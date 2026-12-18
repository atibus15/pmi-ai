# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/reporting/sessions.py)
#   Purpose   : ScentXP session reports: collection through MCP (list_table_sessions), authoritative
#               Pandas analytics (usage, journey funnel, scent releases, flavours, Pods, hours,
#               products) and deterministic findings.
#   Data flow : DF-6 (collection + analytics for report_type scentxp_sessions) via DF-3
#   Input     : ReportSpec (period, pods), Principal
#   Output    : SessionData / session analysis dict
#   Used by   : reporting/service.py, agents/tools.py (calculate_session_metrics)
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""ScentXP session analytics (never computed by the LLM).

Definitions
-----------
* session            = one customer journey on one Pod (CMS table session)
* scent release      = a step ``release_scent`` or ``release_scent_again`` (the ScentXP fires the scent)
* fired session      = a session with at least one scent release
* fire_rate_pct      = fired sessions / sessions × 100
* completion_rate    = sessions with CMS state "completed" / sessions × 100 (the CMS sets "completed" only
                       when the journey reaches its final product steps, not when the scent is released)
* quick exit         = a session with at most 2 steps (start + category tap: usually an accidental touch)
* duration           = last step time − first step time; sessions longer than 1 hour are treated as not
                       closed and left out of duration figures
* days and hours     = in the configured ScentXP time zone (SCENTXP_TIMEZONE)
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from app.core.config import get_settings
from app.core.logging import get_logger
from app.mcp.client import McpClientProtocol, McpToolError
from app.reporting.analytics import _delta, _r
from app.reporting.spec import PODS, ReportSpec
from app.security.permissions import Principal

log = get_logger(__name__)

FIRE_STATES = {"release_scent", "release_scent_again"}
CATEGORY_STATES = {"pre_session_category_selection", "category_selection"}
VIEW_STATES = {"view_flavor_info", "view_regular_subcategory", "view_sub_content"}
SELECT_STATES = {"flavor_selection", "sub_category_selection", "subcontent_flavor_selection"}
PRODUCT_STATES = {"product_overview", "view_recommendation", "explore_zyn", "compare_flavors", "see_more_suggestions"}
FUNNEL = [
    ("Started a session", None),
    ("Chose a category", CATEGORY_STATES),
    ("Viewed a flavour", VIEW_STATES),
    ("Selected a flavour", SELECT_STATES),
    ("Released the scent", FIRE_STATES),
    ("Reached product recommendations", PRODUCT_STATES),
]
QUICK_EXIT_MAX_STEPS = 2
NOT_CLOSED_SECONDS = 3600
SESSION_LIMIT = 20000

FORMULAS = {
    "fire_rate_pct": "Sessions with at least one scent release / sessions × 100",
    "scent_releases": "Count of release_scent + release_scent_again steps",
    "completion_rate_pct": "Sessions in CMS state 'completed' / sessions × 100 (completed = reached the final product steps)",
    "quick_exit_pct": f"Sessions with at most {QUICK_EXIT_MAX_STEPS} steps / sessions × 100",
    "median_duration_s": "Median of (last step − first step) in seconds, sessions over 1 hour excluded",
    "funnel": "Share of started sessions that reached each step at least once",
    "flavour share": "Scent releases of the flavour / all scent releases × 100",
    "time zone": "Days and hours are in SCENTXP_TIMEZONE",
}


class SessionDataError(Exception):
    """The session data could not be collected (permission, CMS or MCP failure)."""


@dataclass
class SessionData:
    start: date
    end: date  # inclusive
    current: list[dict[str, Any]]
    previous: list[dict[str, Any]] | None
    quality_notes: list[str] = field(default_factory=list)
    is_mock: bool = False
    timezone: str = "Asia/Tokyo"
    data_as_of: str | None = None  # when the MCP server last retrieved the history from the CMS (UTC)
    location: str = "PMI-GINZA"

    def to_dict(self) -> dict[str, Any]:
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "timezone": self.timezone,
                "location": self.location, "data_as_of": self.data_as_of,
                "current": self.current, "previous": self.previous, "quality_notes": self.quality_notes,
                "is_mock": self.is_mock}


