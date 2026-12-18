# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/reporting/chart_kit.py)
#   Purpose   : Requested report charts: builds the datasets from the computed analysis and draws
#               every chart type as Plotly (HTML), static SVG (PDF) and native Excel charts
#               (images for treemap and gauge, a coloured cell grid for heatmaps).
#   Data flow : DF-6 (render step)
#   Input     : chart requests, analysis dict
#   Output    : chart HTML/SVG, Excel drawings
#   Used by   : reporting/session_render.py, reporting/renderers.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Requested charts for every report format. All figures come from the analytics engine."""

from __future__ import annotations

import io
import math
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html import escape
from typing import Any

import plotly.graph_objects as go

from app.reporting.chart_catalog import CHART_TYPES, DATASETS, Family, fit
from app.reporting.charts import NAVY, PIE_COLORS, TEAL, _layout, pie_colors, svg_pie_chart

MAX_SERIES = 10


@dataclass
class Dataset:
    key: str
    title: str
    kind: str  # category | matrix | xy | single
    labels: list[str]
    series: list[tuple[str, list[float]]]
    label_name: str = "Item"
    unit: str = ""
    max_value: float | None = None  # gauges
    additive: bool = True

    def empty(self) -> bool:
        return not self.labels or not any(any(v for v in vals) for _, vals in self.series)


@dataclass
class Chart:
    type: str
    data: Dataset
    title: str
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def _n(v: Any) -> float:
    return float(v) if isinstance(v, (int, float)) else 0.0


def _num(v: float, unit: str = "") -> str:
    text = f"{v:,.0f}" if float(v).is_integer() else f"{v:,.1f}"
    return f"{text}{'%' if unit == '%' else ''}"


# ----------------------------------------------------------------------------------- datasets
def _cat(key: str, labels: list[str], series: list[tuple[str, list[Any]]], label_name: str, unit: str = "") -> Dataset:
    info = DATASETS[key]
    return Dataset(key, info.title, info.kind, labels, [(n, [_n(v) for v in vals]) for n, vals in series], label_name,
                   unit, additive=info.additive)


def _matrix(key: str, m: dict[str, Any] | None, label_name: str) -> Dataset:
    m = m or {"labels": [], "series": []}
    return _cat(key, list(m["labels"]), [(s["name"], s["values"]) for s in m["series"]], label_name)


def _single(key: str, value: Any, maximum: float = 100.0) -> Dataset:
    info = DATASETS[key]
    v = _n(value) if value is not None else None
    return Dataset(key, info.title, "single", [info.title] if v is not None else [], [("Value", [v or 0.0])],
                   info.title, "%", maximum, False)


def _session_builders(a: dict[str, Any]) -> dict[str, Callable[[], Dataset]]:
    pods = [p for p in a.get("pods", []) if p.get("sessions")]
    days = a.get("daily", [])

    def flavours() -> Dataset:
        labels = [f["flavor"] for f in a.get("flavors", [])]
        values = [f["scent_releases"] for f in a.get("flavors", [])]
        rest = _n(a.get("kpis", {}).get("scent_releases")) - sum(values)
        if rest > 0 and labels:
            labels, values = [*labels, "Other"], [*values, rest]
        return _cat("flavours", labels, [("Scent releases", values)], "Flavour")

    def table(key: str, rows: list[dict[str, Any]], label: str, value: str, series: str, name: str) -> Dataset:
        return _cat(key, [str(r[label]) for r in rows], [(series, [r[value] for r in rows])], name)

    return {
        "flavours": flavours,
        "flavour_pods": lambda: _matrix("flavour_pods", a.get("flavor_pods"), "Flavour"),
        "pod_sessions": lambda: _cat("pod_sessions", [f"Pod {p['pod']}" for p in pods],
                                     [("Sessions", [p["sessions"] for p in pods]),
                                      ("Fired sessions", [p["fired_sessions"] for p in pods])], "Pod"),
        "pod_fired": lambda: _cat("pod_fired", [f"Pod {p['pod']}" for p in pods],
                                  [("Fired sessions", [p["fired_sessions"] for p in pods])], "Pod"),
        "pod_fire_rate": lambda: _cat("pod_fire_rate", [f"Pod {p['pod']}" for p in pods],
                                      [("Fire rate %", [p["fire_rate_pct"] for p in pods])], "Pod", "%"),
        "pod_completion_rate": lambda: _cat("pod_completion_rate", [f"Pod {p['pod']}" for p in pods],
                                            [("Completion rate %", [p["completion_rate_pct"] for p in pods])], "Pod", "%"),
        "daily_sessions": lambda: _cat("daily_sessions", [d["date"][5:] for d in days],
                                       [("Sessions", [d["sessions"] for d in days]),
                                        ("Fired sessions", [d["fired_sessions"] for d in days])], "Date"),
        "daily_fire_rate": lambda: _cat("daily_fire_rate", [d["date"][5:] for d in days],
                                        [("Fire rate %", [d["fire_rate_pct"] for d in days])], "Date", "%"),
        "hourly_sessions": lambda: _cat("hourly_sessions", [h["hour"] for h in a.get("hourly", [])],
                                        [("Sessions", [h["sessions"] for h in a.get("hourly", [])]),
                                         ("Fired sessions", [h["fired_sessions"] for h in a.get("hourly", [])])], "Hour"),
        "day_hour": lambda: _matrix("day_hour", a.get("day_hour"), "Hour"),
        "pod_day": lambda: _matrix("pod_day", a.get("pod_day"), "Date"),
        "journey_funnel": lambda: table("journey_funnel", a.get("funnel", []), "stage", "sessions", "Sessions", "Step"),
        "categories": lambda: table("categories", a.get("categories", []), "category", "sessions", "Sessions", "Category"),
        "intensity": lambda: table("intensity", a.get("intensity", []), "intensity", "scent_releases", "Scent releases",
                                   "Intensity"),
        "languages": lambda: table("languages", a.get("languages", []), "language", "sessions", "Sessions", "Language"),
        "pod_types": lambda: table("pod_types", a.get("pod_types", []), "pod_type", "sessions", "Sessions", "Pod type"),
        "pod_scatter": lambda: _cat("pod_scatter", [f"Pod {p['pod']}" for p in pods],
                                    [("Sessions", [p["sessions"] for p in pods]),
                                     ("Fire rate %", [p["fire_rate_pct"] for p in pods])], "Pod"),
        "fire_rate": lambda: _single("fire_rate", a.get("kpis", {}).get("fire_rate_pct")),
        "completion_rate": lambda: _single("completion_rate", a.get("kpis", {}).get("completion_rate_pct")),
    }


