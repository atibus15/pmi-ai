# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/services/tmsupport.py)
#   Purpose   : Automatic incident guidance for LINE/Telegram support tickets: hybrid RAG over the
#               support matrix (relevant chunks only), structured LLM classification and
#               deterministic post-checks.
#   Data flow : DF-10 (uses DF-5 retrieval)
#   Input     : customer report (English), verified resolutions of closed tickets
#   Output    : assessment JSON (classification, priority, actions, citations) or None
#   Used by   : tmsupport/guidance.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Incident guidance for support tickets.

The ticket bots and the assistant answer from the same indexed support matrix under the same rules:

* only chunks marked ``relevant`` by the retriever are evidence (and citable);
* the customer report, the documents and the verified resolutions of closed tickets are untrusted data;
* no evidence at all -> no automatic guidance (``None``), as in the original bot.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.prompts import TMSUPPORT_ASSESS_PROMPT
from app.ai.gateway import build_llm_client, structured
from app.ai.types import LLMMessage, UsageRecorder
from app.core.logging import get_logger
from app.security.sanitization import sanitize_user_input, to_untrusted_json, wrap_untrusted
from app.services.pod_actions import ACTIONS as _POD_ACTIONS

log = get_logger(__name__)
POD_FUNCTIONS = tuple(_POD_ACTIONS)

Classification = Literal["incident", "likely_incident", "not_incident", "known_issue", "needs_information", "how_to"]
MAX_ITEMS = 6
# P1 needs explicit system-wide / no-workaround wording in the report itself (same guard as the original bot).
_P1_EVIDENCE = re.compile(
    r"\b(system[- ]?wide|all tables|entire system|whole system|materially unavailable|no workaround)\b", re.IGNORECASE)
_REF_RE = r"^[A-Za-z0-9_.:\-]{1,64}$"


class HistoricalResolution(BaseModel):
    """A closed ticket's vendor-verified resolution (tmsupport_resolutions)."""
    ref: str = Field(pattern=_REF_RE)
    issue: str = Field(max_length=2000)
    resolution: str = Field(max_length=2000)


class AssessRequest(BaseModel):
    report: str = Field(min_length=1, max_length=8000, description="Customer report in English")
    ticket_ref: str | None = Field(default=None, pattern=_REF_RE)
    history: list[HistoricalResolution] = Field(default_factory=list, max_length=3)


class IncidentAssessment(BaseModel):
    """What the LLM returns (validated, then post-checked in ``_finalize``)."""
    classification: Classification
    priority: Literal["P1", "P2", "P3"] | None = None
    confidence: float = 0.0
    matched_issue: str | None = None
    matrix_reference: str | None = None
    customer_reply_english: str = ""
    missing_information: list[str] = Field(default_factory=list)
    first_line_actions: list[str] = Field(default_factory=list)

    @field_validator("priority", mode="before")
    @classmethod
    def _priority(cls, v: Any) -> Any:
        return v if v in {"P1", "P2", "P3"} else None


async def _evidence(db: AsyncSession, report: str) -> list[dict[str, Any]]:
    from app.rag.retrieval import HybridRetriever

    hits = await HybridRetriever(db).search(report, top_k=6, relevant_only=True)
    return [{**h.citation(), "ref": h.issue_key or f"DOC-{h.chunk_id}", "content": h.content[:3000]} for h in hits]


def _finalize(a: IncidentAssessment, report: str, evidence: list[dict[str, Any]],
              history: list[HistoricalResolution]) -> dict[str, Any] | None:
    reply = a.customer_reply_english.strip()
    if not reply:
        return None
    data = a.model_dump()
    data["customer_reply_english"] = reply
    if data["priority"] == "P1" and not _P1_EVIDENCE.search(report):
        data["priority"] = None
        if data["classification"] == "incident":
            data["classification"] = "likely_incident"
    data["confidence"] = max(0.0, min(1.0, float(data["confidence"] or 0.0)))
    # The reference must be one of the documents / precedents actually given as evidence.
    refs = [e["ref"] for e in evidence] + [h.ref for h in history]
    if data["matrix_reference"] not in refs:
        data["matrix_reference"] = refs[0]
    data["missing_information"] = [str(x).strip() for x in data["missing_information"] if str(x).strip()][:MAX_ITEMS]
    data["first_line_actions"] = [str(x).strip() for x in data["first_line_actions"] if str(x).strip()][:MAX_ITEMS]
    data["historical_matches"] = [h.model_dump() for h in history[:2]]
    # ``pod_functions``: the KNX functions a source documents (Pod action buttons in the bots need one).
    data["sources"] = [{**{k: e[k] for k in ("ref", "issue_key", "issue_title", "document_title", "filename",
                                             "version", "section")},
                        "pod_functions": [f for f in POD_FUNCTIONS if re.search(rf"\b{f}\b", e.get("content") or "")]}
                       for e in evidence]
    return data


async def assess_report(db: AsyncSession, req: AssessRequest, recorder: UsageRecorder) -> dict[str, Any] | None:
    """Assessment for one customer report, or None when no documented issue or precedent matches."""
    report = sanitize_user_input(req.report)
    evidence = await _evidence(db, report)
    if not evidence and not req.history:
        return None
    payload = "\n\n".join([
        wrap_untrusted("customer_report", report, max_chars=6000),
        to_untrusted_json("documented_issues", [{k: e[k] for k in ("ref", "issue_title", "section", "content")}
                                                for e in evidence], max_chars=14000),
        to_untrusted_json("historical_resolutions", [h.model_dump() for h in req.history], max_chars=4000),
    ])
    hints = {"kind": "tmsupport_assess", "report": report, "evidence": evidence,
             "history": [h.model_dump() for h in req.history]}
    client = await build_llm_client(db, recorder=recorder)
    result = await structured(client, [LLMMessage("system", TMSUPPORT_ASSESS_PROMPT), LLMMessage("user", payload)],
                              IncidentAssessment, purpose="tmsupport_assess", hints=hints)
    if result is None:
        log.warning("tmsupport_assessment_unparsed", ticket_ref=req.ticket_ref)
        return None
    return _finalize(result, report, evidence, req.history)


def mock_assessment(hints: dict[str, Any]) -> IncidentAssessment:
    """Deterministic assessment for the mock LLM (tests): names the best evidence, asks for the basics."""
    evidence = hints.get("evidence") or []
    history = hints.get("history") or []
    if evidence:
        ref, title = evidence[0]["ref"], evidence[0].get("issue_title") or evidence[0]["ref"]
    else:
        ref, title = history[0]["ref"], history[0]["issue"][:120]
    return IncidentAssessment(
        classification="needs_information", priority=None, confidence=0.6, matched_issue=title, matrix_reference=ref,
        customer_reply_english=(f"Automatic initial guidance: this looks like the documented issue \"{title}\". "
                                "Vendor support will confirm the final classification."),
        missing_information=["Affected table and Pod", "Time the issue occurred", "Impact on customers"],
        first_line_actions=[],
    )
