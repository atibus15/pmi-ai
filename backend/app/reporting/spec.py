# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/reporting/spec.py)
#   Purpose   : Validated ReportSpec (types, period, sites, formats, SLA) and natural-language
#               spec extraction heuristics.
#   Data flow : DF-6 (specification step)
#   Input     : form JSON or chat text
#   Output    : ReportSpec
#   Used by   : api/v1/reports.py, agents, workers/scheduling.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Validated report specification + natural-language extraction heuristics."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Literal, cast

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.config import get_settings
from app.reporting.chart_catalog import DATASETS, family_for, normalize_type, parse_chart_requests


class ReportType(StrEnum):
    OPERATIONS_DAILY = "operations_daily"
    OPERATIONS_WEEKLY = "operations_weekly"
    OPERATIONS_MONTHLY = "operations_monthly"
    DEVICE_HEALTH = "device_health"
    AVAILABILITY = "availability"
    INCIDENT_ANALYSIS = "incident_analysis"
    RECURRING_ISSUES = "recurring_issues"
    SLA_COMPLIANCE = "sla_compliance"
    SITE_PERFORMANCE = "site_performance"
    ROOT_CAUSE = "root_cause"
    CUSTOM = "custom"
    SCENTXP_SESSIONS = "scentxp_sessions"  # ScentXP customer sessions (usage, funnel, flavours) per Pod


REPORT_TITLES = {
    ReportType.OPERATIONS_DAILY: "Daily Operations Report",
    ReportType.OPERATIONS_WEEKLY: "Weekly Operations Report",
    ReportType.OPERATIONS_MONTHLY: "Monthly Operations Report",
    ReportType.DEVICE_HEALTH: "Device Health & Availability Report",
    ReportType.AVAILABILITY: "Availability Report",
    ReportType.INCIDENT_ANALYSIS: "Incident Analysis Report",
    ReportType.RECURRING_ISSUES: "Recurring Issues Report",
    ReportType.SLA_COMPLIANCE: "SLA Compliance Report",
    ReportType.SITE_PERFORMANCE: "Site Performance Report",
    ReportType.ROOT_CAUSE: "Root Cause Analysis Report",
    ReportType.CUSTOM: "Custom Operations Report",
    ReportType.SCENTXP_SESSIONS: "ScentXP Session Report",
}
PODS = ("1A", "1B", "2A", "2B", "3A", "3B")

Format = Literal["pdf", "xlsx", "html"]


class ChartRequest(BaseModel):
    """A chart the user asked for: a chart type and, optionally, which computed figures it shows (see
    ``chart_catalog``). The report draws it first; the figures always come from the analytics engine."""

    type: str = Field(description="chart type, e.g. pie, line, heatmap (synonyms such as donut are accepted)")
    data: str | None = Field(default=None, max_length=40, description="dataset key; empty = the chart's default")
    title: str | None = Field(default=None, max_length=120)

    @field_validator("type")
    @classmethod
    def _type(cls, v: str) -> str:
        return normalize_type(v)

    @field_validator("data")
    @classmethod
    def _data(cls, v: str | None) -> str | None:
        if v in (None, "", "default", "null"):
            return None
        key = str(v).strip().lower()
        if key not in DATASETS:
            raise ValueError(f"unknown chart data {v!r}; use one of {', '.join(DATASETS)}")
        return key
_ID_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")


