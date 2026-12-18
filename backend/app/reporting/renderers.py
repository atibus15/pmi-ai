# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/reporting/renderers.py)
#   Purpose   : Renders reports to PDF (Jinja2 + WeasyPrint), Excel (OpenPyXL with native charts,
#               formula-safe cells) and HTML.
#   Data flow : DF-6 (render step)
#   Input     : report document dict
#   Output    : file bytes
#   Used by   : reporting/service.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""PDF (Jinja2 + WeasyPrint), Excel (OpenPyXL) and HTML report rendering."""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.reporting.charts import plotly_charts, plotly_js, svg_charts
from app.security.spreadsheet import safe_cell

_env = Environment(
    loader=FileSystemLoader(str(Path(__file__).parent / "templates")),
    autoescape=select_autoescape(["html", "j2"]),
)
NAVY_FILL = PatternFill("solid", fgColor="132B40")
TEAL_FILL = PatternFill("solid", fgColor="0F766E")


def _fmt(v: Any, suffix: str = "") -> str:
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:,.2f}{suffix}" if abs(v) < 1000 else f"{v:,.0f}{suffix}"
    return f"{v}{suffix}"


def kpi_cards(analysis: dict[str, Any]) -> list[dict[str, str]]:
    k = analysis["kpis"]
    comp = analysis.get("comparison") or {}

    def delta(key: str, higher_is_better: bool, unit: str = "") -> tuple[str, str]:
        d = (comp.get(key) or {}).get("delta")
        if d is None:
            return "", ""
        good = (d > 0) == higher_is_better if d != 0 else True
        return f"{d:+.2f}{unit}", "up" if good else "down"

    cards = []
    for label, key, value, hib, unit in [
        ("Availability", "availability_pct", _fmt(k["availability_pct"], "%"), True, " pp"),
        ("Downtime", "downtime_hours", _fmt(k["downtime_hours"], " h"), False, " h"),
        ("Incidents", "incident_count", _fmt(k["incident_count"]), False, ""),
        ("Resolution rate", "resolution_rate_pct", _fmt(k["resolution_rate_pct"], "%"), True, " pp"),
        ("MTTR", "mttr_hours", _fmt(k["mttr_hours"], " h"), False, " h"),
        ("MTBF", "mtbf_hours", _fmt(k["mtbf_hours"], " h"), True, " h"),
        ("SLA compliance", "sla_compliance_pct", _fmt(k["sla_compliance_pct"], "%"), True, " pp"),
        ("Devices / Sites", "", f"{k['device_count']} / {k['site_count']}", True, ""),
    ]:
        d, trend = delta(key, hib, unit) if key else ("", "")
        cards.append({"label": label, "value": value, "delta": d, "trend": trend})
    return cards


def build_context(doc: dict[str, Any], *, interactive: bool) -> dict[str, Any]:
    from app.reporting import chart_kit as ck

    analysis = doc["analysis"]
    title = doc["title"]
    wanted, notes = ck.resolve_charts(doc.get("charts") or [], "operations", analysis)
    skip = ck.requested_keys(wanted)
    return {
        **doc,
        "title_css": re.sub(r"[^A-Za-z0-9 .,:()\-/]", "", f"{title} - {doc['period']}")[:120],
        "interactive": interactive,
        "plotly_js": plotly_js() if interactive else "",
        "requested_charts": [ck.plotly_html(c) if interactive else ck.svg_chart(c) for c in wanted],
        "chart_notes": notes,
        "charts": (plotly_charts(analysis, doc["sla_target"], skip) if interactive
                   else svg_charts(analysis, doc["sla_target"], skip)),
        "kpi_cards": kpi_cards(analysis),
        "sites": analysis["site_table"],
        "breaches": analysis["sla_breaches"],
        "recurring": analysis["recurring"],
        "error_codes": analysis["error_code_table"],
        "incidents": analysis.get("incidents", []),
        "incident_limit": 60 if not interactive else 500,
        "formulas": analysis["formulas"],
    }


def render_html(doc: dict[str, Any]) -> bytes:
    return _env.get_template("report.html.j2").render(**build_context(doc, interactive=True)).encode("utf-8")


def render_pdf(doc: dict[str, Any]) -> bytes:
    from weasyprint import HTML

    html = _env.get_template("report.html.j2").render(**build_context(doc, interactive=False))
    # base_url=None and no url_fetcher access to remote resources: the template is self-contained.
    return bytes(HTML(string=html, base_url=None, url_fetcher=_deny_fetch).write_pdf())


