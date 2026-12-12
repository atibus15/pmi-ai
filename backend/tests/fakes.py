# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/fakes.py)
#   Purpose   : Deterministic fakes: MCP client with site enforcement and synthetic CMS data; in-
#               memory object storage.
#   Data flow : tests for DF-3, DF-6
#   Input     : -
#   Output    : fake tool results / stored bytes
#   Used by   : tests/conftest.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Deterministic test doubles: MCP client (with site enforcement) and object storage."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from app.mcp.client import CMS_TOOL_NAMES, McpToolError, McpToolInfo
from app.security.permissions import Principal

NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

DEVICES = [
    {"id": "DEV-0001", "name": "NT-MEDIA-01", "site_id": "SITE-01", "type": "media_player", "status": "online", "error_code": None},
    {"id": "DEV-0006", "name": "NT-DISPLAY-06", "site_id": "SITE-01", "type": "display_controller", "status": "offline",
     "error_code": "E-1042"},
    {"id": "DEV-0002", "name": "HOC-GW-02", "site_id": "SITE-02", "type": "network_gateway", "status": "offline",
     "error_code": "E-2001"},
    {"id": "DEV-0003", "name": "HOC-KIOSK-03", "site_id": "SITE-02", "type": "kiosk", "status": "degraded", "error_code": "E-4410"},
]
SITES = [{"id": "SITE-01", "name": "North Terminal", "region": "North", "device_count": 2},
         {"id": "SITE-02", "name": "Harbor Operations Center", "region": "Central", "device_count": 2}]


def _incidents() -> list[dict[str, Any]]:
    out = []
    for n, (dev, code, sev, hours_ago, dur) in enumerate([
        ("DEV-0006", "E-1042", "high", 30, 2.0), ("DEV-0006", "E-1042", "high", 60, 1.0), ("DEV-0006", "E-1042", "high", 90, 3.0),
        ("DEV-0002", "E-2001", "critical", 20, 4.0), ("DEV-0003", "E-4410", "medium", 10, None),
    ], start=1):
        dev_row = next(d for d in DEVICES if d["id"] == dev)
        opened = NOW - timedelta(hours=hours_ago)
        out.append({"id": f"INC-{n:05d}", "device_id": dev, "site_id": dev_row["site_id"], "title": f"{code} on {dev}",
                    "severity": sev, "status": "resolved" if dur else "open", "error_code": code, "category": "hardware",
                    "opened_at": opened.isoformat(), "resolved_at": (opened + timedelta(hours=dur)).isoformat() if dur else None})
    return out


INCIDENTS = _incidents()


def _availability() -> list[dict[str, Any]]:
    rows = []
    for day in range(1, 15):
        date = (NOW - timedelta(days=day)).date().isoformat()
        for d in DEVICES:
            down = {"DEV-0006": 90, "DEV-0002": 240}.get(d["id"], 0) if day % 3 == 0 else 0
            rows.append({"device_id": d["id"], "site_id": d["site_id"], "date": date, "uptime_minutes": 1440 - down,
                         "downtime_minutes": down, "availability_pct": round((1440 - down) / 14.4, 3)})
    return rows


AVAILABILITY = _availability()
SCHEMAS = {name: {"type": "object", "properties": {}, "additionalProperties": True} for name in CMS_TOOL_NAMES}
SCHEMAS["get_device_status"] = {"type": "object", "properties": {"device_id": {"type": "string"}}, "required": ["device_id"]}


class FakeMcpClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], str]] = []

    async def list_tools(self, principal: Principal | None = None, **_: Any) -> list[McpToolInfo]:
        return [McpToolInfo(name=n, description=f"fake {n}", input_schema=SCHEMAS[n]) for n in CMS_TOOL_NAMES]

    @staticmethod
    def _visible(p: Principal, site: str | None) -> bool:
        return p.site_ids is None or site in p.site_ids

    def _meta(self, **kw: Any) -> dict[str, Any]:
        return {"source": "cms", "mock_data": True, "truncated": False, **kw}

    def _device(self, p: Principal, device_id: str) -> dict[str, Any]:
        dev = next((d for d in DEVICES if d["id"] == device_id), None)
        if dev is None or not self._visible(p, dev["site_id"]):
            raise McpToolError("not_found: device not found or not accessible", code="not_found")
        return dev

    async def call_tool(self, name: str, arguments: dict[str, Any], principal: Principal) -> dict[str, Any]:
        self.calls.append((name, arguments, str(principal.user_id)))
        p = principal
        if name in {"get_device_logs", "get_device_metrics"} and "cms:diagnose" not in p.permissions:
            raise McpToolError("forbidden: missing permission cms:diagnose", code="forbidden")
        if "cms:read" not in p.permissions:
            raise McpToolError("forbidden: missing permission cms:read", code="forbidden")
        site = arguments.get("site_id")
        if site and not self._visible(p, site):
            raise McpToolError("forbidden: no access to this site", code="forbidden")
        vis = lambda rows: [r for r in rows if self._visible(p, r.get("site_id")) and (not site or r.get("site_id") == site)]  # noqa: E731
        if name == "list_devices":
            rows = vis(DEVICES)
            if arguments.get("status"):
                rows = [r for r in rows if r["status"] == arguments["status"]]
            return {"data": rows[: arguments.get("limit", 50)], "meta": self._meta(count=len(rows))}
        if name == "get_offline_devices":
            rows = [r for r in vis(DEVICES) if r["status"] == "offline"]
            return {"data": rows, "meta": self._meta(count=len(rows))}
        if name == "get_device":
            return {"data": self._device(p, arguments["device_id"]), "meta": self._meta()}
        if name == "get_device_status":
            dev = self._device(p, arguments["device_id"])
            return {"data": {"device_id": dev["id"], "status": dev["status"], "error_code": dev["error_code"], "site_id": dev["site_id"],
                             "temperature_c": 48.0, "disk_pct": 55.0, "latency_ms": 40.0}, "meta": self._meta()}
        if name == "get_device_logs":
            dev = self._device(p, arguments["device_id"])
            rows = [{"timestamp": NOW.isoformat(), "level": "ERROR", "message": f"fault ({dev['error_code']})",
                     "error_code": dev["error_code"]}] if dev["error_code"] else []
            return {"data": rows, "meta": self._meta(levels={"ERROR": len(rows)})}
        if name == "get_device_metrics":
            self._device(p, arguments["device_id"])
            return {"data": {"points": [], "summary": {"temperature_c": {"min": 40, "avg": 45, "max": 50}}}, "meta": self._meta()}
        if name == "list_sites":
            return {"data": [s for s in SITES if self._visible(p, s["id"])], "meta": self._meta()}
        if name == "get_site":
            s = next((x for x in SITES if x["id"] == arguments["site_id"]), None)
            if s is None or not self._visible(p, s["id"]):
                raise McpToolError("not_found: site not found or not accessible", code="not_found")
            return {"data": s, "meta": self._meta()}
        if name == "list_incidents":
            rows = vis(INCIDENTS)
            start, end = arguments.get("start"), arguments.get("end")
            if start:
                rows = [r for r in rows if r["opened_at"] >= datetime.fromisoformat(start).replace(tzinfo=UTC).isoformat()[:10]]
            if end:
                rows = [r for r in rows if r["opened_at"][:10] < end[:10]]
            return {"data": rows[: arguments.get("limit", 50)], "meta": self._meta(count=len(rows))}
        if name == "get_incident":
            inc = next((i for i in INCIDENTS if i["id"] == arguments["incident_id"]), None)
            if inc is None or not self._visible(p, inc["site_id"]):
                raise McpToolError("not_found: incident not found or not accessible", code="not_found")
            return {"data": inc, "meta": self._meta()}
        if name == "get_incident_statistics":
            rows = vis(INCIDENTS)
            return {"data": {"total": len(rows), "by_error_code": dict(Counter(r["error_code"] for r in rows))}, "meta": self._meta()}
        if name == "get_system_health":
            rows = vis(DEVICES)
            return {"data": {"device_total": len(rows), "device_states": dict(Counter(r["status"] for r in rows))}, "meta": self._meta()}
        if name == "get_availability_metrics":
            rows = vis(AVAILABILITY)
            start, end = (arguments.get("start") or "")[:10], (arguments.get("end") or "9999")[:10]
            rows = [r for r in rows if start <= r["date"] < end]
            up, down = sum(r["uptime_minutes"] for r in rows), sum(r["downtime_minutes"] for r in rows)
            return {"data": {"rows": rows, "aggregate": {"rows": len(rows), "uptime_minutes": up, "downtime_minutes": down,
                                                          "availability_pct": round(up / (up + down) * 100, 3) if rows else None}},
                    "meta": self._meta()}
        if name == "get_historical_metrics":
            return {"data": {"metric": "availability", "points": []}, "meta": self._meta()}
        raise McpToolError(f"unknown tool {name}")


class MemoryStorage:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    async def aput_bytes(self, bucket: str, key: str, data: bytes, content_type: str) -> None:
        self.objects[(bucket, key)] = data

    async def aget_bytes(self, bucket: str, key: str) -> bytes:
        return self.objects[(bucket, key)]

    async def adelete(self, bucket: str, key: str) -> None:
        self.objects.pop((bucket, key), None)

    def ping(self, bucket: str) -> bool:
        return True
