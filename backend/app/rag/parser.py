# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/rag/parser.py)
#   Purpose   : Parses support TXT files: structured ISSUE_ID/TITLE/... sections or free-form
#               headings; extracts error codes.
#   Data flow : DF-4 (parse step)
#   Input     : TXT text
#   Output    : ParsedDocument (issues / sections)
#   Used by   : rag/ingestion.py, agents/intents.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""TXT support-document parsing.

Two formats are supported:

* **Structured** - one or more issues using ``KEY: value`` sections (ISSUE_ID, TITLE, CATEGORY, PRODUCT,
  ERROR_CODE, SYMPTOMS, POSSIBLE_CAUSES, RESOLUTION, VERIFICATION, LAST_UPDATED). Values may span
  multiple lines. Issues are separated by a new ``ISSUE_ID:`` line (optionally preceded by ``---``).
* **Free-form** - arbitrary text, split into sections by headings (Markdown ``#``, ALL-CAPS lines or
  underlined lines).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

STRUCTURED_KEYS = (
    "ISSUE_ID",
    "TITLE",
    "CATEGORY",
    "PRODUCT",
    "ERROR_CODE",
    "SYMPTOMS",
    "POSSIBLE_CAUSES",
    "RESOLUTION",
    "VERIFICATION",
    "LAST_UPDATED",
)
_KEY_RE = re.compile(r"^\s*(" + "|".join(STRUCTURED_KEYS) + r")\s*:\s?(.*)$", re.IGNORECASE)
_SEPARATOR_RE = re.compile(r"^\s*(-{3,}|={3,}|\*{3,})\s*$")
ERROR_CODE_RE = re.compile(
    os.environ.get("ERROR_CODE_PATTERN", r"\b(?:[A-Z]{1,5}-?\d{3,6}|0x[0-9A-Fa-f]{4,8})\b")
)
# Identifier prefixes that look like codes but are not error codes (ids, standards, product models).
_NON_ERROR_PREFIXES = tuple(
    p.strip().upper()
    for p in os.environ.get(
        "ERROR_CODE_EXCLUDED_PREFIXES",
        "KB,SITE,DEV,INC,ISSUE,SN,RFC,ISO,TLS,UTF,HTTP,DCX,PMX,NGW,SCU,KSK,PSU,FAN,SSD,NTP,PKI",
    ).split(",")
    if p.strip()
)


@dataclass
class ParsedIssue:
    issue_key: str
    title: str = ""
    category: str | None = None
    product: str | None = None
    error_codes: list[str] = field(default_factory=list)
    symptoms: str = ""
    possible_causes: str = ""
    resolution: str = ""
    verification: str = ""
    last_updated: str | None = None

    def header(self) -> str:
        parts = [f"ISSUE_ID: {self.issue_key}", f"TITLE: {self.title}"]
        if self.category:
            parts.append(f"CATEGORY: {self.category}")
        if self.product:
            parts.append(f"PRODUCT: {self.product}")
        if self.error_codes:
            parts.append(f"ERROR_CODE: {', '.join(self.error_codes)}")
        return "\n".join(parts)


@dataclass
class ParsedSection:
    heading: str
    text: str
    error_codes: list[str] = field(default_factory=list)


@dataclass
class ParsedDocument:
    format: str  # structured | freeform
    title: str
    issues: list[ParsedIssue] = field(default_factory=list)
    sections: list[ParsedSection] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def extract_error_codes(text: str) -> list[str]:
    seen: list[str] = []
    for match in ERROR_CODE_RE.findall(text or ""):
        code = match.upper() if not match.lower().startswith("0x") else match.lower()
        prefix = re.split(r"[-\d]", code, maxsplit=1)[0]
        if prefix in _NON_ERROR_PREFIXES:
            continue
        if code not in seen:
            seen.append(code)
    return seen


_NO_CODE = {"N/A", "NA", "NONE", "-", "", "NOT APPLICABLE"}


