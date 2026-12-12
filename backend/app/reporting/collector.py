# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/reporting/collector.py)
#   Purpose   : Collects devices, sites, incidents and availability for the period and previous
#               period through MCP as the report owner; produces data-quality notes.
#   Data flow : DF-6 (collection step) via DF-3
#   Input     : ReportSpec, Principal
#   Output    : ReportData
#   Used by   : reporting/service.py, agents/tools.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Report data collection through the MCP client (same authorization path as the chat agents)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from app.core.logging import get_logger
from app.mcp.client import McpClientProtocol, McpToolError
from app.reporting.spec import ReportSpec
from app.security.permissions import Principal

log = get_logger(__name__)
LIST_LIMIT = 500


@dataclass
class PeriodData:
    start: date
    end: date  # inclusive
    devices: list[dict[str, Any]] = field(default_factory=list)
    sites: list[dict[str, Any]] = field(default_factory=list)
    incidents: list[dict[str, Any]] = field(default_factory=list)
    availability: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "devices": self.devices,
                "sites": self.sites, "incidents": self.incidents, "availability": self.availability}


@dataclass
class ReportData:
    current: PeriodData
    previous: PeriodData | None
    quality_notes: list[str] = field(default_factory=list)
    is_mock: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"current": self.current.to_dict(), "previous": self.previous.to_dict() if self.previous else None,
                "quality_notes": self.quality_notes, "is_mock": self.is_mock}


class _Collector:
    def __init__(self, mcp: McpClientProtocol, principal: Principal) -> None:
        self.mcp = mcp
        self.principal = principal
        self.notes: list[str] = []
        self.is_mock = False

    async def call(self, tool: str, args: dict[str, Any]) -> Any:
        try:
            result = await self.mcp.call_tool(tool, {k: v for k, v in args.items() if v is not None}, self.principal)
        except McpToolError as exc:
            self.notes.append(f"{tool} failed for {args.get('site_id') or 'all sites'}: {exc.code}")
            log.warning("report_collect_failed", tool=tool, error=str(exc))
            return None
        meta = result.get("meta") or {}
        if meta.get("mock_data"):
            self.is_mock = True
        if meta.get("truncated"):
            self.notes.append(f"{tool} results were truncated at the configured limit; totals may be understated.")
        return result.get("data")

    async def period(self, start: date, end: date, site_scope: list[str | None], device_ids: list[str]) -> PeriodData:
        p = PeriodData(start=start, end=end)
        s_iso, e_iso = start.isoformat(), (end + timedelta(days=1)).isoformat()
        for site in site_scope:
            devices = await self.call("list_devices", {"site_id": site, "limit": LIST_LIMIT}) or []
            incidents = await self.call("list_incidents", {"site_id": site, "start": s_iso, "end": e_iso, "limit": LIST_LIMIT}) or []
            avail = await self.call("get_availability_metrics", {"site_id": site, "start": s_iso, "end": e_iso, "limit": 20000})
            p.devices.extend(devices)
            p.incidents.extend(incidents)
            p.availability.extend((avail or {}).get("rows", []))
            if len(incidents) >= LIST_LIMIT:
                self.notes.append(f"Incident list for {site or 'all sites'} reached {LIST_LIMIT} records; older incidents may be missing.")
        if device_ids:
            wanted = set(device_ids)
            p.devices = [d for d in p.devices if d.get("id") in wanted]
            p.incidents = [i for i in p.incidents if i.get("device_id") in wanted]
            p.availability = [a for a in p.availability if a.get("device_id") in wanted]
        # Deduplicate (sites may overlap if CMS ignores filters)
        p.devices = list({d.get("id"): d for d in p.devices}.values())
        p.incidents = list({i.get("id"): i for i in p.incidents}.values())
        return p


async def collect_report_data(
    spec: ReportSpec, principal: Principal, mcp: McpClientProtocol, *, include_previous: bool = True
) -> ReportData:
    collector = _Collector(mcp, principal)
    permitted = principal.filter_sites(spec.site_ids or None)
    site_scope: list[str | None] = list(permitted) if permitted else [None]
    sites = await collector.call("list_sites", {}) or []
    current = await collector.period(spec.period_start, spec.period_end, site_scope, spec.device_ids)
    current.sites = [s for s in sites if not permitted or s.get("id") in permitted]
    previous = None
    if include_previous and spec.compare_previous:
        ps, pe = spec.previous_period()
        previous = await collector.period(ps, pe, site_scope, spec.device_ids)
        previous.sites = current.sites
    notes = collector.notes
    if not current.availability:
        notes.append("No availability data was returned for the period; availability KPIs are unavailable.")
    devices_with_avail = {a.get("device_id") for a in current.availability}
    missing = [d.get("id") for d in current.devices if d.get("id") not in devices_with_avail]
    if missing and current.availability:
        notes.append(f"{len(missing)} device(s) have no availability records in the period and are excluded from availability KPIs.")
    unresolved = sum(1 for i in current.incidents if not i.get("resolved_at"))
    if unresolved:
        notes.append(f"{unresolved} incident(s) are still open and are excluded from MTTR.")
    if collector.is_mock:
        notes.insert(0, "This report was generated from MOCK CMS data (development environment).")
    return ReportData(current=current, previous=previous, quality_notes=notes, is_mock=collector.is_mock)
