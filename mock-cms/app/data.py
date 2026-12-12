# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mock-cms/app/data.py)
#   Purpose   : Deterministic synthetic CMS dataset (sites, 60 devices, incidents, availability,
#               logs, telemetry, error scenarios), flagged as mock.
#   Data flow : DF-3 (dev data source)
#   Input     : seed + current hour
#   Output    : MockDataset
#   Used by   : mock-cms/app/main.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Deterministic mock CMS dataset.

All records are synthetic and flagged ``"_mock": true``. Field names intentionally differ from the
PMIJ canonical model (e.g. ``device_name``, ``state``, ``site.id``) so the configurable field
mapping in the MCP server is exercised exactly as it will be against the real Rails CMS.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

SEED = 20260101
HISTORY_DAYS = 120

SITES = [
    ("SITE-01", "North Terminal", "NT", "North", "Jl. Pelabuhan Utara 1", "Asia/Jakarta"),
    ("SITE-02", "Harbor Operations Center", "HOC", "Central", "Jl. Dermaga 7", "Asia/Jakarta"),
    ("SITE-03", "East Logistics Park", "ELP", "East", "Kawasan Industri Timur 12", "Asia/Jakarta"),
    ("SITE-04", "Central Station", "CS", "Central", "Jl. Stasiun Pusat 3", "Asia/Jakarta"),
    ("SITE-05", "West Distribution Center", "WDC", "West", "Jl. Gudang Barat 22", "Asia/Jakarta"),
]

DEVICE_TYPES = [
    ("media_player", "PMX-400"),
    ("display_controller", "DCX-220"),
    ("network_gateway", "NGW-10"),
    ("sensor_controller", "SCU-8"),
    ("kiosk", "KSK-15"),
]

# Error scenarios mapped to the sample knowledge base.
ERROR_SCENARIOS = {
    "E-1042": ("Display controller timeout", "display_controller", "hardware", "high"),
    "E-2001": ("Network unreachable", "network_gateway", "network", "critical"),
    "E-3107": ("Storage capacity exhausted", "media_player", "storage", "medium"),
    "E-4410": ("Thermal threshold exceeded", "kiosk", "hardware", "high"),
    "E-5002": ("Content synchronisation failure", "media_player", "software", "medium"),
    "E-6100": ("Power supply fault", "sensor_controller", "power", "critical"),
    "E-7203": ("TLS certificate expired", "network_gateway", "security", "high"),
}

LOG_MESSAGES = {
    "INFO": [
        "Heartbeat acknowledged",
        "Content playlist refreshed",
        "Scheduled health check passed",
        "Configuration checksum verified",
    ],
    "WARN": [
        "Response latency above threshold ({lat} ms)",
        "Disk usage at {disk}%",
        "Temperature rising: {temp} C",
        "Retrying upstream connection (attempt {n})",
    ],
}


def _now() -> datetime:
    return datetime.now(UTC).replace(minute=0, second=0, microsecond=0)


def _rng(*parts: object) -> random.Random:
    digest = hashlib.sha256("|".join(str(p) for p in (SEED, *parts)).encode()).hexdigest()
    return random.Random(int(digest[:16], 16))


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat().replace("+00:00", "Z") if dt else None


@dataclass
class MockDataset:
    generated_at: datetime
    sites: list[dict[str, Any]] = field(default_factory=list)
    devices: list[dict[str, Any]] = field(default_factory=list)
    incidents: list[dict[str, Any]] = field(default_factory=list)
    availability: list[dict[str, Any]] = field(default_factory=list)

    def device(self, device_id: str) -> dict[str, Any] | None:
        return next((d for d in self.devices if d["device_id"] == device_id), None)

    def site(self, site_id: str) -> dict[str, Any] | None:
        return next((s for s in self.sites if s["site_code"] == site_id), None)


