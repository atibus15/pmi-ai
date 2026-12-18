# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/reporting/session_render.py)
#   Purpose   : Renders ScentXP session reports: PDF/HTML (Jinja2 + WeasyPrint, Plotly / static
#               SVG charts) and Excel (dashboard sheet with KPI tiles and styled native charts,
#               Excel tables, formula-safe cells).
#   Data flow : DF-6 (render step, report_type scentxp_sessions)
#   Input     : session report document dict
#   Output    : file bytes
#   Used by   : reporting/service.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""ScentXP session report rendering (PDF, Excel, HTML)."""

from __future__ import annotations

import io
import re
from typing import Any

import plotly.graph_objects as go
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from app.reporting import chart_kit as ck
from app.reporting import xlsx_style as xs
from app.reporting.charts import NAVY, TEAL, _layout, plotly_js, svg_bar_chart
from app.reporting.renderers import TEAL_FILL, _deny_fetch, _env, _fmt
from app.security.spreadsheet import safe_cell

KPI_ROWS = [
    ("Sessions", "sessions", "", True),
    ("Fired sessions", "fired_sessions", "", True),
    ("Fire rate", "fire_rate_pct", "%", True),
    ("Scent releases", "scent_releases", "", True),
    ("Completion rate", "completion_rate_pct", "%", True),
    ("Quick exits", "quick_exit_pct", "%", False),
    ("Median duration", "median_duration_s", " s", True),
    ("Busiest Pod / hour", "", "", True),
]


def kpi_cards(a: dict[str, Any]) -> list[dict[str, str]]:
    k, comp = a["kpis"], a.get("comparison") or {}
    cards = []
    for label, key, unit, higher_is_better in KPI_ROWS:
        if not key:
            cards.append({"label": label, "value": f"{k.get('busiest_pod') or '—'} / {k.get('peak_hour') or '—'}",
                          "delta": "", "trend": ""})
            continue
        d = (comp.get(key) or {}).get("delta")
        trend = "" if d is None else ("up" if (d >= 0) == higher_is_better else "down")
        cards.append({"label": label, "value": _fmt(k.get(key), unit),
                      "delta": "" if d is None else f"{d:+g}{' pp' if unit == '%' else unit}", "trend": trend})
    return cards


