# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/reporting/chart_catalog.py)
#   Purpose   : Catalogue of report chart types and chartable datasets, the rules that fit a
#               requested chart to suitable data, and the parser that reads chart requests
#               from chat text ("a pie chart of flavours and a heatmap by hour").
#   Data flow : DF-6 (specification step)
#   Input     : chat text / chart requests
#   Output    : chart requests (type + dataset key)
#   Used by   : reporting/spec.py, reporting/chart_kit.py, agents/prompts.py, api/v1/reports.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Report chart catalogue: chart types, datasets and request parsing.

A chart request names a chart type and, optionally, a dataset. The figures always come from the
analytics engine (``chart_kit`` builds them from the computed analysis), never from the model.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

ChartTypeName = Literal["bar", "horizontal_bar", "stacked_bar", "line", "area", "pie", "doughnut", "funnel",
                        "heatmap", "radar", "scatter", "treemap", "gauge"]
Family = Literal["sessions", "operations"]

CHART_TYPES: dict[str, str] = {
    "bar": "Bar (column) chart",
    "horizontal_bar": "Horizontal bar chart",
    "stacked_bar": "Stacked bar chart",
    "line": "Line chart",
    "area": "Area chart",
    "pie": "Pie chart",
    "doughnut": "Doughnut chart",
    "funnel": "Funnel chart",
    "heatmap": "Heatmap",
    "radar": "Radar (spider) chart",
    "scatter": "Scatter plot",
    "treemap": "Treemap",
    "gauge": "Gauge",
}
# Other names people use for the same chart. Charts without a meaningful source in these reports map to
# the closest type: a histogram is a bar chart of counts, a sunburst a one-level treemap, a bubble chart a
# scatter plot, a polar chart a radar chart.
TYPE_SYNONYMS: dict[str, str] = {
    "column": "bar", "columns": "bar", "column_chart": "bar", "bar_chart": "bar", "histogram": "bar",
    "vertical_bar": "bar", "grouped_bar": "bar", "clustered_bar": "bar",
    "horizontal": "horizontal_bar", "hbar": "horizontal_bar", "row": "horizontal_bar", "ranking": "horizontal_bar",
    "stacked": "stacked_bar", "stacked_column": "stacked_bar",
    "line_chart": "line", "trend": "line", "sparkline": "line", "time_series": "line",
    "area_chart": "area", "stacked_area": "area", "mountain": "area",
    "pie_chart": "pie", "donut": "doughnut", "ring": "doughnut",
    "funnel_chart": "funnel", "heat_map": "heatmap", "matrix": "heatmap",
    "spider": "radar", "web": "radar", "polar": "radar", "star": "radar",
    "scatter_plot": "scatter", "bubble": "scatter", "xy": "scatter",
    "tree_map": "treemap", "sunburst": "treemap", "mosaic": "treemap",
    "dial": "gauge", "speedometer": "gauge", "meter": "gauge", "kpi": "gauge",
}
# Charts that show parts of a whole: their data must add up (counts), not be rates.
PART_OF_WHOLE = {"pie", "doughnut", "treemap"}


def normalize_type(value: str) -> str:
    key = re.sub(r"[\s\-]+", "_", str(value).strip().lower()).removesuffix("_chart").removesuffix("_graph")
    key = TYPE_SYNONYMS.get(key, TYPE_SYNONYMS.get(f"{key}_chart", key))
    if key not in CHART_TYPES:
        raise ValueError(f"unknown chart type {value!r}; use one of {', '.join(CHART_TYPES)}")
    return key


@dataclass(frozen=True)
class DatasetInfo:
    title: str
    family: Family
    kind: Literal["category", "matrix", "xy", "single"]
    description: str
    additive: bool = True  # values add up to a whole (counts); False for rates and percentages
    # Related datasets used when the requested chart needs another shape: "additive" (for a pie of a rate),
    # "matrix" (heatmap), "single" (gauge), "category" (one value per item), "xy" (scatter).
    alt: dict[str, str] = field(default_factory=dict)


