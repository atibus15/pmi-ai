# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/v1/tmsupport.py)
#   Purpose   : Support desk API (dashboard): LINE/Telegram ticket queue and conversation, staff
#               replies, close with verified resolution, reopen, assignment, attachments, bot
#               accounts and access requests. Replaces tmsupport's separate web desk.
#   Data flow : DF-10
#   Input     : dashboard requests (bearer JWT, tmsupport:* permissions)
#   Output    : JSON, attachment bytes, bot notifications
#   Used by   : admin-frontend SupportDesk page
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import String, cast, or_, select

from app.api.deps import DB, client_ip, require
from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, NotFoundError, PermissionDeniedError, UpstreamError
from app.models import TmAccount, TmAssessment, TmAttachment, TmMessage, TmRegistration, TmResolution, TmTicket
from app.security.permissions import P, Principal
from app.security.ratelimit import check_rate_limit
from app.services.audit import audit
from app.tmsupport import actions, linking, media
from app.tmsupport.actions import Actor, Deferred
from app.tmsupport.delivery import get_channels
from app.tmsupport.platforms import PlatformError, valid_user_id
from app.tmsupport.store import configured_admins, effective_role, linked_user, remove_account, upsert_account
from app.tmsupport.translation import TranslationError

router = APIRouter(prefix="/tmsupport", tags=["support desk"])
Viewer = Annotated[Principal, Depends(require(P.TMSUPPORT_VIEW))]
Replier = Annotated[Principal, Depends(require(P.TMSUPPORT_VIEW, P.TMSUPPORT_REPLY))]
Manager = Annotated[Principal, Depends(require(P.TMSUPPORT_VIEW, P.TMSUPPORT_MANAGE))]
PlatformName = Literal["telegram", "line"]
EDITABLE_ROLES = ("operator", "operator_admin", "specialist")


def _iso(value: Any) -> str | None:
    return value.isoformat() if value else None


def _actor(p: Principal) -> Actor:
    return Actor(id=f"web:{p.user_id}", name=p.display_name or p.email, role=None)


def _ticket(t: TmTicket, assignee: str | None = None) -> dict[str, Any]:
    return {"id": t.id, "platform": t.platform, "client_id": t.client_id, "client_name": t.client_name,
            "status": t.status, "assigned_to": t.assigned_to, "assignee_name": assignee,
            "created_at": _iso(t.created_at), "updated_at": _iso(t.updated_at)}


async def _get_ticket(db: DB, ticket_id: int) -> TmTicket:
    ticket = await db.get(TmTicket, ticket_id)
    if ticket is None:
        raise NotFoundError("Ticket not found")
    return ticket


@router.get("/status")
async def desk_status(_: Viewer) -> dict[str, Any]:
    s = get_settings()
    return {"enabled": s.tmsupport_enabled, "telegram": bool(s.tmsupport_telegram_bot_token),
            "line": bool(s.tmsupport_line_channel_access_token and s.tmsupport_line_channel_secret),
            "translation": bool(s.tmsupport_openai_key), "line_webhook_url": f"{s.tmsupport_media_base_url}/webhooks/line",
            "min_confidence": s.tmsupport_min_confidence}


@router.get("/tickets")
async def list_tickets(
    db: DB, _: Viewer,
    status: Literal["all", "open", "closed"] = "open",
    platform: Literal["all", "telegram", "line"] = "all",
    assigned: Literal["all", "unassigned"] = "all",
    q: Annotated[str, Query(max_length=100)] = "",
) -> list[dict[str, Any]]:
    stmt = select(TmTicket, TmAccount.name).outerjoin(TmAccount, TmAccount.user_id == TmTicket.assigned_to)
    if status != "all":
        stmt = stmt.where(TmTicket.status == status)
    if platform != "all":
        stmt = stmt.where(TmTicket.platform == platform)
    if assigned == "unassigned":
        stmt = stmt.where(TmTicket.assigned_to.is_(None))
    if q.strip():
        term = f"%{q.strip()}%"
        stmt = stmt.where(or_(cast(TmTicket.id, String).ilike(term), TmTicket.client_name.ilike(term),
                              TmTicket.client_id.ilike(term)))
    rows = (await db.execute(stmt.order_by(TmTicket.status.desc(), TmTicket.updated_at.desc()).limit(200))).all()
    return [_ticket(t, name) for t, name in rows]


