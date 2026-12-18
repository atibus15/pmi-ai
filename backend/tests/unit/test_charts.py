# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/unit/test_charts.py)
#   Purpose   : Requested report charts: parsing chart requests from chat text, fitting a chart to
#               suitable data, and drawing every chart type in PDF (SVG), HTML (Plotly) and Excel.
#   Data flow : tests for DF-6 (charts)
#   Input     : -
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import io
import zipfile
from datetime import date
from typing import Any

import pytest
from openpyxl import load_workbook

from app.reporting import chart_kit as ck
from app.reporting.chart_catalog import CHART_TYPES, DATASETS, DEFAULT_DATASET, fit, parse_chart_requests
from app.reporting.session_render import render_session_html, render_session_pdf, render_session_xlsx
from app.reporting.sessions import analyze_sessions
from app.reporting.spec import ChartRequest, ReportSpec, ReportType, heuristic_report_spec, reconcile_report_type
from tests.unit.test_sessions import FULL, _data, _doc, _session, _spec

ALL_TYPES = list(CHART_TYPES)


@pytest.mark.parametrize(("text", "family", "expected"), [
    ("generate report with a pie chart and show all the flavor firing rate", "sessions", [("pie", "flavours")]),
    ("line chart of daily sessions and a heatmap of usage by hour", "sessions",
     [("line", "daily_sessions"), ("heatmap", "hourly_sessions")]),
    ("flavours as a pie chart and sessions per day as a line chart", "sessions",
     [("pie", "flavours"), ("line", "daily_sessions")]),
    ("add a gauge for the fire rate and a radar chart of fire rate by pod", "sessions",
     [("gauge", "fire_rate"), ("radar", "pod_fire_rate")]),
    ("treemap of flavours. Stacked bar chart of sessions by pod and day", "sessions",
     [("treemap", "flavours"), ("stacked_bar", "pod_day")]),
    ("scatter plot of sessions vs fire rate", "sessions", [("scatter", "pod_scatter")]),
    ("doughnut of the categories", "sessions", [("doughnut", "categories")]),
    ("an area chart and a funnel chart", "sessions", [("area", None), ("funnel", None)]),
    ("flavour pie chart", "sessions", [("pie", "flavours")]),
    ("show me the funnel and the bar at the store", "sessions", []),  # no chart asked for
    ("incident report with a pie chart by severity and a line chart of availability over time", "operations",
     [("pie", "severity"), ("line", "daily_availability")]),
    ("pie chart of flavours", "operations", [("pie", "error_codes")]),  # nearest data of this report
])
def test_chart_requests_are_read_from_text(text: str, family: Any, expected: list[tuple[str, str | None]]) -> None:
    assert [(c["type"], c["data"]) for c in parse_chart_requests(text, family)] == expected


@pytest.mark.parametrize(("chart_type", "data", "family", "fitted", "note"), [
    ("pie", "pod_fire_rate", "sessions", ("pie", "pod_fired"), "percentages"),   # a rate is not part of a whole
    ("pie", "journey_funnel", "sessions", ("bar", "journey_funnel"), "not parts of a whole"),
    ("heatmap", "flavours", "sessions", ("heatmap", "flavour_pods"), ""),
    ("heatmap", "hourly_sessions", "sessions", ("heatmap", "day_hour"), ""),
    ("gauge", None, "sessions", ("gauge", "fire_rate"), ""),
    ("pie", "day_hour", "sessions", ("pie", "hourly_sessions"), ""),
    ("line", "fire_rate", "sessions", ("line", "pod_fire_rate"), ""),
    ("pie", "severity", "sessions", ("pie", "categories"), ""),               # operations data in a session report
    ("gauge", "site_availability", "operations", ("gauge", "availability"), ""),
    ("doughnut", "daily_availability", "operations", ("doughnut", "daily_downtime"), "percentages"),
])
def test_charts_are_fitted_to_suitable_data(chart_type: str, data: str | None, family: Any,
                                            fitted: tuple[str, str], note: str) -> None:
    f = fit(chart_type, data, family)
    assert (f.type, f.dataset) == fitted
    assert note in f.note


def test_every_chart_type_has_a_default_for_both_reports() -> None:
    for family in ("sessions", "operations"):
        for t in CHART_TYPES:
            f = fit(t, None, family)  # type: ignore[arg-type]
            assert DATASETS[f.dataset].family == family and f.type == t
    assert set(DEFAULT_DATASET["sessions"]) == set(CHART_TYPES)


def test_chart_request_validation() -> None:
    assert ChartRequest(type="Donut chart").type == "doughnut"
    assert ChartRequest(type="column").type == "bar" and ChartRequest(type="spider").type == "radar"
    assert ChartRequest(type="pie", data="default").data is None
    with pytest.raises(ValueError, match="unknown chart type"):
        ChartRequest(type="hologram")
    with pytest.raises(ValueError, match="unknown chart data"):
        ChartRequest(type="pie", data="salaries")
    # Specs saved with the earlier single option still load.
    legacy = ReportSpec.model_validate({"report_type": "scentxp_sessions", "period_start": "2026-12-01",
                                        "period_end": "2026-12-02", "chart_type": "pie"})
    assert [(c.type, c.data) for c in legacy.charts] == [("pie", "flavours")]


