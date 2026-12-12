# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/models/integration.py)
#   Purpose   : CMS connection/endpoint mappings, MCP connections, tool executions, AI providers,
#               AI usage logs and agent executions.
#   Data flow : DF-3, DF-8, DF-9
#   Input     : admin config, tool calls, LLM calls
#   Output    : configuration + audit/usage rows
#   Used by   : api/v1/admin.py, agents/tools.py, services/chat.py, api/internal.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, Timestamps, UUIDPk


class CmsConnection(UUIDPk, Timestamps, Base):
    """CMS connection settings. Secrets are never stored here - only the *name* of the env var."""

    __tablename__ = "cms_connections"
    name: Mapped[str] = mapped_column(String(128), unique=True)
    base_url: Mapped[str] = mapped_column(String(500))
    auth_type: Mapped[str] = mapped_column(String(32), default="api_key")  # none|api_key|query|bearer|basic
    auth_header: Mapped[str] = mapped_column(String(128), default="X-API-Key")
    secret_env_var: Mapped[str | None] = mapped_column(String(128))
    allowed_hosts: Mapped[list] = mapped_column(JSONB, default=list)
    timeout_seconds: Mapped[float] = mapped_column(Float, default=15.0)
    max_retries: Mapped[int] = mapped_column(Integer, default=2)
    page_size: Mapped[int] = mapped_column(Integer, default=100)
    max_pages: Mapped[int] = mapped_column(Integer, default=20)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    field_mappings: Mapped[dict] = mapped_column(JSONB, default=dict)
    endpoints: Mapped[list[CmsEndpointMapping]] = relationship(
        back_populates="connection", cascade="all, delete-orphan", lazy="selectin"
    )


class CmsEndpointMapping(UUIDPk, Timestamps, Base):
    __tablename__ = "cms_endpoint_mappings"
    __table_args__ = (UniqueConstraint("connection_id", "operation", name="uq_cms_endpoint_conn_op"),)
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cms_connections.id", ondelete="CASCADE"), index=True
    )
    operation: Mapped[str] = mapped_column(String(64))  # e.g. list_devices
    method: Mapped[str] = mapped_column(String(8), default="GET")
    path: Mapped[str] = mapped_column(String(500))
    query_params: Mapped[dict] = mapped_column(JSONB, default=dict)
    items_path: Mapped[str | None] = mapped_column(String(128))
    entity: Mapped[str | None] = mapped_column(String(64))
    paginated: Mapped[bool] = mapped_column(Boolean, default=False)
    connection: Mapped[CmsConnection] = relationship(back_populates="endpoints")


class McpConnection(UUIDPk, Timestamps, Base):
    __tablename__ = "mcp_connections"
    name: Mapped[str] = mapped_column(String(128), unique=True)
    url: Mapped[str] = mapped_column(String(500))
    transport: Mapped[str] = mapped_column(String(32), default="streamable_http")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    tool_allowlist: Mapped[list] = mapped_column(JSONB, default=list)
    discovered_tools: Mapped[list] = mapped_column(JSONB, default=list)


class ToolExecution(UUIDPk, Timestamps, Base):
    __tablename__ = "tool_executions"
    request_id: Mapped[str | None] = mapped_column(String(64), index=True)
    agent_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_executions.id", ondelete="SET NULL"), index=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    tool_name: Mapped[str] = mapped_column(String(128), index=True)
    tool_source: Mapped[str] = mapped_column(String(32))  # mcp | internal
    arguments: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(16))  # success | error | denied | timeout
    result_summary: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)


class AiProvider(UUIDPk, Timestamps, Base):
    """LLM provider configuration. API keys are referenced by env var name, never stored."""

    __tablename__ = "ai_providers"
    name: Mapped[str] = mapped_column(String(128), unique=True)
    provider: Mapped[str] = mapped_column(String(32))  # openai|anthropic|gemini|ollama|openai_compatible|mock
    model: Mapped[str] = mapped_column(String(255))
    base_url: Mapped[str | None] = mapped_column(String(500))
    api_key_env_var: Mapped[str | None] = mapped_column(String(128))
    temperature: Mapped[float] = mapped_column(Float, default=0.1)
    max_tokens: Mapped[int] = mapped_column(Integer, default=1500)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    capabilities: Mapped[dict] = mapped_column(JSONB, default=dict)


class AiUsageLog(UUIDPk, Timestamps, Base):
    __tablename__ = "ai_usage_logs"
    request_id: Mapped[str | None] = mapped_column(String(64), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(255))
    purpose: Mapped[str] = mapped_column(String(64))  # classify|answer|agent|report_narrative|...
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    cost_usd: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(16), default="success")
    error: Mapped[str | None] = mapped_column(Text)


class AgentExecution(UUIDPk, Timestamps, Base):
    __tablename__ = "agent_executions"
    request_id: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("conversations.id", ondelete="SET NULL"), index=True
    )
    intent: Mapped[str | None] = mapped_column(String(32))
    mode: Mapped[str | None] = mapped_column(String(16))
    capability: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="running")
    iterations: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str | None] = mapped_column(Text)
    trace: Mapped[list] = mapped_column(JSONB, default=list)