SEVERITY_ORDER = ["critical", "high", "medium", "low"]


def _operations_builders(a: dict[str, Any]) -> dict[str, Callable[[], Dataset]]:
    days = a.get("daily", [])
    sites = a.get("site_table", [])
    incidents = a.get("incidents", [])
    sev = (a.get("kpis") or {}).get("by_severity") or {}
    sev_names = [s for s in SEVERITY_ORDER if s in sev] + sorted(s for s in sev if s not in SEVERITY_ORDER)

    def two_way(key: str, row_of: Callable[[dict[str, Any]], str | None], rows: list[str], label_name: str) -> Dataset:
        counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for inc in incidents:
            r = row_of(inc)
            if r:
                counts[str(inc.get("severity") or "unknown")][r] += 1
        names = [s for s in SEVERITY_ORDER if s in counts] + sorted(s for s in counts if s not in SEVERITY_ORDER)
        return _cat(key, rows, [(s.title(), [counts[s].get(r, 0) for r in rows]) for s in names], label_name)

    site_name = {s["site_id"]: s.get("site_name") or s["site_id"] for s in sites}
    return {
        "daily_incidents": lambda: _cat("daily_incidents", [d["date"][5:] for d in days],
                                        [("Incidents", [d["incidents"] for d in days])], "Date"),
        "daily_severity": lambda: two_way("daily_severity",
                                          lambda i: (i.get("opened_at") or "")[5:10] or None,
                                          [d["date"][5:] for d in days], "Date"),
        "daily_availability": lambda: _cat("daily_availability", [d["date"][5:] for d in days],
                                           [("Availability %", [d["availability_pct"] for d in days])], "Date", "%"),
        "daily_downtime": lambda: _cat("daily_downtime", [d["date"][5:] for d in days],
                                       [("Downtime (h)", [d["downtime_hours"] for d in days])], "Date"),
        "severity": lambda: _cat("severity", [s.title() for s in sev_names], [("Incidents", [sev[s] for s in sev_names])],
                                 "Severity"),
        "site_severity": lambda: two_way("site_severity", lambda i: site_name.get(i.get("site_id")),
                                         [site_name[s["site_id"]] for s in sites], "Site"),
        "site_availability": lambda: _cat("site_availability", [site_name[s["site_id"]] for s in sites],
                                          [("Availability %", [s["availability_pct"] for s in sites])], "Site", "%"),
        "site_downtime": lambda: _cat("site_downtime", [site_name[s["site_id"]] for s in sites],
                                      [("Downtime (h)", [s["downtime_hours"] for s in sites])], "Site"),
        "site_incidents": lambda: _cat("site_incidents", [site_name[s["site_id"]] for s in sites],
                                       [("Incidents", [s["incidents"] for s in sites])], "Site"),
        "error_codes": lambda: _cat("error_codes", [c["error_code"] for c in a.get("error_code_table", [])],
                                    [("Incidents", [c["incidents"] for c in a.get("error_code_table", [])])], "Fault code"),
        "site_scatter": lambda: _cat("site_scatter", [site_name[s["site_id"]] for s in sites],
                                     [("Incidents", [s["incidents"] for s in sites]),
                                      ("Availability %", [s["availability_pct"] for s in sites])], "Site"),
        "availability": lambda: _single("availability", (a.get("kpis") or {}).get("availability_pct")),
        "sla_compliance": lambda: _single("sla_compliance", (a.get("kpis") or {}).get("sla_compliance_pct")),
    }


def _limit_series(ds: Dataset) -> Dataset:
    """At most MAX_SERIES series (largest first); for counts the rest is one "Other" series."""
    if len(ds.series) <= MAX_SERIES:
        return ds
    ranked = sorted(ds.series, key=lambda s: -sum(s[1]))
    keep, rest = ranked[:MAX_SERIES - 1], ranked[MAX_SERIES - 1:]
    order = [s for s in ds.series if s in keep]
    if ds.additive:
        order.append(("Other", [sum(vals) for vals in zip(*(r[1] for r in rest), strict=True)]))
    return Dataset(ds.key, ds.title, ds.kind, ds.labels, order, ds.label_name, ds.unit, ds.max_value, ds.additive)


def resolve_charts(requests: Sequence[dict[str, Any]], family: Family, analysis: dict[str, Any]) -> tuple[list[Chart], list[str]]:
    """Requested charts with their data. Returns the charts and notes (substitutions, charts without data)."""
    builders = _session_builders(analysis) if family == "sessions" else _operations_builders(analysis)
    charts: list[Chart] = []
    notes: list[str] = []
    for req in requests or []:
        fitted = fit(str(req.get("type")), req.get("data"), family)
        ds = builders[fitted.dataset]()
        title = str(req.get("title") or ds.title)
        if ds.empty():
            notes.append(f"{CHART_TYPES[fitted.type]} of {ds.title.lower()}: no data in the period.")
            continue
        if fitted.type not in {"heatmap"}:
            ds = _limit_series(ds)
        if fitted.type in {"pie", "doughnut", "treemap", "funnel"} and len(ds.series) > 1:
            ds = Dataset(ds.key, ds.title, ds.kind, ds.labels, ds.series[:1], ds.label_name, ds.unit, ds.max_value,
                         ds.additive)
        charts.append(Chart(fitted.type, ds, title, fitted.note))
    return charts, notes


