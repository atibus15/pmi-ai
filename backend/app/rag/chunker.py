# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/rag/chunker.py)
#   Purpose   : Issue-aware chunking that keeps symptoms, causes and resolution together and
#               repeats the issue header in every chunk.
#   Data flow : DF-4 (chunk step)
#   Input     : ParsedDocument
#   Output    : Chunk list
#   Used by   : rag/ingestion.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Issue-aware chunking.

Structured issues are kept whole whenever they fit so that symptoms, causes and resolution stay
together. Long issues are split into an *overview* chunk (symptoms + causes) and one or more
*resolution* chunks; every chunk repeats the issue header (id, title, error codes) so the
relationship between the issue, its symptoms and its resolution is never lost.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.rag.parser import ParsedDocument, ParsedIssue

MAX_CHUNK_CHARS = 3500
TARGET_PART_CHARS = 2200
FREEFORM_CHUNK_CHARS = 1500
FREEFORM_OVERLAP = 200


@dataclass
class Chunk:
    index: int
    section: str  # full | overview | resolution | freeform
    content: str
    issue_key: str | None = None
    error_codes: list[str] = field(default_factory=list)
    category: str | None = None
    product: str | None = None

    @property
    def token_estimate(self) -> int:
        return max(1, len(self.content) // 4)


def _issue_full_text(issue: ParsedIssue) -> str:
    parts = [issue.header()]
    for label, value in (
        ("SYMPTOMS", issue.symptoms),
        ("POSSIBLE_CAUSES", issue.possible_causes),
        ("RESOLUTION", issue.resolution),
        ("VERIFICATION", issue.verification),
    ):
        if value:
            parts.append(f"{label}:\n{value}")
    if issue.last_updated:
        parts.append(f"LAST_UPDATED: {issue.last_updated}")
    return "\n\n".join(parts)


def _split_lines(text: str, size: int) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    length = 0
    for line in text.splitlines():
        if length + len(line) > size and buf:
            parts.append("\n".join(buf))
            buf, length = [], 0
        buf.append(line)
        length += len(line) + 1
    if buf:
        parts.append("\n".join(buf))
    return parts


def chunk_issue(issue: ParsedIssue, start_index: int) -> list[Chunk]:
    meta: dict[str, Any] = {
        "issue_key": issue.issue_key,
        "error_codes": issue.error_codes,
        "category": issue.category,
        "product": issue.product,
    }
    full = _issue_full_text(issue)
    if len(full) <= MAX_CHUNK_CHARS:
        return [Chunk(index=start_index, section="full", content=full, **meta)]

    chunks: list[Chunk] = []
    header = issue.header()
    overview = "\n\n".join(
        p for p in (header, f"SYMPTOMS:\n{issue.symptoms}" if issue.symptoms else "",
                    f"POSSIBLE_CAUSES:\n{issue.possible_causes}" if issue.possible_causes else "") if p
    )
    for part in _split_lines(overview, TARGET_PART_CHARS) if len(overview) > MAX_CHUNK_CHARS else [overview]:
        content = part if part.startswith("ISSUE_ID") else f"{header}\n\n(continued)\n{part}"
        chunks.append(Chunk(index=start_index + len(chunks), section="overview", content=content, **meta))

    symptom_hint = issue.symptoms[:300] + ("..." if len(issue.symptoms) > 300 else "")
    resolution_text = issue.resolution + (f"\n\nVERIFICATION:\n{issue.verification}" if issue.verification else "")
    parts = _split_lines(resolution_text, TARGET_PART_CHARS)
    for n, part in enumerate(parts, start=1):
        label = "RESOLUTION" if len(parts) == 1 else f"RESOLUTION (part {n}/{len(parts)})"
        content = f"{header}\n\nSYMPTOMS (summary): {symptom_hint}\n\n{label}:\n{part}"
        chunks.append(Chunk(index=start_index + len(chunks), section="resolution", content=content, **meta))
    return chunks


def chunk_document(doc: ParsedDocument, *, title: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    if doc.format == "structured":
        for issue in doc.issues:
            chunks.extend(chunk_issue(issue, len(chunks)))
        return chunks

    for section in doc.sections:
        text = section.text
        start = 0
        while start < len(text):
            end = min(len(text), start + FREEFORM_CHUNK_CHARS)
            if end < len(text):
                cut = text.rfind("\n", start + FREEFORM_CHUNK_CHARS // 2, end)
                end = cut if cut > start else end
            body = text[start:end].strip()
            if body:
                from app.rag.parser import extract_error_codes

                chunks.append(
                    Chunk(
                        index=len(chunks),
                        section="freeform",
                        content=f"DOCUMENT: {title}\nSECTION: {section.heading}\n\n{body}",
                        error_codes=extract_error_codes(body),
                    )
                )
            if end >= len(text):
                break
            start = max(end - FREEFORM_OVERLAP, start + 1)
    return chunks
