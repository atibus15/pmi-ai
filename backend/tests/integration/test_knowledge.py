# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/integration/test_knowledge.py)
#   Purpose   : Verifies upload, indexing, hybrid search, relevance gate, versioning, duplicates,
#               deletion and upload validation.
#   Data flow : tests for DF-4, DF-5
#   Input     : knowledge/samples
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import pytest

from tests.conftest import auth

pytestmark = pytest.mark.integration


async def test_upload_index_and_hybrid_search(app_client, tokens, indexed_samples) -> None:
    statuses = {r["filename"]: r["status"] for r in indexed_samples["results"]}
    assert set(statuses.values()) <= {"created", "new_version", "duplicate"}
    docs = (await app_client.get("/api/v1/knowledge/documents", headers=auth(tokens["admin"]))).json()
    indexed = [d for d in docs if d["status"] == "indexed"]
    assert len(indexed) >= 5 and all(d["chunks"] > 0 for d in indexed)

    # Exact error-code match ranks the documented issue first.
    res = (await app_client.post("/api/v1/knowledge/search", json={"query": "E-1042 screen frozen"},
                                 headers=auth(tokens["viewer"]))).json()["results"]
    assert res[0]["issue_key"] == "KB-1042"
    assert "error_code" in res[0]["signals"] and "vector" in res[0]["signals"]
    assert res[0]["relevant"] and res[0]["relevance_reason"] == "error_code"

    # Natural language, no code: hybrid retrieval still finds the right issue.
    res = (await app_client.post("/api/v1/knowledge/search", json={"query": "kiosk overheating fan ventilation"},
                                 headers=auth(tokens["viewer"]))).json()["results"]
    assert res[0]["issue_key"] == "KB-4410"

    # Relevance gate: nearest neighbours of an undocumented problem are never marked citable.
    res = (await app_client.post("/api/v1/knowledge/search", json={"query": "How do I fix error ZZ-4242 on the coffee machine?"},
                                 headers=auth(tokens["viewer"]))).json()["results"]
    assert res and not any(r["relevant"] for r in res)
    res = (await app_client.post("/api/v1/knowledge/search", json={"query": "What are the escalation levels?"},
                                 headers=auth(tokens["viewer"]))).json()["results"]
    assert res[0]["relevant"] and "Escalation" in res[0]["content"]

    # Metadata filtering.
    res = (await app_client.post("/api/v1/knowledge/search", json={"query": "offline", "categories": ["network"]},
                                 headers=auth(tokens["viewer"]))).json()["results"]
    assert res and all(r["category"] == "network" for r in res)


async def test_duplicate_detection_and_versioning(app_client, tokens, indexed_samples) -> None:
    content = b"ISSUE_ID: KB-T1\nTITLE: Test issue\nERROR_CODE: E-9911\nSYMPTOMS: s\nRESOLUTION: Version one steps.\n"
    files = {"files": ("versioned.txt", content, "text/plain")}
    r1 = (await app_client.post("/api/v1/knowledge/documents", files=files, headers=auth(tokens["admin"]))).json()
    assert r1["results"][0]["status"] == "created"
    await app_client.drain()
    r2 = (await app_client.post("/api/v1/knowledge/documents", files=files, headers=auth(tokens["admin"]))).json()
    assert r2["results"][0]["status"] == "duplicate"

    v2 = content.replace(b"Version one steps.", b"Version two steps.")
    r3 = (await app_client.post("/api/v1/knowledge/documents", files={"files": ("versioned.txt", v2, "text/plain")},
                                headers=auth(tokens["admin"]))).json()
    assert r3["results"][0]["status"] == "new_version" and r3["results"][0]["version"] == 2
    await app_client.drain()
    res = (await app_client.post("/api/v1/knowledge/search", json={"query": "E-9911"}, headers=auth(tokens["admin"]))).json()
    contents = [r["content"] for r in res["results"] if r["issue_key"] == "KB-T1"]
    assert contents and all("Version two" in c for c in contents)  # only the current version is searchable

    doc_id = r3["results"][0]["document_id"]
    detail = (await app_client.get(f"/api/v1/knowledge/documents/{doc_id}", headers=auth(tokens["admin"]))).json()
    assert [v["version"] for v in detail["versions"]] == [2, 1] and detail["versions"][0]["is_current"]

    assert (await app_client.delete(f"/api/v1/knowledge/documents/{doc_id}", headers=auth(tokens["admin"]))).status_code == 204
    res = (await app_client.post("/api/v1/knowledge/search", json={"query": "E-9911"}, headers=auth(tokens["admin"]))).json()
    assert not [r for r in res["results"] if r["issue_key"] == "KB-T1"]


async def test_upload_validation_and_permissions(app_client, tokens, database) -> None:
    bad = await app_client.post("/api/v1/knowledge/documents", files={"files": ("x.exe", b"MZ\x00\x00", "application/octet-stream")},
                                headers=auth(tokens["admin"]))
    assert bad.json()["results"][0]["status"] == "rejected"
    binary = await app_client.post("/api/v1/knowledge/documents", files={"files": ("x.txt", b"abc\x00def", "text/plain")},
                                   headers=auth(tokens["admin"]))
    assert binary.json()["results"][0]["status"] == "rejected"
    denied = await app_client.post("/api/v1/knowledge/documents", files={"files": ("y.txt", b"hello", "text/plain")},
                                   headers=auth(tokens["viewer"]))
    assert denied.status_code == 403
