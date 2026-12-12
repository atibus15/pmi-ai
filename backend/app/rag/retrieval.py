# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/rag/retrieval.py)
#   Purpose   : Hybrid retrieval: vector (HNSW) + full-text + exact error code, metadata filters,
#               reciprocal rank fusion, optional rerank, relevance gate, retrieval logs.
#   Data flow : DF-5
#   Input     : query, filters
#   Output    : ranked RetrievedChunk list with relevance verdicts
#   Used by   : agents/tools.py, api/v1/knowledge.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Hybrid retrieval: vector + full-text + exact error code, metadata filters, RRF and optional reranking."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger, request_id_var
from app.core.metrics import RAG_QUERIES
from app.models import RetrievalLog
from app.rag.embeddings import aembed_query, ensure_active_embedding_model
from app.rag.parser import extract_error_codes

log = get_logger(__name__)
_WORD_RE = re.compile(r"[A-Za-z0-9]{2,}")
_STOP = {
    "the", "and", "for", "with", "what", "how", "why", "does", "are", "is", "to", "of", "in", "on", "my", "a",
    "an", "it", "do", "can", "i", "we", "you", "this", "that", "there", "from", "be", "me", "please", "show",
}
# Words too generic to establish that a document is about the user's problem.
_GENERIC = _STOP | {
    "fix", "fixing", "error", "errors", "issue", "issues", "problem", "problems", "resolve", "resolution", "solve",
    "device", "devices", "help", "troubleshoot", "troubleshooting", "code", "failing", "failure", "fails", "not",
    "working", "keeps", "get", "got", "steps", "procedure", "documented", "documentation", "known", "about", "tell",
    "explain", "mean", "means", "happens", "happening", "when", "should", "need", "our", "your", "after", "before",
}
# Minimum cosine similarity for a chunk to count as relevant on embeddings alone (per provider).
SIMILARITY_THRESHOLDS = {"sentence_transformers": 0.55, "hash": 0.60}


def _content_terms(query: str) -> list[str]:
    return list(dict.fromkeys(w.lower() for w in _WORD_RE.findall(query) if w.lower() not in _GENERIC and not w.isdigit()))


def assess_relevance(chunk: RetrievedChunk, query: str, query_codes: list[str], provider: str) -> None:
    """Decide whether a chunk may be cited as documentation for this query.

    Hybrid search always returns *some* nearest neighbours; this gate prevents an unrelated document
    from being presented as a documented resolution.
    """
    terms = [t for t in _content_terms(query) if t.upper() not in query_codes and t.lower() not in {c.lower() for c in query_codes}]
    text = chunk.content.lower()
    hits = sum(1 for t in terms if t in text or (len(t) > 5 and t[:-2] in text))
    chunk.coverage = hits / len(terms) if terms else 0.0
    configured = get_settings().rag_min_similarity
    threshold = configured if configured is not None else SIMILARITY_THRESHOLDS.get(provider, 0.5)
    if query_codes:
        if set(query_codes) & set(chunk.error_codes):
            chunk.relevant, chunk.relevance_reason = True, "error_code"
        elif chunk.coverage >= 0.6 and len(terms) >= 2:
            chunk.relevant, chunk.relevance_reason = True, "keywords"
        return
    if terms and chunk.coverage >= 0.5 and (hits >= 2 or len(terms) == 1):
        chunk.relevant, chunk.relevance_reason = True, "keywords"
    elif chunk.similarity is not None and chunk.similarity >= threshold:
        chunk.relevant, chunk.relevance_reason = True, "semantic"


@dataclass
class RetrievalFilters:
    categories: list[str] | None = None
    products: list[str] | None = None
    error_codes: list[str] | None = None
    document_ids: list[uuid.UUID] | None = None


