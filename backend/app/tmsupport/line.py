# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/line.py)
#   Purpose   : LINE Messaging API webhook (signature-verified) and the public media route LINE
#               fetches attachments from (unguessable tokens).
#   Data flow : DF-10
#   Input     : POST /webhooks/line (X-Line-Signature), GET /webhooks/line/media/{token}
#   Output    : bot.handle_event calls (background), attachment bytes
#   Used by   : main.py (router), NGINX location /webhooks/line
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""LINE expects a fast 200; events are handled in the background, in order per user."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request, Response
from sqlalchemy import or_, select

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.errors import AppError, AuthenticationError, NotFoundError
from app.core.logging import get_logger
from app.models import TmAttachment
from app.security.ratelimit import check_rate_limit
from app.tmsupport import media
from app.tmsupport.bot import UNSUPPORTED, IncomingMedia, handle_event
from app.tmsupport.delivery import get_channels, send_text, spawn
from app.tmsupport.platforms import PlatformError, verify_line_signature

log = get_logger(__name__)
router = APIRouter(prefix="/webhooks/line", include_in_schema=False)
MAX_BODY = 1024 * 1024
_names: dict[str, str | None] = {}
LINE_MEDIA = {"image": ("image", ".jpg"), "video": ("video", ".mp4"), "audio": ("voice", ".m4a")}


def _enabled() -> bool:
    s = get_settings()
    return s.tmsupport_enabled and bool(s.tmsupport_line_channel_access_token and s.tmsupport_line_channel_secret)


@router.post("")
async def webhook(request: Request) -> dict[str, str]:
    if not _enabled():
        raise NotFoundError("Not found")
    body = await request.body()
    if len(body) > MAX_BODY:
        raise AppError("Payload too large", code="payload_too_large")
    if not verify_line_signature(get_settings().tmsupport_line_channel_secret or "", body,
                                 request.headers.get("x-line-signature")):
        raise AuthenticationError("Invalid signature")
    await check_rate_limit("webhook:line", get_settings().tmsupport_webhook_rate_limit_per_minute)
    try:
        events = list(json.loads(body.decode("utf-8")).get("events") or [])
    except (ValueError, AttributeError):
        raise AppError("Invalid webhook body", code="invalid_body") from None
    if events:
        spawn(process_events(events))
    return {"status": "ok"}


async def _display_name(user_id: str) -> str | None:
    if user_id not in _names:
        line = get_channels().line
        if len(_names) > 5000:
            _names.clear()
        _names[user_id] = await line.profile_name(user_id) if line else None
    return _names[user_id]


async def process_events(events: list[dict[str, Any]]) -> None:
    for event in events:
        source = event.get("source") or {}
        user_id = source.get("userId")
        if source.get("type") != "user" or not user_id:
            continue  # group/room events are out of scope for this 1:1 support desk
        try:
            await dispatch(event, str(user_id))
        except Exception:
            log.exception("tmsupport_line_event_failed", type=event.get("type"))


async def dispatch(event: dict[str, Any], user_id: str) -> None:
    kind, token = event.get("type"), event.get("replyToken")
    name = await _display_name(user_id)
    if kind == "follow":
        await handle_event(user_id, name, follow=True, reply_token=token)
    elif kind == "postback":
        await handle_event(user_id, name, callback=str((event.get("postback") or {}).get("data") or ""), reply_token=token)
    elif kind == "message":
        message = event.get("message") or {}
        mtype = message.get("type")
        if mtype == "text":
            await handle_event(user_id, name, text=str(message.get("text") or ""), reply_token=token)
        elif mtype in LINE_MEDIA:
            media_type, suffix = LINE_MEDIA[mtype]
            line = get_channels().line
            try:
                if line is None:
                    raise PlatformError("line is not configured")
                data = await line.content(str(message.get("id")), get_settings().tmsupport_max_media_bytes)
            except PlatformError as exc:
                log.warning("tmsupport_line_download_failed", error=str(exc)[:200])
                await send_text(user_id, "Sorry, I could not save that attachment. / 添付ファイルを保存できませんでした。",
                                reply_token=token)
                return
            await handle_event(user_id, name, incoming=IncomingMedia(media_type=media_type, data=data, suffix=suffix),
                               reply_token=token)
        else:
            await send_text(user_id, UNSUPPORTED, reply_token=token)


@router.get("/media/{token}")
async def media_file(token: str) -> Response:
    """Attachment bytes for LINE's servers. Only stored attachment tokens resolve; everything else is 404."""
    if not get_settings().tmsupport_enabled or not media.TOKEN_RE.match(token):
        raise NotFoundError("Not found")
    async with session_scope() as db:
        att = (await db.execute(select(TmAttachment).where(
            or_(TmAttachment.media_token == token, TmAttachment.thumbnail_token == token)))).scalar_one_or_none()
    if att is None:
        raise NotFoundError("Not found")
    content_type = att.content_type if att.media_token == token else "image/jpeg"
    try:
        data = await media.load(token)
    except Exception:
        raise NotFoundError("Not found") from None
    return Response(content=data, media_type=content_type, headers={
        "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox", "Content-Disposition": "inline"})
