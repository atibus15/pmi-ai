# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/agents/intents.py)
#   Purpose   : Intent model (support/operations/diagnostics/report/general), mode/capability
#               mapping and the rule-based classifier.
#   Data flow : DF-2 (classify step)
#   Input     : user text, page context
#   Output    : IntentClassification
#   Used by   : agents/orchestrator.py, ai/mock.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Intent model and deterministic rule-based classifier (used as fast path and as LLM fallback)."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

Intent = Literal["support", "operations", "diagnostics", "report", "general"]

MODE_FOR_INTENT: dict[str, str] = {
    "support": "rag",
    "operations": "agentic",
    "diagnostics": "agentic",
    "report": "workflow",
    "general": "rag",
}
CAPABILITY_FOR_INTENT: dict[str, str] = {
    "support": "technical_support",
    "operations": "operations",
    "diagnostics": "diagnostics",
    "report": "reporting",
    "general": "technical_support",
}


class IntentClassification(BaseModel):
    intent: Intent
    confidence: float = Field(ge=0, le=1)
    reason: str = Field(default="", max_length=300)
    device_id: str | None = None
    site_id: str | None = None
    error_codes: list[str] = Field(default_factory=list)


DEVICE_RE = re.compile(r"\bDEV-\d{3,6}\b", re.IGNORECASE)
SITE_RE = re.compile(r"\bSITE-\d{2,4}\b", re.IGNORECASE)
INCIDENT_RE = re.compile(r"\bINC-\d{3,8}\b", re.IGNORECASE)

_REPORT = re.compile(
    r"\b(generate|create|produce|make|build|prepare|export|send|give me)\b.{0,40}\breports?\b|\breports?\b.{0,30}\b(pdf|excel|xlsx|html)\b|"
    r"\b(pdf|excel|xlsx|spreadsheet)\b",
    re.IGNORECASE,
)
_DIAG = re.compile(
    r"\b(diagnos\w*|troubleshoot\w*|why (is|does|did|are)|root cause|investigate|what('?s| is) wrong|failing|keeps? (going|dropping))\b",
    re.IGNORECASE,
)
_OPS = re.compile(
    r"\b(list|show|how many|which|offline|online|status|sites?|devices?|incidents?|availability|uptime|downtime|"
    r"health|metrics?|statistics|stats|mttr|open)\b",
    re.IGNORECASE,
)
_SUPPORT = re.compile(
    r"\b(how (do|can|to) (i |we )?(fix|resolve|repair|solve|troubleshoot|reset|recover)|resolution|procedure|steps|"
    r"what does .* mean|error code|known issue|workaround|documentation|kb-?\d+|fix|resolve)\b",
    re.IGNORECASE,
)
# A station action on a named Pod (1A-3B): always a knowledge-backed support request, so the documented
# procedure is retrieved and the Pod action button can be offered (operations has no knowledge search).
_POD = (r"(?:(?<![A-Za-z0-9])(?:pod\s*)?[1-3][ab](?![A-Za-z0-9])"
        r"|\b(?:all|every|each)\s+(?:of\s+)?(?:the\s+)?(?:six\s+|6\s+)?pods?\b)")
_POD_VERB = (r"\b(?:restart|reboot|reload|refresh|power[ -]?cycle|shut ?down|power (?:off|on)|turn (?:off|on)|"
             r"volume|loud|quiet|mute|unmute|load(?:s|ed|ing)?\s+(?:the\s+)?(?:aromatic|tobacco|regular|menthol)|"
             r"aromatic|tobacco|menthol)")
_POD_ACTION = re.compile(rf"{_POD_VERB}\w*\b.{{0,40}}{_POD}|{_POD}.{{0,40}}{_POD_VERB}", re.IGNORECASE)
# A short reply to a Pod action question ("yes", "all of them", "1A and 2B", "go ahead").
_POD_FOLLOWUP = re.compile(r"^\W*(?:yes|yep|yeah|ok(?:ay)?|sure|please|go ahead|do it|confirm(?:ed)?|all|both|"
                           r"(?:all|each|every\s*one) of them|[\w\s,]*\b(?:pods?\s*)?[1-3][ab]\b)[\w\s,.!]{0,40}$",
                           re.IGNORECASE)
