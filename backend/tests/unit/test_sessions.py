# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/unit/test_sessions.py)
#   Purpose   : ScentXP session reports: analytics formulas (fire rate, funnel, per Pod, time zone,
#               exclusions), findings, report spec and routing, chat tool, renderers.
#   Data flow : tests for DF-6 (scentxp_sessions)
#   Input     : fake MCP client with slim session rows
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import io
import uuid
from datetime import date
from typing import Any

import pytest
from openpyxl import load_workbook

from app.agents.intents import rule_classify
from app.agents.tools import CAPABILITY_TOOLS, SessionMetricsArgs, ToolContext, _calculate_session_metrics
from app.mcp.client import McpToolError
from app.reporting.session_render import render_session_html, render_session_pdf, render_session_xlsx
from app.reporting.sessions import (
    SessionData,
    SessionDataError,
    analyze_sessions,
    collect_sessions,
    session_findings,
    session_narrative_template,
)
from app.reporting.spec import ReportSpec, ReportType, heuristic_report_spec, reconcile_report_type
from app.security.permissions import P, Principal


def _steps(*states: str, flavor: str = "Frosty Pear") -> list[dict[str, Any]]:
    out = []
    for i, st in enumerate(states):
        step: dict[str, Any] = {"state": st, "at": f"2026-12-01T01:00:{i * 10:02d}Z"}
        if st in ("pre_session_category_selection",):
            step["category"] = "Menthol"
        if st in ("view_flavor_info", "flavor_selection", "release_scent", "release_scent_again"):
            step["flavor"] = flavor
        if st == "release_scent":
            step["intensity"] = "icy"
        if st == "view_recommendation":
            step["skus"] = {"viewed": "TEREA BLACK MENTHOL"}
        out.append(step)
    return out


FULL = ("start_session", "pre_session_category_selection", "view_flavor_info", "flavor_selection", "release_scent",
        "view_recommendation")


def _session(i: int, pod: str, started: str, states: tuple[str, ...], state: str = "incomplete",
             flavor: str = "Frosty Pear") -> dict[str, Any]:
    steps = _steps(*states, flavor=flavor)
    return {"id": i, "pod": pod, "pod_type": "Menthol", "state": state, "language": "jp", "started_at": started,
            "steps_count": len(steps), "steps": steps}


CURRENT = [
    _session(1, "1A", "2026-12-01T10:00:00+08:00", FULL, "completed"),                       # 11:00 Tokyo
    _session(2, "1A", "2026-12-01T10:30:00+08:00", ("start_session", "pre_session_category_selection")),  # quick exit
    _session(3, "3B", "2026-12-02T14:00:00+08:00", FULL[:5], flavor="Raspberry"),
    _session(4, "3B", "2026-12-02T23:30:00+08:00", FULL[:5], flavor="Raspberry"),          # 00:30 Tokyo on Dec 3
    _session(5, "4A", "2026-12-02T15:00:00+08:00", FULL),                                   # unknown Pod: excluded
]
PREVIOUS = [_session(9, "1A", "2026-11-25T10:00:00+08:00", ("start_session", "pre_session_category_selection",
                                                             "view_flavor_info"))]


def _spec(**kw: Any) -> ReportSpec:
    base: dict[str, Any] = {"report_type": ReportType.SCENTXP_SESSIONS, "period_start": date(2026, 12, 1),
                            "period_end": date(2026, 12, 3), "formats": ["pdf", "xlsx", "html"]}
    return ReportSpec(**{**base, **kw})


def _data(current: list[dict[str, Any]] | None = None) -> SessionData:
    return SessionData(start=date(2026, 12, 1), end=date(2026, 12, 3), current=CURRENT if current is None else current,
                       previous=PREVIOUS, timezone="Asia/Tokyo")


