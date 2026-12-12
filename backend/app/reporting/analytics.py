# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/reporting/analytics.py)
#   Purpose   : Authoritative Pandas metrics: availability, uptime/downtime, incidents, resolution
#               rate, MTTR, MTBF, SLA compliance, comparisons, recurring issues, findings.
#   Data flow : DF-6 (analytics step)
#   Input     : PeriodData
#   Output    : Kpis / Analysis
#   Used by   : reporting/service.py, agents/tools.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Authoritative report metrics computed with Pandas (never by the LLM).

Formulas
--------
* availability_pct   = Σ uptime_minutes / Σ (uptime_minutes + downtime_minutes) × 100 over device-days
* uptime_hours       = Σ uptime_minutes / 60;   downtime_hours = Σ downtime_minutes / 60
* incident_count     = incidents opened within the period
* resolution_rate    = resolved incidents / incident_count × 100
* MTTR (hours)       = mean(resolved_at − opened_at) over resolved incidents opened in the period
* MTBF (hours)       = Σ uptime hours / number of service-affecting failures (critical + high incidents)
* SLA compliance     = devices with period availability ≥ target / devices with availability data × 100
* recurring issue    = same error code on the same device ≥ 3 times in the period
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from app.reporting.collector import PeriodData
from app.reporting.spec import ReportSpec

FORMULAS = {
    "availability_pct": "Σ uptime_minutes / Σ (uptime_minutes + downtime_minutes) × 100 (device-days in period)",
    "uptime_hours": "Σ uptime_minutes / 60",
    "downtime_hours": "Σ downtime_minutes / 60",
    "incident_count": "Number of incidents opened within the period",
    "resolution_rate_pct": "Resolved incidents / incident_count × 100",
    "mttr_hours": "Mean of (resolved_at − opened_at) for resolved incidents opened in the period",
    "mtbf_hours": "Σ uptime hours / count of service-affecting (critical + high) incidents",
    "sla_compliance_pct": "Devices with availability ≥ SLA target / devices with availability data × 100",
    "recurring_issue": "Same error code on the same device at least 3 times in the period",
}
FAILURE_SEVERITIES = {"critical", "high"}
RECURRING_THRESHOLD = 3


def _r(value: float | None, digits: int = 2) -> float | None:
    if value is None or (isinstance(value, float) and (np.isnan(value) or np.isinf(value))):
        return None
    return round(float(value), digits)


@dataclass
class Kpis:
    device_count: int = 0
    site_count: int = 0
    availability_pct: float | None = None
    uptime_hours: float | None = None
    downtime_hours: float | None = None
    incident_count: int = 0
    open_count: int = 0
    resolved_count: int = 0
    resolution_rate_pct: float | None = None
    mttr_hours: float | None = None
    mtbf_hours: float | None = None
    failure_count: int = 0
    sla_target: float = 99.0
    sla_compliance_pct: float | None = None
    sla_breaches: int = 0
    by_severity: dict[str, int] = field(default_factory=dict)
    top_error_codes: list[dict[str, Any]] = field(default_factory=list)
    formulas: dict[str, str] = field(default_factory=lambda: dict(FORMULAS))

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("formulas", None)
        return d


@dataclass
class Analysis:
    kpis: Kpis
    previous: Kpis | None
    comparison: dict[str, dict[str, float | None]]
    device_table: list[dict[str, Any]]
    site_table: list[dict[str, Any]]
    daily: list[dict[str, Any]]
    incidents: list[dict[str, Any]]
    recurring: list[dict[str, Any]]
    sla_breaches: list[dict[str, Any]]
    error_code_table: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "kpis": self.kpis.to_dict(), "previous": self.previous.to_dict() if self.previous else None,
            "comparison": self.comparison, "device_table": self.device_table, "site_table": self.site_table,
            "daily": self.daily, "recurring": self.recurring, "sla_breaches": self.sla_breaches,
            "error_code_table": self.error_code_table, "formulas": FORMULAS,
        }


def _frames(data: PeriodData) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    avail = pd.DataFrame(data.availability, columns=["device_id", "site_id", "date", "uptime_minutes", "downtime_minutes", "availability_pct"])
    for col in ("uptime_minutes", "downtime_minutes"):
        avail[col] = pd.to_numeric(avail[col], errors="coerce")
    avail = avail.dropna(subset=["uptime_minutes", "downtime_minutes"])
    inc = pd.DataFrame(data.incidents, columns=["id", "device_id", "site_id", "title", "severity", "status", "error_code", "category", "opened_at", "resolved_at"])
    inc["opened_at"] = pd.to_datetime(inc["opened_at"], utc=True, errors="coerce")
    inc["resolved_at"] = pd.to_datetime(inc["resolved_at"], utc=True, errors="coerce")
    dev = pd.DataFrame(data.devices, columns=["id", "name", "site_id", "type", "status", "error_code"])
    return avail, inc, dev


