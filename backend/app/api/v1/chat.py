# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/v1/chat.py)
#   Purpose   : Chat endpoints: blocking chat, SSE streaming (queue -> event stream, keep-alives,
#               disconnect handling) and cancellation.
#   Data flow : DF-2 entry point
#   Input     : ChatRequest
#   Output    : ChatResponse / text/event-stream
#   Used by   : widget (via Rails or directly), admin assistant
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Chat endpoints: blocking chat, SSE streaming chat and cancellation."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.api.deps import DB, CurrentUser
from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.errors import AppError
from app.core.logging import get_logger, request_id_var
from app.mcp.client import get_mcp_client
from app.schemas.chat import ChatRequest, ChatResponse
from app.security.ratelimit import check_rate_limit
from app.services.chat import ChatService, request_cancel
from app.services.serializers import message_out

router = APIRouter(tags=["chat"])
log = get_logger(__name__)
_BACKGROUND: set[asyncio.Task[None]] = set()


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str, ensure_ascii=False)}\n\n"


def _request_id(body: ChatRequest) -> str:
    return body.request_id or uuid.uuid4().hex


@router.post("/chat", response_model=ChatResponse)
async def chat(body: ChatRequest, db: DB, principal: CurrentUser) -> ChatResponse:
    await check_rate_limit(f"chat:{principal.user_id}", get_settings().rate_limit_chat_per_minute)
    request_id = _request_id(body)
    request_id_var.set(request_id)
    service = ChatService(db, principal, get_mcp_client())
    conv, text, ctx, _warnings = await service.prepare(body.message, body.conversation_id, body.context)

    async def noop(_: str, __: dict[str, Any]) -> None:
        return None

    msg, result = await service.run(request_id=request_id, conversation=conv, text=text, context=ctx, emit=noop)
    return ChatResponse(
        request_id=request_id,
        conversation_id=conv.id,
        message=await message_out(db, msg, user_id=principal.user_id),
        reports=result.reports if result else [],
    )


@router.post("/chat/stream")
async def chat_stream(body: ChatRequest, principal: CurrentUser) -> StreamingResponse:
    await check_rate_limit(f"chat:{principal.user_id}", get_settings().rate_limit_chat_per_minute)
    request_id = _request_id(body)
    request_id_var.set(request_id)
    session = get_sessionmaker()()
    try:
        service = ChatService(session, principal, get_mcp_client())
        conv, text, ctx, warnings = await service.prepare(body.message, body.conversation_id, body.context)
        await session.commit()
    except Exception:
        await session.rollback()
        await session.close()
        raise

    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

    async def emit(event: str, data: dict[str, Any]) -> None:
        await queue.put((event, data))

    async def runner() -> None:
        request_id_var.set(request_id)
        try:
            msg, _ = await service.run(request_id=request_id, conversation=conv, text=text, context=ctx, emit=emit)
            out = await message_out(session, msg, user_id=principal.user_id)
            for a in out.attachments:
                await queue.put(("attachment", {**a.meta, "id": str(a.id), "kind": a.kind,
                                                "report_id": str(a.report_id) if a.report_id else None, "title": a.name}))
            await queue.put(("done", {"request_id": request_id, "conversation_id": str(conv.id), "status": msg.status,
                                      "message": out.model_dump(mode="json")}))
        except Exception as exc:
            log.exception("stream_failed")
            code = exc.code if isinstance(exc, AppError) else "internal_error"
            await queue.put(("error", {"code": code, "message": "The request failed."}))
            await queue.put(("done", {"request_id": request_id, "conversation_id": str(conv.id), "status": "error"}))
        finally:
            await session.close()
            await queue.put(None)

    async def gen() -> AsyncIterator[str]:
        yield _sse("status", {"stage": "accepted", "message": "Request accepted", "request_id": request_id,
                              "conversation_id": str(conv.id), "context": ctx, "warnings": warnings})
        task = asyncio.create_task(runner())
        finished = False
        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if item is None:
                    finished = True
                    break
                yield _sse(*item)
        finally:
            if not finished:
                # Client disconnected: stop generation; the runner persists the partial answer.
                from app.services.chat import _RUNNING

                running = _RUNNING.get(request_id)
                if running is not None and not running.done():
                    running.cancel()
            # Keep a strong reference until the runner has persisted its result.
            _BACKGROUND.add(task)
            task.add_done_callback(_BACKGROUND.discard)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "X-Request-ID": request_id},
    )


@router.post("/chat/{request_id}/cancel")
async def cancel(request_id: str, principal: CurrentUser) -> dict[str, Any]:
    if not request_id.replace("-", "").isalnum() or len(request_id) > 64:
        raise AppError("Invalid request id")
    ok = await request_cancel(request_id, principal)
    return {"request_id": request_id, "cancelled": ok}
