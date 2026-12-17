# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/security/permissions.py)
#   Purpose   : Permission codes, default roles and the Principal (authenticated user) with
#               permission and site-access checks.
#   Data flow : DF-1 (used in DF-2/3/5/6/8)
#   Input     : user roles/sites
#   Output    : Principal.require / can_access_site / filter_sites
#   Used by   : every service and router
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Role-based and site-level authorization primitives."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from app.core.errors import PermissionDeniedError


class P:
    """Permission codes."""

    CHAT_USE = "chat:use"
    KNOWLEDGE_READ = "knowledge:read"
    KNOWLEDGE_MANAGE = "knowledge:manage"
    CMS_READ = "cms:read"
    CMS_DIAGNOSE = "cms:diagnose"
    REPORTS_CREATE = "reports:create"
    REPORTS_READ_ALL = "reports:read_all"
    REPORTS_SCHEDULE = "reports:schedule"
    CONVERSATIONS_READ_ALL = "conversations:read_all"
    FEEDBACK_MANAGE = "feedback:manage"
    ADMIN_CONFIG = "admin:config"
    ADMIN_USERS = "admin:users"
    ADMIN_AUDIT = "admin:audit"
    ADMIN_USAGE = "admin:usage"
    MCP_TEST = "mcp:test"
    POD_CONTROL = "pod:control"
    TMSUPPORT_VIEW = "tmsupport:view"
    TMSUPPORT_REPLY = "tmsupport:reply"
    TMSUPPORT_MANAGE = "tmsupport:manage"


PERMISSION_DESCRIPTIONS: dict[str, str] = {
    P.CHAT_USE: "Use the AI assistant",
    P.KNOWLEDGE_READ: "Search support knowledge",
    P.KNOWLEDGE_MANAGE: "Upload, reindex and delete knowledge documents",
    P.CMS_READ: "Read operational CMS data through MCP tools",
    P.CMS_DIAGNOSE: "Run diagnostics (logs, metrics) on devices",
    P.REPORTS_CREATE: "Create reports",
    P.REPORTS_READ_ALL: "Read all users' reports",
    P.REPORTS_SCHEDULE: "Manage report schedules",
    P.CONVERSATIONS_READ_ALL: "Read all conversations (admin review)",
    P.FEEDBACK_MANAGE: "Review feedback",
    P.ADMIN_CONFIG: "Manage CMS, MCP, AI provider and system configuration",
    P.ADMIN_USERS: "Manage users, roles and site access",
    P.ADMIN_AUDIT: "Read audit logs",
    P.ADMIN_USAGE: "Read AI usage statistics",
    P.MCP_TEST: "Discover and test MCP tools",
    P.POD_CONTROL: "Trigger confirmed Pod actions (reload app, restart PC) through the KNX MCP service",
    P.TMSUPPORT_VIEW: "Read LINE/Telegram support tickets (Support desk)",
    P.TMSUPPORT_REPLY: "Reply to, close and reopen LINE/Telegram support tickets",
    P.TMSUPPORT_MANAGE: "Assign support tickets and manage LINE/Telegram support accounts and access requests",
}

DEFAULT_ROLES: dict[str, tuple[str, list[str]]] = {
    "admin": ("Full administrative access", list(PERMISSION_DESCRIPTIONS)),
    "operator": (
        "Operations staff: CMS data, diagnostics and reports",
        [P.CHAT_USE, P.KNOWLEDGE_READ, P.CMS_READ, P.CMS_DIAGNOSE, P.REPORTS_CREATE, P.REPORTS_SCHEDULE],
    ),
    "support": (
        "Support engineers: knowledge and diagnostics",
        [P.CHAT_USE, P.KNOWLEDGE_READ, P.KNOWLEDGE_MANAGE, P.CMS_READ, P.CMS_DIAGNOSE, P.REPORTS_CREATE,
         P.POD_CONTROL, P.TMSUPPORT_VIEW, P.TMSUPPORT_REPLY],
    ),
    "viewer": ("Read-only assistant usage", [P.CHAT_USE, P.KNOWLEDGE_READ, P.CMS_READ]),
}


@dataclass(frozen=True)
class Principal:
    """The authenticated user as seen by services and tools."""

    user_id: uuid.UUID
    email: str
    display_name: str
    roles: frozenset[str]
    permissions: frozenset[str]
    site_ids: frozenset[str] | None  # None => all sites
    auth_source: str = "local"
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def is_admin(self) -> bool:
        return "admin" in self.roles

    def has(self, permission: str) -> bool:
        return permission in self.permissions

    def require(self, permission: str) -> None:
        if not self.has(permission):
            raise PermissionDeniedError(f"Missing permission: {permission}")

    def can_access_site(self, site_id: str | None) -> bool:
        if site_id is None:
            return True
        return self.site_ids is None or str(site_id) in self.site_ids

    def require_site(self, site_id: str | None) -> None:
        if not self.can_access_site(site_id):
            raise PermissionDeniedError("You do not have access to this site")

    def filter_sites(self, requested: list[str] | None) -> list[str] | None:
        """Intersect requested site ids with permitted ones. ``None`` means unrestricted."""
        if self.site_ids is None:
            return requested
        if not requested:
            return sorted(self.site_ids)
        denied = [s for s in requested if s not in self.site_ids]
        if denied:
            raise PermissionDeniedError(f"No access to site(s): {', '.join(denied)}")
        return requested

    def site_list(self) -> list[str] | None:
        return None if self.site_ids is None else sorted(self.site_ids)
