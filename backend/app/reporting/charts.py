# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/reporting/charts.py)
#   Purpose   : Charts: interactive Plotly for HTML reports, static SVG for PDF.
#   Data flow : DF-6 (render step)
#   Input     : analysis dict
#   Output    : HTML/SVG fragments
#   Used by   : reporting/renderers.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Charts.

* Interactive charts for HTML reports are rendered with Plotly.
* PDF charts are rendered as static SVG by a small built-in renderer so the PDF pipeline has no
  headless-browser dependency (Plotly static export requires Chrome via Kaleido).
"""

from __future__ import annotations

from html import escape
from typing import Any

import plotly.graph_objects as go

NAVY = "#132B40"
TEAL = "#0F766E"
TEAL_LIGHT = "#5EEAD4"
PALETTE = [TEAL, NAVY, "#F59E0B", "#DC2626", "#6366F1", "#64748B"]
SEVERITY_COLORS = {"critical": "#B91C1C", "high": "#EA580C", "medium": "#D97706", "low": "#64748B"}


def _layout(fig: go.Figure, title: str) -> go.Figure:
    fig.update_layout(
        title={"text": title, "font": {"size": 15, "color": NAVY}},
        template="plotly_white",
        margin={"l": 50, "r": 20, "t": 50, "b": 50},
        height=340,
        font={"family": "Inter, Segoe UI, Arial, sans-serif", "size": 12},
        colorway=PALETTE,
    )
    return fig


def plotly_charts(analysis: dict[str, Any], sla_target: float) -> list[str]:
    charts: list[str] = []
    daily = analysis.get("daily") or []
    if daily:
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=[d["date"] for d in daily], y=[d["availability_pct"] for d in daily],
                                 mode="lines+markers", name="Availability %", line={"color": TEAL, "width": 3}))
        fig.add_hline(y=sla_target, line_dash="dash", line_color="#DC2626", annotation_text=f"SLA {sla_target}%")
        fig.update_yaxes(title="Availability %")
        charts.append(_layout(fig, "Daily availability").to_html(full_html=False, include_plotlyjs=False))
        fig = go.Figure(go.Bar(x=[d["date"] for d in daily], y=[d["incidents"] for d in daily], marker_color=NAVY))
        fig.update_yaxes(title="Incidents")
        charts.append(_layout(fig, "Incidents per day").to_html(full_html=False, include_plotlyjs=False))
    sev = (analysis.get("kpis") or {}).get("by_severity") or {}
    if sev:
        fig = go.Figure(go.Pie(labels=list(sev), values=list(sev.values()), hole=0.5,
                               marker={"colors": [SEVERITY_COLORS.get(s, "#94A3B8") for s in sev]}))
        charts.append(_layout(fig, "Incidents by severity").to_html(full_html=False, include_plotlyjs=False))
    sites = analysis.get("site_table") or []
    if sites:
        fig = go.Figure(go.Bar(x=[s["site_name"] for s in sites], y=[s["availability_pct"] for s in sites], marker_color=TEAL))
        fig.add_hline(y=sla_target, line_dash="dash", line_color="#DC2626")
        lo = min((s["availability_pct"] or 100) for s in sites)
        fig.update_yaxes(title="Availability %", range=[max(0, min(lo, sla_target) - 1), 100.2])
        charts.append(_layout(fig, "Availability by site").to_html(full_html=False, include_plotlyjs=False))
    codes = analysis.get("error_code_table") or []
    if codes:
        fig = go.Figure(go.Bar(x=[c["error_code"] for c in codes[:10]], y=[c["incidents"] for c in codes[:10]], marker_color=NAVY))
        charts.append(_layout(fig, "Incidents by fault code").to_html(full_html=False, include_plotlyjs=False))
    return charts


def plotly_js() -> str:
    from plotly.offline import get_plotlyjs

    return get_plotlyjs()


# ------------------------------------------------------------------------------------ static SVG
def svg_bar_chart(labels: list[str], values: list[float], title: str, *, color: str = TEAL,
                  ref_line: float | None = None, y_min: float | None = None, width: int = 680, height: int = 260) -> str:
    if not values:
        return ""
    pad_l, pad_r, pad_t, pad_b = 60, 12, 34, 54
    w, h = width - pad_l - pad_r, height - pad_t - pad_b
    integers = all(float(v).is_integer() for v in values) and y_min is None
    vmax = max(max(values), ref_line or 0) or 1.0
    vmin = y_min if y_min is not None else 0.0
    if integers:
        step = max(1, int(-(-vmax // 4)))  # ceil(vmax / 4): whole-number ticks for counts
        vmax = float(step * 4)
    span = (vmax - vmin) or 1.0
    bw = w / len(values)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="Arial" font-size="10">',
             f'<text x="{pad_l}" y="18" font-size="13" font-weight="bold" fill="{NAVY}">{escape(title)}</text>']
    for i in range(5):
        val = vmin + span * i / 4
        y = pad_t + h - h * i / 4
        label = f"{val:.0f}" if integers else f"{val:.1f}"
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l + w}" y2="{y:.1f}" stroke="#E2E8F0"/>')
        parts.append(f'<text x="{pad_l - 8}" y="{y + 3:.1f}" text-anchor="end" fill="#64748B">{label}</text>')
    step = max(1, len(labels) // 14)
    for i, (label, v) in enumerate(zip(labels, values, strict=True)):
        bh = max(0.0, (v - vmin) / span * h)
        x = pad_l + i * bw + bw * 0.15
        parts.append(f'<rect x="{x:.1f}" y="{pad_t + h - bh:.1f}" width="{bw * 0.7:.1f}" height="{bh:.1f}" fill="{color}" rx="2"/>')
        if i % step == 0:
            lx = pad_l + i * bw + bw / 2
            parts.append(f'<text x="{lx:.1f}" y="{pad_t + h + 14}" text-anchor="end" transform="rotate(-35 {lx:.1f} {pad_t + h + 14})" fill="#334155">{escape(str(label)[:16])}</text>')
    if ref_line is not None:
        y = pad_t + h - (ref_line - vmin) / span * h
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l + w}" y2="{y:.1f}" stroke="#DC2626" stroke-dasharray="5,4"/>')
        parts.append(f'<text x="{pad_l + w}" y="{pad_t - 6}" text-anchor="end" fill="#DC2626">- - target {ref_line}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_charts(analysis: dict[str, Any], sla_target: float) -> list[str]:
    out: list[str] = []
    daily = analysis.get("daily") or []
    if daily:
        vals = [d["availability_pct"] or 0 for d in daily]
        out.append(svg_bar_chart([d["date"][5:] for d in daily], vals, "Daily availability (%)",
                                 ref_line=sla_target, y_min=max(0.0, min([*vals, sla_target]) - 1)))
        out.append(svg_bar_chart([d["date"][5:] for d in daily], [d["incidents"] for d in daily], "Incidents per day", color=NAVY))
    sites = analysis.get("site_table") or []
    if sites:
        vals = [s["availability_pct"] or 0 for s in sites]
        out.append(svg_bar_chart([s["site_name"] for s in sites], vals, "Availability by site (%)",
                                 ref_line=sla_target, y_min=max(0.0, min([*vals, sla_target]) - 1)))
    codes = analysis.get("error_code_table") or []
    if codes:
        out.append(svg_bar_chart([c["error_code"] for c in codes[:10]], [c["incidents"] for c in codes[:10]],
                                 "Incidents by fault code", color=NAVY))
    return [c for c in out if c]