# ------------------------------------------------------------------------------------------ collect
def _bounds(start: date, end: date, tz: ZoneInfo) -> tuple[str, str]:
    """Local calendar days [start, end] as an ISO window [start 00:00, end+1 00:00) in the store's zone."""
    s = datetime.combine(start, time.min, tzinfo=tz)
    e = datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz)
    return s.isoformat(), e.isoformat()


async def _fetch(mcp: McpClientProtocol, principal: Principal, start: date, end: date, pods: list[str],
                 tz: ZoneInfo, notes: list[str], location: str) -> tuple[list[dict[str, Any]], bool, dict[str, Any]]:
    s, e = _bounds(start, end, tz)
    args: dict[str, Any] = {"start": s, "end": e, "location": location, "include_steps": True, "limit": SESSION_LIMIT}
    if pods:
        args["pods"] = pods
    try:
        result = await mcp.call_tool("list_table_sessions", args, principal)
    except McpToolError as exc:
        log.warning("session_collect_failed", error=str(exc)[:200])
        if exc.code == "forbidden":
            raise SessionDataError(f"You are not allowed to read ScentXP session data for {location} "
                                   "(it requires CMS read access to that location).") from exc
        raise SessionDataError(f"The CMS session data could not be retrieved ({exc.code}).") from exc
    meta = result.get("meta") or {}
    if meta.get("truncated"):
        notes.append(f"Only the first {SESSION_LIMIT} sessions of {start} to {end} were analysed; totals are understated.")
    cache = meta.get("cache") or {}
    if cache.get("status") == "stale_fallback":
        note = (f"The CMS could not be reached; cached session data from {str(cache.get('fetched_at'))[:16]} UTC "
                "was used, so the most recent sessions may be missing.")
        if note not in notes:
            notes.append(note)
    rows = result.get("data") or []
    return [r for r in rows if isinstance(r, dict)], bool(meta.get("mock_data")), cache


async def collect_sessions(spec: ReportSpec, principal: Principal, mcp: McpClientProtocol, *,
                           include_previous: bool = True) -> SessionData:
    settings = get_settings()
    tz_name, location = settings.scentxp_timezone, settings.scentxp_location
    tz = ZoneInfo(tz_name)
    if spec.site_ids and location.lower() not in {s.lower() for s in spec.site_ids}:
        raise SessionDataError(f"ScentXP sessions are only recorded at {location}; the request was limited to "
                               f"{', '.join(spec.site_ids)}.")
    notes: list[str] = []
    current, mock, cache = await _fetch(mcp, principal, spec.period_start, spec.period_end, spec.pods, tz, notes,
                                        location)
    previous = None
    if include_previous and spec.compare_previous:
        ps, pe = spec.previous_period()
        previous, prev_mock, _ = await _fetch(mcp, principal, ps, pe, spec.pods, tz, notes, location)
        mock = mock or prev_mock
    if mock:
        notes.insert(0, "This report was generated from MOCK CMS data (development environment).")
    return SessionData(start=spec.period_start, end=spec.period_end, current=current, previous=previous,
                       quality_notes=notes, is_mock=mock, timezone=tz_name, location=location,
                       data_as_of=str(cache["fetched_at"])[:16].replace("T", " ") + " UTC" if cache.get("fetched_at") else None)


# ---------------------------------------------------------------------------------------- analytics
def _fired_label(step: dict[str, Any]) -> str | None:
    return step.get("flavor") or step.get("sub_category") or step.get("sub_flavor")


