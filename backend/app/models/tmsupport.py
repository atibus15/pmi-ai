# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/models/tmsupport.py)
#   Purpose   : LINE/Telegram support tickets: bot accounts and access requests, tickets, messages,
#               attachments, automatic assessments (recovery workflow), verified resolutions,
#               per-chat state and the notification outbox.
#   Data flow : DF-10
#   Input     : bot events (Telegram polling, LINE webhook), Support desk actions
#   Output    : tmsupport_* rows
#   Used by   : app/tmsupport/*, api/v1/tmsupport.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Support-ticket tables (ported from the standalone tmsupport bot's SQLite schema).

Ticket ids stay small integers because clients and staff type them (``/ticket 12``). Bot users are
identified by ``(platform, user_id)``: Telegram ids are numeric, LINE ids are ``U`` + 32 hex characters.
No ORM relationships on purpose: every read is an explicit query (async SQLAlchemy never lazy-loads).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, utcnow


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), default=utcnow, nullable=False)


class TmAccount(Timestamps, Base):
    """An approved bot user. Roles: client, operator, operator_admin, specialist, admin."""

    __tablename__ = "tmsupport_accounts"
    __table_args__ = (UniqueConstraint("platform", "user_id", name="uq_tmsupport_accounts_platform_user"),
                      UniqueConstraint("platform", "app_user_id", name="uq_tmsupport_accounts_platform_app_user"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(16))
    user_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(24))
    # Dashboard user this bot account is bound to (proved with a one-time /link code). When set, the bot role
    # also follows the user's dashboard permissions, and deactivating the user ends bot access.
    app_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))


class TmLinkCode(Base):
    """One-time code (stored hashed, 10 minutes) a dashboard user sends to a bot as /link CODE."""

    __tablename__ = "tmsupport_link_codes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    app_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"),
                                                   index=True)
    platform: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()


class TmRegistration(Base):
    """Access request: awaiting_name -> pending -> approved | rejected."""

    __tablename__ = "tmsupport_registrations"
    __table_args__ = (UniqueConstraint("platform", "user_id", name="uq_tmsupport_registrations_platform_user"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(16))
    user_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(16), default="awaiting_name")
    assigned_role: Mapped[str | None] = mapped_column(String(24))
    requested_at: Mapped[datetime] = _created()
    reviewed_by: Mapped[str | None] = mapped_column(String(128))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TmTicket(Timestamps, Base):
    __tablename__ = "tmsupport_tickets"
    __table_args__ = (
        Index("ix_tmsupport_tickets_status_updated", "status", "updated_at"),
        Index("ix_tmsupport_tickets_client", "platform", "client_id"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(16))  # the client's platform
    client_id: Mapped[str] = mapped_column(String(64))
    client_name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(16), default="open")  # open|closed
    assigned_to: Mapped[str | None] = mapped_column(String(64))  # a specialist/admin bot user id


