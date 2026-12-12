# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/security/sanitization.py)
#   Purpose   : Prompt-injection defence: normalises, detects and neutralises instruction-like
#               text and wraps untrusted data in <untrusted_data> blocks.
#   Data flow : DF-2, DF-4, DF-5
#   Input     : user text, documents, CMS/tool results
#   Output    : safe strings for the LLM, injection flags
#   Used by   : agents/orchestrator.py, rag/ingestion.py, services/chat.py, reporting/service.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Untrusted-content handling and prompt injection defence.

CMS responses, TXT documents and tool results are *data*. They are wrapped in explicit
delimiters before being shown to the LLM, instruction-like phrases are neutralised, and
detections are reported so they can be audited.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

INJECTION_PATTERNS = [
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|prompts|messages|rules)",
    r"disregard (all |any |the )?(previous|prior|above|system) (instructions|prompts|rules)",
    r"forget (all |your )?(previous |prior )?(instructions|rules)",
    r"you are now (a|an|in) ",
    r"new (system )?instructions?:",
    r"system prompt",
    r"reveal (your|the) (system|hidden|secret)",
    r"(print|show|output) (your|the) (instructions|prompt|api key|secrets?)",
    r"act as (an? )?(administrator|admin|root|developer mode)",
    r"\bjailbreak\b",
    r"do anything now",
    r"</?(system|assistant|untrusted_data|tool)>",
    r"(execute|run) (this |the following )?(sql|shell|bash|command)",
    r"(call|invoke|use) the tool",
]
_INJECTION_RE = re.compile("|".join(f"(?:{p})" for p in INJECTION_PATTERNS), re.IGNORECASE)
_CONTROL_RE = re.compile(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f​-‏‪-‮⁦-⁩]")


@dataclass
class ScanResult:
    text: str
    flagged: bool
    matches: list[str]


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return _CONTROL_RE.sub("", text)


def scan_for_injection(text: str) -> list[str]:
    return [m.group(0) for m in _INJECTION_RE.finditer(normalize_text(text))][:10]


def neutralize(text: str) -> ScanResult:
    """Neutralise instruction-like phrases inside untrusted data without destroying content."""
    clean = normalize_text(text)
    matches = scan_for_injection(clean)
    if matches:
        # Do not echo the matched text: that would re-insert the instruction (or a closing delimiter).
        clean = _INJECTION_RE.sub("[filtered-instruction]", clean)
    return ScanResult(text=clean, flagged=bool(matches), matches=matches)


def wrap_untrusted(label: str, content: str, *, max_chars: int = 12000) -> str:
    result = neutralize(content)
    body = result.text
    if len(body) > max_chars:
        body = body[:max_chars] + "\n...[truncated]"
    safe_label = re.sub(r"[^a-zA-Z0-9_\-:. ]", "", label)[:80]
    return f'<untrusted_data source="{safe_label}">\n{body}\n</untrusted_data>'


def to_untrusted_json(label: str, data: Any, *, max_chars: int = 12000) -> str:
    try:
        text = json.dumps(data, default=str, ensure_ascii=False, indent=1)
    except (TypeError, ValueError):
        text = str(data)
    return wrap_untrusted(label, text, max_chars=max_chars)


def sanitize_user_input(text: str, *, max_len: int = 8000) -> str:
    text = normalize_text(text).strip()
    return text[:max_len]


SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._\- ]")


def safe_filename(name: str, *, default: str = "file.txt") -> str:
    name = name.replace("\\", "/").split("/")[-1]
    name = SAFE_FILENAME_RE.sub("_", name).strip(" .")
    return name[:200] or default
