# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/unit/test_reporting.py)
#   Purpose   : Verifies KPI formulas, missing-data handling, comparisons, findings and
#               XLSX/HTML/PDF rendering safety.
#   Data flow : tests for DF-6
#   Input     : synthetic period data
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta

import pytest
from openpyxl import load_workbook

from app.reporting.analytics import analyze, compute_kpis, findings
from app.reporting.collector import PeriodData
from app.reporting.renderers import render_html, render_xlsx
from app.reporting.spec import ReportSpec, ReportType

TODAY = datetime.now(UTC).date()


def _spec(**kw: object) -> ReportSpec:
    base = {"report_type": ReportType.OPERATIONS_WEEKLY, "period_start": TODAY - timedelta(days=2),
            "period_end": TODAY - timedelta(days=1), "sla_target": 99.0}
    base.update(kw)
    return ReportSpec(**base)  # type: ignore[arg-type]


def _period() -> PeriodData:
    d1, d2 = (TODAY - timedelta(days=2)).isoformat(), (TODAY - timedelta(days=1)).isoformat()
    opened = datetime.combine(TODAY - timedelta(days=2), datetime.min.time(), tzinfo=UTC)
    return PeriodData(
        start=TODAY - timedelta(days=2), end=TODAY - timedelta(days=1),
        devices=[{"id": "A", "name": "=cmd()", "site_id": "S1", "type": "t", "status": "online"},
                 {"id": "B", "name": "b", "site_id": "S1", "type": "t", "status": "offline"}],
        sites=[{"id": "S1", "name": "Site One"}],
        availability=[
            {"device_id": "A", "site_id": "S1", "date": d1, "uptime_minutes": 1440, "downtime_minutes": 0},
            {"device_id": "A", "site_id": "S1", "date": d2, "uptime_minutes": 1440, "downtime_minutes": 0},
            {"device_id": "B", "site_id": "S1", "date": d1, "uptime_minutes": 1296, "downtime_minutes": 144},
            {"device_id": "B", "site_id": "S1", "date": d2, "uptime_minutes": 1440, "downtime_minutes": 0},
        ],
        incidents=[
            {"id": "I1", "device_id": "B", "site_id": "S1", "title": "+evil", "severity": "high", "status": "resolved",
             "error_code": "E-1", "opened_at": opened.isoformat(), "resolved_at": (opened + timedelta(hours=2)).isoformat()},
            {"id": "I2", "device_id": "B", "site_id": "S1", "title": "x", "severity": "critical", "status": "resolved",
             "error_code": "E-1", "opened_at": opened.isoformat(), "resolved_at": (opened + timedelta(hours=4)).isoformat()},
            {"id": "I3", "device_id": "B", "site_id": "S1", "title": "y", "severity": "low", "status": "open",
             "error_code": "E-1", "opened_at": opened.isoformat(), "resolved_at": None},
        ],
    )


def test_kpi_formulas() -> None:
    k = compute_kpis(_period(), _spec())
    total = 4 * 1440
    assert k.availability_pct == pytest.approx((total - 144) / total * 100, abs=1e-3)
    assert k.downtime_hours == pytest.approx(2.4)
    assert k.incident_count == 3 and k.resolved_count == 2 and k.open_count == 1
    assert k.resolution_rate_pct == pytest.approx(66.7, abs=0.05)
    assert k.mttr_hours == pytest.approx(3.0)  # mean(2h, 4h)
    assert k.failure_count == 2  # critical + high
    assert k.mtbf_hours == pytest.approx(round((total - 144) / 60 / 2, 1))
    # Device B: (2880-144)/2880 = 95% < 99% -> 1 of 2 devices compliant
    assert k.sla_compliance_pct == 50.0 and k.sla_breaches == 1


def test_missing_data_handled() -> None:
    empty = PeriodData(start=TODAY, end=TODAY)
    k = compute_kpis(empty, _spec())
    assert k.availability_pct is None and k.mttr_hours is None and k.mtbf_hours is None and k.incident_count == 0


def test_analysis_comparison_recurring_and_findings() -> None:
    cur = _period()
    prev = _period()
    prev.incidents = prev.incidents[:1]
    a = analyze(cur, prev, _spec())
    assert a.comparison["incident_count"]["delta"] == 2
    assert a.recurring and a.recurring[0]["error_code"] == "E-1" and a.recurring[0]["occurrences"] == 3
    assert a.sla_breaches[0]["device_id"] == "B"
    assert any("SLA" in f for f in findings(a, _spec()))


def _doc() -> dict:
    a = analyze(_period(), None, _spec())
    analysis = a.to_dict()
    analysis["incidents"] = a.incidents
    return {"report_id": "r1", "title": "Weekly <b>Report</b>", "period": "p", "scope": "all", "generated_at": "now",
            "is_mock": True, "summary": "=1+1 summary", "narrative_source": "template", "analysis": analysis,
            "findings": ["f1"], "resolutions": [{"error_code": "E-1", "issue_key": "KB-1", "title": "t", "resolution": "do x",
                                                  "filename": "f.txt", "version": 1}],
            "recommendations": [{"documented": True, "text": "apply KB-1"}, {"documented": False, "text": "general"}],
            "data_quality": ["note"], "sla_target": 99.0, "snapshot_hash": "abc" * 10, "record_counts": "devices: 2",
            "references": ["KB-1 (f.txt v1)"]}


def test_xlsx_render_and_formula_injection_protection() -> None:
    wb = load_workbook(io.BytesIO(render_xlsx(_doc())))
    assert {"Summary", "Devices", "Incidents", "Formulas", "Data quality"} <= set(wb.sheetnames)
    values = [c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row if isinstance(c.value, str)]
    assert not any(v.startswith(("=", "+", "@")) for v in values), [v for v in values if v.startswith(("=", "+", "@"))]
    assert "'=cmd()" in values and "'+evil" in values
    # Dashboard first, with native charts whose axes are visible in Excel.
    import zipfile

    assert wb.sheetnames[0] == "Dashboard"
    with zipfile.ZipFile(io.BytesIO(render_xlsx(_doc()))) as z:
        charts = [n for n in z.namelist() if n.startswith("xl/charts/chart")]
        assert len(charts) >= 4
        xml = [z.read(n).decode() for n in charts]
        assert all('<delete val="1"' not in c for c in xml) and sum('<delete val="0"' in c for c in xml) >= 3


def test_html_render_escapes_untrusted_text() -> None:
    html = render_html(_doc()).decode()
    assert "Weekly &lt;b&gt;Report&lt;/b&gt;" in html
    assert "Documented" in html and "General suggestion (not from documentation)" in html
    assert "MOCK DATA" in html


def test_pdf_render() -> None:
    pytest.importorskip("weasyprint")
    from app.reporting.renderers import render_pdf

    try:
        pdf = render_pdf(_doc())
    except OSError as exc:  # missing Pango libraries outside the Docker image
        pytest.skip(f"WeasyPrint system libraries unavailable: {exc}")
    assert pdf.startswith(b"%PDF") and len(pdf) > 5000
