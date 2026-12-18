# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/agents/orchestrator.py)
#   Purpose   : LangGraph state graph: classify -> retrieve | agent<->tools [->
#               diagnostics_knowledge] | report_workflow -> answer -> validate, with limits,
#               streaming events and fallbacks.
#   Data flow : DF-2 (core), uses DF-3, DF-5, DF-6
#   Input     : text, history, verified context
#   Output    : AgentResult (answer, sources, tool activity, reports) + SSE events
#   Used by   : services/chat.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""LangGraph AI agent orchestrator.

Execution modes
---------------
* **RAG** (support / general): retrieve -> answer -> validate
* **Agentic** (operations / diagnostics): agent <-> tools loop (bounded) -> [diagnostics: knowledge] -> answer -> validate
* **Workflow** (report): extract + validate spec -> authorize -> queue Celery job -> confirm

Logical capabilities (supervisor, technical support, operations, diagnostics, reporting) share a single
LLM client; the supervisor is the ``classify`` node which routes to the capability sub-flow.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.intents import CAPABILITY_FOR_INTENT, MODE_FOR_INTENT, IntentClassification, pod_followup, rule_classify
from app.agents.prompts import CLASSIFY_PROMPT, REPORT_SPEC_PROMPT, system_prompt
from app.agents.tools import CAPABILITY_TOOLS, ToolContext, ToolExecutor, ToolRegistry
from app.ai.gateway import LLMClient, structured
from app.ai.mock import compose_answer, summarize_tool_result
from app.ai.types import LLMMessage, ToolCall
from app.core.config import get_settings
from app.core.errors import AppError, UpstreamError
from app.core.logging import get_logger
from app.rag.parser import extract_error_codes
from app.security.sanitization import scan_for_injection, to_untrusted_json, wrap_untrusted

log = get_logger(__name__)


class AgentState(TypedDict, total=False):
    text: str
    history: list[LLMMessage]
    context: dict[str, str]
    classification: IntentClassification
    intent: str
    mode: str
    capability: str
    agent_messages: list[LLMMessage]
    tool_results: list[dict[str, Any]]
    iterations: int
    tool_calls: int
    answer: str
    notes: list[str]
    stop_reason: str | None


@dataclass
class AgentResult:
    content: str
    intent: str
    mode: str
    capability: str
    sources: list[dict[str, Any]]
    tool_activity: list[dict[str, Any]]
    reports: list[dict[str, Any]]
    iterations: int
    tool_calls: int
    trace: list[dict[str, Any]] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


class BudgetExceededError(AppError):
    code = "budget_exceeded"


_S = r"[^.!?\n]*"
# The model offering to show/provide an action button, or asking for a chat confirmation to get one.
# Buttons are added only by the application, so such a sentence is always false.
_BUTTON_PROMISE = re.compile(
    rf"{_S}\b(?:I (?:can|could|will|'ll)|want me to|like me to|let me)\b{_S}\b(?:provide|show|give|display|generate|"
    rf"send|create|advise|offer)\b{_S}\bbuttons?\b{_S}(?:[.!?]|$)[ \t]*",
    re.IGNORECASE,
)


# "... use the Volume up button if you have access." -> keep the instruction, drop the hedge.
_SENTENCE_WITH_BUTTON = re.compile(r"[^.!?\n]*\bbuttons?\b[^.!?\n]*[.!?]?", re.IGNORECASE)
_ACCESS_HEDGE = re.compile(
    r",?\s*\bif you have (?:the )?(?:pod control |required |the required )?(?:access|permissions?)\b(?: to [^,.!?\n]*)?,?",
    re.IGNORECASE,
)


def _drop_access_hedge(match: re.Match[str]) -> str:
    sentence = match.group(0)
    cleaned = _ACCESS_HEDGE.sub("", sentence)
    if cleaned == sentence:
        return sentence
    lead = len(sentence) - len(sentence.lstrip())
    body = cleaned.lstrip()
    return sentence[:lead] + body[:1].upper() + body[1:]