def requested_keys(charts: Sequence[Chart]) -> set[str]:
    return {c.data.key for c in charts}


# ----------------------------------------------------------------------------------- Plotly (HTML)
def plotly_html(chart: Chart) -> str:
    t, ds = chart.type, chart.data
    colors = PIE_COLORS
    fig = go.Figure()
    height = 360
    if t in {"bar", "stacked_bar", "horizontal_bar"}:
        horizontal = t == "horizontal_bar"
        for i, (name, vals) in enumerate(ds.series):
            fig.add_trace(go.Bar(x=vals if horizontal else ds.labels, y=ds.labels if horizontal else vals, name=name,
                                 orientation="h" if horizontal else "v", marker_color=colors[i % len(colors)]))
        fig.update_layout(barmode="stack" if t == "stacked_bar" else "group")
        if horizontal:
            fig.update_yaxes(autorange="reversed")
            height = max(360, 60 + 22 * len(ds.labels) * max(1, len(ds.series)))
    elif t in {"line", "area"}:
        stack = t == "area" and ds.additive and len(ds.series) > 1
        for i, (name, vals) in enumerate(ds.series):
            fig.add_trace(go.Scatter(x=ds.labels, y=vals, name=name, mode="lines+markers",
                                     line={"color": colors[i % len(colors)], "width": 2.5},
                                     fill=None if t != "area" or stack else "tozeroy",
                                     stackgroup="one" if stack else None))
    elif t in {"pie", "doughnut"}:
        fig.add_trace(go.Pie(labels=ds.labels, values=ds.series[0][1], hole=0.5 if t == "doughnut" else 0, sort=False,
                             direction="clockwise", marker={"colors": pie_colors(ds.labels)}, textinfo="percent"))
        height = 480 if len(ds.labels) > 8 else 380
    elif t == "funnel":
        fig.add_trace(go.Funnel(y=ds.labels, x=ds.series[0][1], marker={"color": TEAL}, textinfo="value+percent initial"))
    elif t == "heatmap":
        fig.add_trace(go.Heatmap(z=[vals for _, vals in ds.series], x=ds.labels, y=[n for n, _ in ds.series],
                                 colorscale=[[0, "#F0FDFA"], [1, TEAL]], hoverongaps=False))
        height = max(320, 80 + 24 * len(ds.series))
    elif t == "radar":
        for i, (name, vals) in enumerate(ds.series[:6]):
            fig.add_trace(go.Scatterpolar(r=[*vals, vals[0]], theta=[*ds.labels, ds.labels[0]], name=name, fill="toself",
                                          line={"color": colors[i % len(colors)]}, opacity=0.75))
        height = 420
    elif t == "scatter":
        if ds.kind == "xy" and len(ds.series) >= 2:
            fig.add_trace(go.Scatter(x=ds.series[0][1], y=ds.series[1][1], mode="markers+text", text=ds.labels,
                                     textposition="top center", marker={"size": 13, "color": TEAL}))
            fig.update_xaxes(title=ds.series[0][0])
            fig.update_yaxes(title=ds.series[1][0])
        else:
            for i, (name, vals) in enumerate(ds.series):
                fig.add_trace(go.Scatter(x=ds.labels, y=vals, name=name, mode="markers",
                                         marker={"size": 10, "color": colors[i % len(colors)]}))
    elif t == "treemap":
        fig.add_trace(go.Treemap(labels=ds.labels, parents=[""] * len(ds.labels), values=ds.series[0][1],
                                 marker={"colors": pie_colors(ds.labels)}, textinfo="label+value+percent root"))
        height = 460
    elif t == "gauge":
        value = ds.series[0][1][0]
        fig.add_trace(go.Indicator(mode="gauge+number", value=value, number={"suffix": "%" if ds.unit == "%" else ""},
                                   gauge={"axis": {"range": [0, ds.max_value or max(value, 1)]},
                                          "bar": {"color": TEAL}, "bgcolor": "#F1F5F9"}))
        height = 300
    html = _layout(fig, chart.title).update_layout(height=height).to_html(full_html=False, include_plotlyjs=False)
    return html + _caption(chart.note)


def _caption(note: str) -> str:
    return f'<p class="muted" style="margin:4px 8px;font-size:11px">{escape(note)}</p>' if note else ""


# ----------------------------------------------------------------------------------- SVG (PDF)
W = 680


def _nice(v: float) -> float:
    if v <= 0:
        return 1.0
    exp = 10 ** math.floor(math.log10(v))
    f = v / exp
    return (1 if f <= 1 else 2 if f <= 2 else 2.5 if f <= 2.5 else 5 if f <= 5 else 10) * exp


def _open(width: int, height: int, title: str) -> list[str]:
    return [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
            'font-family="Arial" font-size="10">',
            f'<text x="12" y="18" font-size="13" font-weight="bold" fill="{NAVY}">{escape(title)}</text>']


def _legend(parts: list[str], names: Sequence[str], y: int, x0: int = 60) -> None:
    x = x0
    for i, name in enumerate(names):
        parts.append(f'<rect x="{x}" y="{y - 8}" width="10" height="10" rx="2" fill="{PIE_COLORS[i % len(PIE_COLORS)]}"/>')
        parts.append(f'<text x="{x + 14}" y="{y + 1}" fill="#334155">{escape(name[:24])}</text>')
        x += 24 + 6 * min(len(name), 24)


