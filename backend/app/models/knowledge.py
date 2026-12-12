# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/models/knowledge.py)
#   Purpose   : Knowledge base tables: documents, versions, issues, chunks (with generated
#               tsvector), per-model embeddings (dimensionless pgvector) and retrieval logs.
#   Data flow : DF-4, DF-5
#   Input     : parsed/chunked TXT documents, embeddings
#   Output    : rows queried by hybrid retrieval
#   Used by   : rag/ingestion.py, rag/retrieval.py, agents/tools.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk

# Dimensions with dedicated HNSW partial indexes. Embeddings of any other dimension are stored
# but searched exactly (sequential scan) - see migration 0001.
INDEXED_DIMENSIONS = (384, 768, 1024)


class EmbeddingModel(UUIDPk, Timestamps, Base):
    __tablename__ = "embedding_models"
    __table_args__ = (UniqueConstraint("provider", "name", name="uq_embedding_models_provider_name"),)
    provider: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255))
    dimension: Mapped[int] = mapped_column(Integer)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    config: Mapped[dict] = mapped_column(JSONB, default=dict)


class KnowledgeDocument(UUIDPk, Timestamps, Base):
    __tablename__ = "knowledge_documents"
    title: Mapped[str] = mapped_column(String(500))
    filename: Mapped[str] = mapped_column(String(255), index=True)
    source_type: Mapped[str] = mapped_column(String(32), default="txt")
    status: Mapped[str] = mapped_column(String(32), default="pending")  # pending|indexing|indexed|failed
    error: Mapped[str | None] = mapped_column(Text)
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    category: Mapped[str | None] = mapped_column(String(128))
    product: Mapped[str | None] = mapped_column(String(128))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    versions: Mapped[list[KnowledgeDocumentVersion]] = relationship(
        back_populates="document", cascade="all, delete-orphan", order_by="KnowledgeDocumentVersion.version"
    )


class KnowledgeDocumentVersion(UUIDPk, Timestamps, Base):
    __tablename__ = "knowledge_document_versions"
    __table_args__ = (UniqueConstraint("document_id", "version", name="uq_kdv_document_version"),)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    content: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer)
    parse_format: Mapped[str] = mapped_column(String(32), default="structured")  # structured | freeform
    storage_key: Mapped[str | None] = mapped_column(String(512))
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    document: Mapped[KnowledgeDocument] = relationship(back_populates="versions")


class KnowledgeIssue(UUIDPk, Timestamps, Base):
    __tablename__ = "knowledge_issues"
    __table_args__ = (Index("ix_knowledge_issues_error_codes", "error_codes", postgresql_using="gin"),)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True
    )
    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_document_versions.id", ondelete="CASCADE"), index=True
    )
    issue_key: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(500), default="")
    category: Mapped[str | None] = mapped_column(String(128), index=True)
    product: Mapped[str | None] = mapped_column(String(128), index=True)
    error_codes: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    symptoms: Mapped[str] = mapped_column(Text, default="")
    possible_causes: Mapped[str] = mapped_column(Text, default="")
    resolution: Mapped[str] = mapped_column(Text, default="")
    verification: Mapped[str] = mapped_column(Text, default="")
    last_updated: Mapped[str | None] = mapped_column(String(64))
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class KnowledgeChunk(UUIDPk, Timestamps, Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        Index("ix_knowledge_chunks_tsv", "search_vector", postgresql_using="gin"),
        Index("ix_knowledge_chunks_error_codes", "error_codes", postgresql_using="gin"),
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True
    )
    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_document_versions.id", ondelete="CASCADE"), index=True
    )
    issue_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_issues.id", ondelete="CASCADE"), index=True
    )
    chunk_index: Mapped[int] = mapped_column(Integer)
    section: Mapped[str] = mapped_column(String(64), default="full")
    content: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer, default=0)
    error_codes: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    category: Mapped[str | None] = mapped_column(String(128), index=True)
    product: Mapped[str | None] = mapped_column(String(128), index=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', coalesce(content, ''))", persisted=True)
    )


class KnowledgeChunkEmbedding(UUIDPk, Timestamps, Base):
    """One row per (chunk, embedding model).

    The ``embedding`` column is dimensionless; ``dimension`` plus ``embedding_model_id`` guarantee
    that only vectors produced by the same model are ever compared. Partial HNSW indexes per
    supported dimension are created in the migration.
    """

    __tablename__ = "knowledge_chunk_embeddings"
    __table_args__ = (UniqueConstraint("chunk_id", "embedding_model_id", name="uq_kce_chunk_model"),)
    chunk_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("knowledge_chunks.id", ondelete="CASCADE"), index=True
    )
    embedding_model_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("embedding_models.id", ondelete="CASCADE"), index=True
    )
    dimension: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[list[float]] = mapped_column(Vector())


class RetrievalLog(UUIDPk, Timestamps, Base):
    __tablename__ = "retrieval_logs"
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    request_id: Mapped[str | None] = mapped_column(String(64), index=True)
    query: Mapped[str] = mapped_column(Text)
    filters: Mapped[dict] = mapped_column(JSONB, default=dict)
    embedding_model_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    results: Mapped[list] = mapped_column(JSONB, default=list)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
