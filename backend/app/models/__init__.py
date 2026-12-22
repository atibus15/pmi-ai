# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/models/__init__.py)
#   Purpose   : Exports all SQLAlchemy ORM models (used by Alembic metadata and services).
#   Data flow : all flows (persistence)
#   Input     : -
#   Output    : ORM classes
#   Used by   : services, API, migrations/env.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from app.models.auth import Permission, Role, User, UserSiteAccess, role_permissions, user_roles
from app.models.base import Base
from app.models.conversation import Conversation, Feedback, Message, MessageAttachment, MessageSource
from app.models.integration import (
    AgentExecution,
    AiProvider,
    AiUsageLog,
    CmsConnection,
    CmsEndpointMapping,
    McpConnection,
    ToolExecution,
)
from app.models.knowledge import (
    EmbeddingModel,
    KnowledgeChunk,
    KnowledgeChunkEmbedding,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    KnowledgeIssue,
    RetrievalLog,
)
from app.models.report import Report, ReportFile, ReportRun, ReportSchedule, ReportSnapshot, ReportTemplate
from app.models.system import AuditLog, SystemSetting
from app.models.tmsupport import (
    TmAccount,
    TmAssessment,
    TmAttachment,
    TmChatState,
    TmLinkCode,
    TmMessage,
    TmOutbox,
    TmPodAction,
    TmRegistration,
    TmResolution,
    TmTicket,
)

__all__ = [
    "AgentExecution",
    "AiProvider",
    "AiUsageLog",
    "AuditLog",
    "Base",
    "CmsConnection",
    "CmsEndpointMapping",
    "Conversation",
    "EmbeddingModel",
    "Feedback",
    "KnowledgeChunk",
    "KnowledgeChunkEmbedding",
    "KnowledgeDocument",
    "KnowledgeDocumentVersion",
    "KnowledgeIssue",
    "McpConnection",
    "Message",
    "MessageAttachment",
    "MessageSource",
    "Permission",
    "Report",
    "ReportFile",
    "ReportRun",
    "ReportSchedule",
    "ReportSnapshot",
    "ReportTemplate",
    "RetrievalLog",
    "Role",
    "SystemSetting",
    "TmAccount",
    "TmAssessment",
    "TmAttachment",
    "TmChatState",
    "TmLinkCode",
    "TmMessage",
    "TmOutbox",
    "TmPodAction",
    "TmRegistration",
    "TmResolution",
    "TmTicket",
    "ToolExecution",
    "User",
    "UserSiteAccess",
    "role_permissions",
    "user_roles",
]
