# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/models/auth.py)
#   Purpose   : Users, roles, permissions (RBAC) and per-user site access tables.
#   Data flow : DF-1
#   Input     : Rails assertions / admin edits
#   Output    : users, roles, permissions, role_permissions, user_roles, user_site_access
#   Used by   : services/auth.py, api/v1/admin.py, bootstrap.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, String, Table, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk

user_roles = Table(
    "user_roles",
    Base.metadata,
    Column("user_id", UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", UUID(as_uuid=True), ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
)

role_permissions = Table(
    "role_permissions",
    Base.metadata,
    Column("role_id", UUID(as_uuid=True), ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
    Column(
        "permission_id", UUID(as_uuid=True), ForeignKey("permissions.id", ondelete="CASCADE"), primary_key=True
    ),
)


class Permission(UUIDPk, Base):
    __tablename__ = "permissions"
    code: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str] = mapped_column(String(255), default="")


class Role(UUIDPk, Timestamps, Base):
    __tablename__ = "roles"
    name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    description: Mapped[str] = mapped_column(String(255), default="")
    is_system: Mapped[bool] = mapped_column(Boolean, default=False)
    permissions: Mapped[list[Permission]] = relationship(secondary=role_permissions, lazy="selectin")


class User(UUIDPk, Timestamps, Base):
    __tablename__ = "users"
    external_id: Mapped[str | None] = mapped_column(String(128), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), default="")
    password_hash: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    all_sites: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auth_source: Mapped[str] = mapped_column(String(32), default="local")  # local | rails | dev
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attributes: Mapped[dict] = mapped_column(JSONB, default=dict)
    roles: Mapped[list[Role]] = relationship(secondary=user_roles, lazy="selectin")
    site_access: Mapped[list[UserSiteAccess]] = relationship(
        back_populates="user", lazy="selectin", cascade="all, delete-orphan"
    )


class UserSiteAccess(UUIDPk, Timestamps, Base):
    __tablename__ = "user_site_access"
    __table_args__ = (UniqueConstraint("user_id", "site_id", name="uq_user_site_access_user_site"),)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    site_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    access_level: Mapped[str] = mapped_column(String(32), default="read")
    user: Mapped[User] = relationship(back_populates="site_access")