@dataclass
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    filename: str
    version: int
    issue_key: str | None
    issue_title: str | None
    section: str
    content: str
    error_codes: list[str]
    category: str | None
    product: str | None
    score: float = 0.0
    signals: dict[str, int] = field(default_factory=dict)  # retriever -> rank
    rerank_score: float | None = None
    similarity: float | None = None
    coverage: float = 0.0
    relevant: bool = False
    relevance_reason: str = ""

    def citation(self) -> dict[str, Any]:
        return {
            "chunk_id": str(self.chunk_id),
            "document_id": str(self.document_id),
            "document_title": self.document_title,
            "filename": self.filename,
            "version": self.version,
            "issue_key": self.issue_key,
            "issue_title": self.issue_title,
            "section": self.section,
            "score": round(self.score, 5),
        }


def _fts_query(query: str) -> str | None:
    words = [w.lower() for w in _WORD_RE.findall(query) if w.lower() not in _STOP]
    words = list(dict.fromkeys(words))[:24]
    return " | ".join(words) if words else None


def _filter_sql(filters: RetrievalFilters, params: dict[str, Any]) -> str:
    clauses = ["c.is_current = true"]
    if filters.categories:
        clauses.append("c.category = ANY(:f_categories)")
        params["f_categories"] = filters.categories
    if filters.products:
        clauses.append("c.product = ANY(:f_products)")
        params["f_products"] = filters.products
    if filters.error_codes:
        clauses.append("c.error_codes && CAST(:f_codes AS varchar[])")
        params["f_codes"] = filters.error_codes
    if filters.document_ids:
        clauses.append("c.document_id = ANY(:f_docs)")
        params["f_docs"] = filters.document_ids
    return " AND ".join(clauses)


_SELECT = """
SELECT c.id, c.document_id, d.title AS document_title, d.filename, v.version, i.issue_key, i.title AS issue_title,
       c.section, c.content, c.error_codes, c.category, c.product
FROM knowledge_chunks c
JOIN knowledge_documents d ON d.id = c.document_id AND d.deleted_at IS NULL
JOIN knowledge_document_versions v ON v.id = c.version_id
LEFT JOIN knowledge_issues i ON i.id = c.issue_id
"""


def _row_to_chunk(row: Any) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=row.id,
        document_id=row.document_id,
        document_title=row.document_title,
        filename=row.filename,
        version=row.version,
        issue_key=row.issue_key,
        issue_title=row.issue_title,
        section=row.section,
        content=row.content,
        error_codes=list(row.error_codes or []),
        category=row.category,
        product=row.product,
    )


