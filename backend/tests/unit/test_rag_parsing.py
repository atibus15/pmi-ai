# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/unit/test_rag_parsing.py)
#   Purpose   : Verifies TXT parsing, error-code extraction, issue-aware chunking and hash
#               embeddings.
#   Data flow : tests for DF-4
#   Input     : sample texts
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import math

from app.rag.chunker import MAX_CHUNK_CHARS, chunk_document, chunk_issue
from app.rag.embeddings import HashEmbeddingProvider
from app.rag.parser import ParsedIssue, extract_error_codes, is_structured, parse_document
from tests.conftest import KNOWLEDGE_DIR

STRUCTURED = """ISSUE_ID: KB-9001
TITLE: Widget overheats (E-9001)
CATEGORY: hardware
PRODUCT: Widget 3000
ERROR_CODE: E-9001, E-9002
SYMPTOMS:
- Device gets hot
- Fan noise
POSSIBLE_CAUSES:
Blocked vents.
RESOLUTION:
1. Clean the vents.
2. Replace the fan.
VERIFICATION:
Temperature below 60 C.
LAST_UPDATED: 2026-01-01
---
ISSUE_ID: KB-9002
TITLE: Second issue
SYMPTOMS: Something odd
RESOLUTION: Restart the service.
"""


def test_structured_detection_and_fields() -> None:
    assert is_structured(STRUCTURED)
    doc = parse_document(STRUCTURED, filename="x.txt")
    assert doc.format == "structured"
    assert [i.issue_key for i in doc.issues] == ["KB-9001", "KB-9002"]
    first = doc.issues[0]
    assert first.error_codes == ["E-9001", "E-9002"]
    assert first.category == "hardware" and first.product == "Widget 3000"
    assert "Clean the vents" in first.resolution and "Replace the fan" in first.resolution
    assert first.verification.startswith("Temperature")
    assert first.last_updated == "2026-01-01"


def test_na_error_code_and_missing_resolution_warning() -> None:
    doc = parse_document("ISSUE_ID: KB-1\nTITLE: t\nERROR_CODE: N/A\nSYMPTOMS: s\nPOSSIBLE_CAUSES: c\n", filename="f.txt")
    assert doc.issues[0].error_codes == []
    assert any("RESOLUTION" in w for w in doc.warnings)


def test_freeform_sections() -> None:
    text = "# Guide\n\nIntro text.\n\n## Escalation\nCall level 2 for E-5555 faults.\n\nSAFETY\nDo not open."
    doc = parse_document(text, filename="guide.txt")
    assert doc.format == "freeform"
    headings = [s.heading for s in doc.sections]
    assert "Escalation" in headings and "SAFETY" in headings
    esc = next(s for s in doc.sections if s.heading == "Escalation")
    assert esc.error_codes == ["E-5555"]


def test_error_code_extraction_excludes_identifiers() -> None:
    codes = extract_error_codes("Device DEV-0006 at SITE-01 raised E-1042 and 0x80070005; see KB-1042 and model DCX-220")
    assert codes == ["E-1042", "0x80070005"]


def test_issue_aware_chunking_keeps_issue_together() -> None:
    doc = parse_document(STRUCTURED, filename="x.txt")
    chunks = chunk_document(doc, title="x")
    assert len(chunks) == 2
    assert all(c.section == "full" for c in chunks)
    assert "SYMPTOMS" in chunks[0].content and "RESOLUTION" in chunks[0].content
    assert chunks[0].error_codes == ["E-9001", "E-9002"]


def test_long_issue_split_repeats_header() -> None:
    issue = ParsedIssue(issue_key="KB-LONG", title="Long", error_codes=["E-7777"], symptoms="symptom " * 200,
                        possible_causes="cause " * 200, resolution="\n".join(f"{i}. step {'x' * 80}" for i in range(80)))
    chunks = chunk_issue(issue, 0)
    assert len(chunks) >= 3
    assert {c.section for c in chunks} == {"overview", "resolution"}
    for c in chunks:
        assert c.content.startswith("ISSUE_ID: KB-LONG")
        assert "E-7777" in c.content
        assert len(c.content) <= MAX_CHUNK_CHARS + 800
    assert all("SYMPTOMS (summary)" in c.content for c in chunks if c.section == "resolution")


def test_sample_knowledge_files_parse() -> None:
    files = sorted(KNOWLEDGE_DIR.glob("*.txt"))
    assert len(files) >= 5
    keys = []
    for f in files:
        doc = parse_document(f.read_text(encoding="utf-8"), filename=f.name)
        keys += [i.issue_key for i in doc.issues]
    assert {"KB-1042", "KB-2001", "KB-3107", "KB-4410", "KB-5002", "KB-6100", "KB-7203"} <= set(keys)


def test_hash_embeddings_deterministic_and_normalized() -> None:
    p = HashEmbeddingProvider(dimension=256)
    a, b = p.embed_query("display controller timeout"), p.embed_query("display controller timeout")
    assert a == b
    assert math.isclose(sum(x * x for x in a), 1.0, rel_tol=1e-6)
    related = p.embed_query("controller timeout on display")
    unrelated = p.embed_query("invoice payment overdue")
    dot = lambda x, y: sum(i * j for i, j in zip(x, y, strict=True))  # noqa: E731
    assert dot(a, related) > dot(a, unrelated)