class ReportSpec(BaseModel):
    report_type: ReportType = ReportType.OPERATIONS_WEEKLY
    title: str | None = Field(default=None, max_length=200)
    period_start: date
    period_end: date  # inclusive
    site_ids: list[str] = Field(default_factory=list, max_length=50)
    device_ids: list[str] = Field(default_factory=list, max_length=200)
    # ScentXP session reports: Pods to include (empty = all Pods).
    pods: list[str] = Field(default_factory=list, max_length=6)
    formats: list[Format] = Field(default_factory=lambda: cast(list[Format], ["pdf", "xlsx"]), min_length=1, max_length=3)
    compare_previous: bool = True
    sla_target: float = Field(default=99.0, ge=50, le=100)
    include_narrative: bool = True
    focus: str | None = Field(default=None, max_length=500)
    charts: list[ChartRequest] = Field(default_factory=list, max_length=12)

    @model_validator(mode="before")
    @classmethod
    def _legacy_chart_type(cls, data: object) -> object:
        # Specs saved on 2026-12-18 carry chart_type ("pie" = a pie of flavour releases) instead of charts.
        if isinstance(data, dict) and "chart_type" in data:
            data = dict(data)
            if data.pop("chart_type") == "pie" and not data.get("charts"):
                data["charts"] = [{"type": "pie", "data": "flavours"}]
        return data

    @field_validator("site_ids", "device_ids")
    @classmethod
    def _ids(cls, values: list[str]) -> list[str]:
        for v in values:
            if not _ID_RE.match(v):
                raise ValueError(f"invalid identifier: {v!r}")
        return list(dict.fromkeys(values))

    @field_validator("pods")
    @classmethod
    def _pods(cls, values: list[str]) -> list[str]:
        out = [str(v).upper().removeprefix("POD").strip() for v in values]
        for v in out:
            if v not in PODS:
                raise ValueError(f"unknown Pod {v!r}; use 1A, 1B, 2A, 2B, 3A or 3B")
        return [p for p in PODS if p in out]

    @field_validator("formats")
    @classmethod
    def _formats(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(values))

    @model_validator(mode="after")
    def _period(self) -> ReportSpec:
        if self.period_end < self.period_start:
            raise ValueError("period_end must not be before period_start")
        max_days = get_settings().report_max_period_days
        if (self.period_end - self.period_start).days + 1 > max_days:
            raise ValueError(f"report period must not exceed {max_days} days")
        today = datetime.now(UTC).date()
        if self.period_start > today:
            raise ValueError("period_start is in the future")
        if self.period_end > today:
            self.period_end = today
        return self

    @property
    def days(self) -> int:
        return (self.period_end - self.period_start).days + 1

    def display_title(self) -> str:
        return self.title or REPORT_TITLES[self.report_type]

    def previous_period(self) -> tuple[date, date]:
        length = timedelta(days=self.days)
        return self.period_start - length, self.period_start - timedelta(days=1)


# ----------------------------------------------------------------------------------- NL heuristics
_SESSION_SIGNALS = (r"scent ?xp|\bsessions?\b|flavou?rs?|fire rate|\bfired\b|scent release|customer journey|\bfunnel\b"
                    r"|flavou?r station")
# Words that ask for a CMS operations report (devices, incidents, availability) rather than ScentXP sessions.
_OPERATIONS_SIGNALS = (r"incident|\bsla\b|service level|availability|uptime|downtime|outage|offline|fault|"
                       r"error code|\bmttr\b|\bmtbf\b|root[- ]cause|\brca\b|recurring|device health|health report")
_TYPE_RULES: list[tuple[str, ReportType]] = [
    (_SESSION_SIGNALS, ReportType.SCENTXP_SESSIONS),
    (r"\bsla\b|service level", ReportType.SLA_COMPLIANCE),
    (r"root[- ]cause|\brca\b", ReportType.ROOT_CAUSE),
    (r"recurring|repeat(ed|ing)? (issue|incident|fault)", ReportType.RECURRING_ISSUES),
    (r"incident", ReportType.INCIDENT_ANALYSIS),
    (r"site performance|per[- ]site|site comparison|sites? report", ReportType.SITE_PERFORMANCE),
    (r"device health|health report|device report", ReportType.DEVICE_HEALTH),
    (r"availability|uptime|downtime", ReportType.AVAILABILITY),
    (r"\bdaily\b|yesterday|today", ReportType.OPERATIONS_DAILY),
    (r"\bmonthly\b|month", ReportType.OPERATIONS_MONTHLY),
    (r"\bweekly\b|week", ReportType.OPERATIONS_WEEKLY),
]


def _period_from_text(text: str, today: date, report_type: ReportType) -> tuple[date, date]:
    t = text.lower()
    m = re.search(r"(\d{4}-\d{2}-\d{2})\s*(?:to|until|-|–|and|through)\s*(\d{4}-\d{2}-\d{2})", t)
    if m:
        return date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))
    m = re.search(r"(?:last|past|previous)\s+(\d{1,3})\s+days?", t)
    if m:
        n = max(1, min(int(m.group(1)), 366))
        return today - timedelta(days=n), today - timedelta(days=1)
    if "yesterday" in t:
        y = today - timedelta(days=1)
        return y, y
    if "today" in t:
        return today, today
    if re.search(r"(last|previous|past) month", t):
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        return last_prev.replace(day=1), last_prev
    if re.search(r"this month|month to date|mtd", t):
        return today.replace(day=1), today
    if re.search(r"(last|previous|past) week", t):
        start = today - timedelta(days=today.weekday() + 7)
        return start, start + timedelta(days=6)
    if re.search(r"this week|week to date", t):
        return today - timedelta(days=today.weekday()), today
    if re.search(r"(last|past) quarter|90 days", t):
        return today - timedelta(days=90), today - timedelta(days=1)
    defaults = {
        ReportType.OPERATIONS_DAILY: 1,
        ReportType.OPERATIONS_MONTHLY: 30,
        ReportType.RECURRING_ISSUES: 30,
        ReportType.ROOT_CAUSE: 30,
        ReportType.SLA_COMPLIANCE: 30,
    }
    n = defaults.get(report_type, 7)
    return today - timedelta(days=n), today - timedelta(days=1)


