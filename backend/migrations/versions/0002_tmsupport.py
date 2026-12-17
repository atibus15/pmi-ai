# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/migrations/versions/0002_tmsupport.py)
#   Purpose   : LINE/Telegram support-ticket tables (tmsupport_*), ported from the standalone
#               tmsupport bot's SQLite schema.
#   Data flow : DF-10
#   Input     : -
#   Output    : database schema
#   Used by   : alembic
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""tmsupport: bot accounts, access requests, tickets, messages, attachments, assessments, resolutions,
chat state and notification outbox.

Revision ID: 0002_tmsupport
Revises: 0001_initial
Create Date: 2026-12-15
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_tmsupport"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _ts(name: str, nullable: bool = False) -> sa.Column:
    if nullable:
        return sa.Column(name, sa.DateTime(timezone=True), nullable=True)
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "tmsupport_accounts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tmsupport_accounts")),
        sa.UniqueConstraint("platform", "user_id", name="uq_tmsupport_accounts_platform_user"),
    )
    op.create_table(
        "tmsupport_registrations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("assigned_role", sa.String(length=24), nullable=True),
        _ts("requested_at"),
        sa.Column("reviewed_by", sa.String(length=128), nullable=True),
        _ts("reviewed_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tmsupport_registrations")),
        sa.UniqueConstraint("platform", "user_id", name="uq_tmsupport_registrations_platform_user"),
    )
    op.create_table(
        "tmsupport_tickets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("client_id", sa.String(length=64), nullable=False),
        sa.Column("client_name", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("assigned_to", sa.String(length=64), nullable=True),
        _ts("created_at"),
        _ts("updated_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tmsupport_tickets")),
    )
    op.create_index("ix_tmsupport_tickets_status_updated", "tmsupport_tickets", ["status", "updated_at"])
    op.create_index("ix_tmsupport_tickets_client", "tmsupport_tickets", ["platform", "client_id"])
    op.create_table(
        "tmsupport_messages",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("sender_id", sa.String(length=64), nullable=False),
        sa.Column("sender_name", sa.String(length=255), nullable=False),
        sa.Column("sender_role", sa.String(length=16), nullable=False),
        sa.Column("original_text", sa.Text(), nullable=False),
        sa.Column("translated_text", sa.Text(), nullable=False),
        _ts("created_at"),
        sa.ForeignKeyConstraint(["ticket_id"], ["tmsupport_tickets.id"], ondelete="CASCADE",
                                name=op.f("fk_tmsupport_messages_ticket_id_tmsupport_tickets")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tmsupport_messages")),
    )
    op.create_index(op.f("ix_tmsupport_messages_ticket_id"), "tmsupport_messages", ["ticket_id"])
    op.create_table(
        "tmsupport_attachments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("sender_id", sa.String(length=64), nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("media_type", sa.String(length=16), nullable=False),
        sa.Column("file_id", sa.String(length=255), nullable=True),
        sa.Column("storage_key", sa.String(length=512), nullable=True),
        sa.Column("media_token", sa.String(length=48), nullable=True),
        sa.Column("thumbnail_token", sa.String(length=48), nullable=True),
        sa.Column("content_type", sa.String(length=128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("original_transcript", sa.Text(), nullable=True),
        sa.Column("translated_transcript", sa.Text(), nullable=True),
        _ts("created_at"),
        sa.ForeignKeyConstraint(["ticket_id"], ["tmsupport_tickets.id"], ondelete="CASCADE",
                                name=op.f("fk_tmsupport_attachments_ticket_id_tmsupport_tickets")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tmsupport_attachments")),
        sa.UniqueConstraint("media_token", name=op.f("uq_tmsupport_attachments_media_token")),
        sa.UniqueConstraint("thumbnail_token", name=op.f("uq_tmsupport_attachments_thumbnail_token")),
    )
    op.create_index(op.f("ix_tmsupport_attachments_ticket_id"), "tmsupport_attachments", ["ticket_id"])
    op.create_table(
        "tmsupport_assessments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("source_message_id", sa.Integer(), nullable=False),
        sa.Column("classification", sa.String(length=32), nullable=False),
        sa.Column("priority", sa.String(length=8), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("matched_issue", sa.Text(), nullable=True),
        sa.Column("matrix_reference", sa.String(length=128), nullable=True),
        sa.Column("response_english", sa.Text(), nullable=False),
        sa.Column("response_japanese", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=True),
        sa.Column("workflow_status", sa.String(length=64), nullable=True),
        sa.Column("actions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("missing_information", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("sources", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("current_step", sa.Integer(), nullable=False),
        sa.Column("recovery_complete", sa.Boolean(), nullable=False),
        _ts("created_at"),
        sa.ForeignKeyConstraint(["ticket_id"], ["tmsupport_tickets.id"], ondelete="CASCADE",
                                name=op.f("fk_tmsupport_assessments_ticket_id_tmsupport_tickets")),
        sa.ForeignKeyConstraint(["source_message_id"], ["tmsupport_messages.id"], ondelete="CASCADE",
                                name=op.f("fk_tmsupport_assessments_source_message_id_tmsupport_messages")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tmsupport_assessments")),
        sa.UniqueConstraint("source_message_id", name=op.f("uq_tmsupport_assessments_source_message_id")),
    )
    op.create_index(op.f("ix_tmsupport_assessments_ticket_id"), "tmsupport_assessments", ["ticket_id"])
    op.create_table(
        "tmsupport_resolutions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("issue_summary", sa.Text(), nullable=False),
        sa.Column("resolution", sa.Text(), nullable=False),
        sa.Column("approved_by", sa.String(length=128), nullable=False),
        _ts("created_at"),
        _ts("updated_at"),
        sa.ForeignKeyConstraint(["ticket_id"], ["tmsupport_tickets.id"], ondelete="CASCADE",
                                name=op.f("fk_tmsupport_resolutions_ticket_id_tmsupport_tickets")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tmsupport_resolutions")),
        sa.UniqueConstraint("ticket_id", name=op.f("uq_tmsupport_resolutions_ticket_id")),
    )
    op.create_table(
        "tmsupport_chat_state",
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("active_ticket_id", sa.Integer(), nullable=True),
        sa.Column("active_staff_ticket_id", sa.Integer(), nullable=True),
        sa.Column("pending", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        _ts("updated_at"),
        sa.ForeignKeyConstraint(["active_ticket_id"], ["tmsupport_tickets.id"], ondelete="SET NULL",
                                name=op.f("fk_tmsupport_chat_state_active_ticket_id_tmsupport_tickets")),
        sa.ForeignKeyConstraint(["active_staff_ticket_id"], ["tmsupport_tickets.id"], ondelete="SET NULL",
                                name=op.f("fk_tmsupport_chat_state_active_staff_ticket_id_tmsupport_tickets")),
        sa.PrimaryKeyConstraint("platform", "user_id", name=op.f("pk_tmsupport_chat_state")),
    )
    op.create_table(
        "tmsupport_outbox",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("keyboard", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        _ts("available_at"),
        _ts("locked_at", nullable=True),
        _ts("delivered_at", nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        _ts("created_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tmsupport_outbox")),
    )
    op.create_index("ix_tmsupport_outbox_due", "tmsupport_outbox", ["status", "available_at"])


def downgrade() -> None:
    for table in ("tmsupport_outbox", "tmsupport_chat_state", "tmsupport_resolutions", "tmsupport_assessments",
                  "tmsupport_attachments", "tmsupport_messages", "tmsupport_tickets", "tmsupport_registrations",
                  "tmsupport_accounts"):
        op.drop_table(table)