def test_session_kpis_and_definitions() -> None:
    a = analyze_sessions(_data(), _spec())
    k = a["kpis"]
    assert k["sessions"] == 4  # 4A excluded
    assert k["fired_sessions"] == 3 and k["fire_rate_pct"] == 75.0 and k["scent_releases"] == 3
    assert k["completed_sessions"] == 1 and k["completion_rate_pct"] == 25.0
    assert k["quick_exits"] == 1 and k["quick_exit_pct"] == 25.0
    assert k["busiest_pod"] in {"1A", "3B"} and k["pods_active"] == 2
    assert any("Pod 4A" in n for n in a["notes"])
    funnel = {f["stage"]: f["sessions"] for f in a["funnel"]}
    assert funnel["Started a session"] == 4 and funnel["Released the scent"] == 3
    assert funnel["Reached product recommendations"] == 1
    pods = {p["pod"]: p for p in a["pods"]}
    assert pods["3B"]["fire_rate_pct"] == 100.0 and pods["3B"]["top_flavor"] == "Raspberry"
    assert pods["2A"]["sessions"] == 0 and pods["2A"]["fire_rate_pct"] is None
    assert a["flavors"][0] == {"flavor": "Raspberry", "scent_releases": 2, "sessions": 2, "share_pct": 66.7}


def test_days_and_hours_use_the_store_time_zone() -> None:
    a = analyze_sessions(_data(), _spec())
    days = {d["date"]: d["sessions"] for d in a["daily"]}
    assert days == {"2026-12-01": 2, "2026-12-02": 1, "2026-12-03": 1}  # 23:30 +08:00 = 00:30 Tokyo next day
    hours = {h["hour"]: h["sessions"] for h in a["hourly"]}
    assert hours["11:00"] == 2 and hours["00:00"] == 1


def test_comparison_and_findings() -> None:
    a = analyze_sessions(_data(), _spec())
    assert a["previous"]["sessions"] == 1 and a["comparison"]["sessions"]["delta"] == 3
    found = session_findings(a)
    assert found[0].startswith("4 sessions were started; 3 of them released a scent (fire rate 75.0%)")
    assert any("Raspberry (2)" in f for f in found)
    text = session_narrative_template({"period": "2026-12-01 to 2026-12-03", "kpis": a["kpis"], "findings": found})
    assert text.startswith("Between 2026-12-01 and 2026-12-03, customers started 4") and "fire rate 75.0%" in text
    at = session_narrative_template({"period": "2026-12-01 to 2026-12-03", "location": "PMI-GINZA", "kpis": a["kpis"]})
    assert at.startswith("Between 2026-12-01 and 2026-12-03 at PMI-GINZA, customers started 4")


def test_pod_filter_and_empty_period() -> None:
    a = analyze_sessions(_data(), _spec(pods=["3B"]))
    assert [p["pod"] for p in a["pods"]] == ["3B"]
    empty = analyze_sessions(_data(current=[]), _spec())
    assert empty["kpis"]["sessions"] == 0 and empty["kpis"]["fire_rate_pct"] is None
    assert session_findings(empty) == ["No ScentXP sessions were recorded in the period."]