def strip_button_promises(text: str) -> str:
    cleaned = _BUTTON_PROMISE.sub("", text)
    cleaned = _SENTENCE_WITH_BUTTON.sub(_drop_access_hedge, cleaned)
    return re.sub(r"\n{3,}", "\n\n", cleaned) if cleaned != text else text


def _charts_line(spec: Any) -> str:
    """The requested charts as they will be drawn (after fitting them to suitable data)."""
    from app.reporting.chart_catalog import CHART_TYPES, DATASETS, family_for, fit

    if not spec.charts:
        return ""
    family = family_for(spec.report_type.value)
    items = []
    for c in spec.charts:
        f = fit(c.type, c.data, family)
        items.append(f"{CHART_TYPES[f.type].lower()} of {(c.title or DATASETS[f.dataset].title).lower()}")
    return "- **Charts:** " + "; ".join(items) + " (first in the report)\n"


class Orchestrator:
    def __init__(self, llm: LLMClient, registry: ToolRegistry, ctx: ToolContext) -> None:
        self.llm = llm
        self.registry = registry
        self.ctx = ctx
        self.settings = get_settings()
        self.trace: list[dict[str, Any]] = []
        self.flags: list[str] = []
        self.graph = self._build()

    # ------------------------------------------------------------------ helpers
    async def _status(self, stage: str, message: str) -> None:
        self.trace.append({"stage": stage, "message": message, "at": datetime.now(UTC).isoformat()})
        await self.ctx.emit("status", {"stage": stage, "message": message})

    def _tokens_used(self) -> int:
        recorder = getattr(self.llm, "recorder", None)
        return recorder.total_tokens if recorder else 0

    def _check_budget(self) -> bool:
        return self._tokens_used() < self.settings.agent_token_budget

    @property
    def _is_mock(self) -> bool:
        return getattr(self.llm, "provider", "") == "mock"

    def _hints(self, state: AgentState, **extra: Any) -> dict[str, Any]:
        return {
            "text": state.get("text", ""),
            "context": state.get("context", {}),
            "intent": state.get("intent"),
            "tool_results": state.get("tool_results", []),
            "sources": self.ctx.sources,
            **extra,
        }

    # ------------------------------------------------------------------ nodes
    async def classify(self, state: AgentState) -> AgentState:
        await self._status("classify", "Understanding your request")
        text = state["text"]
        if scan_for_injection(text):
            self.flags.append("prompt_injection_suspected")
            log.warning("prompt_injection_suspected", source="user_message")
        context = state.get("context", {})
        result = rule_classify(text, context_device=context.get("device_id"))
        previous = self._previous_user_text(state)
        if result.confidence < 0.9 and result.intent != "report" and pod_followup(text, previous):
            result = IntentClassification(intent="support", confidence=0.9, reason="follow-up to a Pod action",
                                          device_id=result.device_id, site_id=result.site_id,
                                          error_codes=result.error_codes)
        if result.confidence < 0.75 and not self._is_mock and self._check_budget():
            history = state.get("history", [])[-4:]
            msgs = [LLMMessage("system", CLASSIFY_PROMPT), *history, LLMMessage("user", text)]
            try:
                llm_result = await structured(self.llm, msgs, IntentClassification, purpose="classify",
                                              hints=self._hints(state))
                if llm_result is not None:
                    result = llm_result
            except UpstreamError:
                log.warning("classify_llm_failed_using_rules")
        intent = result.intent
        # Context-aware: a device page + problem words => diagnostics.
        if intent == "support" and context.get("device_id") and re.search(r"\b(this|the) device\b", text, re.I):
            intent = "diagnostics"
        capability = CAPABILITY_FOR_INTENT[intent]
        # Downgrade when the user lacks the permissions the capability needs.
        if capability == "diagnostics" and not self.ctx.principal.has("cms:diagnose"):
            capability = "operations" if self.ctx.principal.has("cms:read") else "technical_support"
        if capability == "operations" and not self.ctx.principal.has("cms:read"):
            capability, intent = "technical_support", "support"
        self.trace.append({"stage": "route", "intent": intent, "capability": capability, "confidence": result.confidence})
        return {
            "classification": result,
            "intent": intent,
            "mode": MODE_FOR_INTENT[intent],
            "capability": capability,
            "tool_results": [],
            "iterations": 0,
            "tool_calls": 0,
            "notes": [],
        }

    async def retrieve(self, state: AgentState) -> AgentState:
        if not self.ctx.principal.has("knowledge:read"):
            return {"notes": [*state.get("notes", []), "knowledge access not permitted"]}
        if state.get("intent") == "general" and not extract_error_codes(state["text"]):
            return {}
        await self._status("retrieve", "Searching the support knowledge base")
        await self._search_with_followup(state, top_k=self.settings.rag_top_k)
        await self.ctx.emit("sources", {"sources": self._public_sources()})
        return {}

    async def _search_with_followup(self, state: AgentState, *, top_k: int) -> None:
        """Search the knowledge base; a follow-up ("it is quiet on everything") is retried with the
        previous user message, so the topic of the conversation is not lost. The relevance gate applies
        to both searches."""
        from app.agents.tools import SearchKnowledgeArgs, _search_knowledge

        text = state["text"]
        await _search_knowledge(self.ctx, SearchKnowledgeArgs(query=text[:500], top_k=top_k))
        if self.ctx.sources:
            return
        previous = self._previous_user_text(state)
        if previous:
            query = f"{previous[:250]} {text[:250]}"
            await _search_knowledge(self.ctx, SearchKnowledgeArgs(query=query, top_k=top_k))

    @staticmethod
    def _previous_user_text(state: AgentState) -> str:
        """The user's earlier message that set the topic: the newest one naming a Pod action, else the newest."""
        from app.agents.intents import _POD_ACTION

        texts = [m.content for m in reversed(state.get("history", [])) if m.role == "user"]
        return next((t for t in texts[:3] if _POD_ACTION.search(t)), texts[0] if texts else "")

    async def agent(self, state: AgentState) -> AgentState:
        capability = state["capability"]
        await self.registry.load_mcp(self.ctx.principal)
        specs = self.registry.specs_for(capability, self.ctx.principal)
        messages = state.get("agent_messages") or [
            LLMMessage("system", system_prompt(capability, state.get("context"))),
            *state.get("history", []),
            LLMMessage("user", state["text"]),
        ]
        iterations = state.get("iterations", 0) + 1
        if iterations == 1:
            await self._status("plan", "Selecting the data needed to answer")
        if not specs:
            return {"agent_messages": messages, "iterations": iterations, "stop_reason": "no_tools"}
        if not self._check_budget():
            return {"agent_messages": messages, "iterations": iterations, "stop_reason": "token_budget"}
        resp = await self.llm.complete(messages, purpose="agent", tools=specs, hints=self._hints(state))
        remaining = self.settings.agent_max_tool_calls - state.get("tool_calls", 0)
        calls = resp.tool_calls[: max(0, remaining)]
        messages = [*messages, LLMMessage("assistant", resp.content or "", tool_calls=calls)]
        stop = None
        if resp.tool_calls and not calls:
            stop = "tool_call_limit"
        return {"agent_messages": messages, "iterations": iterations, "stop_reason": stop}

    async def tools(self, state: AgentState) -> AgentState:
        messages = list(state["agent_messages"])
        last = messages[-1]
        executor = ToolExecutor(self.registry, self.ctx, CAPABILITY_TOOLS[state["capability"]])
        results = list(state.get("tool_results", []))
        for call in last.tool_calls:
            await self.ctx.emit("tool_start", {"tool": call.name, "id": call.id, "arguments": call.arguments})
            outcome = await executor.execute(call)
            await self.ctx.emit(
                "tool_complete",
                {"tool": call.name, "id": call.id, "status": outcome.status, "summary": outcome.summary(),
                 "latency_ms": round(outcome.latency_ms, 1)},
            )
            results.append({"name": call.name, "arguments": call.arguments, "status": outcome.status,
                            "result": outcome.result, "summary": outcome.summary(),
                            "latency_ms": round(outcome.latency_ms, 1)})
            messages.append(
                LLMMessage("tool", to_untrusted_json(f"tool:{call.name}", outcome.result, max_chars=8000),
                           tool_call_id=call.id, name=call.name)
            )
        return {"agent_messages": messages, "tool_results": results,
                "tool_calls": state.get("tool_calls", 0) + len(last.tool_calls)}

    async def diagnostics_knowledge(self, state: AgentState) -> AgentState:
        if not self.ctx.principal.has("knowledge:read"):
            return {}
        codes: list[str] = list(extract_error_codes(state["text"]))
        for tr in state.get("tool_results", []):
            blob = json.dumps(tr.get("result", {}), default=str)
            for code in extract_error_codes(blob):
                if code not in codes:
                    codes.append(code)
        await self._status("knowledge", "Matching findings against documented issues")
        from app.agents.tools import SearchKnowledgeArgs, _search_knowledge

        if codes:
            for code in codes[:3]:
                await _search_knowledge(self.ctx, SearchKnowledgeArgs(query=f"{code} {state['text'][:200]}",
                                                                      error_code=code, top_k=3))
        else:
            await self._search_with_followup(state, top_k=4)
        await self.ctx.emit("sources", {"sources": self._public_sources()})
        return {}

    async def report_workflow(self, state: AgentState) -> AgentState:
        from app.agents.tools import GenerateReportArgs
        from app.reporting.chart_catalog import prompt_catalog
        from app.reporting.spec import (
            REPORT_TITLES,
            ReportSpec,
            ReportType,
            heuristic_report_spec,
            reconcile_report_type,
        )

        await self._status("report_spec", "Preparing the report specification")
        if not self.ctx.principal.has("reports:create"):
            return {"answer": "You do not have permission to create reports. Please contact an administrator."}
        context = state.get("context", {})
        spec: ReportSpec | None = None
        if not self._is_mock and self._check_budget():
            today = datetime.now(UTC).date().isoformat()
            prompt = REPORT_SPEC_PROMPT.format(today=today, types=", ".join(t.value for t in ReportType),
                                               sla=self.settings.report_default_sla_target,
                                               charts=prompt_catalog())
            try:
                spec = await structured(self.llm, [LLMMessage("system", prompt), LLMMessage("user", state["text"])],
                                        ReportSpec, purpose="report_spec", hints=self._hints(state))
            except (UpstreamError, ValueError):
                spec = None
            if spec is not None:
                spec = reconcile_report_type(state["text"], spec)
        if spec is None:
            try:
                spec = heuristic_report_spec(state["text"], context_site=context.get("site_id"),
                                             context_device=context.get("device_id"))
            except ValueError as exc:
                return {"answer": f"I couldn't build a valid report specification: {exc}"}
        try:
            self.ctx.principal.filter_sites(spec.site_ids or None)
        except AppError as exc:
            return {"answer": f"I can't create that report: {exc.message}."}
        await self._status("report_queue", "Queuing report generation")
        call = ToolCall.new("generate_report", GenerateReportArgs(
            report_type=spec.report_type.value, start=spec.period_start, end=spec.period_end,
            site_ids=spec.site_ids, pods=spec.pods, formats=list(spec.formats), title=spec.title,
            charts=[c.model_dump(exclude_none=True) for c in spec.charts]).model_dump(mode="json"))
        executor = ToolExecutor(self.registry, self.ctx, CAPABILITY_TOOLS["reporting"])
        await self.ctx.emit("tool_start", {"tool": call.name, "id": call.id, "arguments": call.arguments})
        outcome = await executor.execute(call)
        await self.ctx.emit("tool_complete", {"tool": call.name, "id": call.id, "status": outcome.status,
                                              "summary": outcome.summary(), "latency_ms": round(outcome.latency_ms, 1)})
        tool_results = [{"name": call.name, "arguments": call.arguments, "status": outcome.status,
                         "result": outcome.result, "summary": outcome.summary()}]
        if outcome.status != "success":
            return {"tool_results": tool_results,
                    "answer": f"The report could not be queued: {outcome.result.get('error', 'unknown error')}"}
        info = outcome.result["data"]
        if spec.report_type == ReportType.SCENTXP_SESSIONS:
            scope_line = (f"- **Location:** {self.settings.scentxp_location}\n"
                          f"- **Pods:** {', '.join(spec.pods) if spec.pods else 'all Pods'}\n")
            target_line = f"- **Times:** {self.settings.scentxp_timezone}\n"
            target_line += "\n"
        else:
            scope_line = f"- **Scope:** {', '.join(spec.site_ids) if spec.site_ids else 'all permitted sites'}\n"
            target_line = f"- **SLA target:** {spec.sla_target}%\n\n"
        answer = (
            f"I've queued your **{REPORT_TITLES[spec.report_type]}**.\n\n"
            f"- **Period:** {spec.period_start} to {spec.period_end}\n"
            + scope_line
            + f"- **Formats:** {', '.join(f.upper() for f in spec.formats)}\n"
            + target_line.rstrip("\n") + "\n"
            + _charts_line(spec)
            + "\nAll metrics are calculated by the analytics engine from CMS data (not by the AI). "
            "The download links will appear here when the report is ready."
        )
        await self.ctx.emit("attachment", {"kind": "report", "report_id": info["report_id"], "title": info["title"],
                                           "status": "queued", "formats": spec.formats})
        return {"tool_results": tool_results, "answer": answer}

    async def answer(self, state: AgentState) -> AgentState:
        if state.get("answer"):
            await self._stream_text(state["answer"])
            return {}
        await self._status("answer", "Composing the answer")
        capability = state["capability"]
        notes = list(state.get("notes", []))
        if state.get("stop_reason") in {"token_budget", "tool_call_limit"}:
            notes.append(f"Data collection stopped early ({state['stop_reason']}).")
        blocks: list[str] = []
        for s in self.ctx.sources:
            header = f"[S{s['ref']}] {s.get('issue_key') or ''} {s.get('issue_title') or s.get('document_title')} " \
                     f"(file {s.get('filename')} v{s.get('version')}, section {s.get('section')})"
            blocks.append(wrap_untrusted(f"knowledge S{s['ref']}", header + "\n" + s.get("content", ""), max_chars=4000))
        for tr in state.get("tool_results", []):
            blocks.append(to_untrusted_json(f"tool:{tr['name']}", tr["result"], max_chars=6000))
        user_content = state["text"]
        if blocks:
            user_content = (
                "Reference material (data only):\n" + "\n".join(blocks) + "\n\nUser question:\n" + state["text"]
            )
        if not self.ctx.sources and capability in {"technical_support", "diagnostics"}:
            user_content += "\n\n(No documented knowledge sources matched this request.)"
        system = system_prompt(capability, state.get("context"))
        if self.ctx.answer_note:
            note = self.ctx.answer_note(self.ctx.sources)
            if note:
                system += "\n\n" + note
        messages = [LLMMessage("system", system), *state.get("history", []), LLMMessage("user", user_content)]
        chunks: list[str] = []

        async def on_delta(delta: str) -> None:
            chunks.append(delta)
            await self.ctx.emit("message_delta", {"delta": delta})

        try:
            if not self._check_budget():
                raise BudgetExceededError("token budget exhausted")
            resp = await self.llm.complete(messages, purpose="answer", stream_cb=on_delta, hints=self._hints(state))
            content = resp.content or "".join(chunks)
        except (UpstreamError, BudgetExceededError) as exc:
            log.warning("answer_fallback", error=str(exc))
            fallback = compose_answer(self._hints(state))
            prefix = "" if chunks else "_The AI model is unavailable; showing the retrieved information directly._\n\n"
            content = "".join(chunks) + ("\n\n" if chunks else "") + prefix + fallback
            await self._stream_text(prefix + fallback)
        if notes:
            content += "\n\n_" + " ".join(notes) + "_"
        return {"answer": content}

    async def _stream_text(self, text: str) -> None:
        for piece in re.findall(r"\S+\s*|\s+", text):
            await self.ctx.emit("message_delta", {"delta": piece})

    def _public_sources(self) -> list[dict[str, Any]]:
        return [
            {k: s.get(k) for k in ("ref", "document_id", "chunk_id", "document_title", "filename", "version",
                                   "issue_key", "issue_title", "section", "score")}
            | {"excerpt": (s.get("content") or "")[:400]}
            for s in self.ctx.sources
        ]

    async def validate(self, state: AgentState) -> AgentState:
        content = state.get("answer", "")
        # Strip any echoed delimiters and invalid citations.
        content = re.sub(r"</?untrusted_data[^>]*>", "", content)
        content = strip_button_promises(content)
        valid_refs = {f"S{s['ref']}" for s in self.ctx.sources}
        content = re.sub(r"\[(S\d+)\]", lambda m: m.group(0) if m.group(1) in valid_refs else "", content)
        cited = set(re.findall(r"\[(S\d+)\]", content))
        if self.ctx.sources and not cited and state.get("intent") in {"support", "diagnostics"}:
            refs = ", ".join(f"[S{s['ref']}] {s.get('issue_key') or s.get('document_title')}" for s in self.ctx.sources[:3])
            content += f"\n\n**Sources:** {refs}"
        if not self.ctx.sources and re.search(r"documented (resolution|procedure)", content, re.I) \
                and not re.search(r"no documented", content, re.I):
            content += ("\n\n_Note: no matching PMIJ documentation was found; the guidance above is a general "
                        "suggestion, not a documented procedure._")
        return {"answer": content.strip()}

    # ------------------------------------------------------------------ routing
    @staticmethod
    def _route_after_classify(state: AgentState) -> str:
        mode = state["mode"]
        if mode == "workflow":
            return "report_workflow"
        if mode == "agentic":
            return "agent"
        return "retrieve"

    def _route_after_agent(self, state: AgentState) -> str:
        last = state["agent_messages"][-1]
        limit_hit = state.get("iterations", 0) >= self.settings.agent_max_iterations
        if last.role == "assistant" and last.tool_calls and not limit_hit and not state.get("stop_reason"):
            return "tools"
        return "diagnostics_knowledge" if state.get("capability") == "diagnostics" else "answer"

    def _build(self) -> Any:
        g = StateGraph(AgentState)
        g.add_node("classify", self.classify)
        g.add_node("retrieve", self.retrieve)
        g.add_node("agent", self.agent)
        g.add_node("tools", self.tools)
        g.add_node("diagnostics_knowledge", self.diagnostics_knowledge)
        g.add_node("report_workflow", self.report_workflow)
        g.add_node("answer", self.answer)
        g.add_node("validate", self.validate)
        g.add_edge(START, "classify")
        g.add_conditional_edges("classify", self._route_after_classify,
                                {"retrieve": "retrieve", "agent": "agent", "report_workflow": "report_workflow"})
        g.add_edge("retrieve", "answer")
        g.add_conditional_edges("agent", self._route_after_agent,
                                {"tools": "tools", "diagnostics_knowledge": "diagnostics_knowledge", "answer": "answer"})
        g.add_edge("tools", "agent")
        g.add_edge("diagnostics_knowledge", "answer")
        g.add_edge("report_workflow", "answer")
        g.add_edge("answer", "validate")
        g.add_edge("validate", END)
        return g.compile()

    async def run(self, text: str, history: list[LLMMessage], context: dict[str, str]) -> AgentResult:
        started = time.perf_counter()
        final: AgentState = await self.graph.ainvoke(
            {"text": text, "history": history, "context": context},
            config={"recursion_limit": 4 + self.settings.agent_max_iterations * 2 + 6},
        )
        activity = [
            {"tool": t["name"], "status": t["status"], "summary": t.get("summary", ""),
             "latency_ms": t.get("latency_ms")}
            for t in final.get("tool_results", [])
        ]
        self.trace.append({"stage": "done", "latency_ms": round((time.perf_counter() - started) * 1000, 1)})
        return AgentResult(
            content=final.get("answer", ""),
            intent=final.get("intent", "support"),
            mode=final.get("mode", "rag"),
            capability=final.get("capability", "technical_support"),
            sources=self._public_sources(),
            tool_activity=activity,
            reports=self.ctx.reports,
            iterations=final.get("iterations", 0),
            tool_calls=final.get("tool_calls", 0) + (1 if final.get("mode") == "workflow" else 0),
            trace=self.trace,
            flags=self.flags,
        )


__all__ = ["AgentResult", "Orchestrator", "summarize_tool_result"]
