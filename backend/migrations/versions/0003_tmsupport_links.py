# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/migrations/versions/0003_tmsupport_links.py)
#   Purpose   : Binding of LINE/Telegram bot accounts to dashboard users (tmsupport_accounts.
#               app_user_id) and one-time link codes.
#   Data flow : DF-10, DF-1
#   Input     : -
#   Output    : database schema
#   Used by   : alembic
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""tmsupport: bind bot accounts to dashboard users.

Revision ID: 0003_tmsupport_links
Revises: 0002_tmsupport
Create Date: 2026-12-15
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_tmsupport_links"
down_revision: str | None = "0002_tmsupport"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tmsupport_accounts", sa.Column("app_user_id", sa.UUID(), nullable=True))
    op.create_foreign_key(op.f("fk_tmsupport_accounts_app_user_id_users"), "tmsupport_accounts", "users",
                          ["app_user_id"], ["id"], ondelete="SET NULL")
    op.create_unique_constraint("uq_tmsupport_accounts_platform_app_user", "tmsupport_accounts",
                                ["platform", "app_user_id"])
    op.create_table(
        "tmsupport_link_codes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("app_user_id", sa.UUID(), nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["app_user_id"], ["users.id"], ondelete="CASCADE",
                                name=op.f("fk_tmsupport_link_codes_app_user_id_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tmsupport_link_codes")),
        sa.UniqueConstraint("code_hash", name=op.f("uq_tmsupport_link_codes_code_hash")),
    )
    op.create_index(op.f("ix_tmsupport_link_codes_app_user_id"), "tmsupport_link_codes", ["app_user_id"])


def downgrade() -> None:
    op.drop_table("tmsupport_link_codes")
    op.drop_constraint("uq_tmsupport_accounts_platform_app_user", "tmsupport_accounts", type_="unique")
    op.drop_constraint(op.f("fk_tmsupport_accounts_app_user_id_users"), "tmsupport_accounts", type_="foreignkey")
    op.drop_column("tmsupport_accounts", "app_user_id")
