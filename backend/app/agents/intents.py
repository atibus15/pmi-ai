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
_GENERAL = re.compile(r"^\s*(hi|hello|hey|thanks|thank you|good (morning|afternoon|evening)|help|what can you do)\b", re.IGNORECASE)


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