def compute_kpis(data: PeriodData, spec: ReportSpec) -> Kpis:
    avail, inc, dev = _frames(data)
    k = Kpis(sla_target=spec.sla_target)
    k.device_count = int(dev["id"].nunique()) if not dev.empty else int(avail["device_id"].nunique())
    k.site_count = len(data.sites) or int(dev["site_id"].nunique() if not dev.empty else 0)
    if not avail.empty:
        up, down = float(avail["uptime_minutes"].sum()), float(avail["downtime_minutes"].sum())
        k.uptime_hours = _r(up / 60, 1)
        k.downtime_hours = _r(down / 60, 1)
        k.availability_pct = _r(up / (up + down) * 100, 3) if up + down > 0 else None
        per_dev = avail.groupby("device_id")[["uptime_minutes", "downtime_minutes"]].sum()
        per_dev["pct"] = per_dev["uptime_minutes"] / (per_dev["uptime_minutes"] + per_dev["downtime_minutes"]) * 100
        compliant = int((per_dev["pct"] >= spec.sla_target).sum())
        k.sla_compliance_pct = _r(compliant / len(per_dev) * 100, 2) if len(per_dev) else None
        k.sla_breaches = len(per_dev) - compliant
    k.incident_count = len(inc)
    if not inc.empty:
        resolved = inc.dropna(subset=["resolved_at", "opened_at"])
        k.resolved_count = len(resolved)
        k.open_count = k.incident_count - k.resolved_count
        k.resolution_rate_pct = _r(k.resolved_count / k.incident_count * 100, 1)
        if not resolved.empty:
            durations = (resolved["resolved_at"] - resolved["opened_at"]).dt.total_seconds() / 3600
            k.mttr_hours = _r(durations[durations >= 0].mean(), 2)
        k.by_severity = {str(a): int(b) for a, b in inc["severity"].value_counts().items()}
        codes = inc["error_code"].dropna().value_counts().head(10)
        k.top_error_codes = [{"error_code": str(c), "count": int(n)} for c, n in codes.items()]
        k.failure_count = int(inc["severity"].isin(FAILURE_SEVERITIES).sum())
    if k.failure_count and k.uptime_hours is not None:
        k.mtbf_hours = _r(k.uptime_hours / k.failure_count, 1)
    return k


def _delta(cur: float | None, prev: float | None) -> dict[str, float | None]:
    if cur is None or prev is None:
        return {"current": cur, "previous": prev, "delta": None, "delta_pct": None}
    delta = cur - prev
    return {"current": cur, "previous": prev, "delta": _r(delta, 3),
            "delta_pct": _r(delta / prev * 100, 1) if prev else None}


