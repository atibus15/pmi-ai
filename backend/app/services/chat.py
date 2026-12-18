# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/services/chat.py)
#   Purpose   : Chat service: validates page context through MCP, persists conversation/messages,
#               runs the orchestrator with timeout and cancellation, stores sources, attachments,
#               usage and execution trace.
#   Data flow : DF-2 (core), DF-3 (context validation)
#   Input     : message, conversation id, page context, Principal
#   Output    : assistant Message + SSE events via emit()
#   Used by   : api/v1/chat.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Chat service: conversation persistence, context validation, orchestration, cancellation."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator import AgentResult, Orchestrator
from app.agents.tools import ToolContext, ToolRegistry
from app.ai.gateway import build_llm_client
from app.ai.types import LLMMessage, UsageRecorder
from app.core.config import get_settings
from app.core.errors import NotFoundError, PermissionDeniedError
from app.core.logging import get_logger, request_id_var
from app.core.redis import get_redis
from app.mcp.client import McpClientProtocol, McpToolError
from app.models import AgentExecution, Conversation, Message, MessageAttachment, MessageSource
from app.schemas.chat import ChatContext
from app.security.permissions import P, Principal
from app.security.sanitization import sanitize_user_input
from app.services import pod_actions
from app.services.audit import audit
from app.services.usage import persist_usage

log = get_logger(__name__)
EmitFn = Callable[[str, dict[str, Any]], Awaitable[None]]
CANCEL_KEY = "chat:cancel:{}"


async def get_conversation_for_user(
    db: AsyncSession, principal: Principal, conversation_id: uuid.UUID, *, allow_admin: bool = True
) -> Conversation:
    conv = await db.get(Conversation, conversation_id)
    if conv is None or conv.deleted_at is not None:
        raise NotFoundError("Conversation not found")
    if conv.user_id != principal.user_id and not (allow_admin and principal.has(P.CONVERSATIONS_READ_ALL)):
        raise NotFoundError("Conversation not found")
    return conv


async def validate_context(
    context: ChatContext | None, principal: Principal, mcp: McpClientProtocol
) -> tuple[dict[str, str], list[str]]:
    """Verify every context identifier against the user's permissions via MCP; drop unverifiable ones."""
    if context is None:
        return {}, []
    out: dict[str, str] = {}
    warnings: list[str] = []
    if context.page:
        out["page"] = context.page
    checks = [("site_id", "get_site", "site_id"), ("device_id", "get_device", "device_id"),
              ("incident_id", "get_incident", "incident_id")]
    for field, tool, arg in checks:
        value = getattr(context, field)
        if not value:
            continue
        if field == "site_id" and not principal.can_access_site(value):
            raise PermissionDeniedError("You do not have access to the site in this page context")
        if not principal.has(P.CMS_READ):
            warnings.append(f"{field} ignored (no CMS access)")
            continue
        try:
            result = await mcp.call_tool(tool, {arg: value}, principal)
            data = result.get("data") or {}
            out[field] = value
            if field == "device_id" and isinstance(data, dict) and data.get("site_id") and "site_id" not in out:
                out["site_id"] = str(data["site_id"])
        except McpToolError as exc:
            if exc.code in {"forbidden", "not_found"}:
                raise PermissionDeniedError(f"The {field.replace('_id', '')} in this page context is not accessible") from exc
            warnings.append(f"{field} could not be verified ({exc.code}) and was ignored")
    return out, warnings