@router.get("/tickets/{ticket_id}")
async def get_ticket(ticket_id: int, db: DB, _: Viewer) -> dict[str, Any]:
    ticket = await _get_ticket(db, ticket_id)
    assignee = (await db.execute(select(TmAccount.name).where(TmAccount.user_id == ticket.assigned_to))).scalar() \
        if ticket.assigned_to else None
    messages = (await db.execute(select(TmMessage).where(TmMessage.ticket_id == ticket_id).order_by(TmMessage.id))).scalars()
    attachments = (await db.execute(select(TmAttachment).where(TmAttachment.ticket_id == ticket_id)
                                    .order_by(TmAttachment.id))).scalars()
    assessments = (await db.execute(select(TmAssessment).where(TmAssessment.ticket_id == ticket_id)
                                    .order_by(TmAssessment.id))).scalars()
    resolution = (await db.execute(select(TmResolution).where(TmResolution.ticket_id == ticket_id))).scalar_one_or_none()
    return {
        "ticket": _ticket(ticket, assignee),
        "messages": [{"id": m.id, "sender_id": m.sender_id, "sender_name": m.sender_name, "sender_role": m.sender_role,
                      "original_text": m.original_text, "translated_text": m.translated_text,
                      "created_at": _iso(m.created_at)} for m in messages],
        "attachments": [{"id": a.id, "sender_id": a.sender_id, "media_type": a.media_type, "content_type": a.content_type,
                         "size_bytes": a.size_bytes, "caption": a.caption, "original_transcript": a.original_transcript,
                         "translated_transcript": a.translated_transcript, "created_at": _iso(a.created_at),
                         "downloadable": bool(a.media_token or a.file_id)} for a in attachments],
        "assessments": [{"id": a.id, "source_message_id": a.source_message_id, "classification": a.classification,
                         "priority": a.priority, "confidence": a.confidence, "matched_issue": a.matched_issue,
                         "matrix_reference": a.matrix_reference, "category": a.category,
                         "workflow_status": a.workflow_status, "actions": a.actions, "current_step": a.current_step,
                         "recovery_complete": a.recovery_complete, "sources": a.sources,
                         "created_at": _iso(a.created_at)} for a in assessments],
        "resolution": {"issue_summary": resolution.issue_summary, "resolution": resolution.resolution,
                       "approved_by": resolution.approved_by, "updated_at": _iso(resolution.updated_at)}
        if resolution else None,
    }