def _frame(rows: list[dict[str, Any]], tz: ZoneInfo) -> tuple[pd.DataFrame, list[str]]:
    """One row per session with derived journey flags; sessions on unknown Pods are excluded."""
    notes: list[str] = []
    records = []
    unknown: Counter[str] = Counter()
    for r in rows:
        pod = str(r.get("pod") or "").upper()
        if pod not in PODS:
            unknown[pod or "(none)"] += 1
            continue
        steps = [s for s in (r.get("steps") or []) if isinstance(s, dict)]
        states = {s.get("state") for s in steps}
        fires = [s for s in steps if s.get("state") in FIRE_STATES]
        times = pd.to_datetime([s.get("at") for s in steps if s.get("at")], utc=True, errors="coerce").dropna()
        duration = (times.max() - times.min()).total_seconds() if len(times) >= 2 else None
        rec = {
            "id": r.get("id"), "pod": pod, "pod_type": r.get("pod_type") or "(unknown)",
            "state": r.get("state"), "language": (r.get("language") or "").lower() or "(unknown)",
            "started_at": r.get("started_at"),
            "steps": int(r.get("steps_count") or len(steps)),
            "duration_s": duration,
            "releases": len(fires),
            "fired_flavors": [lbl for lbl in (_fired_label(s) for s in fires) if lbl],
            "intensities": [s.get("intensity") for s in fires if s.get("intensity")],
            "categories": sorted({s["category"] for s in steps if s.get("state") in CATEGORY_STATES and s.get("category")}),
            "products": [(kind, name) for s in steps for kind, name in (s.get("skus") or {}).items()],
        }
        for i, (_, wanted) in enumerate(FUNNEL):
            rec[f"stage_{i}"] = True if wanted is None else bool(states & wanted)
        records.append(rec)
    if unknown:
        notes.append("Excluded " + ", ".join(f"{n} session(s) on Pod {p}" for p, n in sorted(unknown.items()))
                     + f" (not one of {', '.join(PODS)}; likely test data).")
    df = pd.DataFrame(records)
    if df.empty:
        return df, notes
    df["started"] = pd.to_datetime(df["started_at"], utc=True, errors="coerce")
    bad = int(df["started"].isna().sum())
    if bad:
        notes.append(f"Excluded {bad} session(s) without a readable start time.")
        df = df.dropna(subset=["started"])
    df["local"] = df["started"].dt.tz_convert(tz)
    df["day"] = df["local"].dt.strftime("%Y-%m-%d")
    df["hour"] = df["local"].dt.hour
    df["duration_s"] = pd.to_numeric(df["duration_s"], errors="coerce")
    df["fired"] = df["releases"] > 0
    df["completed"] = df["state"] == "completed"
    df["quick_exit"] = df["steps"] <= QUICK_EXIT_MAX_STEPS
    df["closed_duration"] = df["duration_s"].where(df["duration_s"].fillna(0) <= NOT_CLOSED_SECONDS)
    not_closed = int((df["duration_s"].fillna(0) > NOT_CLOSED_SECONDS).sum())
    if not_closed:
        notes.append(f"{not_closed} session(s) lasted over 1 hour (not closed on the Pod) and are left out of duration figures.")
    return df, notes


def _pct(part: float, whole: float, digits: int = 1) -> float | None:
    return _r(part / whole * 100, digits) if whole else None


def _kpis(df: pd.DataFrame) -> dict[str, Any]:
    n = len(df)
    if not n:
        return {"sessions": 0, "fired_sessions": 0, "fire_rate_pct": None, "scent_releases": 0, "completed_sessions": 0,
                "completion_rate_pct": None, "quick_exits": 0, "quick_exit_pct": None, "median_duration_s": None,
                "avg_steps": None, "english_pct": None, "pods_active": 0, "busiest_pod": None, "peak_hour": None}
    by_pod = df.groupby("pod").size()
    by_hour = df.groupby("hour").size()
    return {
        "sessions": n,
        "fired_sessions": int(df["fired"].sum()),
        "fire_rate_pct": _pct(df["fired"].sum(), n),
        "scent_releases": int(df["releases"].sum()),
        "completed_sessions": int(df["completed"].sum()),
        "completion_rate_pct": _pct(df["completed"].sum(), n),
        "quick_exits": int(df["quick_exit"].sum()),
        "quick_exit_pct": _pct(df["quick_exit"].sum(), n),
        "median_duration_s": _r(df["closed_duration"].median(), 0),
        "avg_steps": _r(df["steps"].mean(), 1),
        "english_pct": _pct((df["language"] == "en").sum(), n),
        "pods_active": int(df["pod"].nunique()),
        "busiest_pod": str(by_pod.idxmax()),
        "peak_hour": f"{int(by_hour.idxmax()):02d}:00",
    }


def _counter_table(counter: Counter[str], total: int, key: str, value: str, limit: int = 20) -> list[dict[str, Any]]:
    return [{key: k, value: int(v), "share_pct": _pct(v, total)} for k, v in counter.most_common(limit)]