class TmMessage(Base):
    __tablename__ = "tmsupport_messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(Integer, ForeignKey("tmsupport_tickets.id", ondelete="CASCADE"), index=True)
    # Bot user id, "web:<dashboard user uuid>" for Support desk replies, "assistant" for automatic guidance.
    sender_id: Mapped[str] = mapped_column(String(64))
    sender_name: Mapped[str] = mapped_column(String(255), default="")
    sender_role: Mapped[str] = mapped_column(String(16))  # client|staff|assistant
    original_text: Mapped[str] = mapped_column(Text)
    translated_text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class TmAttachment(Base):
    __tablename__ = "tmsupport_attachments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(Integer, ForeignKey("tmsupport_tickets.id", ondelete="CASCADE"), index=True)
    sender_id: Mapped[str] = mapped_column(String(64))
    platform: Mapped[str] = mapped_column(String(16))  # where it was received
    media_type: Mapped[str] = mapped_column(String(16))  # image|video|video_note|voice|audio
    # Telegram file_id (re-sendable to Telegram users without uploading again).
    file_id: Mapped[str | None] = mapped_column(String(255))
    # Object storage (documents bucket). Public LINE URLs use the unguessable token, never the key.
    storage_key: Mapped[str | None] = mapped_column(String(512))
    media_token: Mapped[str | None] = mapped_column(String(48), unique=True)
    thumbnail_token: Mapped[str | None] = mapped_column(String(48), unique=True)
    content_type: Mapped[str] = mapped_column(String(128), default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    caption: Mapped[str | None] = mapped_column(Text)
    original_transcript: Mapped[str | None] = mapped_column(Text)
    translated_transcript: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()


class TmAssessment(Base):
    """Automatic guidance for one client message, and the first-line recovery workflow it started."""

    __tablename__ = "tmsupport_assessments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(Integer, ForeignKey("tmsupport_tickets.id", ondelete="CASCADE"), index=True)
    source_message_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tmsupport_messages.id", ondelete="CASCADE"), unique=True)
    classification: Mapped[str] = mapped_column(String(32))
    priority: Mapped[str | None] = mapped_column(String(8))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    matched_issue: Mapped[str | None] = mapped_column(Text)
    matrix_reference: Mapped[str | None] = mapped_column(String(128))
    response_english: Mapped[str] = mapped_column(Text)
    response_japanese: Mapped[str] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(64))
    workflow_status: Mapped[str | None] = mapped_column(String(64))
    actions: Mapped[list] = mapped_column(JSONB, default=list)
    missing_information: Mapped[list] = mapped_column(JSONB, default=list)
    sources: Mapped[list] = mapped_column(JSONB, default=list)
    current_step: Mapped[int] = mapped_column(Integer, default=0)
    recovery_complete: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _created()



class TmPodAction(Base):
    """A Pod action button sent in Telegram/LINE (approved 2026-12-22, see AGENTS.md).

    Offered only to one bot account bound to an active dashboard user with ``pod:control``; only that account may
    press it, and only while the binding to the same dashboard user still holds. Executed through
    ``app.services.pod_actions`` (never by the LLM).
    """

    __tablename__ = "tmsupport_pod_actions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(Integer, ForeignKey("tmsupport_tickets.id", ondelete="CASCADE"), index=True)
    assessment_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tmsupport_assessments.id", ondelete="SET NULL"))
    bot_user_id: Mapped[str] = mapped_column(String(64))
    app_user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    function: Mapped[str] = mapped_column(String(32))
    pods: Mapped[list] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(16), default="available")  # available|sent|dry_run|partial|failed
    results: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created()

class TmResolution(Timestamps, Base):
    """Vendor-verified resolution of a closed ticket: a precedent for future automatic guidance."""

    __tablename__ = "tmsupport_resolutions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tmsupport_tickets.id", ondelete="CASCADE"), unique=True)
    issue_summary: Mapped[str] = mapped_column(Text)
    resolution: Mapped[str] = mapped_column(Text)
    approved_by: Mapped[str] = mapped_column(String(128))


class TmChatState(Base):
    """Per bot user: the active ticket(s) and the guided-input step in progress."""

    __tablename__ = "tmsupport_chat_state"
    platform: Mapped[str] = mapped_column(String(16), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    active_ticket_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tmsupport_tickets.id", ondelete="SET NULL"))
    active_staff_ticket_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tmsupport_tickets.id", ondelete="SET NULL"))
    pending: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), default=utcnow, onupdate=utcnow, nullable=False)


class TmOutbox(Base):
    """Notifications that could not be delivered immediately (retried with backoff)."""

    __tablename__ = "tmsupport_outbox"
    __table_args__ = (Index("ix_tmsupport_outbox_due", "status", "available_at"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(16))
    user_id: Mapped[str] = mapped_column(String(64))
    text: Mapped[str] = mapped_column(Text)
    keyboard: Mapped[list | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|delivered|failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = _created()
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created()
