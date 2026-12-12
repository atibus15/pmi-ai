# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/v1/conversations.py)
#   Purpose   : Conversation list/create/get/rename/archive/delete and message feedback, with
#               ownership checks.
#   Data flow : DF-2
#   Input     : conversation ids, feedback
#   Output    : conversation/message JSON
#   Used by   : widget history, admin Conversations page
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from app.api.deps import DB, CurrentUser
from app.core.errors import NotFoundError
from app.mcp.client import get_mcp_client
from app.models import Conversation, Feedback, Message, User
from app.schemas.chat import ConversationCreate, ConversationDetail, ConversationOut, ConversationUpdate, FeedbackIn
from app.security.permissions import P
from app.services.audit import audit
from app.services.chat import get_conversation_for_user, validate_context
from app.services.serializers import message_out

router = APIRouter(tags=["conversations"])


def _out(c: Conversation, count: int | None = None, owner: str | None = None) -> ConversationOut:
    return ConversationOut(id=c.id, title=c.title, created_at=c.created_at, updated_at=c.updated_at,
                           is_archived=c.is_archived, context=c.context or {}, message_count=count, owner_email=owner)


@router.get("/conversations", response_model=list[ConversationOut])
async def list_conversations(
    db: DB,
    principal: CurrentUser,
    all_users: bool = Query(False, alias="all"),
    archived: bool = False,
    q: str | None = Query(None, max_length=100),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> list[ConversationOut]:
    counts = (
        select(Message.conversation_id, func.count(Message.id).label("n")).group_by(Message.conversation_id).subquery()
    )
    stmt = (
        select(Conversation, counts.c.n, User.email)
        .outerjoin(counts, counts.c.conversation_id == Conversation.id)
        .join(User, User.id == Conversation.user_id)
        .where(Conversation.deleted_at.is_(None), Conversation.is_archived.is_(archived))
    )
    if all_users:
        principal.require(P.CONVERSATIONS_READ_ALL)
    else:
        stmt = stmt.where(Conversation.user_id == principal.user_id)
    if q:
        stmt = stmt.where(Conversation.title.ilike(f"%{q.replace('%', '').replace('_', '')}%"))
    rows = (await db.execute(stmt.order_by(Conversation.updated_at.desc()).limit(limit).offset(offset))).all()
    return [_out(c, n or 0, email if all_users else None) for c, n, email in rows]


@router.post("/conversations", response_model=ConversationOut, status_code=201)
async def create_conversation(body: ConversationCreate, db: DB, principal: CurrentUser) -> ConversationOut:
    principal.require(P.CHAT_USE)
    ctx, _ = await validate_context(body.context, principal, get_mcp_client())
    conv = Conversation(user_id=principal.user_id, title=body.title or "New conversation", context=ctx)
    db.add(conv)
    await db.flush()
    return _out(conv, 0)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(conversation_id: uuid.UUID, db: DB, principal: CurrentUser) -> ConversationDetail:
    conv = await get_conversation_for_user(db, principal, conversation_id)
    if conv.user_id != principal.user_id:
        await audit(db, action="conversation.admin_view", resource_type="conversation", resource_id=conv.id,
                    actor_id=principal.user_id)
    msgs = (
        await db.execute(select(Message).where(Message.conversation_id == conv.id).order_by(Message.created_at))
    ).scalars().all()
    out = [await message_out(db, m, user_id=principal.user_id) for m in msgs]
    base = _out(conv, len(msgs))
    return ConversationDetail(**base.model_dump(), messages=out)


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
async def update_conversation(conversation_id: uuid.UUID, body: ConversationUpdate, db: DB, principal: CurrentUser) -> ConversationOut:
    conv = await get_conversation_for_user(db, principal, conversation_id, allow_admin=False)
    if body.title is not None:
        conv.title = body.title
    if body.is_archived is not None:
        conv.is_archived = body.is_archived
    conv.updated_at = datetime.now(UTC)
    return _out(conv)


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: uuid.UUID, db: DB, principal: CurrentUser) -> None:
    conv = await get_conversation_for_user(db, principal, conversation_id, allow_admin=False)
    conv.deleted_at = datetime.now(UTC)
    await audit(db, action="conversation.delete", resource_type="conversation", resource_id=conv.id,
                actor_id=principal.user_id)


@router.post("/messages/{message_id}/feedback", status_code=201)
async def feedback(message_id: uuid.UUID, body: FeedbackIn, db: DB, principal: CurrentUser) -> dict[str, str]:
    msg = await db.get(Message, message_id)
    if msg is None or msg.role != "assistant":
        raise NotFoundError("Message not found")
    await get_conversation_for_user(db, principal, msg.conversation_id, allow_admin=False)
    existing = (
        await db.execute(select(Feedback).where(Feedback.message_id == message_id, Feedback.user_id == principal.user_id))
    ).scalars().first()
    if existing:
        existing.rating, existing.comment, existing.status = body.rating, body.comment, "new"
    else:
        db.add(Feedback(message_id=message_id, user_id=principal.user_id, rating=body.rating, comment=body.comment))
    return {"status": "recorded"}