def analyze_sessions(data: SessionData, spec: ReportSpec) -> dict[str, Any]:
    tz = ZoneInfo(data.timezone)
    df, notes = _frame(data.current, tz)
    prev_df, _ = _frame(data.previous or [], tz) if data.previous is not None else (None, [])
    kpis = _kpis(df)
    prev_kpis = _kpis(prev_df) if prev_df is not None else None
    comparison = {}
    if prev_kpis is not None:
        for key in ("sessions", "fired_sessions", "fire_rate_pct", "scent_releases", "completion_rate_pct",
                    "quick_exit_pct", "median_duration_s"):
            comparison[key] = _delta(kpis.get(key), prev_kpis.get(key))

    n = len(df)
    funnel: list[dict[str, Any]] = []
    prev_count = None
    for i, (stage, _) in enumerate(FUNNEL):
        count = int(df[f"stage_{i}"].sum()) if n else 0
        funnel.append({"stage": stage, "sessions": count, "pct_of_started": _pct(count, n),
                       "pct_of_previous_step": _pct(count, prev_count) if prev_count is not None else None})
        prev_count = count

    pod_rows: list[dict[str, Any]] = []
    for pod in spec.pods or list(PODS):
        p = df[df["pod"] == pod] if n else df
        pod_flavors = Counter(f for fl in p["fired_flavors"] for f in fl) if len(p) else Counter()
        pod_rows.append({
            "pod": pod, "sessions": len(p), "fired_sessions": int(p["fired"].sum()) if len(p) else 0,
            "fire_rate_pct": _pct(p["fired"].sum(), len(p)) if len(p) else None,
            "scent_releases": int(p["releases"].sum()) if len(p) else 0,
            "completion_rate_pct": _pct(p["completed"].sum(), len(p)) if len(p) else None,
            "quick_exit_pct": _pct(p["quick_exit"].sum(), len(p)) if len(p) else None,
            "median_duration_s": _r(p["closed_duration"].median(), 0) if len(p) else None,
            "top_flavor": pod_flavors.most_common(1)[0][0] if pod_flavors else None,
        })

    daily: list[dict[str, Any]] = []
    day = data.start
    grouped = df.groupby("day").agg(sessions=("id", "size"), fired=("fired", "sum")) if n else pd.DataFrame()
    while day <= data.end:
        key = day.isoformat()
        s = int(grouped.loc[key, "sessions"]) if n and key in grouped.index else 0
        f = int(grouped.loc[key, "fired"]) if n and key in grouped.index else 0
        daily.append({"date": key, "weekday": day.strftime("%a"), "sessions": s, "fired_sessions": f,
                      "fire_rate_pct": _pct(f, s)})
        day += timedelta(days=1)

    hourly = []
    if n:
        hours = df.groupby("hour").agg(sessions=("id", "size"), fired=("fired", "sum"))
        for h in range(int(hours.index.min()), int(hours.index.max()) + 1):
            s = int(hours.loc[h, "sessions"]) if h in hours.index else 0
            f = int(hours.loc[h, "fired"]) if h in hours.index else 0
            hourly.append({"hour": f"{h:02d}:00", "sessions": s, "fired_sessions": f})

    releases = Counter(f for fl in df["fired_flavors"] for f in fl) if n else Counter()
    flavor_sessions = Counter(f for fl in df["fired_flavors"] for f in set(fl)) if n else Counter()
    total_releases = sum(releases.values())
    flavors = [{"flavor": k, "scent_releases": int(v), "sessions": int(flavor_sessions[k]),
                "share_pct": _pct(v, total_releases)} for k, v in releases.most_common(100)]
    # Least released flavours (of those released at least once; never-released flavours are not in the data).
    least_flavors = [{"flavor": k, "scent_releases": int(v), "sessions": int(flavor_sessions[k]),
                      "share_pct": _pct(v, total_releases)}
                     for k, v in sorted(releases.items(), key=lambda kv: (kv[1], kv[0]))[:5]] if len(releases) > 3 else []
    categories = _counter_table(Counter(c for cs in df["categories"] for c in cs) if n else Counter(), n,
                                "category", "sessions")
    intensity = _counter_table(Counter(i for its in df["intensities"] for i in its) if n else Counter(),
                               total_releases, "intensity", "scent_releases")
    pod_types: list[dict[str, Any]] = []
    if n:
        for pt, g in df.groupby("pod_type"):
            pod_types.append({"pod_type": str(pt), "sessions": len(g), "fired_sessions": int(g["fired"].sum()),
                              "fire_rate_pct": _pct(g["fired"].sum(), len(g))})
        pod_types.sort(key=lambda x: -x["sessions"])
    languages = _counter_table(Counter(df["language"]) if n else Counter(), n, "language", "sessions")
    product_counts = Counter((k, name) for ps in df["products"] for k, name in ps) if n else Counter()
    products = [{"product": name, "shown_as": kind, "times": int(v)} for (kind, name), v in product_counts.most_common(30)]

    sessions_out = []
    if n:
        for r in df.sort_values("started").itertuples():
            sessions_out.append({
                "id": r.id, "pod": r.pod, "pod_type": r.pod_type, "state": r.state, "language": r.language,
                "started": r.local.strftime("%Y-%m-%d %H:%M"), "steps": int(r.steps),
                "duration_s": _r(r.duration_s, 0),
                "scent_releases": int(r.releases), "fired_flavors": ", ".join(dict.fromkeys(r.fired_flavors)),
            })

    # Two-way tables for heatmaps and stacked charts: {"labels": columns, "series": [{"name": row, "values"}]}.
    pod_list = spec.pods or list(PODS)
    flavor_pods: dict[str, Any] = {"labels": [f["flavor"] for f in flavors], "series": []}
    day_hour: dict[str, Any] = {"labels": [h["hour"] for h in hourly], "series": []}
    pod_day: dict[str, Any] = {"labels": [d["date"][5:] for d in daily], "series": []}
    if n:
        per_pod = {p: Counter(f for fl in df[df["pod"] == p]["fired_flavors"] for f in fl) for p in pod_list}
        flavor_pods["series"] = [{"name": f"Pod {p}", "values": [int(per_pod[p][f]) for f in flavor_pods["labels"]]}
                                 for p in pod_list if per_pod[p]]
        dh = df.groupby(["day", "hour"]).size()
        hours = [int(str(h["hour"])[:2]) for h in hourly]
        day_hour["series"] = [{"name": d["date"][5:], "values": [int(dh.get((d["date"], h), 0)) for h in hours]}
                              for d in daily]
        pdy = df.groupby(["pod", "day"]).size()
        pod_day["series"] = [{"name": f"Pod {p}", "values": [int(pdy.get((p, d["date"]), 0)) for d in daily]}
                             for p in pod_list if p in set(df["pod"])]

    if not n:
        notes.append("No sessions were recorded in the period for the selected Pods.")
    return {
        "kpis": kpis, "previous": prev_kpis, "comparison": comparison, "funnel": funnel, "pods": pod_rows,
        "daily": daily, "hourly": hourly, "flavors": flavors, "least_flavors": least_flavors, "categories": categories, "intensity": intensity,
        "pod_types": pod_types, "languages": languages, "products": products, "sessions": sessions_out,
        "flavor_pods": flavor_pods, "day_hour": day_hour, "pod_day": pod_day,
        "formulas": FORMULAS, "timezone": data.timezone, "notes": notes,
    }