class HybridRetriever:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.settings = get_settings()

    async def _vector(self, qvec: list[float], model_id: uuid.UUID, dim: int, filters: RetrievalFilters, k: int) -> list[RetrievedChunk]:
        params: dict[str, Any] = {"q": "[" + ",".join(f"{x:.7f}" for x in qvec) + "]", "mid": model_id, "dim": dim, "k": k}
        where = _filter_sql(filters, params)
        # dim is an int from the DB model row (never user input); it must be inlined for the cast/index match.
        d = int(dim)
        sql = (
            _SELECT.replace("SELECT ", f"SELECT 1 - (e.embedding::vector({d}) <=> CAST(:q AS vector({d}))) AS similarity, ", 1)
            + f"JOIN knowledge_chunk_embeddings e ON e.chunk_id = c.id "
            f"WHERE e.embedding_model_id = :mid AND e.dimension = {d} AND {where} "
            f"ORDER BY e.embedding::vector({d}) <=> CAST(:q AS vector({d})) LIMIT :k"
        )
        rows = (await self.db.execute(text(sql), params)).all()
        out = []
        for r in rows:
            chunk = _row_to_chunk(r)
            chunk.similarity = float(r.similarity)
            out.append(chunk)
        return out

    async def _fulltext(self, query: str, filters: RetrievalFilters, k: int) -> list[RetrievedChunk]:
        tsq = _fts_query(query)
        if not tsq:
            return []
        params: dict[str, Any] = {"tsq": tsq, "k": k}
        where = _filter_sql(filters, params)
        sql = (
            _SELECT
            + f"WHERE {where} AND c.search_vector @@ to_tsquery('english', :tsq) "
            "ORDER BY ts_rank_cd(c.search_vector, to_tsquery('english', :tsq)) DESC LIMIT :k"
        )
        rows = (await self.db.execute(text(sql), params)).all()
        return [_row_to_chunk(r) for r in rows]

    async def _error_codes(self, codes: list[str], filters: RetrievalFilters, k: int) -> list[RetrievedChunk]:
        if not codes:
            return []
        params: dict[str, Any] = {"codes": codes, "k": k}
        where = _filter_sql(filters, params)
        sql = (
            _SELECT
            + f"WHERE {where} AND c.error_codes && CAST(:codes AS varchar[]) "
            "ORDER BY CASE c.section WHEN 'full' THEN 0 WHEN 'resolution' THEN 1 ELSE 2 END, c.chunk_index LIMIT :k"
        )
        rows = (await self.db.execute(text(sql), params)).all()
        return [_row_to_chunk(r) for r in rows]

    async def search(
        self,
        query: str,
        *,
        filters: RetrievalFilters | None = None,
        top_k: int | None = None,
        user_id: uuid.UUID | None = None,
        log_query: bool = True,
        relevant_only: bool = False,
    ) -> list[RetrievedChunk]:
        """Hybrid search. Every result carries a relevance verdict; ``relevant_only`` drops the rest
        (used when results become citations)."""
        started = time.perf_counter()
        filters = filters or RetrievalFilters()
        top_k = top_k or self.settings.rag_top_k
        cand_k = max(self.settings.rag_candidate_k, top_k)
        model = await ensure_active_embedding_model(self.db)
        codes = extract_error_codes(query)

        qvec = await aembed_query(query)
        vector_hits = await self._vector(qvec, model.id, model.dimension, filters, cand_k)
        fts_hits = await self._fulltext(query, filters, cand_k)
        code_hits = await self._error_codes(codes, filters, cand_k)

        fused: dict[uuid.UUID, RetrievedChunk] = {}
        weights = {"vector": 1.0, "fulltext": 1.0, "error_code": 2.0}
        k = self.settings.rag_rrf_k
        for name, hits in (("vector", vector_hits), ("fulltext", fts_hits), ("error_code", code_hits)):
            for rank, hit in enumerate(hits, start=1):
                entry = fused.setdefault(hit.chunk_id, hit)
                entry.signals[name] = rank
                entry.score += weights[name] / (k + rank)

        ranked = sorted(fused.values(), key=lambda c: c.score, reverse=True)
        if self.settings.reranker_enabled and ranked:
            ranked = await _rerank(query, ranked[: cand_k])
        for r in ranked:
            assess_relevance(r, query, codes, self.settings.embedding_provider)
        if relevant_only:
            ranked = [r for r in ranked if r.relevant]
        results = [r for r in ranked if r.score >= self.settings.rag_min_score][:top_k]

        RAG_QUERIES.labels(mode="hybrid").inc()
        latency = (time.perf_counter() - started) * 1000
        if log_query:
            self.db.add(
                RetrievalLog(
                    user_id=user_id,
                    request_id=request_id_var.get(),
                    query=query[:2000],
                    filters={k2: v for k2, v in asdict(filters).items() if v and k2 != "document_ids"},
                    embedding_model_id=model.id,
                    results=[{**r.citation(), "signals": r.signals, "relevant": r.relevant,
                              "similarity": r.similarity, "coverage": round(r.coverage, 3)} for r in results],
                    latency_ms=latency,
                )
            )
        log.info("rag_search", hits=len(results), codes=codes, latency_ms=round(latency, 1))
        return results


@lru_cache
def _cross_encoder() -> Any:
    from sentence_transformers import CrossEncoder

    s = get_settings()
    return CrossEncoder(s.reranker_model, device=s.embedding_device, cache_folder=s.model_cache_dir)


async def _rerank(query: str, chunks: list[RetrievedChunk]) -> list[RetrievedChunk]:
    try:
        model = _cross_encoder()
        scores = await asyncio.to_thread(model.predict, [(query, c.content) for c in chunks])
    except Exception as exc:  # reranking is optional - keep fused order on failure
        log.warning("rerank_failed", error=str(exc))
        return chunks
    for c, s in zip(chunks, scores, strict=True):
        c.rerank_score = float(s)
    return sorted(chunks, key=lambda c: c.rerank_score or 0.0, reverse=True)