def _plotly(a: dict[str, Any], skip: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Standard charts; ``skip``: datasets already drawn as requested charts."""
    out = []

    def add(fig: go.Figure, title: str) -> None:
        out.append(_layout(fig, title).to_html(full_html=False, include_plotlyjs=False))

    if a["daily"] and "daily_sessions" not in skip:
        fig = go.Figure()
        fig.add_trace(go.Bar(x=[d["date"] for d in a["daily"]], y=[d["sessions"] for d in a["daily"]], name="Sessions",
                             marker_color=NAVY))
        fig.add_trace(go.Bar(x=[d["date"] for d in a["daily"]], y=[d["fired_sessions"] for d in a["daily"]],
                             name="Fired sessions", marker_color=TEAL))
        add(fig, "Sessions per day")
    pods = [p for p in a["pods"] if p["sessions"]]
    if pods and "pod_fire_rate" not in skip:
        add(go.Figure(go.Bar(x=[f"Pod {p['pod']}" for p in pods], y=[p["fire_rate_pct"] for p in pods], marker_color=TEAL)),
            "Fire rate by Pod (%)")
    if pods and "pod_sessions" not in skip:
        add(go.Figure(go.Bar(x=[f"Pod {p['pod']}" for p in pods], y=[p["sessions"] for p in pods], marker_color=NAVY)),
            "Sessions by Pod")
    if a["funnel"] and "journey_funnel" not in skip:
        add(go.Figure(go.Funnel(y=[f["stage"] for f in a["funnel"]], x=[f["sessions"] for f in a["funnel"]],
                                marker={"color": TEAL})), "Customer journey funnel")
    if a["hourly"] and "hourly_sessions" not in skip:
        add(go.Figure(go.Bar(x=[h["hour"] for h in a["hourly"]], y=[h["sessions"] for h in a["hourly"]], marker_color=NAVY)),
            f"Sessions by hour ({a['timezone']})")
    if a["flavors"] and "flavours" not in skip:
        top = a["flavors"][:12]
        add(go.Figure(go.Bar(x=[f["scent_releases"] for f in top][::-1], y=[f["flavor"] for f in top][::-1],
                             orientation="h", marker_color=TEAL)), "Most released flavours")
    return out


def _svg(a: dict[str, Any], skip: set[str] | frozenset[str] = frozenset()) -> list[str]:
    out = []
    if a["daily"] and "daily_sessions" not in skip:
        out.append(svg_bar_chart([d["date"][5:] for d in a["daily"]], [d["sessions"] for d in a["daily"]],
                                 "Sessions per day", color=NAVY))
    pods = [p for p in a["pods"] if p["sessions"]]
    if pods and "pod_fire_rate" not in skip:
        out.append(svg_bar_chart([f"Pod {p['pod']}" for p in pods], [p["fire_rate_pct"] or 0 for p in pods],
                                 "Fire rate by Pod (%)", y_min=0.0))
    if a["funnel"] and "journey_funnel" not in skip:
        out.append(svg_bar_chart([f["stage"] for f in a["funnel"]], [f["sessions"] for f in a["funnel"]],
                                 "Customer journey funnel (sessions)"))
    if a["hourly"] and "hourly_sessions" not in skip:
        out.append(svg_bar_chart([h["hour"] for h in a["hourly"]], [h["sessions"] for h in a["hourly"]],
                                 f"Sessions by hour ({a['timezone']})", color=NAVY))
    if a["flavors"] and "flavours" not in skip:
        top = a["flavors"][:12]
        out.append(svg_bar_chart([f["flavor"] for f in top], [f["scent_releases"] for f in top], "Most released flavours"))
    return [c for c in out if c]


def requested(doc: dict[str, Any]) -> tuple[list[ck.Chart], list[str]]:
    return ck.resolve_charts(doc.get("charts") or [], "sessions", doc["analysis"])


def build_context(doc: dict[str, Any], *, interactive: bool) -> dict[str, Any]:
    a = doc["analysis"]
    charts, notes = requested(doc)
    return {
        **doc,
        "title_css": re.sub(r"[^A-Za-z0-9 .,:()\-/]", "", f"{doc['title']} - {doc['period']}")[:120],
        "interactive": interactive,
        "plotly_js": plotly_js() if interactive else "",
        "requested_charts": [ck.plotly_html(c) if interactive else ck.svg_chart(c) for c in charts],
        "chart_notes": notes,
        "charts": _plotly(a, ck.requested_keys(charts)) if interactive else _svg(a, ck.requested_keys(charts)),
        "kpi_cards": kpi_cards(a),
        "a": a,
    }


def render_session_html(doc: dict[str, Any]) -> bytes:
    return _env.get_template("session_report.html.j2").render(**build_context(doc, interactive=True)).encode("utf-8")


def render_session_pdf(doc: dict[str, Any]) -> bytes:
    from weasyprint import HTML

    html = _env.get_template("session_report.html.j2").render(**build_context(doc, interactive=False))
    return bytes(HTML(string=html, base_url=None, url_fetcher=_deny_fetch).write_pdf())


def _change(key: str, comp: dict[str, Any], unit: str, higher_is_better: bool) -> tuple[str, str]:
    d = (comp.get(key) or {}).get("delta")
    if d is None:
        return "", ""
    arrow = "▲" if d > 0 else "▼" if d < 0 else "■"
    trend = "" if d == 0 else ("up" if (d > 0) == higher_is_better else "down")
    return f"{arrow} {d:+g}{unit} vs previous", trend


def _dashboard(wb: Workbook, doc: dict[str, Any], sheets: dict[str, tuple[Any, int]]) -> None:
    a, k = doc["analysis"], doc["analysis"]["kpis"]
    comp = a.get("comparison") or {}
    subtitle = (f"{doc['period']}  ·  Location: {doc.get('location') or '-'}  ·  Pods: {doc['scope']}  ·  Times: {a['timezone']}  ·  Generated {doc['generated_at']}"
                + (f"  ·  CMS data as of {doc['data_as_of']}" if doc.get("data_as_of") else ""))
    ws = xs.dashboard_sheet(wb, doc["title"], subtitle, mock=bool(doc.get("is_mock")))
    tiles = []
    for label, key, unit, fmt, hib in [
        ("Sessions", "sessions", "", xs.FMT_INT, True),
        ("Fired sessions", "fired_sessions", "", xs.FMT_INT, True),
        ("Fire rate", "fire_rate_pct", " pp", '0.0"%"', True),
        ("Scent releases", "scent_releases", "", xs.FMT_INT, True),
        ("Completion rate", "completion_rate_pct", " pp", '0.0"%"', True),
        ("Quick exits", "quick_exit_pct", " pp", '0.0"%"', False),
        ("Median duration", "median_duration_s", " s", '0" s"', True),
    ]:
        change, trend = _change(key, comp, unit, hib)
        tiles.append({"label": label, "value": k.get(key), "number_format": fmt, "change": change, "trend": trend})
    tiles.append({"label": "Busiest Pod / hour", "value": f"{k.get('busiest_pod') or '—'} · {k.get('peak_hour') or '—'}",
                  "change": f"{k.get('pods_active', 0)} active Pods", "trend": ""})
    first = xs.kpi_tiles(ws, tiles, row=4)
    xs.section_title(ws, f"B{first}", "Charts")
    first += 1

    wanted, notes = requested(doc)
    if wanted or notes:
        xs.section_title(ws, f"B{first - 1}", "Requested charts")
        first = ck.add_excel_charts(wb, ws, first, wanted, notes)
        xs.section_title(ws, f"B{first}", "Charts")
        first += 1
    skip = ck.requested_keys(wanted)
    charts: list[Any] = []
    daily_ws, daily_n = sheets["Daily"]
    if daily_n and "daily_sessions" not in skip:
        charts.append(xs.combo_chart(daily_ws, title="Sessions per day and fire rate", cat_col=1,
                                     bars=[(3, xs.NAVY), (4, xs.TEAL)], line=(5, xs.AMBER), first_row=2,
                                     last_row=daily_n + 1, bar_title="Sessions", line_title="Fire rate %"))
    pod_ws, pod_n = sheets["By Pod"]
    if pod_n and "pod_fire_rate" not in skip:
        charts.append(xs.bar_chart(pod_ws, title="Fire rate by Pod (%)", cat_col=1, series=[(4, xs.TEAL)], first_row=2,
                                   last_row=pod_n + 1, labels=True, number_format=xs.FMT_PCT, y_title="%"))
    if pod_n and "pod_sessions" not in skip:
        charts.append(xs.bar_chart(pod_ws, title="Sessions and fired sessions by Pod", cat_col=1,
                                   series=[(2, xs.NAVY), (3, xs.TEAL)], first_row=2, last_row=pod_n + 1, labels=True,
                                   number_format=xs.FMT_INT))
    funnel_ws, funnel_n = sheets["Journey funnel"]
    if funnel_n and "journey_funnel" not in skip:
        charts.append(xs.bar_chart(funnel_ws, title="Customer journey (sessions reaching each step)", cat_col=1,
                                   series=[(2, xs.TEAL)], first_row=2, last_row=funnel_n + 1, horizontal=True,
                                   labels=True, number_format=xs.FMT_INT, top_down=True, gap=30))
    hour_ws, hour_n = sheets["By hour"]
    if hour_n and "hourly_sessions" not in skip:
        charts.append(xs.bar_chart(hour_ws, title=f"Sessions by hour ({a['timezone']})", cat_col=1,
                                   series=[(2, xs.NAVY), (3, xs.TEAL)], first_row=2, last_row=hour_n + 1, gap=30))
    flav_ws, flav_n = sheets["Flavours"]
    if flav_n and "flavours" not in skip:
        charts.append(xs.bar_chart(flav_ws, title="Top 10 released flavours", cat_col=1, series=[(2, xs.TEAL)],
                                   first_row=2, last_row=min(flav_n, 10) + 1, horizontal=True, labels=True,
                                   number_format=xs.FMT_INT, top_down=True, gap=40))
    cat_ws, cat_n = sheets["Categories"]
    if cat_n and "categories" not in skip:
        charts.append(xs.doughnut_chart(cat_ws, title="Categories chosen", cat_col=1, val_col=2, first_row=2,
                                        last_row=min(cat_n, 8) + 1))
    lang_ws, lang_n = sheets["Languages"]
    if lang_n and "languages" not in skip:
        charts.append(xs.doughnut_chart(lang_ws, title="Session language", cat_col=1, val_col=2, first_row=2,
                                        last_row=lang_n + 1))
    for i, chart in enumerate(charts):
        ws.add_chart(chart, xs.chart_anchor(i, first))
    if not charts and not wanted:
        ws[f"B{first}"] = "No sessions in the period: no charts to show."


def _summary(wb: Workbook, doc: dict[str, Any]) -> None:
    a, k = doc["analysis"], doc["analysis"]["kpis"]
    prev, comp = a.get("previous") or {}, a.get("comparison") or {}
    ws = wb.active  # the workbook's default sheet; the Dashboard is inserted before it at the end
    ws.title = "Summary"
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 30
    for col in "BCD":
        ws.column_dimensions[col].width = 16
    ws["A1"] = safe_cell(doc["title"])
    ws["A1"].font = Font(bold=True, size=16, color=xs.NAVY)
    ws["A2"] = safe_cell(f"Period: {doc['period']}  |  Location: {doc.get('location') or '-'}  |  Pods: {doc['scope']}  |  "
                         f"Times: {a['timezone']}")
    ws["A2"].font = Font(color=xs.SLATE)
    xs.section_title(ws, "A4", "Executive summary")
    ws["A5"] = safe_cell(doc["summary"])
    ws["A5"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells("A5:F11")
    xs.section_title(ws, "A13", "Key figures")
    headers = ("KPI", "Current", "Previous", "Change")
    for c, label in zip("ABCD", headers, strict=True):
        cell = ws[f"{c}14"]
        cell.value = label
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = TEAL_FILL
    rows = [("Sessions", "sessions", xs.FMT_INT), ("Fired sessions", "fired_sessions", xs.FMT_INT),
            ("Fire rate %", "fire_rate_pct", xs.FMT_PCT), ("Scent releases", "scent_releases", xs.FMT_INT),
            ("Completed sessions", "completed_sessions", xs.FMT_INT), ("Completion rate %", "completion_rate_pct", xs.FMT_PCT),
            ("Quick exits", "quick_exits", xs.FMT_INT), ("Quick exit %", "quick_exit_pct", xs.FMT_PCT),
            ("Median duration (s)", "median_duration_s", "0"), ("Average steps", "avg_steps", xs.FMT_1),
            ("English sessions %", "english_pct", xs.FMT_PCT), ("Active Pods", "pods_active", xs.FMT_INT),
            ("Busiest Pod", "busiest_pod", None), ("Peak hour", "peak_hour", None)]
    for i, (label, key, fmt) in enumerate(rows, start=15):
        ws.cell(row=i, column=1, value=label)
        for col_no, val in ((2, k.get(key)), (3, prev.get(key) if prev else None), (4, (comp.get(key) or {}).get("delta"))):
            cell = ws.cell(row=i, column=col_no, value=safe_cell(val))
            if fmt:
                cell.number_format = fmt
    r = 15 + len(rows) + 1
    xs.section_title(ws, f"A{r}", "Key findings")
    for j, f in enumerate(doc["findings"], start=1):
        ws.cell(row=r + j, column=1, value=safe_cell(f"• {f}"))
    if doc.get("recommendations"):
        r = r + len(doc["findings"]) + 2
        xs.section_title(ws, f"A{r}", "Suggestions (general, not from documentation)")
        for j, rec in enumerate(doc["recommendations"], start=1):
            ws.cell(row=r + j, column=1, value=safe_cell(f"• {rec['text']}"))


def render_session_xlsx(doc: dict[str, Any]) -> bytes:
    a = doc["analysis"]
    wb = Workbook()
    sheets: dict[str, tuple[Any, int]] = {}

    def table(title: str, headers: list[str], rows: list[list[Any]], **kw: Any) -> None:
        sheets[title] = (xs.table_sheet(wb, title, headers, rows, **kw), len(rows))

    _summary(wb, doc)
    pct, i = xs.FMT_PCT, xs.FMT_INT
    table("By Pod", ["Pod", "Sessions", "Fired sessions", "Fire rate %", "Scent releases", "Completion rate %",
                     "Quick exit %", "Median duration (s)", "Top flavour"],
          [[p["pod"], p["sessions"], p["fired_sessions"], p["fire_rate_pct"], p["scent_releases"], p["completion_rate_pct"],
            p["quick_exit_pct"], p["median_duration_s"], p["top_flavor"]] for p in a["pods"]],
          widths=[8, 11, 14, 12, 14, 17, 13, 19, 24], formats={2: i, 3: i, 4: pct, 5: i, 6: pct, 7: pct, 8: "0"})
    table("Journey funnel", ["Step", "Sessions", "% of started", "% of previous step"],
          [[f["stage"], f["sessions"], f["pct_of_started"], f["pct_of_previous_step"]] for f in a["funnel"]],
          widths=[34, 12, 14, 18], formats={2: i, 3: pct, 4: pct})
    table("Daily", ["Date", "Day", "Sessions", "Fired sessions", "Fire rate %"],
          [[d["date"], d["weekday"], d["sessions"], d["fired_sessions"], d["fire_rate_pct"]] for d in a["daily"]],
          widths=[12, 8, 11, 15, 12], formats={3: i, 4: i, 5: pct})
    table("By hour", [f"Hour ({a['timezone']})", "Sessions", "Fired sessions"],
          [[h["hour"], h["sessions"], h["fired_sessions"]] for h in a["hourly"]], widths=[20, 11, 15], formats={2: i, 3: i})
    table("Flavours", ["Flavour", "Scent releases", "Sessions", "Share of releases %"],
          [[f["flavor"], f["scent_releases"], f["sessions"], f["share_pct"]] for f in a["flavors"]],
          widths=[28, 15, 12, 20], formats={2: i, 3: i, 4: pct})
    table("Categories", ["Category", "Sessions", "Share of sessions %"],
          [[c["category"], c["sessions"], c["share_pct"]] for c in a["categories"]], widths=[28, 12, 20],
          formats={2: i, 3: pct})
    table("Pod types", ["Pod type", "Sessions", "Fired sessions", "Fire rate %"],
          [[p["pod_type"], p["sessions"], p["fired_sessions"], p["fire_rate_pct"]] for p in a["pod_types"]],
          widths=[16, 11, 15, 12], formats={2: i, 3: i, 4: pct})
    table("Intensity", ["Intensity", "Scent releases", "Share %"],
          [[x["intensity"], x["scent_releases"], x["share_pct"]] for x in a["intensity"]], widths=[14, 15, 10],
          formats={2: i, 3: pct})
    table("Languages", ["Language", "Sessions", "Share %"],
          [[x["language"], x["sessions"], x["share_pct"]] for x in a["languages"]], widths=[12, 11, 10],
          formats={2: i, 3: pct})
    table("Products shown", ["Product", "Shown as", "Times"],
          [[p["product"], p["shown_as"], p["times"]] for p in a["products"]], widths=[40, 14, 10], formats={3: i})
    table("Sessions", ["Session", "Pod", "Pod type", "CMS state", "Language", f"Started ({a['timezone']})", "Steps",
                       "Duration (s)", "Scent releases", "Released flavours"],
          [[s["id"], s["pod"], s["pod_type"], s["state"], s["language"], s["started"], s["steps"], s["duration_s"],
            s["scent_releases"], s["fired_flavors"]] for s in a["sessions"]],
          widths=[10, 6, 10, 12, 10, 18, 8, 12, 14, 40], formats={7: i, 8: "0", 9: i})
    table("Data quality", ["Note"], [[n] for n in doc["data_quality"]] or [["No data quality issues detected."]],
          widths=[120], style="TableStyleLight9")
    table("Definitions", ["Metric", "Definition"], [[m, f] for m, f in a["formulas"].items()], widths=[24, 100],
          style="TableStyleLight9")
    _dashboard(wb, doc, sheets)  # last: its charts point to the data sheets above
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