DATASETS: dict[str, DatasetInfo] = {
    # ScentXP session reports
    "flavours": DatasetInfo("Scent releases by flavour", "sessions", "category", "scent releases of every flavour",
                            alt={"matrix": "flavour_pods"}),
    "flavour_pods": DatasetInfo("Scent releases by flavour and Pod", "sessions", "matrix",
                                "scent releases per flavour on each Pod", alt={"category": "flavours"}),
    "pod_sessions": DatasetInfo("Sessions by Pod", "sessions", "category", "sessions and fired sessions per Pod",
                                alt={"matrix": "pod_day", "xy": "pod_scatter"}),
    "pod_fired": DatasetInfo("Fired sessions by Pod", "sessions", "category",
                             "sessions with a scent release per Pod", alt={"matrix": "pod_day"}),
    "pod_fire_rate": DatasetInfo("Fire rate by Pod (%)", "sessions", "category", "fire rate % per Pod", additive=False,
                                 alt={"additive": "pod_fired", "single": "fire_rate", "xy": "pod_scatter"}),
    "pod_completion_rate": DatasetInfo("Completion rate by Pod (%)", "sessions", "category",
                                       "completion rate % per Pod", additive=False,
                                       alt={"additive": "pod_sessions", "single": "completion_rate"}),
    "daily_sessions": DatasetInfo("Sessions per day", "sessions", "category", "sessions and fired sessions per day",
                                  alt={"matrix": "day_hour"}),
    "daily_fire_rate": DatasetInfo("Fire rate per day (%)", "sessions", "category", "fire rate % per day",
                                   additive=False, alt={"additive": "daily_sessions", "single": "fire_rate",
                                                        "matrix": "day_hour"}),
    "hourly_sessions": DatasetInfo("Sessions by hour", "sessions", "category", "sessions per hour of the day",
                                   alt={"matrix": "day_hour"}),
    "day_hour": DatasetInfo("Sessions by day and hour", "sessions", "matrix", "sessions per day and hour",
                            alt={"category": "hourly_sessions"}),
    "pod_day": DatasetInfo("Sessions by Pod and day", "sessions", "matrix", "sessions per Pod and day",
                           alt={"category": "pod_sessions"}),
    "journey_funnel": DatasetInfo("Customer journey funnel", "sessions", "category",
                                  "sessions reaching each journey step", additive=False),
    "categories": DatasetInfo("Categories chosen", "sessions", "category", "sessions per category chosen"),
    "intensity": DatasetInfo("Scent releases by intensity", "sessions", "category", "scent releases per intensity"),
    "languages": DatasetInfo("Sessions by language", "sessions", "category", "sessions per language"),
    "pod_types": DatasetInfo("Sessions by Pod type", "sessions", "category", "sessions per Pod type"),
    "pod_scatter": DatasetInfo("Sessions vs fire rate by Pod", "sessions", "xy",
                               "each Pod: sessions (x) and fire rate % (y)", additive=False,
                               alt={"category": "pod_fire_rate"}),
    "fire_rate": DatasetInfo("Fire rate", "sessions", "single", "overall fire rate %", additive=False,
                             alt={"category": "pod_fire_rate"}),
    "completion_rate": DatasetInfo("Completion rate", "sessions", "single", "overall completion rate %",
                                   additive=False, alt={"category": "pod_completion_rate"}),
    # Operations reports (CMS devices, incidents, availability)
    "daily_incidents": DatasetInfo("Incidents per day", "operations", "category", "incidents opened per day",
                                   alt={"matrix": "daily_severity"}),
    "daily_severity": DatasetInfo("Incidents per day by severity", "operations", "matrix",
                                  "incidents per day and severity", alt={"category": "severity"}),
    "daily_availability": DatasetInfo("Availability per day (%)", "operations", "category", "availability % per day",
                                      additive=False, alt={"additive": "daily_downtime", "single": "availability"}),
    "daily_downtime": DatasetInfo("Downtime per day (hours)", "operations", "category", "downtime hours per day"),
    "severity": DatasetInfo("Incidents by severity", "operations", "category", "incidents per severity",
                            alt={"matrix": "site_severity"}),
    "site_severity": DatasetInfo("Incidents by site and severity", "operations", "matrix",
                                 "incidents per site and severity", alt={"category": "site_incidents"}),
    "site_availability": DatasetInfo("Availability by site (%)", "operations", "category", "availability % per site",
                                     additive=False, alt={"additive": "site_downtime", "single": "availability",
                                                          "xy": "site_scatter"}),
    "site_downtime": DatasetInfo("Downtime by site (hours)", "operations", "category", "downtime hours per site"),
    "site_incidents": DatasetInfo("Incidents by site", "operations", "category", "incidents per site",
                                  alt={"matrix": "site_severity"}),
    "error_codes": DatasetInfo("Incidents by fault code", "operations", "category", "incidents per fault code"),
    "site_scatter": DatasetInfo("Incidents vs availability by site", "operations", "xy",
                                "each site: incidents (x) and availability % (y)", additive=False,
                                alt={"category": "site_availability"}),
    "availability": DatasetInfo("Availability", "operations", "single", "overall availability %", additive=False,
                                alt={"category": "site_availability"}),
    "sla_compliance": DatasetInfo("SLA compliance", "operations", "single", "devices meeting the SLA %",
                                  additive=False, alt={"category": "site_availability"}),
}