async def _history(db: AsyncSession, conversation_id: uuid.UUID, limit: int) -> list[LLMMessage]:
    rows = (
        await db.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id, Message.role.in_(["user", "assistant"]),
                   Message.status == "complete")
            .order_by(Message.created_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return [LLMMessage(m.role, m.content[:4000]) for m in reversed(rows)]


async def request_cancel(request_id: str, principal: Principal) -> bool:
    redis = get_redis()
    owner = await redis.get(f"chat:owner:{request_id}")
    if owner is None:
        return False
    if owner != str(principal.user_id):
        raise NotFoundError("Request not found")
    await redis.set(CANCEL_KEY.format(request_id), "1", ex=300)
    task = _RUNNING.get(request_id)
    if task is not None and not task.done():
        task.cancel()
    return True


_RUNNING: dict[str, asyncio.Task[Any]] = {}


async def _watch_cancel(request_id: str, task: asyncio.Task[Any]) -> None:
    redis = get_redis()
    while not task.done():
        try:
            if await redis.exists(CANCEL_KEY.format(request_id)):
                task.cancel()
                return
        except Exception:
            pass
        await asyncio.sleep(0.4)


class ChatService:
    def __init__(self, db: AsyncSession, principal: Principal, mcp: McpClientProtocol) -> None:
        self.db = db
        self.principal = principal
        self.mcp = mcp
        self.settings = get_settings()

    async def prepare(self, message: str, conversation_id: uuid.UUID | None, context: ChatContext | None) -> tuple[Conversation, str, dict[str, str], list[str]]:
        self.principal.require(P.CHAT_USE)
        text = sanitize_user_input(message)
        if not text:
            from app.core.errors import AppError

            raise AppError("Message is empty")
        ctx, warnings = await validate_context(context, self.principal, self.mcp)
        if conversation_id:
            conv = await get_conversation_for_user(self.db, self.principal, conversation_id, allow_admin=False)
            if ctx:
                conv.context = ctx
        else:
            conv = Conversation(user_id=self.principal.user_id, title=text[:60] or "New conversation", context=ctx)
            self.db.add(conv)
            await self.db.flush()
        return conv, text, ctx, warnings

    async def run(
        self,
        *,
        request_id: str,
        conversation: Conversation,
        text: str,
        context: dict[str, str],
        emit: EmitFn,
    ) -> tuple[Message, AgentResult | None]:
        request_id_var.set(request_id)
        started = time.perf_counter()
        conversation_id = conversation.id
        history = await _history(self.db, conversation.id, self.settings.conversation_history_messages)
        user_msg = Message(conversation_id=conversation.id, role="user", content=text, request_id=request_id, context=context)
        self.db.add(user_msg)
        execution = AgentExecution(request_id=request_id, user_id=self.principal.user_id,
                                   conversation_id=conversation.id, status="running")
        self.db.add(execution)
        await self.db.flush()
        execution_id = execution.id
        # Commit so the user message survives cancellation/errors.
        await self.db.commit()
        try:
            await get_redis().set(f"chat:owner:{request_id}", str(self.principal.user_id), ex=3600)
        except Exception:
            log.warning("redis_unavailable_cancel_disabled")

        recorder = UsageRecorder()
        streamed: list[str] = []

        async def tracking_emit(event: str, data: dict[str, Any]) -> None:
            if event == "message_delta":
                streamed.append(data.get("delta", ""))
            await emit(event, data)

        llm = await build_llm_client(self.db, recorder=recorder)
        tool_ctx = ToolContext(db=self.db, principal=self.principal, mcp=self.mcp, emit=tracking_emit,
                               conversation_id=conversation.id, agent_execution_id=execution.id)
        # Tell the model, truthfully, which Pod action buttons can appear (decided by code, not the LLM).
        user_texts = [text] + [m.content for m in reversed(history) if m.role == "user"]
        pods = pod_actions.detect_pods(user_texts)
        open_names = await pod_actions.open_actions(self.db, conversation_id, pods) if pod_actions.enabled_for(self.principal) else []
        principal = self.principal
        tool_ctx.answer_note = lambda sources: pod_actions.action_note(
            sources=sources, pods=pods, principal=principal, open_names=open_names, request=text,
            earlier=user_texts[1:])
        orchestrator = Orchestrator(llm, ToolRegistry(self.mcp), tool_ctx)
        result: AgentResult | None = None
        status, error = "complete", None
        task = asyncio.ensure_future(
            asyncio.wait_for(orchestrator.run(text, history, context), timeout=self.settings.agent_request_timeout_seconds)
        )
        _RUNNING[request_id] = task
        watcher = asyncio.ensure_future(_watch_cancel(request_id, task))
        try:
            result = await task
            content = result.content
        except asyncio.CancelledError:
            status, content = "cancelled", "".join(streamed) + "\n\n_Generation stopped._"
            if not task.cancelled():
                raise
        except TimeoutError:
            status, error = "error", "timeout"
            content = "".join(streamed) + "\n\n_The request timed out. Please try again or narrow the question._"
        except Exception as exc:
            log.exception("chat_failed")
            status, error = "error", type(exc).__name__
            content = "Sorry, something went wrong while processing your request. The error has been logged."
        finally:
            watcher.cancel()
            _RUNNING.pop(request_id, None)

        if status != "complete":
            # A cancelled/failed run may leave the session mid-operation: reset and reload.
            await self.db.rollback()
            reloaded = await self.db.get(Conversation, conversation_id)
            assert reloaded is not None
            conversation = reloaded
        assistant = Message(
            conversation_id=conversation_id,
            role="assistant",
            content=content.strip(),
            request_id=request_id,
            intent=result.intent if result else None,
            mode=result.mode if result else None,
            status=status,
            context=context,
            tool_activity=result.tool_activity if result else [],
            token_usage={"total_tokens": recorder.total_tokens},
        )
        self.db.add(assistant)
        await self.db.flush()
        sources = result.sources if result else tool_ctx.sources
        for s in sources:
            self.db.add(MessageSource(
                message_id=assistant.id, ref=int(s["ref"]), source_type="knowledge",
                document_id=uuid.UUID(str(s["document_id"])) if s.get("document_id") else None,
                chunk_id=uuid.UUID(str(s["chunk_id"])) if s.get("chunk_id") else None,
                issue_key=s.get("issue_key"), title=s.get("issue_title") or s.get("document_title") or "",
                excerpt=(s.get("excerpt") or s.get("content") or "")[:1000], score=s.get("score"),
                meta={"filename": s.get("filename"), "version": s.get("version"), "section": s.get("section")},
            ))
        for r in (result.reports if result else tool_ctx.reports):
            self.db.add(MessageAttachment(message_id=assistant.id, kind="report", report_id=uuid.UUID(r["report_id"]),
                                          name=r.get("title", "Report"), meta={"formats": r.get("formats", [])}))
        if status == "complete":
            # Offer confirmed Pod action buttons (deterministic; the LLM cannot trigger them).
            for action in pod_actions.suggest_actions(answer=content, sources=tool_ctx.sources,
                                                      pods=pods, principal=self.principal, request=text,
                                                      earlier=user_texts[1:]):
                self.db.add(MessageAttachment(message_id=assistant.id, kind=pod_actions.KIND, name=action["name"],
                                              meta=action["meta"]))
        conversation.updated_at = datetime.now(UTC)
        execution = await self.db.get(AgentExecution, execution_id) or execution
        execution.status = status
        execution.error = error
        execution.intent = result.intent if result else None
        execution.mode = result.mode if result else None
        execution.capability = result.capability if result else None
        execution.iterations = result.iterations if result else 0
        execution.tool_calls = result.tool_calls if result else 0
        execution.total_tokens = recorder.total_tokens
        execution.latency_ms = (time.perf_counter() - started) * 1000
        execution.trace = result.trace if result else []
        await persist_usage(self.db, recorder, user_id=self.principal.user_id, request_id=request_id)
        if result and result.flags:
            await audit(self.db, action="chat.security_flag", resource_type="conversation", resource_id=conversation.id,
                        actor_id=self.principal.user_id, outcome="flagged", details={"flags": result.flags})
        await self.db.commit()
        await self.db.refresh(assistant, attribute_names=["sources", "attachments"])
        return assistant, result