def session_findings(a: dict[str, Any]) -> list[str]:
    """Deterministic findings derived from the computed metrics."""
    k, out = a["kpis"], []
    if not k["sessions"]:
        return ["No ScentXP sessions were recorded in the period."]
    out.append(f"{k['sessions']} sessions were started; {k['fired_sessions']} of them released a scent "
               f"(fire rate {k['fire_rate_pct']}%), with {k['scent_releases']} scent releases in total.")
    pods = [p for p in a["pods"] if p["sessions"]]
    if len(pods) > 1:
        best = max(pods, key=lambda p: p["fire_rate_pct"] or 0)
        worst = min(pods, key=lambda p: p["fire_rate_pct"] or 0)
        if best["pod"] != worst["pod"]:
            out.append(f"Fire rate ranged from {worst['fire_rate_pct']}% on Pod {worst['pod']} to "
                       f"{best['fire_rate_pct']}% on Pod {best['pod']}.")
        busiest = max(pods, key=lambda p: p["sessions"])
        out.append(f"Pod {busiest['pod']} was the busiest with {busiest['sessions']} sessions.")
    funnel = a["funnel"]
    drops = [(funnel[i - 1]["stage"], f["stage"], (funnel[i - 1]["sessions"] or 0) - (f["sessions"] or 0))
             for i, f in enumerate(funnel) if i]
    if drops:
        frm, to, lost = max(drops, key=lambda d: d[2])
        if lost > 0:
            out.append(f"The largest drop-off is between '{frm}' and '{to}' ({lost} sessions).")
    if a["flavors"]:
        top = a["flavors"][:3]
        out.append("Most released flavours: " + ", ".join(f"{f['flavor']} ({f['scent_releases']})" for f in top) + ".")
    if a.get("least_flavors"):
        low = a["least_flavors"][:3]
        out.append("Least released flavours: " + ", ".join(f"{f['flavor']} ({f['scent_releases']})" for f in low) + ".")
    if k["peak_hour"]:
        out.append(f"The busiest hour was {k['peak_hour']} ({a['timezone']}).")
    if k["quick_exit_pct"] is not None and k["quick_exit_pct"] >= 10:
        out.append(f"{k['quick_exit_pct']}% of sessions ended after at most {QUICK_EXIT_MAX_STEPS} steps (likely accidental touches).")
    d = (a["comparison"].get("fire_rate_pct") or {}).get("delta")
    if d is not None:
        out.append(f"Fire rate {'rose' if d > 0 else 'fell' if d < 0 else 'was unchanged'} by {abs(d):.1f} percentage "
                   "points versus the previous period.")
    d = (a["comparison"].get("sessions") or {}).get("delta_pct")
    if d is not None:
        out.append(f"Sessions {'increased' if d > 0 else 'decreased' if d < 0 else 'were unchanged'} by {abs(d):.1f}% "
                   "versus the previous period.")
    return out