def charts_from_text(text: str, report_type: ReportType) -> list[ChartRequest]:
    family = family_for(report_type.value)
    return [ChartRequest.model_validate(c) for c in parse_chart_requests(text, family)]


def reconcile_report_type(text: str, spec: ReportSpec) -> ReportSpec:
    """Correct an LLM-extracted report type that contradicts the request.

    A request about flavours / sessions / the flavour station with no operations wording (incidents, SLA,
    availability ...) is a ScentXP session report, whatever type the model chose; otherwise it would run the
    incident pipeline over CMS devices and produce an empty operations report.
    Charts named in the request are kept even when the model left them out.
    """
    spec = _with_text_charts(text, spec)
    if spec.report_type == ReportType.SCENTXP_SESSIONS:
        return spec
    t = text.lower()
    if not re.search(_SESSION_SIGNALS, t) or re.search(_OPERATIONS_SIGNALS, t):
        return spec
    pods: list[str] = []
    if not re.search(r"\b(all|every|each)\s+(?:of\s+)?(?:the\s+)?pods?\b", t):
        found = {m.upper() for m in re.findall(r"(?<![A-Za-z0-9])(?:pod\s*)?([1-3][ab])(?![A-Za-z0-9])", text, re.IGNORECASE)}
        pods = [p for p in PODS if p in found]
    # Session reports are not scoped by CMS site or device.
    spec = spec.model_copy(update={"report_type": ReportType.SCENTXP_SESSIONS, "site_ids": [], "device_ids": [],
                                   "pods": spec.pods or pods})
    return _with_text_charts(text, spec)


def _with_text_charts(text: str, spec: ReportSpec) -> ReportSpec:
    """Use the charts parsed from the text when the model returned none."""
    if spec.charts:
        return spec
    parsed = charts_from_text(text, spec.report_type)
    return spec.model_copy(update={"charts": parsed}) if parsed else spec


def heuristic_report_spec(text: str, *, context_site: str | None = None, context_device: str | None = None) -> ReportSpec:
    t = text.lower()
    report_type = ReportType.OPERATIONS_WEEKLY
    for pattern, rtype in _TYPE_RULES:
        if re.search(pattern, t):
            report_type = rtype
            break
    today = datetime.now(UTC).date()
    start, end = _period_from_text(text, today, report_type)
    formats: list[str] = []
    if "pdf" in t:
        formats.append("pdf")
    if re.search(r"excel|xlsx|spreadsheet", t):
        formats.append("xlsx")
    if "html" in t or "web page" in t:
        formats.append("html")
    pods: list[str] = []
    if report_type == ReportType.SCENTXP_SESSIONS and not re.search(r"\b(all|every|each)\s+(?:of\s+)?(?:the\s+)?pods?\b", t):
        found = {m.upper() for m in re.findall(r"(?<![A-Za-z0-9])(?:pod\s*)?([1-3][ab])(?![A-Za-z0-9])", text, re.IGNORECASE)}
        pods = [p for p in PODS if p in found]
    sites = re.findall(r"\bSITE-\d{2,4}\b", text, re.IGNORECASE)
    devices = re.findall(r"\bDEV-\d{3,6}\b", text, re.IGNORECASE)
    if not sites and context_site and re.search(r"this site|current site|here", t):
        sites = [context_site]
    if not devices and context_device and re.search(r"this device|current device", t):
        devices = [context_device]
    sla = re.search(r"(\d{2}(?:\.\d+)?)\s*%\s*sla|sla (?:target )?(?:of )?(\d{2}(?:\.\d+)?)\s*%", t)
    sla_target = float(next(g for g in sla.groups() if g)) if sla else get_settings().report_default_sla_target
    return ReportSpec(
        report_type=report_type,
        period_start=start,
        period_end=end,
        site_ids=[s.upper() for s in sites],
        device_ids=[d.upper() for d in devices],
        pods=pods,
        formats=formats or ["pdf", "xlsx"],  # type: ignore[arg-type]
        sla_target=min(max(sla_target, 50.0), 100.0),
        charts=charts_from_text(text, report_type),
    )