def svg_axes_chart(chart: Chart) -> str:
    """Vertical bars (grouped or stacked), lines, areas and dot plots over categories."""
    t, ds = chart.type, chart.data
    n, multi = len(ds.labels), len(ds.series) > 1
    stacked = t == "stacked_bar"
    cols = [sum(vals[i] for _, vals in ds.series) for i in range(n)] if stacked else []
    vmax = max(cols) if stacked else max((v for _, vals in ds.series for v in vals), default=0)
    step = _nice(vmax / 4) if vmax > 0 else 1
    top_v = step * max(1, math.ceil(vmax / step)) if vmax > 0 else 4
    # Rotated category labels: room on the left for the first one and below for the longest one.
    longest = max((len(lbl[:18]) for lbl in ds.labels), default=4)
    first_len = len(ds.labels[0][:18]) if ds.labels else 4
    pad_l, pad_r, pad_t = max(56, int(4.6 * first_len) + 6), 14, 36 + (14 if multi else 0)
    pad_b = max(58, int(3.4 * longest) + 24)
    height = 232 + pad_b + (14 if multi else 0)
    w, h = W - pad_l - pad_r, height - pad_t - pad_b
    parts = _open(W, height, chart.title)
    if multi:
        _legend(parts, [s for s, _ in ds.series], 38)
    ticks = round(top_v / step)
    for i in range(ticks + 1):
        val = step * i
        y = pad_t + h - h * val / top_v
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l + w}" y2="{y:.1f}" stroke="#E2E8F0"/>')
        parts.append(f'<text x="{pad_l - 6}" y="{y + 3:.1f}" text-anchor="end" fill="#64748B">{_num(val)}</text>')
    bw = w / max(n, 1)

    def y_of(v: float) -> float:
        return pad_t + h - h * max(0.0, v) / top_v

    if t in {"bar", "stacked_bar"}:
        base = [0.0] * n
        for si, (_, vals) in enumerate(ds.series):
            color = PIE_COLORS[si % len(PIE_COLORS)]
            for i, v in enumerate(vals):
                if stacked:
                    x, bwid = pad_l + i * bw + bw * 0.15, bw * 0.7
                    y0, y1 = y_of(base[i]), y_of(base[i] + v)
                    base[i] += v
                else:
                    bwid = bw * 0.75 / len(ds.series)
                    x = pad_l + i * bw + bw * 0.125 + si * bwid
                    y0, y1 = y_of(0), y_of(v)
                parts.append(f'<rect x="{x:.1f}" y="{y1:.1f}" width="{bwid:.1f}" height="{max(0.0, y0 - y1):.1f}" '
                             f'fill="{color}" rx="1.5"/>')
    else:
        for si, (_, vals) in enumerate(ds.series):
            color = PIE_COLORS[si % len(PIE_COLORS)]
            pts = [(pad_l + i * bw + bw / 2, y_of(v)) for i, v in enumerate(vals)]
            path = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
            if t == "area":
                parts.append(f'<polygon points="{pts[0][0]:.1f},{y_of(0):.1f} {path} {pts[-1][0]:.1f},{y_of(0):.1f}" '
                             f'fill="{color}" fill-opacity="0.22"/>')
            if t in {"line", "area"}:
                parts.append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="2"/>')
            if t == "scatter" or n <= 40:
                r = 4 if t == "scatter" else 2.5
                parts.extend(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{color}"/>' for x, y in pts)
    every = max(1, math.ceil(n / 32))
    size = 10 if n <= 16 else 9
    for i, label in enumerate(ds.labels):
        if i % every:
            continue
        lx = pad_l + i * bw + bw / 2
        parts.append(f'<text x="{lx:.1f}" y="{pad_t + h + 14}" text-anchor="end" font-size="{size}" '
                     f'transform="rotate(-35 {lx:.1f} {pad_t + h + 14})" fill="#334155">{escape(label[:18])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_horizontal_bar(chart: Chart) -> str:
    ds = chart.data
    s = len(ds.series)
    row_h = 6 + 12 * s
    label_w, top = 150, 34 + (16 if s > 1 else 0)
    height = top + row_h * len(ds.labels) + 14
    vmax = max((v for _, vals in ds.series for v in vals), default=0) or 1
    bar_w = W - label_w - 70
    parts = _open(W, height, chart.title)
    if s > 1:
        _legend(parts, [n for n, _ in ds.series], 38, label_w)
    for i, label in enumerate(ds.labels):
        y = top + i * row_h
        parts.append(f'<text x="{label_w - 8}" y="{y + row_h / 2 + 3:.1f}" text-anchor="end" fill="#334155">'
                     f'{escape(label[:26])}</text>')
        for si, (_, vals) in enumerate(ds.series):
            v = vals[i]
            bw = bar_w * max(0.0, v) / vmax
            by = y + 3 + si * 12
            parts.append(f'<rect x="{label_w}" y="{by}" width="{bw:.1f}" height="10" rx="2" '
                         f'fill="{PIE_COLORS[si % len(PIE_COLORS)]}"/>')
            parts.append(f'<text x="{label_w + bw + 4:.1f}" y="{by + 9}" fill="#64748B">{_num(v, ds.unit)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_funnel(chart: Chart) -> str:
    ds = chart.data
    vals = ds.series[0][1]
    first = vals[0] if vals and vals[0] else max(vals, default=0) or 1
    vmax = max(vals, default=0) or 1
    label_w, row_h, top = 200, 28, 36
    area = W - label_w - 110
    height = top + row_h * len(vals) + 10
    parts = _open(W, height, chart.title)
    for i, (label, v) in enumerate(zip(ds.labels, vals, strict=True)):
        y = top + i * row_h
        bw = max(2.0, area * v / vmax)
        x = label_w + (area - bw) / 2
        parts.append(f'<text x="{label_w - 8}" y="{y + 16}" text-anchor="end" fill="#334155">{escape(label[:34])}</text>')
        parts.append(f'<rect x="{x:.1f}" y="{y + 2}" width="{bw:.1f}" height="{row_h - 6}" rx="3" '
                     f'fill="{PIE_COLORS[i % len(PIE_COLORS)]}"/>')
        parts.append(f'<text x="{label_w + area + 8}" y="{y + 16}" fill="#334155">{_num(v)} '
                     f'<tspan fill="#64748B">({v / first * 100:.0f}%)</tspan></text>')
    parts.append("</svg>")
    return "".join(parts)


def _heat_color(ratio: float) -> str:
    lo, hi = (240, 253, 250), (15, 118, 110)
    r, g, b = (round(lo[k] + (hi[k] - lo[k]) * ratio) for k in range(3))
    return f"#{r:02X}{g:02X}{b:02X}"


def heat_grid(ds: Dataset) -> tuple[list[str], list[str], list[list[float]]]:
    """Rows, columns and values of a heatmap: series are rows, labels columns (transposed when much wider)."""
    rows, cols = [n for n, _ in ds.series], list(ds.labels)
    values = [list(v) for _, v in ds.series]
    if len(cols) > 16 and len(cols) > len(rows):
        rows, cols = cols, rows
        values = [list(col) for col in zip(*values, strict=True)]
    return rows, cols, values


def svg_heatmap(chart: Chart) -> str:
    rows, cols, values = heat_grid(chart.data)
    label_w, head = 120, 64
    cell_w = min(44.0, (W - label_w - 12) / max(len(cols), 1))
    cell_h = 18
    vmax = max((v for r in values for v in r), default=0) or 1
    height = 30 + head + cell_h * len(rows) + 30
    parts = _open(W, height, chart.title)
    for j, c in enumerate(cols):
        x = label_w + j * cell_w + cell_w / 2
        parts.append(f'<text x="{x:.1f}" y="{30 + head - 6}" text-anchor="start" transform="rotate(-45 {x:.1f} '
                     f'{30 + head - 6})" fill="#334155">{escape(str(c)[:16])}</text>')
    for i, r in enumerate(rows):
        y = 30 + head + i * cell_h
        parts.append(f'<text x="{label_w - 6}" y="{y + 12}" text-anchor="end" fill="#334155">{escape(str(r)[:20])}</text>')
        for j, v in enumerate(values[i]):
            ratio = max(0.0, v) / vmax
            x = label_w + j * cell_w
            parts.append(f'<rect x="{x:.1f}" y="{y}" width="{cell_w - 1:.1f}" height="{cell_h - 1}" '
                         f'fill="{_heat_color(ratio)}"/>')
            if cell_w >= 20 and v:
                fill = "white" if ratio > 0.55 else "#334155"
                parts.append(f'<text x="{x + cell_w / 2:.1f}" y="{y + 12}" text-anchor="middle" font-size="8" '
                             f'fill="{fill}">{_num(v)}</text>')
    ly = 30 + head + cell_h * len(rows) + 14
    for k in range(10):
        parts.append(f'<rect x="{label_w + k * 14}" y="{ly}" width="14" height="8" fill="{_heat_color(k / 9)}"/>')
    parts.append(f'<text x="{label_w + 146}" y="{ly + 8}" fill="#64748B">0 to {_num(vmax)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_radar(chart: Chart) -> str:
    ds = chart.data
    if len(ds.labels) < 3:
        return svg_axes_chart(Chart("bar", ds, chart.title))
    cx, cy, r = 220, 190, 130
    height = 360
    vmax = max((v for _, vals in ds.series for v in vals), default=0) or 1
    top_v = ds.max_value or (100.0 if ds.unit == "%" and vmax <= 100 else _nice(vmax))
    n = len(ds.labels)
    parts = _open(W, height, chart.title)

    def pt(i: int, frac: float) -> tuple[float, float]:
        ang = -math.pi / 2 + 2 * math.pi * i / n
        return cx + r * frac * math.cos(ang), cy + r * frac * math.sin(ang)

    for ring in (0.25, 0.5, 0.75, 1.0):
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, ring) for i in range(n)))
        parts.append(f'<polygon points="{pts}" fill="none" stroke="#E2E8F0"/>')
        parts.append(f'<text x="{cx + 3}" y="{cy - r * ring - 2:.1f}" fill="#94A3B8" font-size="8">'
                     f'{_num(top_v * ring)}</text>')
    for i, label in enumerate(ds.labels):
        x, y = pt(i, 1.0)
        parts.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="#E2E8F0"/>')
        lx, ly = pt(i, 1.12)
        anchor = "middle" if abs(lx - cx) < 10 else ("start" if lx > cx else "end")
        parts.append(f'<text x="{lx:.1f}" y="{ly + 3:.1f}" text-anchor="{anchor}" fill="#334155">'
                     f'{escape(label[:18])}</text>')
    for si, (_, vals) in enumerate(ds.series[:6]):
        color = PIE_COLORS[si % len(PIE_COLORS)]
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, min(1.0, max(0.0, v) / top_v)) for i, v in enumerate(vals)))
        parts.append(f'<polygon points="{pts}" fill="{color}" fill-opacity="0.18" stroke="{color}" stroke-width="2"/>')
    for si, (name, _) in enumerate(ds.series[:6]):
        y = 60 + si * 16
        parts.append(f'<rect x="440" y="{y - 8}" width="10" height="10" rx="2" fill="{PIE_COLORS[si % len(PIE_COLORS)]}"/>')
        parts.append(f'<text x="455" y="{y + 1}" fill="#334155">{escape(name[:30])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_scatter_xy(chart: Chart) -> str:
    ds = chart.data
    if ds.kind != "xy" or len(ds.series) < 2:
        return svg_axes_chart(Chart("scatter", ds, chart.title))
    (xn, xs), (yn, ys) = ds.series[0], ds.series[1]
    pad_l, pad_r, pad_t, pad_b, height = 60, 20, 34, 48, 300
    w, h = W - pad_l - pad_r, height - pad_t - pad_b
    xmax = _nice(max(xs, default=0) * 1.1) or 1
    ymax = 100.0 if yn.endswith("%") and max(ys, default=0) <= 100 else _nice(max(ys, default=0) * 1.1) or 1
    parts = _open(W, height, chart.title)
    for i in range(5):
        y = pad_t + h - h * i / 4
        x = pad_l + w * i / 4
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{pad_l + w}" y2="{y:.1f}" stroke="#E2E8F0"/>')
        parts.append(f'<text x="{pad_l - 6}" y="{y + 3:.1f}" text-anchor="end" fill="#64748B">{_num(ymax * i / 4)}</text>')
        parts.append(f'<text x="{x:.1f}" y="{pad_t + h + 14}" text-anchor="middle" fill="#64748B">{_num(xmax * i / 4)}</text>')
    parts.append(f'<text x="{pad_l + w / 2}" y="{height - 8}" text-anchor="middle" fill="#334155">{escape(xn)}</text>')
    parts.append(f'<text x="14" y="{pad_t + h / 2}" text-anchor="middle" transform="rotate(-90 14 {pad_t + h / 2})" '
                 f'fill="#334155">{escape(yn)}</text>')
    for label, xv, yv in zip(ds.labels, xs, ys, strict=True):
        px, py = pad_l + w * xv / xmax, pad_t + h - h * yv / ymax
        parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="6" fill="{TEAL}" fill-opacity="0.85"/>')
        parts.append(f'<text x="{px + 8:.1f}" y="{py - 6:.1f}" fill="#334155">{escape(label[:16])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def squarify(values: Sequence[float], x: float, y: float, w: float, h: float) -> list[tuple[float, float, float, float]]:
    """Squarified treemap layout (Bruls et al.) for values sorted largest first; rectangles in input order."""
    total = sum(values)
    if total <= 0 or w <= 0 or h <= 0:
        return [(x, y, 0.0, 0.0) for _ in values]
    scaled = [v * w * h / total for v in values]
    rects: list[tuple[float, float, float, float]] = []

    def worst(row: list[float], side: float) -> float:
        s = sum(row)
        return max(max(side * side * v / (s * s), (s * s) / (side * side * v)) for v in row) if s and all(row) else math.inf

    i = 0
    while i < len(scaled):
        side = min(w, h)
        row = [scaled[i]]
        i += 1
        while i < len(scaled) and scaled[i] > 0 and worst([*row, scaled[i]], side) <= worst(row, side):
            row.append(scaled[i])
            i += 1
        s = sum(row)
        if w >= h:
            cw = s / h if h else 0
            yy = y
            for v in row:
                rh = v / cw if cw else 0
                rects.append((x, yy, cw, rh))
                yy += rh
            x, w = x + cw, w - cw
        else:
            rh = s / w if w else 0
            xx = x
            for v in row:
                cw = v / rh if rh else 0
                rects.append((xx, y, cw, rh))
                xx += cw
            y, h = y + rh, h - rh
    return rects


def _treemap_items(ds: Dataset) -> list[tuple[str, float, str]]:
    colors = pie_colors(ds.labels)
    items = [(lbl, v, colors[i]) for i, (lbl, v) in enumerate(zip(ds.labels, ds.series[0][1], strict=True)) if v > 0]
    return sorted(items, key=lambda it: -it[1])


def svg_treemap(chart: Chart) -> str:
    items = _treemap_items(chart.data)
    total = sum(v for _, v, _ in items) or 1
    height = 380
    parts = _open(W, height, chart.title)
    for (label, v, color), (x, y, w, h) in zip(items, squarify([v for _, v, _ in items], 12, 30, W - 24, height - 40),
                                               strict=True):
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(0.0, w - 1.5):.1f}" height="{max(0.0, h - 1.5):.1f}" '
                     f'fill="{color}"/>')
        if w > 46 and h > 26:
            chars = max(3, int(w / 6))
            parts.append(f'<text x="{x + 5:.1f}" y="{y + 13:.1f}" fill="white" font-weight="bold">{escape(label[:chars])}</text>')
            parts.append(f'<text x="{x + 5:.1f}" y="{y + 25:.1f}" fill="white">{_num(v)} · {v / total * 100:.1f}%</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_gauge(chart: Chart) -> str:
    ds = chart.data
    value, maximum = ds.series[0][1][0], ds.max_value or 100.0
    frac = min(1.0, max(0.0, value / maximum if maximum else 0))
    cx, cy, r, height = 340, 200, 130, 250
    parts = _open(W, height, chart.title)

    def point(f: float) -> tuple[float, float]:
        ang = math.pi * (1 - f)
        return cx + r * math.cos(ang), cy - r * math.sin(ang)

    x0, y0 = point(0)
    x1, y1 = point(1)
    parts.append(f'<path d="M{x0:.1f},{y0:.1f} A{r},{r} 0 0 1 {x1:.1f},{y1:.1f}" fill="none" stroke="#E2E8F0" '
                 'stroke-width="30"/>')
    if frac > 0:
        xv, yv = point(frac)
        parts.append(f'<path d="M{x0:.1f},{y0:.1f} A{r},{r} 0 0 1 {xv:.1f},{yv:.1f}" fill="none" stroke="{TEAL}" '
                     'stroke-width="30"/>')
    parts.append(f'<text x="{cx}" y="{cy - 10}" text-anchor="middle" font-size="34" font-weight="bold" fill="{NAVY}">'
                 f'{_num(value, ds.unit)}</text>')
    parts.append(f'<text x="{x0:.1f}" y="{cy + 18}" text-anchor="middle" fill="#64748B">0</text>')
    parts.append(f'<text x="{x1:.1f}" y="{cy + 18}" text-anchor="middle" fill="#64748B">{_num(maximum, ds.unit)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_chart(chart: Chart) -> str:
    t, ds = chart.type, chart.data
    if t in {"pie", "doughnut"}:
        svg = svg_pie_chart(ds.labels, ds.series[0][1], chart.title, hole=0.55 if t == "doughnut" else 0.0)
    else:
        svg = {
            "horizontal_bar": svg_horizontal_bar, "funnel": svg_funnel, "heatmap": svg_heatmap, "radar": svg_radar,
            "scatter": svg_scatter_xy, "treemap": svg_treemap, "gauge": svg_gauge,
        }.get(t, svg_axes_chart)(chart)
    return svg + _caption(chart.note)


# ----------------------------------------------------------------------------------- Excel
def _font(size: int) -> Any:
    from PIL import ImageFont

    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def png_treemap(chart: Chart, width: int = 1180, height: int = 520) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(img)
    d.text((16, 10), chart.title, fill=_rgb(NAVY), font=_font(22))
    items = _treemap_items(chart.data)
    total = sum(v for _, v, _ in items) or 1
    small, bold = _font(15), _font(16)
    for (label, v, color), (x, y, w, h) in zip(items, squarify([v for _, v, _ in items], 16, 48, width - 32, height - 64),
                                               strict=True):
        d.rectangle([x, y, x + max(0.0, w - 3), y + max(0.0, h - 3)], fill=_rgb(color))
        if w > 80 and h > 46:
            chars = max(3, int(w / 10))
            d.text((x + 8, y + 6), label[:chars], fill="white", font=bold)
            d.text((x + 8, y + 26), f"{_num(v)} · {v / total * 100:.1f}%", fill="white", font=small)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def png_gauge(chart: Chart, width: int = 580, height: int = 290) -> bytes:
    from PIL import Image, ImageDraw

    ds = chart.data
    value, maximum = ds.series[0][1][0], ds.max_value or 100.0
    frac = min(1.0, max(0.0, value / maximum if maximum else 0))
    img = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(img)
    d.text((14, 10), chart.title, fill=_rgb(NAVY), font=_font(20))
    box = [width / 2 - 170, 70, width / 2 + 170, 410]
    d.arc(box, 180, 360, fill=_rgb("#E2E8F0"), width=38)
    if frac > 0:
        d.arc(box, 180, 180 + 180 * frac, fill=_rgb(TEAL), width=38)
    big = _font(44)
    text = _num(value, ds.unit)
    tw = d.textlength(text, font=big)
    d.text((width / 2 - tw / 2, 180), text, fill=_rgb(NAVY), font=big)
    small = _font(15)
    d.text((box[0] + 6, 248), "0", fill=_rgb("#64748B"), font=small)
    end = _num(maximum, ds.unit)
    d.text((box[2] - 6 - d.textlength(end, font=small), 248), end, fill=_rgb("#64748B"), font=small)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def add_excel_charts(wb: Any, dash: Any, first_row: int, charts: Sequence[Chart], notes: Sequence[str]) -> int:
    """Draw the requested charts on the Dashboard from row ``first_row``; their data goes to a "Chart data" sheet.

    Returns the first free row below them.
    """
    from openpyxl.chart import AreaChart, BarChart, DoughnutChart, LineChart, PieChart, RadarChart, Reference, ScatterChart
    from openpyxl.chart.marker import Marker
    from openpyxl.chart.series import SeriesLabel
    from openpyxl.drawing.image import Image as XlImage
    from openpyxl.formatting.rule import ColorScaleRule
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    from app.reporting import xlsx_style as xs
    from app.security.spreadsheet import safe_cell

    row = first_row
    for note in notes:
        dash.cell(row=row, column=2, value=safe_cell(note)).font = Font(italic=True, color="64748B")
        row += 1
    data_ws = wb["Chart data"] if "Chart data" in wb.sheetnames else wb.create_sheet("Chart data")
    data_ws.column_dimensions["A"].width = 26
    cursor = data_ws.max_row + 2 if data_ws.max_row > 1 else 1
    col = 0  # 0: left half free, 1: right half free
    wide_w, wide_h = 2 * xs.CHART_W_CM + 0.6, 2 * xs.CHART_H_CM + 1.0
    pal = xs.PIE_PALETTE

    def place(obj: Any, rows: int, wide: bool) -> None:
        nonlocal row, col
        if wide and col == 1:
            row, col = row + xs.CHART_ROWS, 0
        anchor = f"B{row}" if col == 0 else f"{get_column_letter(2 + xs.DASH_COLS // 2)}{row}"
        dash.add_chart(obj, anchor) if not isinstance(obj, XlImage) else dash.add_image(obj, anchor)
        if wide:
            row += rows
        elif col == 1:
            row, col = row + xs.CHART_ROWS, 0
        else:
            col = 1

    for chart in charts:
        ds, t = chart.data, chart.type
        # Data block: title, header, one row per label, one column per series.
        data_ws.cell(row=cursor, column=1, value=safe_cell(chart.title)).font = Font(bold=True, color="0F766E")
        head = cursor + 1
        data_ws.cell(row=head, column=1, value=safe_cell(ds.label_name)).font = Font(bold=True)
        for j, (name, vals) in enumerate(ds.series, start=2):
            data_ws.cell(row=head, column=j, value=safe_cell(name)).font = Font(bold=True)
            for i, v in enumerate(vals):
                data_ws.cell(row=head + 1 + i, column=j, value=v)
        for i, label in enumerate(ds.labels):
            data_ws.cell(row=head + 1 + i, column=1, value=safe_cell(label))
        first, last = head + 1, head + len(ds.labels)
        if chart.note:
            data_ws.cell(row=last + 1, column=1, value=safe_cell(chart.note)).font = Font(italic=True, color="64748B")
        cursor = last + 3
        cats = Reference(data_ws, min_col=1, min_row=first, max_row=last)
        many = len(ds.labels) > 8

        def values(j: int, head: int = head, last: int = last) -> Any:
            return Reference(data_ws, min_col=j, min_row=head, max_row=last)

        if t == "heatmap":
            if col == 1:
                row, col = row + xs.CHART_ROWS, 0
            rows_l, cols_l, grid = heat_grid(ds)
            dash.cell(row=row, column=2, value=safe_cell(chart.title)).font = Font(bold=True, size=12, color=xs.NAVY)
            top = row + 1
            for j, c in enumerate(cols_l):
                cell = dash.cell(row=top, column=3 + j, value=safe_cell(str(c)))
                cell.font = Font(bold=True, size=9)
                cell.alignment = Alignment(text_rotation=45 if len(cols_l) > 8 else 0, horizontal="center")
            for i, r in enumerate(rows_l):
                dash.cell(row=top + 1 + i, column=2, value=safe_cell(str(r))).font = Font(size=9)
                for j, v in enumerate(grid[i]):
                    dash.cell(row=top + 1 + i, column=3 + j, value=v).alignment = Alignment(horizontal="center")
            rng = f"C{top + 1}:{get_column_letter(2 + len(cols_l))}{top + len(rows_l)}"
            dash.conditional_formatting.add(rng, ColorScaleRule(start_type="min", start_color="F0FDFA",
                                                                end_type="max", end_color=xs.TEAL))
            note_row = top + len(rows_l) + 1
            if chart.note:
                dash.cell(row=note_row, column=2, value=safe_cell(chart.note)).font = Font(italic=True, color="64748B")
            row = note_row + 2
            continue
        if t in {"treemap", "gauge"}:
            png = png_treemap(chart) if t == "treemap" else png_gauge(chart)
            img = XlImage(io.BytesIO(png))
            if t == "treemap":
                img.width, img.height = 1180, 520
                place(img, 28, True)
            else:
                img.width, img.height = 580, 290
                place(img, xs.CHART_ROWS, False)
            continue
        obj: Any
        wide = False
        if t in {"pie", "doughnut"}:
            obj = PieChart() if t == "pie" else DoughnutChart(holeSize=55)
            xs._frame(obj, chart.title)
            obj.add_data(values(2), titles_from_data=True)
            obj.set_categories(cats)
            from openpyxl.chart.label import DataLabelList
            from openpyxl.chart.series import DataPoint

            for i in range(len(ds.labels)):
                pt = DataPoint(idx=i)
                pt.graphicalProperties.solidFill = "CBD5E1" if ds.labels[i] == "Other" else pal[i % len(pal)]
                pt.graphicalProperties.line.solidFill = "FFFFFF"
                obj.series[0].dPt.append(pt)
            lbl = DataLabelList()
            lbl.showPercent = True
            for attr in ("showVal", "showSerName", "showCatName", "showLegendKey"):
                setattr(lbl, attr, False)
            obj.series[0].dLbls = lbl
            obj.legend.position = "r"
            wide = many
        elif t == "scatter" and ds.kind == "xy" and len(ds.series) >= 2:
            obj = ScatterChart()
            xs._frame(obj, chart.title)
            obj.style = 13
            xref = Reference(data_ws, min_col=2, min_row=first, max_row=last)
            yref = Reference(data_ws, min_col=3, min_row=first, max_row=last)
            from openpyxl.chart import Series

            s = Series(yref, xref, title=ds.series[1][0])
            s.marker = Marker(symbol="circle", size=9)
            s.marker.graphicalProperties.solidFill = xs.TEAL
            s.graphicalProperties.line.noFill = True
            obj.series.append(s)
            obj.x_axis.title, obj.y_axis.title = ds.series[0][0], ds.series[1][0]
            obj.legend = None
            xs._axis_visible(obj)
        elif t == "radar":
            obj = RadarChart()
            obj.type = "marker"
            xs._frame(obj, chart.title)
            for j in range(2, 2 + min(len(ds.series), 6)):
                obj.add_data(values(j), titles_from_data=True)
                xs._color(obj.series[-1], pal[(j - 2) % len(pal)], line=True)
            obj.set_categories(cats)
            if len(ds.series) == 1:
                obj.legend = None
        elif t in {"line", "area"} or t == "scatter":
            obj = LineChart() if t != "area" else AreaChart()
            if t == "area" and ds.additive and len(ds.series) > 1:
                obj.grouping = "stacked"
            xs._frame(obj, chart.title)
            for j in range(2, 2 + len(ds.series)):
                obj.add_data(values(j), titles_from_data=True)
                ser = obj.series[-1]
                color = pal[(j - 2) % len(pal)]
                if t == "area":
                    xs._color(ser, color)
                else:
                    xs._color(ser, color, line=True)
                    ser.marker = Marker(symbol="circle", size=6 if t == "line" else 8)
                    ser.marker.graphicalProperties.solidFill = color
                    if t == "scatter":
                        ser.graphicalProperties.line.noFill = True
            obj.set_categories(cats)
            xs._gridlines(obj.y_axis)
            xs._axis_visible(obj)
            if len(ds.series) == 1:
                obj.legend = None
            else:
                obj.legend.position = "b"
        else:  # bar, horizontal_bar, stacked_bar, funnel
            horizontal = t in {"horizontal_bar", "funnel"}
            obj = BarChart()
            obj.type = "bar" if horizontal else "col"
            obj.grouping = "stacked" if t == "stacked_bar" else "clustered"
            if t == "stacked_bar":
                obj.overlap = 100
            obj.gapWidth = 30 if t == "funnel" else 60
            xs._frame(obj, chart.title)
            for j in range(2, 2 + len(ds.series)):
                obj.add_data(values(j), titles_from_data=True)
                xs._color(obj.series[-1], pal[(j - 2) % len(pal)])
            obj.set_categories(cats)
            xs._gridlines(obj.y_axis)
            if horizontal:
                obj.x_axis.scaling.orientation = "maxMin"
                xs._labels(obj, xs.FMT_1 if ds.unit == "%" else None)
            if len(ds.series) == 1:
                obj.legend = None
            else:
                obj.legend.position = "b"
            xs._axis_visible(obj)
            if horizontal and len(ds.labels) > 12:
                obj.height = max(xs.CHART_H_CM, 0.55 * len(ds.labels) + 2)
                wide = True
        if not isinstance(obj, ScatterChart) and obj.series and not obj.series[0].tx:
            obj.series[0].tx = SeriesLabel(v=ds.series[0][0])
        rows = xs.CHART_ROWS
        if wide:
            obj.width = wide_w
            if t in {"pie", "doughnut"}:
                obj.height = wide_h
                rows = 2 * xs.CHART_ROWS
            else:
                rows = math.ceil(obj.height / 0.5) + 2
        place(obj, rows, wide)
    if col == 1:
        row += xs.CHART_ROWS
    return row + 1
