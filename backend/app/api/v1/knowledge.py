# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/v1/knowledge.py)
#   Purpose   : Knowledge endpoints: multi-file TXT upload, document list/detail, reindex, delete,
#               retrieval testing, issue lookup.
#   Data flow : DF-4, DF-5
#   Input     : multipart files, search queries
#   Output    : upload results, documents, search results with relevance
#   Used by   : admin Knowledge page
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import DB, require
from app.core.config import get_settings
from app.core.errors import AppError, NotFoundError
from app.core.logging import get_logger
from app.core.storage import get_storage
from app.models import KnowledgeChunk, KnowledgeDocument, KnowledgeDocumentVersion, KnowledgeIssue
from app.rag.ingestion import delete_document, register_upload
from app.rag.retrieval import HybridRetriever, RetrievalFilters
from app.security.permissions import P, Principal
from app.services.audit import audit

router = APIRouter(prefix="/knowledge", tags=["knowledge"])
log = get_logger(__name__)
Reader = Annotated[Principal, Depends(require(P.KNOWLEDGE_READ))]
Manager = Annotated[Principal, Depends(require(P.KNOWLEDGE_MANAGE))]


def _enqueue_index(version_id: uuid.UUID) -> bool:
    try:
        from app.workers.tasks import index_document_task

        index_document_task.apply_async(args=[str(version_id)], queue="indexing")
        return True
    except Exception as exc:
        log.error("index_enqueue_failed", error=str(exc))
        return False


def _doc_out(d: KnowledgeDocument, chunks: int = 0, issues: int = 0, version: int | None = None) -> dict[str, Any]:
    return {
        "id": str(d.id), "title": d.title, "filename": d.filename, "status": d.status, "error": d.error,
        "category": d.category, "product": d.product, "tags": d.tags, "current_version": version,
        "chunks": chunks, "issues": issues, "created_at": d.created_at, "updated_at": d.updated_at,
    }


@router.post("/documents", status_code=202)
async def upload_documents(
    db: DB,
    principal: Manager,
    files: Annotated[list[UploadFile], File(description="One or more .txt support documents")],
    category: Annotated[str | None, Form(max_length=128)] = None,
    product: Annotated[str | None, Form(max_length=128)] = None,
) -> dict[str, Any]:
    s = get_settings()
    if len(files) > s.max_upload_files:
        raise AppError(f"At most {s.max_upload_files} files per upload")
    storage = get_storage()
    results = []
    to_index: list[uuid.UUID] = []
    for f in files:
        data = await f.read(s.max_upload_bytes + 1)
        outcome = await register_upload(db, filename=f.filename or "upload.txt", data=data,
                                        uploaded_by=principal.user_id, category=category, product=product)
        if outcome.status in {"created", "new_version"} and outcome.version_id:
            version = await db.get(KnowledgeDocumentVersion, outcome.version_id)
            if version and version.storage_key:
                try:
                    await storage.aput_bytes(s.s3_bucket_documents, version.storage_key, data, "text/plain; charset=utf-8")
                except Exception as exc:
                    log.warning("document_archive_failed", error=str(exc))
            to_index.append(outcome.version_id)
        results.append(outcome.__dict__ | {"document_id": str(outcome.document_id) if outcome.document_id else None,
                                           "version_id": str(outcome.version_id) if outcome.version_id else None})
        await audit(db, action="knowledge.upload", resource_type="knowledge_document", resource_id=outcome.document_id,
                    actor_id=principal.user_id, outcome="success" if outcome.status != "rejected" else "rejected",
                    details={"filename": outcome.filename, "status": outcome.status, "message": outcome.message})
    await db.commit()
    queued = [str(v) for v in to_index if _enqueue_index(v)]
    return {"results": results, "queued_for_indexing": queued}


@router.get("/documents")
async def list_documents(
    db: DB, _: Reader, status: str | None = None, q: str | None = Query(None, max_length=100)
) -> list[dict[str, Any]]:
    chunk_counts = (
        select(KnowledgeChunk.document_id, func.count().label("n"))
        .where(KnowledgeChunk.is_current.is_(True)).group_by(KnowledgeChunk.document_id).subquery()
    )
    issue_counts = (
        select(KnowledgeIssue.document_id, func.count().label("n"))
        .where(KnowledgeIssue.is_current.is_(True)).group_by(KnowledgeIssue.document_id).subquery()
    )
    stmt = (
        select(KnowledgeDocument, chunk_counts.c.n, issue_counts.c.n, KnowledgeDocumentVersion.version)
        .outerjoin(chunk_counts, chunk_counts.c.document_id == KnowledgeDocument.id)
        .outerjoin(issue_counts, issue_counts.c.document_id == KnowledgeDocument.id)
        .outerjoin(KnowledgeDocumentVersion, KnowledgeDocumentVersion.id == KnowledgeDocument.current_version_id)
        .where(KnowledgeDocument.deleted_at.is_(None))
    )
    if status:
        stmt = stmt.where(KnowledgeDocument.status == status)
    if q:
        safe = q.replace("%", "").replace("_", "")
        stmt = stmt.where(KnowledgeDocument.filename.ilike(f"%{safe}%") | KnowledgeDocument.title.ilike(f"%{safe}%"))
    rows = (await db.execute(stmt.order_by(KnowledgeDocument.updated_at.desc()))).all()
    return [_doc_out(d, c or 0, i or 0, v) for d, c, i, v in rows]