def _deny_fetch(url: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    # Reports are fully self-contained (inline CSS + inline SVG); never fetch anything (SSRF guard).
    raise ValueError(f"External resources are not allowed in reports: {url[:60]}")


def _sheet(wb: Workbook, title: str, headers: list[str], rows: list[list[Any]], widths: list[int] | None = None) -> Any:
    ws = wb.create_sheet(title=title[:31])
    ws.append([safe_cell(h) for h in headers])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = NAVY_FILL
        c.alignment = Alignment(vertical="center")
    for row in rows:
        ws.append([safe_cell(v) for v in row])
    ws.freeze_panes = "A2"
    for i, h in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(i)].width = (widths[i - 1] if widths else max(12, min(40, len(h) + 4)))
    if rows:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(rows) + 1}"
    return ws


def _operations_dashboard(wb: Workbook, doc: dict[str, Any], daily_ws: Any, daily_n: int, sites_ws: Any, sites_n: int,
                          codes_ws: Any, codes_n: int, sev_ws: Any, sev_n: int) -> None:
    from app.reporting import xlsx_style as xs

    a = doc["analysis"]
    subtitle = f"{doc['period']}  ·  Scope: {doc['scope']}  ·  Generated {doc['generated_at']}"
    ws = xs.dashboard_sheet(wb, doc["title"], subtitle, mock=bool(doc.get("is_mock")))
    tiles = [{"label": c["label"], "value": c["value"], "change": f"{c['delta']} vs previous" if c["delta"] else "",
              "trend": c["trend"]} for c in kpi_cards(a)]
    first = xs.kpi_tiles(ws, tiles, row=4)
    xs.section_title(ws, f"B{first}", "Charts")
    first += 1
    from app.reporting import chart_kit as ck

    wanted, notes = ck.resolve_charts(doc.get("charts") or [], "operations", a)
    if wanted or notes:
        xs.section_title(ws, f"B{first - 1}", "Requested charts")
        first = ck.add_excel_charts(wb, ws, first, wanted, notes)
        xs.section_title(ws, f"B{first}", "Charts")
        first += 1
    skip = ck.requested_keys(wanted)
    charts: list[Any] = []
    if daily_n and not {"daily_incidents", "daily_availability"} & skip:
        charts.append(xs.combo_chart(daily_ws, title="Incidents per day and availability", cat_col=1,
                                     bars=[(4, xs.NAVY)], line=(2, xs.TEAL), first_row=2, last_row=daily_n + 1,
                                     bar_title="Incidents", line_title="Availability %", line_format="0.00"))
    if sites_n and "site_availability" not in skip:
        charts.append(xs.bar_chart(sites_ws, title=f"Availability by site (%) - SLA {doc['sla_target']}%", cat_col=2,
                                   series=[(4, xs.TEAL)], first_row=2, last_row=sites_n + 1, labels=True,
                                   number_format="0.00"))
    if sev_n and "severity" not in skip:
        charts.append(xs.doughnut_chart(sev_ws, title="Incidents by severity", cat_col=1, val_col=2, first_row=2,
                                        last_row=sev_n + 1))
    if codes_n and "error_codes" not in skip:
        charts.append(xs.bar_chart(codes_ws, title="Top fault codes", cat_col=1, series=[(2, xs.NAVY)], first_row=2,
                                   last_row=min(codes_n, 10) + 1, horizontal=True, labels=True, top_down=True))
    for i, chart in enumerate(charts):
        ws.add_chart(chart, xs.chart_anchor(i, first))
    if not charts and not wanted:
        ws[f"B{first}"] = "No data in the period: no charts to show."