# The dataset a chart type shows when the request names none.
DEFAULT_DATASET: dict[Family, dict[str, str]] = {
    "sessions": {"bar": "flavours", "horizontal_bar": "flavours", "stacked_bar": "pod_day", "line": "daily_sessions",
                 "area": "daily_sessions", "pie": "flavours", "doughnut": "flavours", "funnel": "journey_funnel",
                 "heatmap": "day_hour", "radar": "pod_fire_rate", "scatter": "pod_scatter", "treemap": "flavours",
                 "gauge": "fire_rate"},
    "operations": {"bar": "daily_incidents", "horizontal_bar": "error_codes", "stacked_bar": "daily_severity",
                   "line": "daily_availability", "area": "daily_downtime", "pie": "severity", "doughnut": "severity",
                   "funnel": "error_codes", "heatmap": "daily_severity", "radar": "site_availability",
                   "scatter": "site_scatter", "treemap": "error_codes", "gauge": "availability"},
}
# A dataset of the other family named in a request ("flavours" in an incident report) maps to the nearest
# dataset of this family, so the chart is still drawn.
CROSS_FAMILY: dict[str, str] = {
    "flavours": "error_codes", "flavour_pods": "site_severity", "pod_sessions": "site_incidents",
    "pod_fired": "site_incidents", "pod_fire_rate": "site_availability", "pod_completion_rate": "site_availability",
    "daily_sessions": "daily_incidents", "daily_fire_rate": "daily_availability", "hourly_sessions": "daily_incidents",
    "day_hour": "daily_severity", "pod_day": "daily_severity", "journey_funnel": "error_codes",
    "categories": "severity", "intensity": "severity", "languages": "severity", "pod_types": "severity",
    "pod_scatter": "site_scatter", "fire_rate": "availability", "completion_rate": "sla_compliance",
    "daily_incidents": "daily_sessions", "daily_severity": "pod_day", "daily_availability": "daily_fire_rate",
    "daily_downtime": "daily_sessions", "severity": "categories", "site_severity": "flavour_pods",
    "site_availability": "pod_fire_rate", "site_downtime": "pod_sessions", "site_incidents": "pod_sessions",
    "error_codes": "flavours", "site_scatter": "pod_scatter", "availability": "fire_rate",
    "sla_compliance": "completion_rate",
}