@router.get("/documents/{document_id}")
async def get_document(document_id: uuid.UUID, db: DB, _: Reader) -> dict[str, Any]:
    doc = await db.get(KnowledgeDocument, document_id)
    if doc is None or doc.deleted_at is not None:
        raise NotFoundError("Document not found")
    versions = (await db.execute(select(KnowledgeDocumentVersion).where(KnowledgeDocumentVersion.document_id == doc.id)
                                 .order_by(KnowledgeDocumentVersion.version.desc()))).scalars().all()
    issues = (await db.execute(select(KnowledgeIssue).where(KnowledgeIssue.document_id == doc.id, KnowledgeIssue.is_current.is_(True))
                               .order_by(KnowledgeIssue.issue_key))).scalars().all()
    chunks = (await db.execute(select(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id, KnowledgeChunk.is_current.is_(True))
                               .order_by(KnowledgeChunk.chunk_index))).scalars().all()
    current = next((v for v in versions if v.id == doc.current_version_id), None)
    return {
        **_doc_out(doc, len(chunks), len(issues), current.version if current else None),
        "versions": [{"id": str(v.id), "version": v.version, "content_hash": v.content_hash, "size_bytes": v.size_bytes,
                      "parse_format": v.parse_format, "created_at": v.created_at, "meta": v.meta,
                      "is_current": v.id == doc.current_version_id} for v in versions],
        "issues": [{"issue_key": i.issue_key, "title": i.title, "category": i.category, "product": i.product,
                    "error_codes": i.error_codes, "last_updated": i.last_updated} for i in issues],
        "chunks": [{"id": str(c.id), "index": c.chunk_index, "section": c.section, "tokens": c.token_count,
                    "error_codes": c.error_codes, "preview": c.content[:300]} for c in chunks],
        "content": current.content if current else None,
    }


@router.post("/documents/{document_id}/reindex", status_code=202)
async def reindex_document(document_id: uuid.UUID, db: DB, principal: Manager) -> dict[str, Any]:
    doc = await db.get(KnowledgeDocument, document_id)
    if doc is None or doc.deleted_at is not None or doc.current_version_id is None:
        raise NotFoundError("Document not found or never indexed")
    doc.status = "pending"
    await audit(db, action="knowledge.reindex", resource_type="knowledge_document", resource_id=doc.id, actor_id=principal.user_id)
    await db.commit()
    return {"queued": _enqueue_index(doc.current_version_id)}


@router.post("/reindex-all", status_code=202)
async def reindex_all(db: DB, principal: Manager) -> dict[str, Any]:
    docs = (await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.deleted_at.is_(None),
                                                             KnowledgeDocument.current_version_id.is_not(None)))).scalars().all()
    versions = [d.current_version_id for d in docs if d.current_version_id]
    for d in docs:
        d.status = "pending"
    await audit(db, action="knowledge.reindex_all", resource_type="knowledge_document", actor_id=principal.user_id,
                details={"documents": len(versions)})
    await db.commit()
    queued = sum(1 for v in versions if _enqueue_index(v))
    return {"queued": queued}


@router.delete("/documents/{document_id}", status_code=204)
async def remove_document(document_id: uuid.UUID, db: DB, principal: Manager) -> None:
    doc = await delete_document(db, document_id)
    storage = get_storage()
    versions = (await db.execute(select(KnowledgeDocumentVersion).where(KnowledgeDocumentVersion.document_id == doc.id))).scalars().all()
    for v in versions:
        if v.storage_key:
            try:
                await storage.adelete(get_settings().s3_bucket_documents, v.storage_key)
            except Exception as exc:
                log.warning("document_archive_delete_failed", error=str(exc))
    await audit(db, action="knowledge.delete", resource_type="knowledge_document", resource_id=doc.id,
                actor_id=principal.user_id, details={"filename": doc.filename})


class SearchIn(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    top_k: int = Field(default=6, ge=1, le=20)
    categories: list[str] | None = None
    products: list[str] | None = None
    error_codes: list[str] | None = None


@router.post("/search")
async def search(body: SearchIn, db: DB, principal: Reader) -> dict[str, Any]:
    filters = RetrievalFilters(categories=body.categories, products=body.products,
                               error_codes=[c.upper() for c in body.error_codes] if body.error_codes else None)
    hits = await HybridRetriever(db).search(body.query, filters=filters, top_k=body.top_k, user_id=principal.user_id)
    return {"query": body.query, "results": [
        {**h.citation(), "signals": h.signals, "rerank_score": h.rerank_score, "content": h.content,
         "relevant": h.relevant, "relevance_reason": h.relevance_reason, "similarity": h.similarity,
         "coverage": round(h.coverage, 3),
         "error_codes": h.error_codes, "category": h.category, "product": h.product} for h in hits]}


@router.get("/issues")
async def list_issues(db: DB, _: Reader, error_code: str | None = Query(None, max_length=32)) -> list[dict[str, Any]]:
    stmt = select(KnowledgeIssue).where(KnowledgeIssue.is_current.is_(True))
    if error_code:
        stmt = stmt.where(KnowledgeIssue.error_codes.contains([error_code.upper()]))
    rows = (await db.execute(stmt.order_by(KnowledgeIssue.issue_key).limit(500))).scalars().all()
    return [{"issue_key": i.issue_key, "title": i.title, "category": i.category, "product": i.product,
             "error_codes": i.error_codes, "document_id": str(i.document_id)} for i in rows]