class FakeMcp:
    def __init__(self, fail: McpToolError | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    async def list_tools(self, principal: Any = None) -> list[Any]:
        return []

    async def call_tool(self, name: str, arguments: dict[str, Any], principal: Any) -> dict[str, Any]:
        assert name == "list_table_sessions"
        self.calls.append(arguments)
        if self.fail:
            raise self.fail
        rows = CURRENT if arguments["start"].startswith("2026-12-01") else PREVIOUS
        return {"data": rows, "meta": {"mock_data": False, "truncated": False}}


def _principal(*perms: str) -> Principal:
    return Principal(user_id=uuid.uuid4(), email="u@pmij.test", display_name="u", roles=frozenset({"support"}),
                     permissions=frozenset(perms), site_ids=None)


async def test_stale_fallback_is_reported() -> None:
    class StaleMcp(FakeMcp):
        async def call_tool(self, name: str, arguments: dict[str, Any], principal: Any) -> dict[str, Any]:
            res = await super().call_tool(name, arguments, principal)
            res["meta"]["cache"] = {"status": "stale_fallback", "fetched_at": "2026-12-11T01:02:03+00:00"}
            return res

    data = await collect_sessions(_spec(), _principal(P.CMS_READ), StaleMcp())
    assert data.data_as_of == "2026-12-11 01:02 UTC"
    assert sum("could not be reached" in n for n in data.quality_notes) == 1  # once, not per period


async def test_collect_uses_store_day_bounds_and_pods() -> None:
    mcp = FakeMcp()
    data = await collect_sessions(_spec(pods=["1A", "3B"]), _principal(P.CMS_READ), mcp)
    first = mcp.calls[0]
    assert first["location"] == "PMI-GINZA" and data.location == "PMI-GINZA"
    assert first["start"] == "2026-12-01T00:00:00+09:00" and first["end"] == "2026-12-04T00:00:00+09:00"
    assert first["pods"] == ["1A", "3B"] and first["include_steps"] is True
    assert len(mcp.calls) == 2 and data.previous == PREVIOUS  # previous period of the same length
    with pytest.raises(SessionDataError, match="not allowed"):
        await collect_sessions(_spec(), _principal(), FakeMcp(McpToolError("forbidden: x", code="forbidden")))
    # Sessions are only recorded at PMI-GINZA: another site is refused before calling the CMS.
    other = FakeMcp()
    with pytest.raises(SessionDataError, match="only recorded at PMI-GINZA"):
        await collect_sessions(_spec(site_ids=["SITE-02"]), _principal(P.CMS_READ), other)
    assert other.calls == []
    ok = await collect_sessions(_spec(site_ids=["pmi-ginza"]), _principal(P.CMS_READ), FakeMcp())
    assert ok.location == "PMI-GINZA"


async def test_chat_tool_returns_computed_figures() -> None:
    ctx = ToolContext(db=None, principal=_principal(P.CMS_READ), mcp=FakeMcp(), emit=None)  # type: ignore[arg-type]
    res = await _calculate_session_metrics(ctx, SessionMetricsArgs(start=date(2026, 12, 1), end=date(2026, 12, 3)))
    assert res["data"]["kpis"]["fire_rate_pct"] == 75.0 and res["meta"]["source"] == "computed"
    assert "fire_rate_pct" in res["meta"]["definitions"]
    # The LLM gets computed figures, never the raw records.
    assert "list_table_sessions" not in CAPABILITY_TOOLS["operations"] | CAPABILITY_TOOLS["diagnostics"]
    assert "calculate_session_metrics" in CAPABILITY_TOOLS["operations"]


@pytest.mark.parametrize(("text", "rtype", "pods"), [
    ("Create a ScentXP session report for Pod 3B last week as Excel", ReportType.SCENTXP_SESSIONS, ["3B"]),
    ("flavour popularity report for pods 1A and 2B in pdf", ReportType.SCENTXP_SESSIONS, ["1A", "2B"]),
    ("export the fire rate for all pods to excel", ReportType.SCENTXP_SESSIONS, []),
    ("weekly incident report as pdf", ReportType.INCIDENT_ANALYSIS, []),
])
def test_report_spec_detection(text: str, rtype: ReportType, pods: list[str]) -> None:
    spec = heuristic_report_spec(text)
    assert spec.report_type == rtype and spec.pods == pods


@pytest.mark.parametrize(("text", "rtype"), [
    ("Generate report for over usage of the flavor station. also include summary for best flavor and unpopular flavor",
     ReportType.SCENTXP_SESSIONS),
    ("flavour popularity report", ReportType.SCENTXP_SESSIONS),
    ("incident report for the flavor station", ReportType.CUSTOM),  # operations wording wins: keep the model's type
    ("monthly availability report", ReportType.CUSTOM),
])
def test_llm_report_type_is_reconciled(text: str, rtype: ReportType) -> None:
    llm = ReportSpec(report_type=ReportType.CUSTOM, title="Flavor Station Usage Report", period_start=date(2026, 11, 1),
                     period_end=date(2026, 11, 30), site_ids=["SITE-01"])
    spec = reconcile_report_type(text, llm)
    assert spec.report_type == rtype
    if rtype == ReportType.SCENTXP_SESSIONS:
        assert spec.site_ids == [] and spec.period_start == date(2026, 11, 1) and spec.title == llm.title


def test_least_released_flavours() -> None:
    rows = [_session(i, "1A", f"2026-12-01T1{i}:00:00+08:00", FULL[:5], flavor=f)
            for i, f in enumerate(["A", "A", "A", "B", "B", "C", "D"])]
    a = analyze_sessions(_data(current=rows), _spec())
    assert [f["flavor"] for f in a["least_flavors"]] == ["C", "D", "B", "A"]
    assert any(f.startswith("Least released flavours: C (1), D (1), B (2)") for f in session_findings(a))
    assert analyze_sessions(_data(), _spec())["least_flavors"] == []  # too few flavours to rank


def test_spec_rejects_unknown_pods() -> None:
    with pytest.raises(ValueError, match="unknown Pod"):
        _spec(pods=["4A"])
    assert _spec(pods=["pod 3b", "1A"]).pods == ["1A", "3B"]


@pytest.mark.parametrize(("text", "intent"), [
    ("how many sessions did Pod 3B have yesterday?", "operations"),
    ("what was the fire rate last week", "operations"),
    ("which is the most popular flavour this month", "operations"),
    ("Pod 3B screen is frozen", "support"),          # a fault, not usage
    ("give me a session report for 1A as pdf", "report"),
])
def test_session_questions_route_to_operations(text: str, intent: str) -> None:
    assert rule_classify(text).intent == intent


def _doc() -> dict[str, Any]:
    a = analyze_sessions(_data(), _spec())
    return {"report_id": "r1", "title": "ScentXP Session Report", "period": "2026-12-01 to 2026-12-03", "scope": "All Pods",
            "location": "PMI-GINZA",
            "generated_at": "now", "is_mock": False, "summary": "=HYPERLINK(\"http://x\") <script>alert(1)</script>",
            "narrative_source": "template", "analysis": a, "findings": session_findings(a), "recommendations": [],
            "data_quality": a["notes"], "snapshot_hash": "0" * 64, "record_counts": "sessions: 5"}


def test_session_xlsx_and_html_render_safely() -> None:
    import zipfile

    content = render_session_xlsx(_doc())
    wb = load_workbook(io.BytesIO(content))
    assert wb.sheetnames[:2] == ["Dashboard", "Summary"]
    assert {"By Pod", "Journey funnel", "Daily", "Flavours", "Sessions", "Definitions"} <= set(wb.sheetnames)
    assert str(wb["Summary"]["A5"].value).startswith("'=")  # formula injection neutralised
    assert wb["By Pod"]["A2"].value == "1A" and wb["By Pod"]["D2"].number_format == "0.0"
    assert "tblByPod" in wb["By Pod"].tables  # real Excel tables (banded rows, filters)
    dash = wb["Dashboard"]
    assert dash["B4"].value == "SESSIONS" and dash["B5"].value == 4 and dash.sheet_view.showGridLines is False
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        charts = [z.read(n).decode() for n in z.namelist() if n.startswith("xl/charts/chart")]
    assert len(charts) == 8  # combo, fire rate, sessions by Pod, funnel, hours, flavours, categories, languages
    assert any("<lineChart>" in c and "<barChart>" in c for c in charts)  # sessions + fire rate on 2 axes
    assert any("<doughnutChart>" in c for c in charts)
    axis_charts = [c for c in charts if "<barChart>" in c]
    # Axes visible in Excel: every axis says delete=0 (openpyxl >= 3.1 would otherwise hide them).
    assert all('<delete val="0"' in c and '<delete val="1"' not in c for c in axis_charts)
    html = render_session_html(_doc()).decode()
    assert "<script>alert(1)</script>" not in html and "Customer journey" in html and "Location: PMI-GINZA" in html
    assert "Location: PMI-GINZA" in str(wb["Dashboard"]["B2"].value)


def test_session_pdf_render() -> None:
    pytest.importorskip("weasyprint")
    try:
        pdf = render_session_pdf(_doc())
    except OSError as exc:  # missing Pango libraries outside the Docker image
        pytest.skip(f"WeasyPrint system libraries unavailable: {exc}")
    assert pdf[:4] == b"%PDF"


def test_agent_prompt_knows_today() -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.agents.prompts import system_prompt

    today = datetime.now(ZoneInfo("Asia/Tokyo")).date().isoformat()
    assert f"Today's date is {today}" in system_prompt("operations")  # relative periods ("last month")
    assert "Today's date" not in system_prompt("technical_support")
