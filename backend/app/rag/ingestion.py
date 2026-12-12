# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/rag/ingestion.py)
#   Purpose   : Upload validation, duplicate detection, versioning, indexing
#               (issues/chunks/embeddings, version activation), deletion and embedding backfill.
#   Data flow : DF-4
#   Input     : uploaded bytes / version id
#   Output    : knowledge_* rows, indexed status
#   Used by   : api/v1/knowledge.py, workers/tasks.py, bootstrap.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Knowledge document ingestion: upload validation, versioning, duplicate detection and indexing."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AppError, NotFoundError
from app.core.logging import get_logger
from app.models import (
    KnowledgeChunk,
    KnowledgeChunkEmbedding,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    KnowledgeIssue,
)
from app.rag.chunker import chunk_document
from app.rag.embeddings import aembed_documents, ensure_active_embedding_model
from app.rag.parser import parse_document
from app.security.sanitization import safe_filename, scan_for_injection

log = get_logger(__name__)
ALLOWED_EXTENSIONS = (".txt",)


@dataclass
class UploadOutcome:
    filename: str
    status: str  # created | new_version | duplicate | rejected
    document_id: uuid.UUID | None = None
    version_id: uuid.UUID | None = None
    version: int | None = None
    message: str = ""


def decode_upload(filename: str, data: bytes) -> str:
    settings = get_settings()
    if not filename.lower().endswith(ALLOWED_EXTENSIONS):
        raise AppError("Only .txt files are accepted", code="invalid_file_type")
    if len(data) == 0:
        raise AppError("File is empty", code="empty_file")
    if len(data) > settings.max_upload_bytes:
        raise AppError(f"File exceeds {settings.max_upload_bytes} bytes", code="file_too_large")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16")
    else:
        if b"\x00" in data:
            raise AppError("Binary content is not allowed", code="invalid_content")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise AppError("File must be UTF-8 encoded text", code="invalid_encoding") from exc
    printable = sum(1 for c in text if c.isprintable() or c in "\n\r\t")
    if printable / max(1, len(text)) < 0.95:
        raise AppError("File does not look like plain text", code="invalid_content")
    return text