def family_for(report_type: str) -> Family:
    return "sessions" if report_type == "scentxp_sessions" else "operations"


@dataclass(frozen=True)
class Fitted:
    type: str
    dataset: str
    note: str = ""


def fit(chart_type: str, dataset: str | None, family: Family) -> Fitted:
    """Fit a request to data that suits the chart: a pie of a rate uses the matching counts, a heatmap the
    matching two-way table, a gauge the overall figure. ``note`` says what was shown instead, if anything."""
    t = normalize_type(chart_type)
    key = dataset if dataset in DATASETS else None
    if key and DATASETS[key].family != family:
        key = CROSS_FAMILY.get(key)
    key = key or DEFAULT_DATASET[family][t]
    info = DATASETS[key]
    asked = info.title
    if t == "heatmap" and info.kind != "matrix":
        key = info.alt.get("matrix", DEFAULT_DATASET[family]["heatmap"])
    elif t == "gauge" and info.kind != "single":
        key = info.alt.get("single", DEFAULT_DATASET[family]["gauge"])
    elif t == "scatter" and info.kind in {"single", "matrix"}:
        key = info.alt.get("xy") or info.alt.get("category") or DEFAULT_DATASET[family]["scatter"]
    elif t not in {"gauge", "scatter"} and info.kind in {"single", "xy"}:
        key = info.alt["category"]
    info = DATASETS[key]
    if t in PART_OF_WHOLE and info.kind == "matrix":
        key = info.alt.get("category", key)
        info = DATASETS[key]
    note = ""
    if t in PART_OF_WHOLE and not info.additive:
        if "additive" in info.alt:
            key = info.alt["additive"]
            rate = info.title.removesuffix(" (%)").lower()
            note = (f"Shows {DATASETS[key].title.lower()}: {rate} values are percentages, which are not parts of a "
                    f"whole, so a {CHART_TYPES[t].lower()} of them would mislead.")
        else:
            note = f"{info.title} shown as a bar chart: its values are not parts of a whole, so a {t} would mislead."
            t = "bar"
    elif key != (dataset if dataset in DATASETS else key) and DATASETS[key].title != asked:
        note = f"Shows {DATASETS[key].title.lower()}, the closest data to {asked.lower()} that suits a {CHART_TYPES[t].lower()}."
    return Fitted(t, key, note)