def build_dataset(device_count: int = 60) -> MockDataset:
    now = _now()
    ds = MockDataset(generated_at=now)
    rng = _rng("dataset")

    for code, name, short, region, address, tz in SITES:
        ds.sites.append(
            {
                "site_code": code,
                "site_name": name,
                "short_name": short,
                "region_name": region,
                "street_address": address,
                "tz": tz,
                "is_active": True,
                "_mock": True,
            }
        )

    problem_codes = list(ERROR_SCENARIOS)
    for i in range(1, device_count + 1):
        site = SITES[(i - 1) % len(SITES)]
        dtype, model = DEVICE_TYPES[(i - 1) % len(DEVICE_TYPES)]
        device_id = f"DEV-{i:04d}"
        state = "online"
        error_code = None
        # Deterministic error scenarios: ~1 in 6 devices currently has a problem.
        if i % 6 == 0:
            error_code = problem_codes[(i // 6) % len(problem_codes)]
            state = "offline" if ERROR_SCENARIOS[error_code][3] in {"critical", "high"} else "degraded"
        elif i % 17 == 0:
            state = "maintenance"
        last_seen = now - (timedelta(hours=rng.randint(2, 30)) if state == "offline" else timedelta(minutes=rng.randint(1, 4)))
        ds.devices.append(
            {
                "device_id": device_id,
                "device_name": f"{site[2]}-{dtype.replace('_', '-').upper()}-{i:02d}",
                "site": {"id": site[0], "name": site[1]},
                "kind": dtype,
                "hardware": {"model": model, "serial": f"SN{hashlib.md5(device_id.encode()).hexdigest()[:10].upper()}"},  # noqa: S324
                "network": {"ip": f"10.{10 + (i - 1) % 5}.{(i // 50) + 1}.{(i % 250) + 1}"},
                "firmware": f"{2 + i % 2}.{i % 7}.{i % 4}",
                "state": state,
                "last_heartbeat": _iso(last_seen),
                "last_error_code": error_code,
                "installed_on": _iso(now - timedelta(days=200 + i * 3)),
                "labels": [dtype, site[2].lower()],
                "_mock": True,
            }
        )

    # Incidents over the history window. Devices with chronic issues get recurring incidents.
    inc_id = 1
    for day in range(HISTORY_DAYS, -1, -1):
        day_start = now - timedelta(days=day)
        day_rng = _rng("incidents", day)
        for _ in range(day_rng.randint(0, 4)):
            dev = ds.devices[day_rng.randrange(len(ds.devices))]
            idx = int(dev["device_id"][-4:])
            if dev["last_error_code"] and day_rng.random() < 0.6:
                code = dev["last_error_code"]
            else:
                code = problem_codes[(idx + day) % len(problem_codes)]
            title, _, category, severity = ERROR_SCENARIOS[code]
            opened = day_start - timedelta(hours=day_rng.randint(0, 23), minutes=day_rng.randint(0, 59))
            resolved: datetime | None = opened + timedelta(minutes=day_rng.randint(15, 600))
            status = "resolved"
            if day <= 2 and day_rng.random() < 0.5:
                resolved, status = None, day_rng.choice(["open", "acknowledged"])
            if resolved and resolved > now:
                resolved, status = None, "open"
            ds.incidents.append(
                {
                    "incident_no": f"INC-{inc_id:05d}",
                    "device_ref": dev["device_id"],
                    "site_ref": dev["site"]["id"],
                    "summary": f"{title} on {dev['device_name']}",
                    "priority": severity,
                    "state": status,
                    "fault_code": code,
                    "category": category,
                    "opened_at": _iso(opened),
                    "closed_at": _iso(resolved),
                    "resolution_notes": "Resolved per documented procedure" if resolved else None,
                    "_mock": True,
                }
            )
            inc_id += 1
    ds.incidents.sort(key=lambda r: r["opened_at"], reverse=True)

    # Daily availability: downtime derived from incidents + small random noise.
    downtime_by_dev_day: dict[tuple[str, str], int] = {}
    for inc in ds.incidents:
        opened = datetime.fromisoformat(inc["opened_at"].replace("Z", "+00:00"))
        closed = datetime.fromisoformat(inc["closed_at"].replace("Z", "+00:00")) if inc["closed_at"] else now
        if inc["priority"] in {"critical", "high"}:
            key = (inc["device_ref"], opened.date().isoformat())
            downtime_by_dev_day[key] = downtime_by_dev_day.get(key, 0) + int(
                min(1440, (closed - opened).total_seconds() // 60)
            )
    for dev in ds.devices:
        for day in range(HISTORY_DAYS, 0, -1):
            date = (now - timedelta(days=day)).date().isoformat()
            r = _rng("avail", dev["device_id"], date)
            down = downtime_by_dev_day.get((dev["device_id"], date), 0) + (r.randint(0, 12) if r.random() < 0.2 else 0)
            down = min(down, 1440)
            ds.availability.append(
                {
                    "device_ref": dev["device_id"],
                    "site_ref": dev["site"]["id"],
                    "day": date,
                    "up_minutes": 1440 - down,
                    "down_minutes": down,
                    "availability": round((1440 - down) / 1440 * 100, 3),
                    "_mock": True,
                }
            )
    return ds


def device_logs(ds: MockDataset, device: dict[str, Any], hours: int = 48, limit: int = 100) -> list[dict[str, Any]]:
    now = ds.generated_at
    rows: list[dict[str, Any]] = []
    for h in range(hours):
        ts = now - timedelta(hours=h)
        r = _rng("logs", device["device_id"], h)
        level = "INFO"
        msg = r.choice(LOG_MESSAGES["INFO"])
        code = None
        if device["last_error_code"] and h < 12 and r.random() < 0.6:
            level, code = "ERROR", device["last_error_code"]
            msg = f"{ERROR_SCENARIOS[code][0]} ({code})"
        elif r.random() < 0.15:
            level = "WARN"
            msg = r.choice(LOG_MESSAGES["WARN"]).format(
                lat=r.randint(250, 900), disk=r.randint(80, 97), temp=r.randint(60, 78), n=r.randint(2, 5)
            )
        rows.append(
            {
                "ts": _iso(ts - timedelta(minutes=r.randint(0, 59))),
                "severity": level,
                "text": msg,
                "code": code,
                "device_ref": device["device_id"],
                "_mock": True,
            }
        )
    return rows[:limit]


def device_metrics(ds: MockDataset, device: dict[str, Any], hours: int = 24) -> list[dict[str, Any]]:
    now = ds.generated_at
    code = device["last_error_code"]
    points = []
    for h in range(hours, 0, -1):
        r = _rng("metrics", device["device_id"], h)
        temp = r.uniform(38, 55) + (25 if code == "E-4410" else 0)
        disk = r.uniform(40, 70) + (28 if code == "E-3107" else 0)
        latency = r.uniform(20, 80) + (900 if code == "E-2001" else 0)
        points.append(
            {
                "at": _iso(now - timedelta(hours=h)),
                "cpu_pct": round(r.uniform(5, 60), 1),
                "mem_pct": round(r.uniform(30, 75), 1),
                "temp_c": round(temp, 1),
                "disk_pct": round(min(disk, 100), 1),
                "latency_ms": round(latency, 1),
                "online": device["state"] != "offline" or h > 12,
                "_mock": True,
            }
        )
    return points
