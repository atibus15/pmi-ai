# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/v1/admin.py)
#   Purpose   : Administration API: overview, CMS connections, MCP tool
#               discovery/testing/executions, AI providers, usage, agent executions, users/roles,
#               feedback, audit logs, settings.
#   Data flow : DF-8, DF-9
#   Input     : admin requests
#   Output    : configuration + statistics (never secrets)
#   Used by   : admin dashboard
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Administration API. Secrets are never returned - only env var *names* are stored and shown."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Date, cast, func, select

from app.ai.gateway import API_KEY_ENV_RE, LITELLM_PREFIX
from app.api.deps import DB, EMAIL_PATTERN, require
from app.core.errors import AppError, ConflictError, NotFoundError
from app.mcp.client import CMS_TOOL_NAMES, McpClient, McpToolError, get_mcp_client
from app.models import (
    AgentExecution,
    AiProvider,
    AiUsageLog,
    AuditLog,
    CmsConnection,
    CmsEndpointMapping,
    Conversation,
    Feedback,
    KnowledgeChunk,
    KnowledgeDocument,
    Message,
    Permission,
    Report,
    Role,
    SystemSetting,
    ToolExecution,
    User,
    UserSiteAccess,
)
from app.security.passwords import hash_password, validate_password_strength
from app.security.permissions import P, Principal
from app.services.audit import audit

router = APIRouter(prefix="/admin", tags=["admin"])
Config = Annotated[Principal, Depends(require(P.ADMIN_CONFIG))]
Users = Annotated[Principal, Depends(require(P.ADMIN_USERS))]
Auditor = Annotated[Principal, Depends(require(P.ADMIN_AUDIT))]
UsageReader = Annotated[Principal, Depends(require(P.ADMIN_USAGE))]
Tester = Annotated[Principal, Depends(require(P.MCP_TEST))]
FeedbackMgr = Annotated[Principal, Depends(require(P.FEEDBACK_MANAGE))]


# ------------------------------------------------------------------------------------- overview
@router.get("/overview")
async def overview(db: DB, _: UsageReader) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=1)

    async def count(model: Any, *where: Any) -> int:
        return int((await db.execute(select(func.count()).select_from(model).where(*where))).scalar() or 0)

    usage = (await db.execute(select(func.coalesce(func.sum(AiUsageLog.total_tokens), 0), func.avg(AiUsageLog.latency_ms))
                              .where(AiUsageLog.created_at >= since))).one()
    from app.api.health import readiness_checks

    return {
        "health": await readiness_checks(),
        "counts": {
            "users": await count(User),
            "conversations": await count(Conversation, Conversation.deleted_at.is_(None)),
            "messages_24h": await count(Message, Message.created_at >= since),
            "documents": await count(KnowledgeDocument, KnowledgeDocument.deleted_at.is_(None)),
            "chunks": await count(KnowledgeChunk, KnowledgeChunk.is_current.is_(True)),
            "reports": await count(Report),
            "reports_running": await count(Report, Report.status.in_(["queued", "running"])),
            "tool_calls_24h": await count(ToolExecution, ToolExecution.created_at >= since),
            "tool_errors_24h": await count(ToolExecution, ToolExecution.created_at >= since, ToolExecution.status != "success"),
            "negative_feedback": await count(Feedback, Feedback.rating < 0, Feedback.status == "new"),
        },
        "tokens_24h": int(usage[0] or 0),
        "avg_llm_latency_ms_24h": round(float(usage[1] or 0), 1),
    }


# ------------------------------------------------------------------------------------------ CMS
class EndpointIn(BaseModel):
    operation: Literal[CMS_TOOL_NAMES]  # type: ignore[valid-type]
    path: str = Field(pattern=r"^/[A-Za-z0-9_\-./{}]*$", max_length=500)
    query_params: dict[str, str] = Field(default_factory=dict)
    items_path: str | None = Field(default=None, max_length=128)
    entity: str | None = Field(default=None, max_length=64)
    paginated: bool = False


class CmsConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    base_url: str = Field(pattern=r"^https?://[A-Za-z0-9.\-]+(:\d+)?(/.*)?$", max_length=500)
    auth_type: Literal["none", "api_key", "query", "bearer", "basic"] = "api_key"
    auth_header: str = Field(default="X-API-Key", pattern=r"^[A-Za-z0-9\-]{1,64}$")
    secret_env_var: str | None = Field(default=None, pattern=r"^CMS_[A-Z0-9_]{1,60}$")
    allowed_hosts: list[str] = Field(default_factory=list)
    timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    max_retries: int = Field(default=2, ge=0, le=5)
    page_size: int = Field(default=100, ge=1, le=1000)
    max_pages: int = Field(default=20, ge=1, le=200)
    is_active: bool = True
    field_mappings: dict[str, dict[str, str]] = Field(default_factory=dict)
    endpoints: list[EndpointIn] = Field(default_factory=list)

    @field_validator("endpoints")
    @classmethod
    def _unique(cls, v: list[EndpointIn]) -> list[EndpointIn]:
        ops = [e.operation for e in v]
        if len(ops) != len(set(ops)):
            raise ValueError("duplicate operations")
        for e in v:
            if ".." in e.path or "//" in e.path:
                raise ValueError(f"invalid path {e.path}")
        return v


def _cms_out(c: CmsConnection) -> dict[str, Any]:
    return {
        "id": str(c.id), "name": c.name, "base_url": c.base_url, "auth_type": c.auth_type, "auth_header": c.auth_header,
        "secret_env_var": c.secret_env_var, "secret_configured": None, "allowed_hosts": c.allowed_hosts,
        "timeout_seconds": c.timeout_seconds, "max_retries": c.max_retries, "page_size": c.page_size,
        "max_pages": c.max_pages, "is_active": c.is_active, "is_mock": c.is_mock, "field_mappings": c.field_mappings,
        "endpoints": [{"operation": e.operation, "path": e.path, "query_params": e.query_params, "items_path": e.items_path,
                       "entity": e.entity, "paginated": e.paginated} for e in c.endpoints],
        "updated_at": c.updated_at,
    }


@router.get("/cms/connections")
async def list_cms(db: DB, _: Config) -> dict[str, Any]:
    rows = (await db.execute(select(CmsConnection).order_by(CmsConnection.name))).scalars().all()
    return {"connections": [_cms_out(c) for c in rows],
            "note": "When no active connection exists, the MCP server uses its YAML mapping (mcp-server/config/cms_mapping.yaml)."}


@router.put("/cms/connections/{name}")
async def upsert_cms(name: str, body: CmsConnectionIn, db: DB, principal: Config) -> dict[str, Any]:
    if body.name != name:
        raise AppError("Name in path and body must match")
    conn = (await db.execute(select(CmsConnection).where(CmsConnection.name == name))).scalar_one_or_none()
    if conn is None:
        conn = CmsConnection(name=name)
        db.add(conn)
    for field in ("base_url", "auth_type", "auth_header", "secret_env_var", "allowed_hosts", "timeout_seconds",
                  "max_retries", "page_size", "max_pages", "is_active", "field_mappings"):
        setattr(conn, field, getattr(body, field))
    conn.is_mock = "mock-cms" in body.base_url
    if body.is_active:
        others = (await db.execute(select(CmsConnection).where(CmsConnection.name != name))).scalars().all()
        for o in others:
            o.is_active = False
    await db.flush()
    conn.endpoints = [CmsEndpointMapping(operation=e.operation, path=e.path, query_params=e.query_params,
                                         items_path=e.items_path, entity=e.entity, paginated=e.paginated) for e in body.endpoints]
    await db.flush()
    await audit(db, action="cms.connection.update", resource_type="cms_connection", resource_id=conn.id,
                actor_id=principal.user_id, details={"base_url": body.base_url, "endpoints": len(body.endpoints)})
    return _cms_out(conn)