def analyze(current: PeriodData, previous: PeriodData | None, spec: ReportSpec) -> Analysis:
    kpis = compute_kpis(current, spec)
    prev_kpis = compute_kpis(previous, spec) if previous is not None else None
    comparison = {}
    if prev_kpis is not None:
        for key in ("availability_pct", "incident_count", "mttr_hours", "mtbf_hours", "resolution_rate_pct", "sla_compliance_pct", "downtime_hours"):
            comparison[key] = _delta(getattr(kpis, key), getattr(prev_kpis, key))

    avail, inc, dev = _frames(current)
    device_names = {d.get("id"): d for d in current.devices}
    site_names = {s.get("id"): s.get("name") for s in current.sites}

    device_table: list[dict[str, Any]] = []
    sla_breaches: list[dict[str, Any]] = []
    if not avail.empty:
        g = avail.groupby(["device_id", "site_id"])[["uptime_minutes", "downtime_minutes"]].sum().reset_index()
        g["availability_pct"] = g["uptime_minutes"] / (g["uptime_minutes"] + g["downtime_minutes"]) * 100
        inc_counts = inc.groupby("device_id").size() if not inc.empty else pd.Series(dtype=int)
        for row in g.sort_values("availability_pct").itertuples():
            d = device_names.get(row.device_id, {})
            entry = {
                "device_id": row.device_id, "device_name": d.get("name"), "site_id": row.site_id,
                "type": d.get("type"), "status": d.get("status"),
                "availability_pct": _r(row.availability_pct, 3), "downtime_hours": _r(row.downtime_minutes / 60, 2),
                "incidents": int(inc_counts.get(row.device_id, 0)), "meets_sla": bool(row.availability_pct >= spec.sla_target),
            }
            device_table.append(entry)
            if not entry["meets_sla"]:
                sla_breaches.append(entry)

    site_table: list[dict[str, Any]] = []
    if not avail.empty:
        s = avail.groupby("site_id")[["uptime_minutes", "downtime_minutes"]].sum()
        s["availability_pct"] = s["uptime_minutes"] / (s["uptime_minutes"] + s["downtime_minutes"]) * 100
        site_inc = inc.groupby("site_id").size() if not inc.empty else pd.Series(dtype=int)
        site_mttr = {}
        if not inc.empty:
            res = inc.dropna(subset=["resolved_at"]).copy()
            res["h"] = (res["resolved_at"] - res["opened_at"]).dt.total_seconds() / 3600
            site_mttr = res.groupby("site_id")["h"].mean().to_dict()
        dev_per_site = avail.groupby("site_id")["device_id"].nunique()
        for site_id, row in s.sort_values("availability_pct").iterrows():
            site_table.append({
                "site_id": site_id, "site_name": site_names.get(site_id, site_id),
                "devices": int(dev_per_site.get(site_id, 0)), "availability_pct": _r(row["availability_pct"], 3),
                "downtime_hours": _r(row["downtime_minutes"] / 60, 1), "incidents": int(site_inc.get(site_id, 0)),
                "mttr_hours": _r(site_mttr.get(site_id), 2),
            })

    daily: list[dict[str, Any]] = []
    if not avail.empty:
        dd = avail.groupby("date")[["uptime_minutes", "downtime_minutes"]].sum()
        dd["availability_pct"] = dd["uptime_minutes"] / (dd["uptime_minutes"] + dd["downtime_minutes"]) * 100
        inc_day = inc.groupby(inc["opened_at"].dt.strftime("%Y-%m-%d")).size() if not inc.empty else pd.Series(dtype=int)
        for day, row in dd.sort_index().iterrows():
            daily.append({"date": str(day), "availability_pct": _r(row["availability_pct"], 3),
                          "downtime_hours": _r(row["downtime_minutes"] / 60, 2), "incidents": int(inc_day.get(day, 0))})

    recurring: list[dict[str, Any]] = []
    error_code_table: list[dict[str, Any]] = []
    incidents_out: list[dict[str, Any]] = []
    if not inc.empty:
        rc = inc.dropna(subset=["error_code"]).groupby(["device_id", "error_code"]).size().reset_index(name="n")
        for row in rc[rc["n"] >= RECURRING_THRESHOLD].sort_values("n", ascending=False).itertuples():
            recurring.append({"device_id": row.device_id, "device_name": device_names.get(row.device_id, {}).get("name"),
                              "error_code": row.error_code, "occurrences": int(row.n)})
        ec = inc.dropna(subset=["error_code"]).copy()
        ec["h"] = (ec["resolved_at"] - ec["opened_at"]).dt.total_seconds() / 3600
        agg = ec.groupby("error_code").agg(count=("id", "size"), devices=("device_id", "nunique"), mttr=("h", "mean"))
        for code, row in agg.sort_values("count", ascending=False).iterrows():
            error_code_table.append({"error_code": code, "incidents": int(row["count"]), "devices": int(row["devices"]),
                                     "mttr_hours": _r(row["mttr"], 2)})
        for row in inc.sort_values("opened_at", ascending=False).itertuples():
            dur = (row.resolved_at - row.opened_at).total_seconds() / 3600 if pd.notna(row.resolved_at) and pd.notna(row.opened_at) else None
            incidents_out.append({
                "id": row.id, "device_id": row.device_id, "site_id": row.site_id, "title": row.title,
                "severity": row.severity, "status": row.status, "error_code": row.error_code,
                "opened_at": row.opened_at.isoformat() if pd.notna(row.opened_at) else None,
                "resolved_at": row.resolved_at.isoformat() if pd.notna(row.resolved_at) else None,
                "duration_hours": _r(dur, 2),
            })

    return Analysis(kpis=kpis, previous=prev_kpis, comparison=comparison, device_table=device_table,
                    site_table=site_table, daily=daily, incidents=incidents_out, recurring=recurring,
                    sla_breaches=sla_breaches, error_code_table=error_code_table)


def findings(analysis: Analysis, spec: ReportSpec) -> list[str]:
    """Deterministic findings derived from computed metrics."""
    k = analysis.kpis
    out: list[str] = []
    if k.availability_pct is not None:
        status = "meets" if k.availability_pct >= spec.sla_target else "is below"
        out.append(f"Overall availability of {k.availability_pct}% {status} the {spec.sla_target}% target.")
    if k.sla_breaches:
        out.append(f"{k.sla_breaches} device(s) breached the SLA target; the lowest was "
                   f"{analysis.sla_breaches[0]['device_id']} at {analysis.sla_breaches[0]['availability_pct']}%.")
    if k.top_error_codes:
        top = k.top_error_codes[0]
        out.append(f"Fault code {top['error_code']} was the most frequent ({top['count']} incidents).")
    if analysis.recurring:
        r = analysis.recurring[0]
        out.append(f"{len(analysis.recurring)} recurring device/fault combinations detected; e.g. {r['device_id']} "
                   f"raised {r['error_code']} {r['occurrences']} times.")
    if analysis.site_table:
        worst = analysis.site_table[0]
        out.append(f"Lowest-performing site: {worst['site_name']} ({worst['availability_pct']}% availability, "
                   f"{worst['incidents']} incidents).")
    comp = analysis.comparison
    d = comp.get("mttr_hours", {}).get("delta")
    if d is not None:
        out.append(f"MTTR {'increased' if d > 0 else 'decreased' if d < 0 else 'was unchanged'} by {abs(d):.2f} h versus the previous period.")
    if k.open_count:
        out.append(f"{k.open_count} incident(s) opened in the period remain unresolved.")
    return out