# ------------------------------------------------------------------------------- parsing chat text
# Chart type words. Words that are also ordinary English ("bar", "line", "area", "column", "funnel",
# "scatter") count only next to chart / graph / plot; the others are unambiguous on their own.
_CHART_WORD = r"(?:charts?|graphs?|plots?|diagrams?|visuali[sz]ations?)"
_TYPE_PATTERNS: list[tuple[str, str]] = [
    ("stacked_bar", rf"\bstacked\s+(?:bar|column|area)?\s*{_CHART_WORD}?"),
    ("horizontal_bar", rf"\bhorizontal\s+(?:bars?|columns?)?\s*{_CHART_WORD}?|\bbar\s*h\b"),
    ("doughnut", r"\b(?:dough?nut|ring)\s*(?:charts?|graphs?)?"),
    ("pie", r"\bpie\b\s*(?:charts?|graphs?)?"),
    ("heatmap", r"\bheat\s*-?\s*maps?\b"),
    ("treemap", r"\b(?:tree\s*-?\s*maps?|sunburst)\b"),
    ("radar", r"\b(?:radar|spider|polar)\s*(?:charts?|graphs?|plots?)?"),
    ("gauge", r"\b(?:gauges?|dials?|speedometers?)\b"),
    ("scatter", rf"\b(?:scatter|bubble)\s*(?:{_CHART_WORD}|chart)?"),
    ("funnel", rf"\bfunnel\s+{_CHART_WORD}"),
    ("area", rf"\barea\s+{_CHART_WORD}"),
    ("line", rf"\b(?:line|trend)\s*-?\s*{_CHART_WORD}|\bsparklines?\b"),
    ("bar", rf"\b(?:bar|column)\s*-?\s*{_CHART_WORD}|\bhistograms?\b|\bbars\b"),
]
_RATE = r"fir(?:e|ing)\s+rates?|fired?\s+%"
# Dataset words, most specific first; a matched span is not reused by a later, more general pattern.
_DATASET_PATTERNS: list[tuple[str, str]] = [
    ("pod_scatter", rf"sessions?.{{0,25}}\b(?:vs\.?|versus|against)\b.{{0,25}}(?:{_RATE})|(?:{_RATE}).{{0,25}}\b(?:vs\.?|versus|against)\b.{{0,25}}sessions?"),
    ("site_scatter", r"incidents?.{0,25}\b(?:vs\.?|versus|against)\b.{0,25}availability|availability.{0,25}\b(?:vs\.?|versus|against)\b.{0,25}incidents?"),
    ("flavour_pods", r"flavou?rs?\s+(?:\w+\s+){0,2}(?:by|per|across|for each|on each)\s+pods?|pods?\s+(?:by|per|and)\s+flavou?rs?"),
    ("day_hour", r"(?:days?|dates?|daily)\s+(?:\w+\s+){0,2}(?:and|by|x|×)\s+hours?|hours?\s+(?:and|by|x|×)\s+(?:days?|dates?)|time of day.{0,15}(?:day|date)"),
    ("pod_day", r"pods?\s+(?:\w+\s+){0,2}(?:by|per|over|and)\s+(?:days?|dates?)|(?:daily|per day)\s+(?:\w+\s+){0,2}(?:by|per)\s+pods?"),
    ("daily_severity", r"severit(?:y|ies)\s+(?:\w+\s+){0,2}(?:by|per|over)\s+(?:days?|dates?)|(?:daily|per day).{0,20}severit"),
    ("site_severity", r"severit(?:y|ies)\s+(?:\w+\s+){0,2}(?:by|per)\s+sites?|sites?\s+(?:by|and)\s+severit"),
    ("pod_fire_rate", rf"(?:{_RATE})\s+(?:\w+\s+){{0,2}}(?:by|per|for each|of each|across)\s+(?:the\s+)?pods?|pods?'?\s+(?:{_RATE})"),
    ("daily_fire_rate", rf"(?:{_RATE})\s+(?:\w+\s+){{0,2}}(?:by|per|each|over)\s+(?:days?|time)|daily\s+(?:{_RATE})|(?:{_RATE})\s+trend"),
    ("pod_completion_rate", r"completion\s+rates?\s+(?:\w+\s+){0,2}(?:by|per)\s+pods?"),
    ("flavours", rf"flavou?rs?(?:\s+(?:{_RATE}|releases?|popularity|shares?|usage))?|scent\s+releases?|scents?\b"),
    ("journey_funnel", r"customer\s+journey|journey|funnel|drop[- ]?offs?|conversion"),
    ("hourly_sessions", r"\bhours?\b|hourly|time of day|peak times?"),
    ("pod_fired", r"fired\s+sessions?\s+(?:by|per)\s+pods?"),
    ("pod_sessions", r"(?:sessions?|usage|visits?)\s+(?:\w+\s+){0,2}(?:by|per|for each|of each)\s+pods?|\bby\s+pods?|\bper\s+pods?|each\s+pod"),
    ("daily_sessions", r"(?:sessions?|usage|visits?)\s+(?:\w+\s+){0,2}(?:by|per|each|over)\s+(?:days?|time)|\bdaily\b|\bper\s+day\b|\bover\s+time\b"),
    ("categories", r"categor(?:y|ies)"),
    ("intensity", r"intensit(?:y|ies)"),
    ("languages", r"languages?"),
    ("pod_types", r"pod\s+types?|table\s+types?"),
    ("completion_rate", r"completion(?:\s+rates?)?"),
    ("fire_rate", _RATE),
    ("severity", r"severit(?:y|ies)|priorit(?:y|ies)"),
    ("daily_availability", r"availability\s+(?:\w+\s+){0,2}(?:by|per|each|over)\s+(?:days?|time)|daily\s+availability|uptime\s+trend"),
    ("site_availability", r"availability\s+(?:\w+\s+){0,2}(?:by|per|for each)\s+sites?|site\s+availability"),
    ("site_downtime", r"downtime\s+(?:\w+\s+){0,2}(?:by|per)\s+sites?"),
    ("daily_downtime", r"downtime"),
    ("site_incidents", r"incidents?\s+(?:\w+\s+){0,2}(?:by|per)\s+sites?|sites?\s+incidents?"),
    ("daily_incidents", r"incidents?"),
    ("error_codes", r"(?:error|fault)\s+codes?"),
    ("sla_compliance", r"\bsla\b|service level"),
    ("availability", r"availability|uptime"),
]
_SENTENCE_BREAK = re.compile(r"[.;!?\n]")