# ScentXP usage questions (session analytics, not a Pod fault): operations has calculate_session_metrics.
_SESSIONS = re.compile(
    r"\bsessions?\b|\bfire rate\b|scent ?xp (?:usage|stats|statistics|data|numbers)|\busage (?:stats|statistics|data)\b|"
    r"\b(?:most|least) (?:popular|released|used|selected|fired|chosen)\b|\b(?:popular|top|favou?rite) "
    r"(?:flavou?rs?|scents?|categor(?:y|ies))\b|\bhow many (?:times|customers|people|fires|scent releases|releases)\b|"
    r"\b(?:busiest|quietest) (?:pod|table|hour|day)\b|\bdrop[- ]?off\b|\bfunnel\b",
    re.IGNORECASE,
)
_GENERAL = re.compile(r"^\s*(hi|hello|hey|thanks|thank you|good (morning|afternoon|evening)|help|what can you do)\b", re.IGNORECASE)


def pod_followup(text: str, previous: str) -> bool:
    """True when ``text`` is a short answer to a conversation about a Pod action (``previous`` = the
    user's previous message), so it stays a knowledge-backed support request."""
    return bool(previous and _POD_ACTION.search(previous) and len(text) <= 60 and _POD_FOLLOWUP.search(text))


def rule_classify(text: str, *, context_device: str | None = None) -> IntentClassification:
    from app.rag.parser import extract_error_codes

    codes = extract_error_codes(text)
    device = DEVICE_RE.search(text)
    site = SITE_RE.search(text)
    device_id = device.group(0).upper() if device else None
    site_id = site.group(0).upper() if site else None
    base = {"device_id": device_id, "site_id": site_id, "error_codes": codes}

    if _REPORT.search(text):
        return IntentClassification(intent="report", confidence=0.9, reason="report keywords", **base)
    if _GENERAL.search(text) and len(text) < 60:
        return IntentClassification(intent="general", confidence=0.85, reason="greeting/help", **base)
    if _SESSIONS.search(text):
        return IntentClassification(intent="operations", confidence=0.85, reason="ScentXP session analytics", **base)
    if _POD_ACTION.search(text):
        return IntentClassification(intent="support", confidence=0.9, reason="Pod action request", **base)
    # Pods are TouchMedia stations documented in the knowledge base, not CMS devices (DEV-xxxx): a report
    # about a Pod must not be routed to operations, which only searches the CMS.
    if re.search(_POD, text, re.IGNORECASE) and not device_id:
        return IntentClassification(intent="support", confidence=0.85, reason="Pod (station) report", **base)
    has_device = bool(device_id or (context_device and re.search(r"\b(this|the|my) device\b|\bit\b", text, re.I)))
    if has_device and (_DIAG.search(text) or codes or re.search(r"\b(problem|issue|error|offline|down|slow)\b", text, re.I)):
        return IntentClassification(intent="diagnostics", confidence=0.85, reason="device + problem", **base)
    if _DIAG.search(text) and (has_device or site_id or INCIDENT_RE.search(text)):
        return IntentClassification(intent="diagnostics", confidence=0.75, reason="diagnostic phrasing", **base)
    if codes or _SUPPORT.search(text):
        return IntentClassification(intent="support", confidence=0.8 if codes else 0.7, reason="support phrasing", **base)
    if _OPS.search(text) or device_id or site_id or INCIDENT_RE.search(text):
        return IntentClassification(intent="operations", confidence=0.7, reason="operational data request", **base)
    return IntentClassification(intent="support", confidence=0.4, reason="default to knowledge search", **base)
