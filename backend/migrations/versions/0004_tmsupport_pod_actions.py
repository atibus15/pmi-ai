# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/migrations/versions/0004_tmsupport_pod_actions.py)
#   Purpose   : Pod action buttons sent in Telegram/LINE to bot accounts bound to a dashboard
#               user with pod:control (tmsupport_pod_actions).
#   Data flow : DF-10, DF-3
#   Input     : -
#   Output    : database schema
#   Used by   : alembic
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""tmsupport: Pod action buttons in the bots.

Revision ID: 0004_tmsupport_pod_actions
Revises: 0003_tmsupport_links
Create Date: 2026-12-22
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_tmsupport_pod_actions"
down_revision: str | None = "0003_tmsupport_links"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tmsupport_pod_actions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("assessment_id", sa.Integer(), nullable=True),
        sa.Column("bot_user_id", sa.String(length=64), nullable=False),
        sa.Column("app_user_id", sa.UUID(), nullable=False),
        sa.Column("function", sa.String(length=32), nullable=False),
        sa.Column("pods", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("results", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["ticket_id"], ["tmsupport_tickets.id"], ondelete="CASCADE",
                                name=op.f("fk_tmsupport_pod_actions_ticket_id_tmsupport_tickets")),
        sa.ForeignKeyConstraint(["assessment_id"], ["tmsupport_assessments.id"], ondelete="SET NULL",
                                name=op.f("fk_tmsupport_pod_actions_assessment_id_tmsupport_assessments")),
        sa.ForeignKeyConstraint(["app_user_id"], ["users.id"], ondelete="CASCADE",
                                name=op.f("fk_tmsupport_pod_actions_app_user_id_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tmsupport_pod_actions")),
    )
    op.create_index(op.f("ix_tmsupport_pod_actions_ticket_id"), "tmsupport_pod_actions", ["ticket_id"])


def downgrade() -> None:
    op.drop_table("tmsupport_pod_actions")