def _split_codes(value: str) -> list[str]:
    if value.strip().upper() in _NO_CODE:
        return []
    codes = [c.strip().upper() for c in re.split(r"[,;\s]+", value) if c.strip()]
    return [c for c in codes if c not in _NO_CODE]


def is_structured(text: str) -> bool:
    keys = {m.group(1).upper() for line in text.splitlines() if (m := _KEY_RE.match(line))}
    return "ISSUE_ID" in keys and len(keys & {"SYMPTOMS", "RESOLUTION", "TITLE"}) >= 2


def _clean(value: str) -> str:
    lines = [ln.rstrip() for ln in value.strip("\n").splitlines()]
    # Drop common indentation while preserving list structure.
    return "\n".join(lines).strip()


def parse_structured(text: str, *, filename: str = "") -> ParsedDocument:
    doc = ParsedDocument(format="structured", title=filename)
    current: dict[str, list[str]] | None = None
    current_key: str | None = None
    raw_issues: list[dict[str, list[str]]] = []

    for line in text.splitlines():
        if _SEPARATOR_RE.match(line):
            current_key = None
            continue
        m = _KEY_RE.match(line)
        if m:
            key = m.group(1).upper()
            if key == "ISSUE_ID" or current is None:
                current = {}
                raw_issues.append(current)
            current_key = key
            current.setdefault(key, []).append(m.group(2))
        elif current is not None and current_key is not None:
            current[current_key].append(line)

    for idx, raw in enumerate(raw_issues, start=1):
        values = {k: _clean("\n".join(v)) for k, v in raw.items()}
        key = values.get("ISSUE_ID") or f"{filename or 'DOC'}#{idx}"
        codes = _split_codes(values.get("ERROR_CODE", ""))
        body = " ".join(values.get(k, "") for k in ("SYMPTOMS", "POSSIBLE_CAUSES", "RESOLUTION"))
        for extra in extract_error_codes(body):
            if extra not in codes:
                codes.append(extra)
        issue = ParsedIssue(
            issue_key=key[:64],
            title=values.get("TITLE", "")[:500],
            category=(values.get("CATEGORY") or None),
            product=(values.get("PRODUCT") or None),
            error_codes=codes,
            symptoms=values.get("SYMPTOMS", ""),
            possible_causes=values.get("POSSIBLE_CAUSES", ""),
            resolution=values.get("RESOLUTION", ""),
            verification=values.get("VERIFICATION", ""),
            last_updated=values.get("LAST_UPDATED") or None,
        )
        if not issue.resolution:
            doc.warnings.append(f"{issue.issue_key}: no RESOLUTION section")
        doc.issues.append(issue)
    if doc.issues and not doc.title:
        doc.title = doc.issues[0].title
    return doc


_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+)$")


def _is_caps_heading(line: str) -> bool:
    s = line.strip()
    return 3 <= len(s) <= 80 and s.upper() == s and any(c.isalpha() for c in s) and not s.endswith(".")


def parse_freeform(text: str, *, filename: str = "") -> ParsedDocument:
    lines = text.splitlines()
    sections: list[ParsedSection] = []
    heading = filename or "Document"
    buf: list[str] = []

    def flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            sections.append(ParsedSection(heading=heading, text=body, error_codes=extract_error_codes(body)))

    i = 0
    while i < len(lines):
        line = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        md = _MD_HEADING.match(line)
        underline = bool(line.strip()) and re.fullmatch(r"\s*(=+|-+)\s*", nxt or "") is not None and len(nxt.strip()) >= 3
        if md or underline or _is_caps_heading(line):
            flush()
            buf = []
            heading = (md.group(1) if md else line).strip()[:200]
            i += 2 if underline else 1
            continue
        buf.append(line)
        i += 1
    flush()
    title = sections[0].heading if sections and sections[0].heading != (filename or "Document") else filename
    return ParsedDocument(format="freeform", title=title or filename, sections=sections)


def parse_document(text: str, *, filename: str = "") -> ParsedDocument:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if is_structured(text):
        return parse_structured(text, filename=filename)
    return parse_freeform(text, filename=filename)