async def register_upload(
    db: AsyncSession,
    *,
    filename: str,
    data: bytes,
    uploaded_by: uuid.UUID | None,
    category: str | None = None,
    product: str | None = None,
) -> UploadOutcome:
    name = safe_filename(filename)
    try:
        text = decode_upload(name, data)
    except AppError as exc:
        return UploadOutcome(filename=name, status="rejected", message=exc.message)

    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    duplicate = (
        await db.execute(
            select(KnowledgeDocumentVersion, KnowledgeDocument)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeDocumentVersion.document_id)
            .where(
                KnowledgeDocumentVersion.content_hash == content_hash,
                KnowledgeDocument.deleted_at.is_(None),
                KnowledgeDocument.current_version_id == KnowledgeDocumentVersion.id,
            )
        )
    ).first()
    if duplicate:
        dup_version, dup_document = duplicate
        return UploadOutcome(
            filename=name,
            status="duplicate",
            document_id=dup_document.id,
            version_id=dup_version.id,
            version=dup_version.version,
            message=f"Identical content already indexed as '{dup_document.filename}' v{dup_version.version}",
        )

    document: KnowledgeDocument | None = (
        await db.execute(
            select(KnowledgeDocument).where(KnowledgeDocument.filename == name, KnowledgeDocument.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    status = "new_version"
    if document is None:
        status = "created"
        document = KnowledgeDocument(
            title=name.rsplit(".", 1)[0], filename=name, uploaded_by=uploaded_by, category=category, product=product
        )
        db.add(document)
        await db.flush()
    last = max((v.version for v in await _versions(db, document.id)), default=0)
    parsed = parse_document(text, filename=name)
    injection = scan_for_injection(text)
    version = KnowledgeDocumentVersion(
        document_id=document.id,
        version=last + 1,
        content_hash=content_hash,
        content=text,
        size_bytes=len(data),
        parse_format=parsed.format,
        storage_key=f"documents/{document.id}/v{last + 1}/{name}",
        meta={"warnings": parsed.warnings, "injection_flags": injection, "issues": len(parsed.issues)},
    )
    db.add(version)
    document.status = "pending"
    document.error = None
    if parsed.title and parsed.format == "structured" and status == "created":
        document.title = parsed.title if len(parsed.issues) == 1 else document.title
    await db.flush()
    return UploadOutcome(
        filename=name, status=status, document_id=document.id, version_id=version.id, version=version.version
    )


async def _versions(db: AsyncSession, document_id: uuid.UUID) -> list[KnowledgeDocumentVersion]:
    return list(
        (await db.execute(select(KnowledgeDocumentVersion).where(KnowledgeDocumentVersion.document_id == document_id)))
        .scalars()
        .all()
    )


async def index_version(db: AsyncSession, version_id: uuid.UUID) -> dict[str, int]:
    """Parse, chunk, embed and activate a document version. Idempotent."""
    version = await db.get(KnowledgeDocumentVersion, version_id)
    if version is None:
        raise NotFoundError("Document version not found")
    document = await db.get(KnowledgeDocument, version.document_id)
    if document is None or document.deleted_at is not None:
        raise NotFoundError("Document not found")
    document.status = "indexing"
    await db.flush()

    model = await ensure_active_embedding_model(db)
    # Remove any previous indexing attempt of this same version.
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.version_id == version.id))
    await db.execute(delete(KnowledgeIssue).where(KnowledgeIssue.version_id == version.id))

    parsed = parse_document(version.content, filename=document.filename)
    chunks = chunk_document(parsed, title=document.title)
    issue_rows: dict[str, KnowledgeIssue] = {}
    for issue in parsed.issues:
        row = KnowledgeIssue(
            document_id=document.id,
            version_id=version.id,
            issue_key=issue.issue_key,
            title=issue.title,
            category=issue.category or document.category,
            product=issue.product or document.product,
            error_codes=issue.error_codes,
            symptoms=issue.symptoms,
            possible_causes=issue.possible_causes,
            resolution=issue.resolution,
            verification=issue.verification,
            last_updated=issue.last_updated,
            is_current=False,
        )
        db.add(row)
        issue_rows[issue.issue_key] = row
    await db.flush()

    chunk_rows: list[KnowledgeChunk] = []
    for ch in chunks:
        issue_row = issue_rows.get(ch.issue_key or "")
        chunk_row = KnowledgeChunk(
            document_id=document.id,
            version_id=version.id,
            issue_id=issue_row.id if issue_row else None,
            chunk_index=ch.index,
            section=ch.section,
            content=ch.content,
            token_count=ch.token_estimate,
            error_codes=ch.error_codes,
            category=ch.category or document.category,
            product=ch.product or document.product,
            is_current=False,
            meta={"issue_key": ch.issue_key, "document_title": document.title, "version": version.version},
        )
        db.add(chunk_row)
        chunk_rows.append(chunk_row)
    await db.flush()

    vectors = await aembed_documents([c.content for c in chunk_rows]) if chunk_rows else []
    for chunk_row, vec in zip(chunk_rows, vectors, strict=True):
        if len(vec) != model.dimension:
            raise ValueError("Embedding dimension mismatch")
        db.add(
            KnowledgeChunkEmbedding(
                chunk_id=chunk_row.id, embedding_model_id=model.id, dimension=model.dimension, embedding=vec
            )
        )

    # Activate this version, deactivate older ones.
    await db.execute(
        update(KnowledgeChunk).where(KnowledgeChunk.document_id == document.id).values(is_current=False)
    )
    await db.execute(
        update(KnowledgeIssue).where(KnowledgeIssue.document_id == document.id).values(is_current=False)
    )
    await db.execute(update(KnowledgeChunk).where(KnowledgeChunk.version_id == version.id).values(is_current=True))
    await db.execute(update(KnowledgeIssue).where(KnowledgeIssue.version_id == version.id).values(is_current=True))
    document.current_version_id = version.id
    document.status = "indexed"
    document.error = None
    document.updated_at = datetime.now(UTC)
    await db.flush()
    log.info("document_indexed", document_id=str(document.id), version=version.version, chunks=len(chunk_rows))
    return {"chunks": len(chunk_rows), "issues": len(issue_rows)}


async def mark_failed(db: AsyncSession, version_id: uuid.UUID, error: str) -> None:
    version = await db.get(KnowledgeDocumentVersion, version_id)
    if version:
        document = await db.get(KnowledgeDocument, version.document_id)
        if document:
            document.status = "failed"
            document.error = error[:2000]


async def delete_document(db: AsyncSession, document_id: uuid.UUID) -> KnowledgeDocument:
    document = await db.get(KnowledgeDocument, document_id)
    if document is None or document.deleted_at is not None:
        raise NotFoundError("Document not found")
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id))
    await db.execute(delete(KnowledgeIssue).where(KnowledgeIssue.document_id == document_id))
    document.deleted_at = datetime.now(UTC)
    document.status = "deleted"
    document.current_version_id = None
    return document


async def ensure_embeddings_for_active_model(db: AsyncSession) -> int:
    """Embed current chunks lacking an embedding for the active model (after a model switch)."""
    model = await ensure_active_embedding_model(db)
    missing = (
        await db.execute(
            select(KnowledgeChunk)
            .outerjoin(
                KnowledgeChunkEmbedding,
                (KnowledgeChunkEmbedding.chunk_id == KnowledgeChunk.id)
                & (KnowledgeChunkEmbedding.embedding_model_id == model.id),
            )
            .where(KnowledgeChunk.is_current.is_(True), KnowledgeChunkEmbedding.id.is_(None))
        )
    ).scalars().all()
    if not missing:
        return 0
    vectors = await aembed_documents([c.content for c in missing])
    for chunk, vec in zip(missing, vectors, strict=True):
        db.add(KnowledgeChunkEmbedding(chunk_id=chunk.id, embedding_model_id=model.id, dimension=model.dimension, embedding=vec))
    return len(missing)