@router.delete("/cms/connections/{name}", status_code=204)
async def delete_cms(name: str, db: DB, principal: Config) -> None:
    conn = (await db.execute(select(CmsConnection).where(CmsConnection.name == name))).scalar_one_or_none()
    if conn is None:
        raise NotFoundError("Connection not found")
    await db.delete(conn)
    await audit(db, action="cms.connection.delete", resource_type="cms_connection", resource_id=conn.id, actor_id=principal.user_id)


@router.post("/cms/test")
async def test_cms(db: DB, principal: Config) -> dict[str, Any]:
    started = datetime.now(UTC)
    try:
        result = await get_mcp_client().call_tool("get_system_health", {}, principal)
        return {"ok": True, "latency_ms": (datetime.now(UTC) - started).total_seconds() * 1000,
                "meta": result.get("meta"), "data": result.get("data")}
    except McpToolError as exc:
        return {"ok": False, "error": str(exc), "code": exc.code}


# ------------------------------------------------------------------------------------------ MCP
@router.get("/mcp/tools")
async def mcp_tools(principal: Tester, refresh: bool = False) -> dict[str, Any]:
    from app.agents.tools import CAPABILITY_TOOLS, INTERNAL_TOOLS, MCP_TOOL_PERMISSIONS

    client = McpClient()
    try:
        tools = await client.list_tools(principal, refresh=refresh)
        error = None
    except Exception as exc:
        tools, error = [], f"{type(exc).__name__}: {str(exc)[:200]}"
    caps = {name: sorted(c for c, names in CAPABILITY_TOOLS.items() if name in names)
            for name in [*CMS_TOOL_NAMES, *INTERNAL_TOOLS]}
    return {
        "server_url": client.url,
        "error": error,
        "mcp_tools": [{"name": t.name, "description": t.description, "input_schema": t.input_schema,
                       "permission": MCP_TOOL_PERMISSIONS.get(t.name), "allowlisted": t.name in CMS_TOOL_NAMES,
                       "capabilities": caps.get(t.name, [])} for t in tools],
        "internal_tools": [{"name": t.name, "description": t.description, "input_schema": t.args_model.model_json_schema(),
                            "permission": t.permission, "capabilities": caps.get(t.name, [])} for t in INTERNAL_TOOLS.values()],
    }