def session_recommendations(a: dict[str, Any]) -> list[dict[str, Any]]:
    """General suggestions derived from the metrics (labelled as not from documentation)."""
    recs: list[dict[str, Any]] = []
    k = a["kpis"]
    pods = [p for p in a["pods"] if p["sessions"]]
    if len(pods) > 1 and k["fire_rate_pct"] is not None:
        low = [p["pod"] for p in pods if (p["fire_rate_pct"] or 0) < k["fire_rate_pct"] - 8]
        if low:
            recs.append({"documented": False, "text": f"Check Pods {', '.join(low)}: their fire rate is well below the "
                         "average (placement, screen responsiveness, cartridge levels)."})
    if k["quick_exit_pct"] is not None and k["quick_exit_pct"] >= 10:
        recs.append({"documented": False, "text": "Many sessions end after one tap; consider an attract screen or "
                     "a shorter idle timeout to reduce accidental starts."})
    funnel = a["funnel"]
    if len(funnel) >= 6 and funnel[4]["sessions"] and funnel[5]["pct_of_previous_step"] is not None \
            and funnel[5]["pct_of_previous_step"] < 50:
        recs.append({"documented": False, "text": "Fewer than half of the customers who released a scent reached the "
                     "product recommendations; review the step after the scent release."})
    return recs


def session_hints(a: dict[str, Any], title: str, findings: list[str], notes: list[str], period: str = "",
                  location: str = "") -> dict[str, Any]:
    """Computed figures for the narrative (the LLM may only restate them)."""
    return {"kind": "scentxp_sessions", "title": title, "period": period, "location": location, "kpis": a["kpis"], "previous": a["previous"] or {},
            "funnel": a["funnel"], "pods": a["pods"], "top_flavors": a["flavors"][:5],
            "least_flavors": a.get("least_flavors", [])[:5], "findings": findings,
            "data_quality": notes}


def session_narrative_template(hints: dict[str, Any]) -> str:
    k = hints.get("kpis") or {}
    period = hints.get("period") or ""
    when = f"Between {period.replace(' to ', ' and ')}" if " to " in period else "In the period"
    if hints.get("location"):
        when += f" at {hints['location']}"
    if not k.get("sessions"):
        return f"{when}, no ScentXP sessions were recorded."
    parts = [f"{when}, customers started {k['sessions']} ScentXP sessions on "
             f"{k.get('pods_active', 0)} Pod(s); {k['fired_sessions']} released a scent (fire rate {k['fire_rate_pct']}%)."]
    parts.extend((hints.get("findings") or [])[1:4])
    return " ".join(parts)