def render_xlsx(doc: dict[str, Any]) -> bytes:
    a = doc["analysis"]
    k = a["kpis"]
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws["A1"] = safe_cell(doc["title"])
    ws["A1"].font = Font(bold=True, size=16, color="132B40")
    ws["A2"] = safe_cell(f"Period: {doc['period']}  |  Scope: {doc['scope']}  |  Generated: {doc['generated_at']}")
    if doc.get("is_mock"):
        ws["A3"] = "MOCK DATA - development environment"
        ws["A3"].font = Font(bold=True, color="92400E")
    ws["A5"] = "Executive summary"
    ws["A5"].font = Font(bold=True, color="0F766E")
    ws["A6"] = safe_cell(doc["summary"])
    ws["A6"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells("A6:F12")
    ws.column_dimensions["A"].width = 28
    for col in "BCDEF":
        ws.column_dimensions[col].width = 18
    ws["A14"], ws["B14"], ws["C14"], ws["D14"] = "KPI", "Current", "Previous", "Change"
    for c in ws[14]:
        if c.value:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = TEAL_FILL
    comp = a.get("comparison") or {}
    prev = a.get("previous") or {}
    rows = [
        ("Availability %", "availability_pct"), ("Uptime (h)", "uptime_hours"), ("Downtime (h)", "downtime_hours"),
        ("Incidents", "incident_count"), ("Resolved", "resolved_count"), ("Open", "open_count"),
        ("Resolution rate %", "resolution_rate_pct"), ("MTTR (h)", "mttr_hours"), ("MTBF (h)", "mtbf_hours"),
        ("SLA target %", "sla_target"), ("SLA compliance %", "sla_compliance_pct"), ("SLA breaches", "sla_breaches"),
        ("Devices", "device_count"), ("Sites", "site_count"),
    ]
    for i, (label, key) in enumerate(rows, start=15):
        ws.cell(row=i, column=1, value=label)
        ws.cell(row=i, column=2, value=safe_cell(k.get(key)))
        ws.cell(row=i, column=3, value=safe_cell(prev.get(key) if prev else None))
        ws.cell(row=i, column=4, value=safe_cell((comp.get(key) or {}).get("delta")))
    r = 15 + len(rows) + 1
    ws.cell(row=r, column=1, value="Key findings").font = Font(bold=True, color="0F766E")
    for j, f in enumerate(doc["findings"], start=1):
        ws.cell(row=r + j, column=1, value=safe_cell(f"• {f}"))

    _sheet(wb, "Devices", ["Device", "Name", "Site", "Type", "Status", "Availability %", "Downtime (h)", "Incidents", "Meets SLA"],
           [[d["device_id"], d["device_name"], d["site_id"], d["type"], d["status"], d["availability_pct"], d["downtime_hours"],
             d["incidents"], "yes" if d["meets_sla"] else "no"] for d in a["device_table"]])
    sites_ws = _sheet(wb, "Sites", ["Site", "Name", "Devices", "Availability %", "Downtime (h)", "Incidents", "MTTR (h)"],
           [[s["site_id"], s["site_name"], s["devices"], s["availability_pct"], s["downtime_hours"], s["incidents"], s["mttr_hours"]]
            for s in a["site_table"]])
    _sheet(wb, "Incidents", ["ID", "Device", "Site", "Title", "Severity", "Status", "Fault code", "Opened", "Resolved", "Duration (h)"],
           [[i["id"], i["device_id"], i["site_id"], i["title"], i["severity"], i["status"], i["error_code"], i["opened_at"],
             i["resolved_at"], i["duration_hours"]] for i in a.get("incidents", [])],
           widths=[12, 11, 10, 45, 10, 12, 11, 26, 26, 12])
    codes_ws = _sheet(wb, "Fault codes", ["Fault code", "Incidents", "Devices", "MTTR (h)"],
           [[c["error_code"], c["incidents"], c["devices"], c["mttr_hours"]] for c in a["error_code_table"]])
    _sheet(wb, "Recurring issues", ["Device", "Name", "Fault code", "Occurrences"],
           [[x["device_id"], x["device_name"], x["error_code"], x["occurrences"]] for x in a["recurring"]])
    daily_ws = _sheet(wb, "Daily trend", ["Date", "Availability %", "Downtime (h)", "Incidents"],
                      [[d["date"], d["availability_pct"], d["downtime_hours"], d["incidents"]] for d in a["daily"]])
    n = len(a["daily"])
    if n:
        line = LineChart()
        line.title, line.y_axis.title, line.height, line.width = "Daily availability %", "%", 8, 18
        line.add_data(Reference(daily_ws, min_col=2, min_row=1, max_row=n + 1), titles_from_data=True)
        line.set_categories(Reference(daily_ws, min_col=1, min_row=2, max_row=n + 1))
        daily_ws.add_chart(line, "F2")
        bar = BarChart()
        bar.title, bar.height, bar.width = "Incidents per day", 8, 18
        bar.add_data(Reference(daily_ws, min_col=4, min_row=1, max_row=n + 1), titles_from_data=True)
        bar.set_categories(Reference(daily_ws, min_col=1, min_row=2, max_row=n + 1))
        daily_ws.add_chart(bar, "F20")
    _sheet(wb, "Documented resolutions", ["Fault code", "Issue", "Title", "Source", "Resolution"],
           [[x["error_code"], x["issue_key"], x["title"], f"{x['filename']} v{x['version']}", x["resolution"]]
            for x in doc["resolutions"]], widths=[12, 12, 40, 30, 90])
    _sheet(wb, "Data quality", ["Note"], [[n_] for n_ in doc["data_quality"]] or [["No data quality issues detected."]], widths=[120])
    _sheet(wb, "Formulas", ["Metric", "Formula"], [[m, f] for m, f in a["formulas"].items()], widths=[24, 100])
    severity = sorted((k.get("by_severity") or {}).items(), key=lambda x: -x[1])
    sev_ws = _sheet(wb, "Severity", ["Severity", "Incidents"], [[sv, n_] for sv, n_ in severity])
    _operations_dashboard(wb, doc, daily_ws, n, sites_ws, len(a["site_table"]), codes_ws, len(a["error_code_table"]),
                          sev_ws, len(severity))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