def _find(patterns: list[tuple[str, str]], text: str) -> list[tuple[int, int, str]]:
    taken: list[tuple[int, int]] = []
    found: list[tuple[int, int, str]] = []
    for key, pattern in patterns:
        for m in re.finditer(pattern, text, re.IGNORECASE):
            if m.end() == m.start() or any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            found.append((m.start(), m.end(), key))
    return sorted(found)


def parse_chart_requests(text: str, family: Family) -> list[dict[str, str | None]]:
    """Chart requests named in chat text: each chart type with the nearest dataset words in the same sentence
    (data after the type first: "a pie chart of flavours"). A type with no data words gets its default."""
    out: list[dict[str, str | None]] = []
    for sentence in _SENTENCE_BREAK.split(text or ""):
        types = _find(_TYPE_PATTERNS, sentence)
        if not types:
            continue
        # This report's own data words first, so "over time" means availability in an operations report.
        patterns = sorted(_DATASET_PATTERNS, key=lambda kp: DATASETS[kp[0]].family != family)
        data = [(s, e, k) for s, e, k in _find(patterns, sentence)
                if not any(s < te and ts < e for ts, te, _ in types)]
        claimed: set[tuple[int, int, str]] = set()
        for i, (ts, te, t) in enumerate(types):
            nxt = types[i + 1][0] if i + 1 < len(types) else len(sentence)
            after = [d for d in data if te <= d[0] < nxt and d not in claimed]
            before = [d for d in data if d[1] <= ts and d not in claimed][::-1]
            # "flavour pie chart": data right before the type; "flavours as a pie chart": data named first;
            # otherwise the data after it ("a pie chart of flavours").
            adjacent = [d for d in before if not sentence[d[1]:ts].strip(" -")]
            data_first = bool(before) and re.fullmatch(r"\s*(?:as|in|into|using|with)\s+(?:an?\s+|the\s+)?",
                                                        sentence[before[0][1]:ts], re.IGNORECASE)
            order = adjacent + (before + after if data_first else after + before)
            pick = order[0] if order else None
            if pick:
                claimed.add(pick)
            key = pick[2] if pick else None
            if key and DATASETS[key].family != family:
                key = CROSS_FAMILY.get(key)
            item = {"type": t, "data": key}
            if item not in out:
                out.append(item)
    return out[:12]


def prompt_catalog() -> str:
    """Chart catalogue for the report-spec prompt."""
    types = ", ".join(CHART_TYPES)
    sessions = "; ".join(f"{k} ({v.description})" for k, v in DATASETS.items() if v.family == "sessions")
    operations = "; ".join(f"{k} ({v.description})" for k, v in DATASETS.items() if v.family == "operations")
    return (f"charts: list of {{type, data}} for every chart the user asks for (empty if none). type is one of {types}. "
            f"data is a dataset key or null for the chart's default. ScentXP session datasets: {sessions}. "
            f"Operations datasets: {operations}.")