class ReplyBody(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


class CloseBody(BaseModel):
    resolution: str = Field(min_length=3, max_length=4000, description="Verified resolution (feeds future guidance)")


class AssignBody(BaseModel):
    assignee_id: str | None = Field(default=None, max_length=64)


async def _commit_and_send(db: DB, later: Deferred) -> None:
    await db.commit()
    later.start()


@router.post("/tickets/{ticket_id}/reply")
async def reply(ticket_id: int, body: ReplyBody, db: DB, p: Replier) -> dict[str, Any]:
    ticket = await _get_ticket(db, ticket_id)
    if ticket.status != "open":
        raise ConflictError("Ticket is closed; reopen it before replying")
    later = Deferred()
    try:
        await actions.staff_reply(db, ticket, _actor(p), body.message.strip(), later)
    except TranslationError as exc:
        raise UpstreamError(f"Translation failed: {exc}") from None
    await audit(db, action="tmsupport.reply", resource_type="tmsupport_ticket", resource_id=str(ticket_id), actor_id=p.user_id)
    await _commit_and_send(db, later)
    return {"status": "sent"}


@router.post("/tickets/{ticket_id}/close")
async def close(ticket_id: int, body: CloseBody, db: DB, p: Replier) -> dict[str, Any]:
    ticket = await _get_ticket(db, ticket_id)
    later = Deferred()
    try:
        await actions.close_ticket(db, ticket, _actor(p), body.resolution.strip(), later)
    except TranslationError as exc:
        raise UpstreamError(f"Translation failed: {exc}") from None
    await audit(db, action="tmsupport.close", resource_type="tmsupport_ticket", resource_id=str(ticket_id), actor_id=p.user_id)
    await _commit_and_send(db, later)
    return {"status": "closed"}


@router.post("/tickets/{ticket_id}/reopen")
async def reopen(ticket_id: int, db: DB, p: Replier) -> dict[str, Any]:
    ticket = await _get_ticket(db, ticket_id)
    later = Deferred()
    await actions.reopen_ticket(db, ticket, later)
    await audit(db, action="tmsupport.reopen", resource_type="tmsupport_ticket", resource_id=str(ticket_id), actor_id=p.user_id)
    await _commit_and_send(db, later)
    return {"status": "open"}


@router.post("/tickets/{ticket_id}/assign")
async def assign(ticket_id: int, body: AssignBody, db: DB, p: Manager) -> dict[str, Any]:
    ticket = await _get_ticket(db, ticket_id)
    assignee = None
    if body.assignee_id:
        assignee = await actions.staff_account(db, body.assignee_id.strip())
        if assignee is None:
            raise AppError("Assignee is not a support specialist or admin", code="invalid_assignee")
    later = Deferred()
    await actions.assign_ticket(db, ticket, assignee, later)
    await audit(db, action="tmsupport.assign", resource_type="tmsupport_ticket", resource_id=str(ticket_id),
                actor_id=p.user_id, details={"assignee": assignee.user_id if assignee else None})
    await _commit_and_send(db, later)
    return {"status": "assigned" if assignee else "unassigned"}


@router.get("/attachments/{attachment_id}/content")
async def attachment_content(attachment_id: int, db: DB, p: Viewer) -> Response:
    att = await db.get(TmAttachment, attachment_id)
    if att is None:
        raise NotFoundError("Attachment not found")
    if att.media_token:
        data = await media.load(att.media_token)
    elif att.file_id and att.platform == "telegram" and get_channels().telegram is not None:
        try:  # attachments imported from the standalone bot may only exist on Telegram's servers
            data = await get_channels().telegram.download(att.file_id, get_settings().tmsupport_max_media_bytes)  # type: ignore[union-attr]
        except PlatformError as exc:
            raise UpstreamError(f"Attachment unavailable: {exc}") from None
    else:
        raise NotFoundError("Attachment content is not stored")
    await audit(db, action="tmsupport.attachment", resource_type="tmsupport_attachment", resource_id=str(attachment_id),
                actor_id=p.user_id)
    ext = (att.media_token or "").rpartition(".")[2] or "bin"
    return Response(content=data, media_type=att.content_type or "application/octet-stream", headers={
        "Content-Disposition": f'attachment; filename="ticket-{att.ticket_id}-attachment-{att.id}.{ext}"',
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


# ------------------------------------------------------------------ accounts and access requests
SupportRole = Literal["operator", "operator_admin", "specialist"]


class AccountBody(BaseModel):
    platform: PlatformName
    user_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=120)
    role: SupportRole


class RoleBody(BaseModel):
    role: SupportRole
    name: str | None = Field(default=None, min_length=1, max_length=120)


class ApproveBody(BaseModel):
    role: SupportRole


def _check_user(platform: str, user_id: str) -> str:
    user_id = user_id.strip()
    if not valid_user_id(platform, user_id):
        raise AppError("Telegram user IDs are numeric; LINE user IDs are U followed by 32 hex characters",
                       code="invalid_user_id")
    return user_id


@router.get("/accounts")
async def accounts(db: DB, _: Manager) -> dict[str, Any]:
    configured = configured_admins()
    rows = list((await db.execute(select(TmAccount).order_by(TmAccount.role, TmAccount.name))).scalars())
    regs = (await db.execute(select(TmRegistration).where(TmRegistration.status == "pending")
                             .order_by(TmRegistration.requested_at))).scalars()
    out = []
    for a in rows:
        user = await linked_user(db, a)
        out.append({"platform": a.platform, "user_id": a.user_id, "name": a.name, "role": a.role,
                    "effective_role": "admin" if (a.platform, a.user_id) in configured else await effective_role(db, a),
                    "configured_admin": (a.platform, a.user_id) in configured, "created_at": _iso(a.created_at),
                    "linked_user": {"id": str(user.id), "email": user.email, "display_name": user.display_name,
                                    "is_active": user.is_active} if user else None})
    return {
        "accounts": out,
        "registrations": [{"id": r.id, "platform": r.platform, "user_id": r.user_id, "name": r.name,
                           "requested_at": _iso(r.requested_at)} for r in regs],
        "roles": list(EDITABLE_ROLES),
    }


@router.post("/accounts", status_code=201)
async def add_account(body: AccountBody, db: DB, p: Manager) -> dict[str, Any]:
    user_id = _check_user(body.platform, body.user_id)
    if (body.platform, user_id) in configured_admins():
        raise ConflictError("Configured admins are managed in .env (TMSUPPORT_*_ADMIN_IDS)")
    await upsert_account(db, user_id, body.name.strip(), body.role)
    await audit(db, action="tmsupport.account_upsert", resource_type="tmsupport_account", resource_id=f"{body.platform}:{user_id}",
                actor_id=p.user_id, details={"role": body.role})
    return {"status": "saved"}


@router.patch("/accounts/{platform}/{user_id}")
async def update_account(platform: PlatformName, user_id: str, body: RoleBody, db: DB, p: Manager) -> dict[str, Any]:
    user_id = _check_user(platform, user_id)
    if (platform, user_id) in configured_admins():
        raise ConflictError("Configured admins are managed in .env (TMSUPPORT_*_ADMIN_IDS)")
    row = (await db.execute(select(TmAccount).where(TmAccount.platform == platform, TmAccount.user_id == user_id))).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Account not found")
    if row.role == "admin":
        raise PermissionDeniedError("Admin accounts cannot be changed here")
    await upsert_account(db, user_id, (body.name or row.name).strip(), body.role)
    await audit(db, action="tmsupport.account_upsert", resource_type="tmsupport_account", resource_id=f"{platform}:{user_id}",
                actor_id=p.user_id, details={"role": body.role})
    return {"status": "saved"}


@router.delete("/accounts/{platform}/{user_id}", status_code=204)
async def delete_account(platform: PlatformName, user_id: str, db: DB, p: Manager) -> Response:
    user_id = _check_user(platform, user_id)
    if (platform, user_id) in configured_admins():
        raise ConflictError("Configured admins are managed in .env (TMSUPPORT_*_ADMIN_IDS)")
    await remove_account(db, user_id)
    await audit(db, action="tmsupport.account_remove", resource_type="tmsupport_account", resource_id=f"{platform}:{user_id}",
                actor_id=p.user_id)
    return Response(status_code=204)


@router.delete("/accounts/{platform}/{user_id}/link", status_code=204)
async def unlink_account(platform: PlatformName, user_id: str, db: DB, p: Manager) -> Response:
    user_id = _check_user(platform, user_id)
    if not await linking.unlink(db, bot_user_id=user_id):
        raise NotFoundError("This bot account is not linked")
    await audit(db, action="tmsupport.unlink", resource_type="tmsupport_account", resource_id=f"{platform}:{user_id}",
                actor_id=p.user_id)
    return Response(status_code=204)


# ------------------------------------------------------------------ my own bot accounts (binding)
class LinkCodeBody(BaseModel):
    platform: PlatformName


@router.get("/me")
async def my_links(db: DB, p: Viewer) -> dict[str, Any]:
    s = get_settings()
    rows = (await db.execute(select(TmAccount).where(TmAccount.app_user_id == p.user_id))).scalars()
    return {"links": [{"platform": a.platform, "user_id": a.user_id, "name": a.name,
                       "effective_role": await effective_role(db, a)} for a in rows],
            "platforms": {"telegram": bool(s.tmsupport_enabled and s.tmsupport_telegram_bot_token),
                          "line": bool(s.tmsupport_enabled and s.tmsupport_line_channel_access_token)}}


@router.post("/me/link-code")
async def my_link_code(body: LinkCodeBody, db: DB, p: Viewer) -> dict[str, Any]:
    await check_rate_limit(f"tmsupport:link-code:{p.user_id}", 10)
    code, row = await linking.create_code(db, p.user_id, body.platform)
    await audit(db, action="tmsupport.link_code", resource_type="tmsupport_link_code", actor_id=p.user_id,
                details={"platform": body.platform})
    return {"code": code, "command": f"/link {code}", "platform": body.platform, "expires_at": _iso(row.expires_at)}


@router.delete("/me/links/{platform}", status_code=204)
async def my_unlink(platform: PlatformName, db: DB, p: Viewer) -> Response:
    if not await linking.unlink(db, app_user_id=p.user_id, platform=platform):
        raise NotFoundError("No linked bot account on this platform")
    await audit(db, action="tmsupport.unlink", resource_type="tmsupport_account", actor_id=p.user_id,
                details={"platform": platform})
    return Response(status_code=204)


@router.post("/registrations/{request_id}/approve")
async def approve(request_id: int, body: ApproveBody, request_ip: Annotated[str | None, Depends(client_ip)], db: DB,
                  p: Manager) -> dict[str, Any]:
    reg = await actions.pending_registration(db, request_id)
    if reg is None:
        raise ConflictError("Registration request is no longer pending")
    later = Deferred()
    await actions.approve_registration(db, reg, body.role, f"web:{p.user_id}", "admin", later)
    await audit(db, action="tmsupport.registration_approve", resource_type="tmsupport_registration",
                resource_id=str(request_id), actor_id=p.user_id, ip_address=request_ip, details={"role": body.role})
    await _commit_and_send(db, later)
    return {"status": "approved"}


@router.post("/registrations/{request_id}/reject")
async def reject(request_id: int, request_ip: Annotated[str | None, Depends(client_ip)], db: DB, p: Manager) -> dict[str, Any]:
    reg = await actions.pending_registration(db, request_id)
    if reg is None:
        raise ConflictError("Registration request is no longer pending")
    later = Deferred()
    await actions.reject_registration(db, reg, f"web:{p.user_id}", later)
    await audit(db, action="tmsupport.registration_reject", resource_type="tmsupport_registration",
                resource_id=str(request_id), actor_id=p.user_id, ip_address=request_ip)
    await _commit_and_send(db, later)
    return {"status": "rejected"}