class ToolTestIn(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.post("/mcp/tools/{name}/test")
async def test_tool(name: str, body: ToolTestIn, db: DB, principal: Tester) -> dict[str, Any]:
    from app.agents.tools import INTERNAL_TOOLS, ToolContext, ToolExecutor, ToolRegistry
    from app.ai.types import ToolCall

    if name not in CMS_TOOL_NAMES and name not in INTERNAL_TOOLS:
        raise NotFoundError("Unknown tool")
    if name in {"generate_report"}:
        raise AppError("generate_report cannot be run from the tool tester; use the Reports page")
    events: list[dict[str, Any]] = []

    async def emit(event: str, data: dict[str, Any]) -> None:
        events.append({"event": event, "data": data})

    mcp = get_mcp_client()
    registry = ToolRegistry(mcp)
    await registry.load_mcp(principal)
    ctx = ToolContext(db=db, principal=principal, mcp=mcp, emit=emit)
    executor = ToolExecutor(registry, ctx, {name})
    outcome = await executor.execute(ToolCall.new(name, body.arguments))
    await audit(db, action="mcp.tool.test", resource_type="tool", resource_id=name, actor_id=principal.user_id,
                outcome=outcome.status)
    return {"status": outcome.status, "latency_ms": round(outcome.latency_ms, 1), "result": outcome.result}


@router.get("/mcp/executions")
async def tool_executions(db: DB, _: Auditor, tool: str | None = None, status: str | None = None,
                          limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
    stmt = select(ToolExecution, User.email).outerjoin(User, User.id == ToolExecution.user_id)
    if tool:
        stmt = stmt.where(ToolExecution.tool_name == tool)
    if status:
        stmt = stmt.where(ToolExecution.status == status)
    rows = (await db.execute(stmt.order_by(ToolExecution.created_at.desc()).limit(limit))).all()
    return [{"id": str(t.id), "created_at": t.created_at, "tool": t.tool_name, "source": t.tool_source, "status": t.status,
             "arguments": t.arguments, "summary": t.result_summary, "error": t.error, "latency_ms": t.latency_ms,
             "request_id": t.request_id, "user": email} for t, email in rows]


# ------------------------------------------------------------------------------------ providers
class ProviderIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    provider: Literal["openai", "anthropic", "gemini", "ollama", "openai_compatible", "mock"]
    model: str = Field(min_length=1, max_length=255)
    base_url: str | None = Field(default=None, pattern=r"^https?://[A-Za-z0-9.\-]+(:\d+)?(/.*)?$", max_length=500)
    api_key_env_var: str | None = Field(default=None, max_length=128)
    temperature: float = Field(default=0.1, ge=0, le=2)
    max_tokens: int = Field(default=1500, ge=64, le=32000)
    is_default: bool = False
    is_enabled: bool = True

    @field_validator("api_key_env_var")
    @classmethod
    def _env(cls, v: str | None) -> str | None:
        if v is not None and not API_KEY_ENV_RE.match(v):
            raise ValueError("env var must match LLM_*, OPENAI_*, ANTHROPIC_*, GEMINI_*, GOOGLE_* or OLLAMA_*")
        return v


def _provider_out(p: AiProvider) -> dict[str, Any]:
    import os

    return {"id": str(p.id), "name": p.name, "provider": p.provider, "model": p.model, "base_url": p.base_url,
            "api_key_env_var": p.api_key_env_var,
            "api_key_configured": bool(p.api_key_env_var and os.environ.get(p.api_key_env_var)),
            "temperature": p.temperature, "max_tokens": p.max_tokens, "is_default": p.is_default,
            "is_enabled": p.is_enabled, "updated_at": p.updated_at}


@router.get("/providers")
async def list_providers(db: DB, _: Config) -> dict[str, Any]:
    from app.core.config import get_settings

    s = get_settings()
    rows = (await db.execute(select(AiProvider).order_by(AiProvider.name))).scalars().all()
    return {"providers": [_provider_out(p) for p in rows],
            "environment_default": {"provider": s.llm_provider, "model": s.llm_model, "base_url": s.llm_base_url,
                                    "api_key_configured": bool(s.llm_api_key), "fallback_enabled": s.llm_fallback_enabled},
            "supported": sorted([*LITELLM_PREFIX, "mock"])}


@router.post("/providers", status_code=201)
async def create_provider(body: ProviderIn, db: DB, principal: Config) -> dict[str, Any]:
    if (await db.execute(select(AiProvider).where(AiProvider.name == body.name))).scalar_one_or_none():
        raise ConflictError("Provider name already exists")
    p = AiProvider(**body.model_dump())
    db.add(p)
    if body.is_default:
        for other in (await db.execute(select(AiProvider))).scalars():
            if other is not p:
                other.is_default = False
    await db.flush()
    await audit(db, action="provider.create", resource_type="ai_provider", resource_id=p.id, actor_id=principal.user_id,
                details=body.model_dump(exclude={"api_key_env_var"}))
    return _provider_out(p)


@router.put("/providers/{provider_id}")
async def update_provider(provider_id: uuid.UUID, body: ProviderIn, db: DB, principal: Config) -> dict[str, Any]:
    p = await db.get(AiProvider, provider_id)
    if p is None:
        raise NotFoundError("Provider not found")
    for k, v in body.model_dump().items():
        setattr(p, k, v)
    if body.is_default:
        for other in (await db.execute(select(AiProvider).where(AiProvider.id != p.id))).scalars():
            other.is_default = False
    await audit(db, action="provider.update", resource_type="ai_provider", resource_id=p.id, actor_id=principal.user_id)
    return _provider_out(p)


@router.delete("/providers/{provider_id}", status_code=204)
async def delete_provider(provider_id: uuid.UUID, db: DB, principal: Config) -> None:
    p = await db.get(AiProvider, provider_id)
    if p is None:
        raise NotFoundError("Provider not found")
    await db.delete(p)
    await audit(db, action="provider.delete", resource_type="ai_provider", resource_id=provider_id, actor_id=principal.user_id)


@router.post("/providers/test")
async def test_provider(db: DB, principal: Config) -> dict[str, Any]:
    from app.ai.gateway import build_llm_client
    from app.ai.types import LLMMessage, UsageRecorder
    from app.services.usage import persist_usage

    recorder = UsageRecorder()
    try:
        client = await build_llm_client(db, recorder=recorder)
        resp = await client.complete([LLMMessage("system", "Reply with the single word: pong"), LLMMessage("user", "ping")],
                                     purpose="provider_test", max_tokens=10, hints={"intent": "general"})
        result = {"ok": True, "provider": resp.provider, "model": resp.model, "latency_ms": round(resp.latency_ms, 1),
                  "reply": resp.content[:200], "tokens": resp.usage.total_tokens}
    except Exception as exc:
        result = {"ok": False, "error": str(exc)[:300]}
    await persist_usage(db, recorder, user_id=principal.user_id, request_id="provider-test")
    return result


# ---------------------------------------------------------------------------------------- usage
@router.get("/usage")
async def usage(db: DB, _: UsageReader, days: int = Query(14, ge=1, le=180)) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=days)
    day = cast(AiUsageLog.created_at, Date)
    daily = (await db.execute(
        select(day, func.sum(AiUsageLog.prompt_tokens), func.sum(AiUsageLog.completion_tokens), func.count(),
               func.avg(AiUsageLog.latency_ms), func.coalesce(func.sum(AiUsageLog.cost_usd), 0))
        .where(AiUsageLog.created_at >= since).group_by(day).order_by(day))).all()
    by_model = (await db.execute(
        select(AiUsageLog.provider, AiUsageLog.model, AiUsageLog.purpose, func.count(), func.sum(AiUsageLog.total_tokens),
               func.avg(AiUsageLog.latency_ms), func.percentile_cont(0.95).within_group(AiUsageLog.latency_ms))
        .where(AiUsageLog.created_at >= since)
        .group_by(AiUsageLog.provider, AiUsageLog.model, AiUsageLog.purpose))).all()
    errors = (await db.execute(select(func.count()).select_from(AiUsageLog)
                               .where(AiUsageLog.created_at >= since, AiUsageLog.status != "success"))).scalar()
    agent = (await db.execute(
        select(func.count(), func.avg(AgentExecution.latency_ms), func.avg(AgentExecution.tool_calls),
               func.percentile_cont(0.95).within_group(AgentExecution.latency_ms))
        .where(AgentExecution.created_at >= since))).one()
    intents = (await db.execute(select(AgentExecution.intent, func.count()).where(AgentExecution.created_at >= since)
                                .group_by(AgentExecution.intent))).all()
    return {
        "days": days,
        "daily": [{"date": str(d), "prompt_tokens": int(p or 0), "completion_tokens": int(c or 0), "calls": int(n),
                   "avg_latency_ms": round(float(lat or 0), 1), "cost_usd": round(float(cost or 0), 4)}
                  for d, p, c, n, lat, cost in daily],
        "by_model": [{"provider": pr, "model": m, "purpose": pu, "calls": int(n), "tokens": int(t or 0),
                      "avg_latency_ms": round(float(a or 0), 1), "p95_latency_ms": round(float(p95 or 0), 1)}
                     for pr, m, pu, n, t, a, p95 in by_model],
        "errors": int(errors or 0),
        "agent": {"requests": int(agent[0] or 0), "avg_latency_ms": round(float(agent[1] or 0), 1),
                  "avg_tool_calls": round(float(agent[2] or 0), 2), "p95_latency_ms": round(float(agent[3] or 0), 1)},
        "intents": {str(i): int(n) for i, n in intents},
    }


@router.get("/agent-executions")
async def agent_executions(db: DB, _: Auditor, limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
    rows = (await db.execute(select(AgentExecution, User.email).outerjoin(User, User.id == AgentExecution.user_id)
                             .order_by(AgentExecution.created_at.desc()).limit(limit))).all()
    return [{"id": str(a.id), "request_id": a.request_id, "user": email, "intent": a.intent, "mode": a.mode,
             "capability": a.capability, "status": a.status, "iterations": a.iterations, "tool_calls": a.tool_calls,
             "total_tokens": a.total_tokens, "latency_ms": a.latency_ms, "error": a.error, "trace": a.trace,
             "created_at": a.created_at} for a, email in rows]


# ---------------------------------------------------------------------------------------- users
class UserIn(BaseModel):
    email: str = Field(pattern=EMAIL_PATTERN, max_length=255)
    display_name: str = Field(default="", max_length=255)
    password: str | None = Field(default=None, max_length=256)
    roles: list[str] = Field(default_factory=lambda: ["viewer"])
    site_ids: list[str] = Field(default_factory=list)
    all_sites: bool = False
    is_active: bool = True


class UserPatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=256)
    roles: list[str] | None = None
    site_ids: list[str] | None = None
    all_sites: bool | None = None
    is_active: bool | None = None


def _user_out(u: User) -> dict[str, Any]:
    return {"id": str(u.id), "email": u.email, "display_name": u.display_name, "auth_source": u.auth_source,
            "is_active": u.is_active, "all_sites": u.all_sites, "roles": sorted(r.name for r in u.roles),
            "site_ids": sorted(a.site_id for a in u.site_access), "last_login_at": u.last_login_at,
            "created_at": u.created_at, "external_id": u.external_id}


async def _roles(db: DB, names: list[str]) -> list[Role]:
    roles = list((await db.execute(select(Role).where(Role.name.in_(names)))).scalars())
    missing = set(names) - {r.name for r in roles}
    if missing:
        raise AppError(f"Unknown roles: {sorted(missing)}")
    return roles


def _check_password(pw: str) -> None:
    problems = validate_password_strength(pw)
    if problems:
        raise AppError("Password must contain " + ", ".join(problems))


@router.get("/users")
async def list_users(db: DB, _: Users, q: str | None = Query(None, max_length=100)) -> list[dict[str, Any]]:
    stmt = select(User)
    if q:
        safe = q.replace("%", "").replace("_", "")
        stmt = stmt.where(User.email.ilike(f"%{safe}%") | User.display_name.ilike(f"%{safe}%"))
    return [_user_out(u) for u in (await db.execute(stmt.order_by(User.email).limit(500))).scalars()]


@router.post("/users", status_code=201)
async def create_user(body: UserIn, db: DB, principal: Users) -> dict[str, Any]:
    if (await db.execute(select(User).where(User.email == body.email.lower()))).scalar_one_or_none():
        raise ConflictError("Email already exists")
    if body.password:
        _check_password(body.password)
    user = User(email=body.email.lower(), display_name=body.display_name, auth_source="local",
                password_hash=hash_password(body.password) if body.password else None, is_active=body.is_active,
                all_sites=body.all_sites, roles=await _roles(db, body.roles),
                site_access=[UserSiteAccess(site_id=s) for s in dict.fromkeys(body.site_ids)])
    db.add(user)
    await db.flush()
    await audit(db, action="user.create", resource_type="user", resource_id=user.id, actor_id=principal.user_id,
                details={"email": user.email, "roles": body.roles, "sites": body.site_ids})
    return _user_out(user)


@router.patch("/users/{user_id}")
async def update_user(user_id: uuid.UUID, body: UserPatch, db: DB, principal: Users) -> dict[str, Any]:
    user = await db.get(User, user_id)
    if user is None:
        raise NotFoundError("User not found")
    if user.id == principal.user_id and (body.is_active is False or (body.roles is not None and "admin" not in body.roles)):
        raise AppError("You cannot disable or demote your own account")
    if body.display_name is not None:
        user.display_name = body.display_name
    if body.password:
        if user.auth_source != "local":
            raise AppError("Passwords can only be set for local users")
        _check_password(body.password)
        user.password_hash = hash_password(body.password)
    if body.roles is not None:
        user.roles = await _roles(db, body.roles)
    if body.site_ids is not None:
        user.site_access = [UserSiteAccess(site_id=s) for s in dict.fromkeys(body.site_ids)]
    if body.all_sites is not None:
        user.all_sites = body.all_sites
    if body.is_active is not None:
        user.is_active = body.is_active
    await db.flush()
    await audit(db, action="user.update", resource_type="user", resource_id=user.id, actor_id=principal.user_id,
                details=body.model_dump(exclude={"password"}, exclude_none=True) | {"password_changed": bool(body.password)})
    return _user_out(user)


@router.get("/roles")
async def list_roles(db: DB, _: Users) -> dict[str, Any]:
    roles = (await db.execute(select(Role).order_by(Role.name))).scalars().all()
    perms = (await db.execute(select(Permission).order_by(Permission.code))).scalars().all()
    return {"roles": [{"id": str(r.id), "name": r.name, "description": r.description, "is_system": r.is_system,
                       "permissions": sorted(p.code for p in r.permissions)} for r in roles],
            "permissions": [{"code": p.code, "description": p.description} for p in perms]}


class RolePermissionsIn(BaseModel):
    permissions: list[str]


@router.put("/roles/{name}")
async def update_role(name: str, body: RolePermissionsIn, db: DB, principal: Users) -> dict[str, Any]:
    role = (await db.execute(select(Role).where(Role.name == name))).scalar_one_or_none()
    if role is None:
        raise NotFoundError("Role not found")
    if role.name == "admin":
        raise AppError("The admin role always has all permissions")
    perms = list((await db.execute(select(Permission).where(Permission.code.in_(body.permissions)))).scalars())
    if len(perms) != len(set(body.permissions)):
        raise AppError("Unknown permission code")
    role.permissions = perms
    await audit(db, action="role.update", resource_type="role", resource_id=role.id, actor_id=principal.user_id,
                details={"permissions": body.permissions})
    return {"name": role.name, "permissions": sorted(p.code for p in perms)}


# -------------------------------------------------------------------------------------- feedback
@router.get("/feedback")
async def list_feedback(db: DB, _: FeedbackMgr, status: str | None = None, rating: int | None = None,
                        limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
    stmt = (select(Feedback, Message, User.email).join(Message, Message.id == Feedback.message_id)
            .join(User, User.id == Feedback.user_id))
    if status:
        stmt = stmt.where(Feedback.status == status)
    if rating:
        stmt = stmt.where(Feedback.rating == rating)
    rows = (await db.execute(stmt.order_by(Feedback.created_at.desc()).limit(limit))).all()
    return [{"id": str(f.id), "rating": f.rating, "comment": f.comment, "status": f.status, "created_at": f.created_at,
             "user": email, "message_id": str(m.id), "conversation_id": str(m.conversation_id), "intent": m.intent,
             "answer_excerpt": m.content[:500]} for f, m, email in rows]


class FeedbackPatch(BaseModel):
    status: Literal["new", "reviewed"]


@router.patch("/feedback/{feedback_id}")
async def update_feedback(feedback_id: uuid.UUID, body: FeedbackPatch, db: DB, _: FeedbackMgr) -> dict[str, str]:
    fb = await db.get(Feedback, feedback_id)
    if fb is None:
        raise NotFoundError("Feedback not found")
    fb.status = body.status
    return {"status": fb.status}


# ----------------------------------------------------------------------------------------- audit
@router.get("/audit-logs")
async def audit_logs(db: DB, _: Auditor, action: str | None = Query(None, max_length=128),
                     resource_type: str | None = Query(None, max_length=64), outcome: str | None = None,
                     limit: int = Query(200, ge=1, le=1000), offset: int = Query(0, ge=0)) -> list[dict[str, Any]]:
    stmt = select(AuditLog, User.email).outerjoin(User, User.id == AuditLog.actor_id)
    if action:
        stmt = stmt.where(AuditLog.action.ilike(f"{action.replace('%', '')}%"))
    if resource_type:
        stmt = stmt.where(AuditLog.resource_type == resource_type)
    if outcome:
        stmt = stmt.where(AuditLog.outcome == outcome)
    rows = (await db.execute(stmt.order_by(AuditLog.created_at.desc()).limit(limit).offset(offset))).all()
    return [{"id": str(a.id), "created_at": a.created_at, "actor": email, "action": a.action,
             "resource_type": a.resource_type, "resource_id": a.resource_id, "outcome": a.outcome,
             "request_id": a.request_id, "ip_address": a.ip_address, "details": a.details} for a, email in rows]


# -------------------------------------------------------------------------------------- settings
EDITABLE_SETTINGS: dict[str, str] = {
    "assistant.suggested_questions": "Suggested questions shown in the chat widget (list of strings)",
    "assistant.welcome_message": "Greeting shown when a conversation starts",
    "assistant.branding": "Widget branding: {title, primary, secondary}",
    "retention.reports_days": "Days before generated reports expire",
    "retention.conversations_days": "Days before inactive conversations are purged",
    "retention.audit_days": "Days audit logs are retained",
    "rag.top_k": "Number of knowledge chunks given to the model",
}


@router.get("/settings")
async def get_settings_(db: DB, _: Config) -> list[dict[str, Any]]:
    rows = {s.key: s for s in (await db.execute(select(SystemSetting))).scalars()}
    return [{"key": k, "description": d, "value": rows[k].value.get("v") if k in rows else None,
             "updated_at": rows[k].updated_at if k in rows else None} for k, d in EDITABLE_SETTINGS.items()]


class SettingIn(BaseModel):
    value: Any


@router.put("/settings/{key}")
async def put_setting(key: str, body: SettingIn, db: DB, principal: Config) -> dict[str, Any]:
    if key not in EDITABLE_SETTINGS:
        raise NotFoundError("Unknown setting")
    if key.startswith("retention.") or key == "rag.top_k":
        if not isinstance(body.value, int) or not 1 <= body.value <= 3650:
            raise AppError("Value must be an integer between 1 and 3650")
    if key == "assistant.suggested_questions" and (
        not isinstance(body.value, list) or len(body.value) > 8 or not all(isinstance(q, str) and len(q) <= 200 for q in body.value)
    ):
        raise AppError("Suggested questions must be a list of up to 8 strings")
    row = await db.get(SystemSetting, key)
    if row is None:
        row = SystemSetting(key=key, description=EDITABLE_SETTINGS[key])
        db.add(row)
    row.value, row.updated_by = {"v": body.value}, principal.user_id
    await audit(db, action="settings.update", resource_type="system_setting", resource_id=key, actor_id=principal.user_id,
                details={"value": body.value})
    return {"key": key, "value": body.value}
