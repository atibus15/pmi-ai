# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/ai/mock.py)
#   Purpose   : Deterministic mock LLM (dev/tests): rule-based classification and tool planning,
#               grounded answers from sources/tool results, template report narrative, streaming.
#   Data flow : DF-2, DF-6 (mock mode)
#   Input     : messages + hints
#   Output    : LLMResponse
#   Used by   : ai/gateway.build_llm_client when LLM_PROVIDER=mock
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Deterministic mock LLM for development and automated tests (no external credentials).

It honours the same interface as the LiteLLM client: tool calling, structured output, streaming and
usage reporting. Behaviour is rule based and driven by ``hints`` the orchestrator passes alongside
the prompt (real providers ignore hints). Output is clearly derived from retrieved documents and
tool results - the mock never invents a documented procedure.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

from pydantic import BaseModel

from app.agents.intents import DEVICE_RE, INCIDENT_RE, SITE_RE, IntentClassification, rule_classify
from app.ai.types import LLMMessage, LLMResponse, StreamCallback, ToolCall, ToolSpec, Usage, UsageRecord, UsageRecorder


def _estimate(text: str) -> int:
    return max(1, len(text) // 4)


def _section(content: str, name: str) -> str:
    m = re.search(rf"{name}[^:\n]*:\s*\n?(.+?)(?:\n\n[A-Z_ ()/0-9]+:|\Z)", content, re.DOTALL)
    return m.group(1).strip() if m else ""


def _fmt_value(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:,.2f}"
    if isinstance(v, (list, dict)):
        return json.dumps(v, default=str)[:80]
    return str(v) if v is not None else "—"


def _table(rows: list[dict[str, Any]], columns: list[str], limit: int = 15) -> str:
    if not rows:
        return "_No records._"
    cols = [c for c in columns if any(c in r for r in rows)] or list(rows[0].keys())[:6]
    out = ["| " + " | ".join(c.replace("_", " ").title() for c in cols) + " |", "|" + "---|" * len(cols)]
    for r in rows[:limit]:
        out.append("| " + " | ".join(_fmt_value(r.get(c)).replace("|", "/") for c in cols) + " |")
    if len(rows) > limit:
        out.append(f"\n_…and {len(rows) - limit} more._")
    return "\n".join(out)


def summarize_tool_result(name: str, payload: Any) -> str:
    """Markdown rendering of one tool result (used by the mock and as a deterministic fallback)."""
    if not isinstance(payload, dict):
        return f"**{name}**: {str(payload)[:500]}"
    if payload.get("error"):
        return f"**{name}** could not be completed: {payload['error']}"
    data = payload.get("data")
    meta = payload.get("meta") or {}
    mock_note = " _(mock CMS data)_" if meta.get("mock_data") else ""
    if name in {"list_devices", "get_offline_devices"} and isinstance(data, list):
        title = "Offline devices" if name == "get_offline_devices" else "Devices"
        return f"**{title}** ({len(data)}){mock_note}\n\n" + _table(
            data, ["id", "name", "site_id", "type", "status", "error_code", "last_seen_at"]
        )
    if name == "list_sites" and isinstance(data, list):
        return f"**Sites** ({len(data)}){mock_note}\n\n" + _table(data, ["id", "name", "region", "device_count"])
    if name == "list_incidents" and isinstance(data, list):
        return f"**Incidents** ({len(data)}){mock_note}\n\n" + _table(
            data, ["id", "device_id", "site_id", "severity", "status", "error_code", "opened_at"]
        )
    if name == "get_device_logs" and isinstance(data, list):
        errors = [r for r in data if r.get("level") == "ERROR"]
        head = f"**Recent logs** — {len(data)} entries, {len(errors)} errors{mock_note}"
        return head + "\n\n" + _table(errors or data, ["timestamp", "level", "message", "error_code"], limit=8)
    if name == "get_device_metrics" and isinstance(data, dict):
        summary = data.get("summary") or {}
        rows = [{"metric": k, **v} for k, v in summary.items()]
        return f"**Telemetry summary** (last {len(data.get('points') or [])} h){mock_note}\n\n" + _table(
            rows, ["metric", "min", "avg", "max"]
        )
    if name == "get_availability_metrics" and isinstance(data, dict):
        agg = data.get("aggregate") or {}
        return (
            f"**Availability**{mock_note}: {_fmt_value(agg.get('availability_pct'))}% "
            f"({_fmt_value(agg.get('downtime_minutes'))} downtime minutes across {agg.get('rows')} device-days)"
        )
    if name == "get_historical_metrics" and isinstance(data, dict):
        pts = data.get("points") or []
        return f"**{str(data.get('metric', 'metric')).title()} history**{mock_note}\n\n" + _table(pts[-10:], ["bucket", "value"])
    if isinstance(data, dict):
        rows = [{"field": k, "value": v} for k, v in data.items() if k not in {"is_mock", "points"}]
        label = name.replace("get_", "").replace("_", " ").title()
        return f"**{label}**{mock_note}\n\n" + _table(rows, ["field", "value"], limit=20)
    if isinstance(data, list):
        return f"**{name}** ({len(data)})\n\n" + _table(data, list(data[0].keys())[:6] if data else [])
    return f"**{name}**: {str(data)[:500]}"


def compose_answer(hints: dict[str, Any]) -> str:
    """Grounded answer from tool results and retrieved sources; never invents procedures."""
    intent = hints.get("intent", "support")
    sources: list[dict[str, Any]] = hints.get("sources") or []
    tool_results: list[dict[str, Any]] = hints.get("tool_results") or []
    parts: list[str] = []

    if intent == "general" and not sources:
        return (
            "Hello! I'm the PMIJ AI Assistant. I can:\n\n"
            "- answer technical support questions using the documented knowledge base (with citations),\n"
            "- look up live device, site and incident data from the CMS,\n"
            "- diagnose device problems by combining live data with documented resolutions,\n"
            "- generate PDF, Excel and HTML operations reports.\n\n"
            "Try: *\"Which devices are offline?\"*, *\"How do I fix error E-1042?\"* or "
            "*\"Generate a weekly operations report as PDF\"*."
        )

    if tool_results:
        parts.append("### Live CMS data")
        for tr in tool_results:
            parts.append(summarize_tool_result(tr["name"], tr.get("result")))

    if sources:
        top = sources[0]
        resolution = _section(top.get("content", ""), "RESOLUTION")
        verification = _section(top.get("content", ""), "VERIFICATION")
        symptoms = _section(top.get("content", ""), "SYMPTOMS")
        label = f"{top.get('issue_key') or top.get('document_title')}"
        title = top.get("issue_title") or top.get("document_title")
        if intent == "diagnostics" and tool_results:
            parts.append(
                f"### Assessment\nThe live data matches documented issue **{label} — {title}** [S{top['ref']}]."
            )
        parts.append(f"### Documented resolution [S{top['ref']}]\n**{label} — {title}**")
        if symptoms and intent != "diagnostics":
            parts.append(f"**Symptoms:** {symptoms[:400]}")
        parts.append(resolution or top.get("content", "")[:1200])
        if verification:
            parts.append(f"**Verification:**\n{verification}")
        related = [s for s in sources[1:3] if s.get("issue_key") != top.get("issue_key")]
        if related:
            parts.append(
                "**Related documentation:** "
                + "; ".join(f"[S{s['ref']}] {s.get('issue_key') or ''} {s.get('issue_title') or s.get('document_title')}" for s in related)
            )
    elif intent in {"support", "diagnostics"}:
        parts.append(
            "### No documented resolution found\nI could not find a documented procedure for this in the knowledge base.\n\n"
            "**General suggestion (not from PMIJ documentation):** verify power and network connectivity, review "
            "the device's recent error logs, and escalate to the support team with the error code and timestamps."
        )
    if not parts:
        parts.append("I could not find relevant information for this request.")
    return "\n\n".join(parts)


def mock_narrative(hints: dict[str, Any]) -> str:
    k = hints.get("kpis") or {}
    prev = hints.get("previous") or {}
    title = hints.get("title", "the reporting period")
    avail = k.get("availability_pct")
    lines = [
        f"During {title}, the monitored estate of {k.get('device_count', 0)} devices across "
        f"{k.get('site_count', 0)} sites achieved an overall availability of "
        f"{avail if avail is not None else 'n/a'}%.",
        f"{k.get('incident_count', 0)} incidents were recorded, of which {k.get('resolved_count', 0)} were resolved "
        f"(resolution rate {k.get('resolution_rate_pct', 'n/a')}%), with a mean time to repair of "
        f"{k.get('mttr_hours', 'n/a')} hours.",
    ]
    if k.get("sla_compliance_pct") is not None:
        lines.append(
            f"SLA compliance against the {k.get('sla_target')}% target was {k['sla_compliance_pct']}% of devices."
        )
    if prev.get("availability_pct") is not None and avail is not None:
        delta = round(avail - prev["availability_pct"], 3)
        trend = "improved" if delta > 0 else "declined" if delta < 0 else "was unchanged"
        lines.append(f"Compared with the previous period, availability {trend} ({delta:+} percentage points).")
    top = hints.get("top_error_codes") or []
    if top:
        lines.append("The most frequent fault codes were " + ", ".join(f"{c['error_code']} ({c['count']})" for c in top[:3]) + ".")
    return " ".join(lines)


class MockLLM:
    provider = "mock"
    model = "mock-deterministic-1"

    def __init__(self, recorder: UsageRecorder | None = None, stream_delay: float = 0.004) -> None:
        self.recorder = recorder or UsageRecorder()
        self.stream_delay = stream_delay

    async def complete(
        self,
        messages: list[LLMMessage],
        *,
        purpose: str,
        tools: list[ToolSpec] | None = None,
        response_schema: type[BaseModel] | None = None,
        stream_cb: StreamCallback | None = None,
        max_tokens: int | None = None,
        hints: dict[str, Any] | None = None,
    ) -> LLMResponse:
        started = time.perf_counter()
        hints = hints or {}
        text = hints.get("text") or next((m.content for m in reversed(messages) if m.role == "user"), "")
        content = ""
        tool_calls: list[ToolCall] = []
        parsed: Any = None

        if response_schema is IntentClassification or purpose == "classify":
            parsed = rule_classify(text, context_device=(hints.get("context") or {}).get("device_id"))
            content = parsed.model_dump_json()
        elif purpose == "report_spec" and response_schema is not None:
            from app.reporting.spec import heuristic_report_spec

            ctx = hints.get("context") or {}
            parsed = heuristic_report_spec(text, context_site=ctx.get("site_id"), context_device=ctx.get("device_id"))
            content = parsed.model_dump_json()
        elif purpose == "agent" and tools is not None:
            if not hints.get("tool_results"):
                tool_calls = self._plan_tools(text, hints, {t.name for t in tools})
            content = "" if tool_calls else "Data collection complete."
        elif purpose == "report_narrative":
            if hints.get("kind") == "scentxp_sessions":
                from app.reporting.sessions import session_narrative_template

                content = session_narrative_template(hints)
            else:
                content = mock_narrative(hints)
        elif purpose == "tmsupport_assess":
            from app.services.tmsupport import mock_assessment

            parsed = mock_assessment(hints)
            content = parsed.model_dump_json()
        elif purpose == "title":
            content = re.sub(r"\s+", " ", text).strip()[:60] or "New conversation"
        else:
            content = compose_answer(hints)

        if stream_cb is not None and content:
            for token in re.findall(r"\S+\s*|\s+", content):
                await stream_cb(token)
                if self.stream_delay:
                    await asyncio.sleep(self.stream_delay)
        prompt_text = " ".join(m.content for m in messages)
        usage = Usage(prompt_tokens=_estimate(prompt_text), completion_tokens=_estimate(content) if content else 5)
        latency = (time.perf_counter() - started) * 1000
        self.recorder.add(UsageRecord("mock", self.model, purpose, usage, latency, cost_usd=0.0))
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            provider="mock",
            model=self.model,
            finish_reason="tool_calls" if tool_calls else "stop",
            latency_ms=latency,
            parsed=parsed,
        )

    @staticmethod
    def _plan_tools(text: str, hints: dict[str, Any], available: set[str]) -> list[ToolCall]:
        t = text.lower()
        ctx = hints.get("context") or {}
        intent = hints.get("intent")
        device = DEVICE_RE.search(text)
        device_id = device.group(0).upper() if device else ctx.get("device_id")
        site = SITE_RE.search(text)
        site_id = site.group(0).upper() if site else (ctx.get("site_id") if re.search(r"\b(this|my|current) site\b", t) else None)
        incident = INCIDENT_RE.search(text)
        calls: list[ToolCall] = []

        def add(name: str, **args: Any) -> None:
            if name in available:
                calls.append(ToolCall.new(name, {k: v for k, v in args.items() if v is not None}))

        if incident:
            add("get_incident", incident_id=incident.group(0).upper())
        elif device_id and (intent == "diagnostics" or re.search(r"\b(this|the) device\b", t) or device):
            add("get_device_status", device_id=device_id)
            if intent == "diagnostics":
                add("get_device_logs", device_id=device_id, hours=24, limit=50)
                add("get_device_metrics", device_id=device_id, hours=24)
            elif re.search(r"\blogs?\b", t):
                add("get_device_logs", device_id=device_id, hours=24, limit=50)
        elif "offline" in t:
            add("get_offline_devices", site_id=site_id)
        elif "incident" in t:
            if re.search(r"statistic|how many|count|summary|trend|by severity|mttr", t):
                add("get_incident_statistics", site_id=site_id)
            else:
                add("list_incidents", site_id=site_id, status="open" if "open" in t else None, limit=20)
        elif re.search(r"availability|uptime|downtime", t):
            add("get_availability_metrics", site_id=site_id)
        elif re.search(r"\bsites?\b", t) and not site_id:
            add("list_sites")
        elif site_id:
            add("get_site", site_id=site_id)
        elif re.search(r"\bdevices?\b", t):
            status = next((s for s in ("online", "degraded", "maintenance") if s in t), None)
            add("list_devices", status=status, limit=25)
        else:
            add("get_system_health", site_id=site_id)
        return calls
