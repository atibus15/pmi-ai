# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mock-cms/app/main.py)
#   Purpose   : Mock CMS JSON API (dev/test only) with API-key auth, pagination and filters,
#               mirroring the expected Rails CMS endpoints.
#   Data flow : DF-3 (dev CMS)
#   Input     : HTTP GET from the MCP adapter
#   Output    : CMS-shaped JSON with _mock flags
#   Used by   : mcp-server adapter in development
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Mock PMIJ CMS JSON API.

A development/test stand-in for the Ruby on Rails CMS. Every response is flagged as mock data
(``"_mock": true`` and the ``X-PMIJ-Mock-Data`` header). Read-only: no write endpoints exist.
"""

from __future__ import annotations

import hmac
import math
import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from app.data import MockDataset, build_dataset, device_logs, device_metrics
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

API_KEY = os.environ.get("MOCK_CMS_API_KEY", "dev-mock-cms-api-key")
DEVICE_COUNT = int(os.environ.get("MOCK_CMS_DEVICE_COUNT", "60"))

app = FastAPI(title="PMIJ Mock CMS (MOCK DATA)", version="1.0.0", docs_url="/docs")
_dataset: MockDataset | None = None


def dataset() -> MockDataset:
    global _dataset
    # Regenerate hourly so "recent" data stays recent while remaining deterministic per hour.
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    if _dataset is None or _dataset.generated_at != now:
        _dataset = build_dataset(DEVICE_COUNT)
    return _dataset


@app.middleware("http")
async def mock_header(request: Request, call_next: Any) -> Any:
    response = await call_next(request)
    response.headers["X-PMIJ-Mock-Data"] = "true"
    return response


def require_key(x_api_key: str | None = Header(default=None), api_key: str | None = None) -> None:
    # Header (X-API-Key) or query string (?api_key=, like the real PMIJ CMS API).
    key = x_api_key or api_key
    if not key or not hmac.compare_digest(key, API_KEY):
        raise HTTPException(status_code=401, detail="invalid api key")


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"invalid datetime: {value}") from exc
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _sites_filter(site_id: str | None, site_ids: str | None) -> set[str] | None:
    values: set[str] = set()
    if site_id:
        values.add(site_id)
    if site_ids:
        values.update(s.strip() for s in site_ids.split(",") if s.strip())
    return values or None


def paginate(items: list[dict[str, Any]], page: int, per_page: int) -> dict[str, Any]:
    per_page = max(1, min(per_page, 500))
    total = len(items)
    start = (page - 1) * per_page
    return {
        "data": items[start : start + per_page],
        "meta": {"page": page, "per_page": per_page, "total": total, "total_pages": max(1, math.ceil(total / per_page))},
        "_mock": True,
    }


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "mock": True}


@app.get("/api/v1/devices", dependencies=[Depends(require_key)])
def list_devices(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=500),
    site_id: str | None = None,
    site_ids: str | None = None,
    state: str | None = None,
    kind: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    sites = _sites_filter(site_id, site_ids)
    items = [
        d
        for d in dataset().devices
        if (not sites or d["site"]["id"] in sites)
        and (not state or d["state"] == state)
        and (not kind or d["kind"] == kind)
        and (not q or q.lower() in d["device_name"].lower() or q.lower() in d["device_id"].lower())
    ]
    return paginate(items, page, per_page)


@app.get("/api/v1/devices/offline", dependencies=[Depends(require_key)])
def offline_devices(site_id: str | None = None, site_ids: str | None = None) -> dict[str, Any]:
    sites = _sites_filter(site_id, site_ids)
    items = [d for d in dataset().devices if d["state"] == "offline" and (not sites or d["site"]["id"] in sites)]
    return {"data": items, "meta": {"total": len(items)}, "_mock": True}


def _device_or_404(device_id: str) -> dict[str, Any]:
    dev = dataset().device(device_id)
    if not dev:
        raise HTTPException(status_code=404, detail="device not found")
    return dev


@app.get("/api/v1/devices/{device_id}", dependencies=[Depends(require_key)])
def get_device(device_id: str) -> dict[str, Any]:
    return {"data": _device_or_404(device_id), "_mock": True}


@app.get("/api/v1/devices/{device_id}/status", dependencies=[Depends(require_key)])
def get_device_status(device_id: str) -> dict[str, Any]:
    dev = _device_or_404(device_id)
    metrics = device_metrics(dataset(), dev, hours=1)[-1]
    open_incidents = [
        i["incident_no"] for i in dataset().incidents if i["device_ref"] == device_id and i["state"] != "resolved"
    ]
    return {
        "data": {
            "device_ref": device_id,
            "state": dev["state"],
            "last_heartbeat": dev["last_heartbeat"],
            "last_error_code": dev["last_error_code"],
            "cpu_pct": metrics["cpu_pct"],
            "mem_pct": metrics["mem_pct"],
            "temp_c": metrics["temp_c"],
            "disk_pct": metrics["disk_pct"],
            "latency_ms": metrics["latency_ms"],
            "open_incidents": open_incidents,
            "_mock": True,
        },
        "_mock": True,
    }


@app.get("/api/v1/devices/{device_id}/logs", dependencies=[Depends(require_key)])
def get_device_logs(
    device_id: str, hours: int = Query(48, ge=1, le=168), level: str | None = None, limit: int = Query(100, ge=1, le=500)
) -> dict[str, Any]:
    dev = _device_or_404(device_id)
    rows = device_logs(dataset(), dev, hours=hours, limit=500)
    if level:
        rows = [r for r in rows if r["severity"] == level.upper()]
    return {"data": rows[:limit], "meta": {"total": len(rows)}, "_mock": True}


@app.get("/api/v1/devices/{device_id}/metrics", dependencies=[Depends(require_key)])
def get_device_metrics(device_id: str, hours: int = Query(24, ge=1, le=168)) -> dict[str, Any]:
    dev = _device_or_404(device_id)
    return {"data": device_metrics(dataset(), dev, hours=hours), "_mock": True}


@app.get("/api/v1/sites", dependencies=[Depends(require_key)])
def list_sites(page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    counts = Counter(d["site"]["id"] for d in dataset().devices)
    items = [{**s, "device_total": counts[s["site_code"]]} for s in dataset().sites]
    return paginate(items, page, per_page)


@app.get("/api/v1/sites/{site_id}", dependencies=[Depends(require_key)])
def get_site(site_id: str) -> dict[str, Any]:
    site = dataset().site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="site not found")
    devices = [d for d in dataset().devices if d["site"]["id"] == site_id]
    states = Counter(d["state"] for d in devices)
    return {"data": {**site, "device_total": len(devices), "device_states": dict(states)}, "_mock": True}


def _filter_incidents(
    site_ids: set[str] | None,
    device_id: str | None,
    state: str | None,
    priority: str | None,
    start: datetime | None,
    end: datetime | None,
    fault_code: str | None = None,
) -> list[dict[str, Any]]:
    out = []
    for inc in dataset().incidents:
        opened = datetime.fromisoformat(inc["opened_at"].replace("Z", "+00:00"))
        if site_ids and inc["site_ref"] not in site_ids:
            continue
        if device_id and inc["device_ref"] != device_id:
            continue
        if state and inc["state"] != state:
            continue
        if priority and inc["priority"] != priority:
            continue
        if fault_code and inc["fault_code"] != fault_code:
            continue
        if start and opened < start:
            continue
        if end and opened >= end:
            continue
        out.append(inc)
    return out


@app.get("/api/v1/incidents", dependencies=[Depends(require_key)])
def list_incidents(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=500),
    site_id: str | None = None,
    site_ids: str | None = None,
    device_id: str | None = None,
    state: str | None = None,
    priority: str | None = None,
    fault_code: str | None = None,
    opened_from: str | None = Query(None, alias="from"),
    opened_to: str | None = Query(None, alias="to"),
) -> dict[str, Any]:
    items = _filter_incidents(
        _sites_filter(site_id, site_ids), device_id, state, priority, _parse_dt(opened_from), _parse_dt(opened_to), fault_code
    )
    return paginate(items, page, per_page)


@app.get("/api/v1/incidents/statistics", dependencies=[Depends(require_key)])
def incident_statistics(
    site_id: str | None = None,
    site_ids: str | None = None,
    opened_from: str | None = Query(None, alias="from"),
    opened_to: str | None = Query(None, alias="to"),
) -> dict[str, Any]:
    start = _parse_dt(opened_from) or (dataset().generated_at - timedelta(days=30))
    end = _parse_dt(opened_to) or dataset().generated_at
    items = _filter_incidents(_sites_filter(site_id, site_ids), None, None, None, start, end)
    resolved = [i for i in items if i["closed_at"]]
    durations = [
        (datetime.fromisoformat(i["closed_at"][:-1]) - datetime.fromisoformat(i["opened_at"][:-1])).total_seconds() / 60
        for i in resolved
    ]
    return {
        "data": {
            "window": {"from": start.isoformat(), "to": end.isoformat()},
            "total": len(items),
            "open": sum(1 for i in items if i["state"] != "resolved"),
            "resolved": len(resolved),
            "by_priority": dict(Counter(i["priority"] for i in items)),
            "by_fault_code": dict(Counter(i["fault_code"] for i in items).most_common()),
            "by_site": dict(Counter(i["site_ref"] for i in items)),
            "avg_resolution_minutes": round(sum(durations) / len(durations), 1) if durations else None,
            "_mock": True,
        },
        "_mock": True,
    }


@app.get("/api/v1/incidents/{incident_id}", dependencies=[Depends(require_key)])
def get_incident(incident_id: str) -> dict[str, Any]:
    inc = next((i for i in dataset().incidents if i["incident_no"] == incident_id), None)
    if not inc:
        raise HTTPException(status_code=404, detail="incident not found")
    return {"data": inc, "_mock": True}


@app.get("/api/v1/system/health", dependencies=[Depends(require_key)])
def system_health(site_id: str | None = None, site_ids: str | None = None) -> dict[str, Any]:
    sites = _sites_filter(site_id, site_ids)
    devices = [d for d in dataset().devices if not sites or d["site"]["id"] in sites]
    states = Counter(d["state"] for d in devices)
    open_inc = [i for i in dataset().incidents if i["state"] != "resolved" and (not sites or i["site_ref"] in sites)]
    total = len(devices) or 1
    return {
        "data": {
            "checked_at": dataset().generated_at.isoformat(),
            "device_total": len(devices),
            "device_states": dict(states),
            "online_ratio": round(states.get("online", 0) / total, 4),
            "open_incidents": len(open_inc),
            "critical_open_incidents": sum(1 for i in open_inc if i["priority"] == "critical"),
            "services": {"cms_api": "ok", "content_sync": "degraded" if states.get("degraded") else "ok"},
            "_mock": True,
        },
        "_mock": True,
    }


@app.get("/api/v1/availability", dependencies=[Depends(require_key)])
def availability(
    page: int = Query(1, ge=1),
    per_page: int = Query(500, ge=1, le=5000),
    site_id: str | None = None,
    site_ids: str | None = None,
    device_id: str | None = None,
    day_from: str | None = Query(None, alias="from"),
    day_to: str | None = Query(None, alias="to"),
) -> dict[str, Any]:
    sites = _sites_filter(site_id, site_ids)
    start = (_parse_dt(day_from) or dataset().generated_at - timedelta(days=30)).date().isoformat()
    end = (_parse_dt(day_to) or dataset().generated_at).date().isoformat()
    items = [
        a
        for a in dataset().availability
        if start <= a["day"] < end and (not sites or a["site_ref"] in sites) and (not device_id or a["device_ref"] == device_id)
    ]
    return paginate(items, page, per_page)


@app.get("/api/v1/metrics/historical", dependencies=[Depends(require_key)])
def historical_metrics(
    metric: str = Query("availability"),
    site_id: str | None = None,
    site_ids: str | None = None,
    day_from: str | None = Query(None, alias="from"),
    day_to: str | None = Query(None, alias="to"),
) -> dict[str, Any]:
    sites = _sites_filter(site_id, site_ids)
    start = (_parse_dt(day_from) or dataset().generated_at - timedelta(days=30)).date().isoformat()
    end = (_parse_dt(day_to) or dataset().generated_at).date().isoformat()
    if metric not in {"availability", "incidents", "downtime"}:
        raise HTTPException(status_code=422, detail="metric must be availability|incidents|downtime")
    series: dict[str, list[float]] = {}
    if metric in {"availability", "downtime"}:
        for a in dataset().availability:
            if start <= a["day"] < end and (not sites or a["site_ref"] in sites):
                series.setdefault(a["day"], []).append(a["availability"] if metric == "availability" else a["down_minutes"])
        points = [
            {"bucket": day, "value": round(sum(v) / len(v), 3) if metric == "availability" else sum(v)}
            for day, v in sorted(series.items())
        ]
    else:
        counts: Counter[str] = Counter()
        for i in dataset().incidents:
            day = i["opened_at"][:10]
            if start <= day < end and (not sites or i["site_ref"] in sites):
                counts[day] += 1
        points = [{"bucket": d, "value": c} for d, c in sorted(counts.items())]
    return {"data": {"metric": metric, "interval": "day", "points": points, "_mock": True}, "_mock": True}


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse({"error": exc.detail, "_mock": True}, status_code=exc.status_code)