def test_spec_charts_from_text_and_model() -> None:
    spec = heuristic_report_spec("generate report with a pie chart and show all the flavor firing rate")
    assert spec.report_type == ReportType.SCENTXP_SESSIONS and [(c.type, c.data) for c in spec.charts] == [("pie", "flavours")]
    llm = ReportSpec(report_type=ReportType.SCENTXP_SESSIONS, period_start=date(2026, 12, 1), period_end=date(2026, 12, 2))
    text = "flavour report with a treemap and a gauge"
    assert [c.type for c in reconcile_report_type(text, llm).charts] == ["treemap", "gauge"]  # model left them out
    chosen = llm.model_copy(update={"charts": [ChartRequest(type="line", data="daily_sessions")]})
    assert [c.type for c in reconcile_report_type(text, chosen).charts] == ["line"]  # the model's charts are kept


def _rich_doc(charts: list[dict[str, Any]]) -> dict[str, Any]:
    rows = [_session(i, pod, f"2026-12-0{1 + i % 3}T{9 + i % 8:02d}:00:00+08:00", FULL[:5], flavor=f)
            for i, (pod, f) in enumerate([("1A", "Peach"), ("1A", "Lemon"), ("2A", "Peach"), ("2B", "Tea"),
                                          ("3A", "Peach"), ("3B", "Mango"), ("1B", "Lemon"), ("3A", "Yuzu"),
                                          ("2A", "Peach"), ("3B", "Tea")])]
    a = analyze_sessions(_data(current=rows), _spec())
    return {**_doc(), "analysis": a, "charts": charts}


@pytest.mark.parametrize("chart_type", ALL_TYPES)
def test_every_chart_type_draws_in_pdf_and_html(chart_type: str) -> None:
    doc = _rich_doc([{"type": chart_type}])
    charts, notes = ck.resolve_charts(doc["charts"], "sessions", doc["analysis"])
    assert len(charts) == 1 and not notes
    svg = ck.svg_chart(charts[0])
    assert svg.startswith("<svg") and "</svg>" in svg and len(svg) > 400
    html = ck.plotly_html(charts[0])
    assert "plotly" in html.lower() and charts[0].title in html


def test_all_chart_types_in_one_excel_workbook() -> None:
    content = render_session_xlsx(_rich_doc([{"type": t} for t in ALL_TYPES]))
    wb = load_workbook(io.BytesIO(content))
    assert "Chart data" in wb.sheetnames
    dash = wb["Dashboard"]
    assert any(cf.sqref for cf in dash.conditional_formatting)  # heatmap: colour-scaled cells
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        xml = "".join(z.read(n).decode() for n in z.namelist() if n.startswith("xl/charts/chart"))
        media = [n for n in z.namelist() if n.startswith("xl/media/")]
    for tag in ("<pieChart>", "<doughnutChart>", "<radarChart>", "<areaChart>", "<lineChart>", "<scatterChart>",
                'grouping val="stacked"', 'barDir val="bar"'):
        assert tag in xml, tag
    assert len(media) == 2  # treemap and gauge images
    # The requested flavour chart replaces the standard top-flavours bar chart.
    assert "Top 10 released flavours" not in xml


def test_requested_charts_lead_the_pdf_and_html() -> None:
    pytest.importorskip("weasyprint")
    doc = _rich_doc([{"type": t} for t in ALL_TYPES] + [{"type": "pie", "data": "pod_fire_rate"}])
    html = render_session_html(doc).decode()
    assert html.index("Requested charts") < html.index("<h2>Charts</h2>")
    assert "percentages, which are not parts of a whole" in html
    try:
        pdf = render_session_pdf(doc)
    except OSError as exc:  # missing Pango libraries outside the Docker image
        pytest.skip(f"WeasyPrint system libraries unavailable: {exc}")
    assert pdf[:4] == b"%PDF"


def test_chart_without_data_is_noted_not_drawn() -> None:
    doc = {**_doc(), "analysis": analyze_sessions(_data(current=[]), _spec()), "charts": [{"type": "treemap"}]}
    charts, notes = ck.resolve_charts(doc["charts"], "sessions", doc["analysis"])
    assert charts == [] and notes == ["Treemap of scent releases by flavour: no data in the period."]
    assert "no data in the period" in render_session_html(doc).decode()


@pytest.mark.parametrize("chart_type", ALL_TYPES)
def test_every_chart_type_in_operations_reports(chart_type: str) -> None:
    from app.reporting.renderers import render_html, render_xlsx
    from tests.unit.test_reporting import _doc as ops_doc

    doc = {**ops_doc(), "charts": [{"type": chart_type}]}
    charts, notes = ck.resolve_charts(doc["charts"], "operations", doc["analysis"])
    assert len(charts) + len(notes) == 1
    assert "Requested charts" in render_html(doc).decode()
    assert load_workbook(io.BytesIO(render_xlsx(doc)))["Dashboard"]["B1"].value


def test_squarify_fills_the_area() -> None:
    rects = ck.squarify([6, 6, 4, 3, 2, 2, 1], 0, 0, 600, 400)
    assert sum(w * h for _, _, w, h in rects) == pytest.approx(600 * 400)
    assert all(x >= 0 and x + w <= 600.001 and y >= 0 and y + h <= 400.001 for x, y, w, h in rects)
