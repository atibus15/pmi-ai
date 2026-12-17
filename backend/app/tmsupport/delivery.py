# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/delivery.py)
#   Purpose   : Outgoing bot messages: per-platform rendering (LINE Quick Reply menu, Telegram
#               keyboards), best-effort notifications with a retried outbox, attachment delivery,
#               background tasks and per-user locks.
#   Data flow : DF-10
#   Input     : user ids, texts, keyboards, attachments
#   Output    : Telegram/LINE API calls, tmsupport_outbox rows
#   Used by   : tmsupport/bot.py, guidance.py, runtime.py, api/v1/tmsupport.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.logging import get_logger
from app.models import TmAttachment, TmOutbox
from app.tmsupport import media
from app.tmsupport.platforms import (
    LINE_TEXT_LIMIT,
    Keyboard,
    LineClient,
    PlatformError,
    TelegramClient,
    chunks,
    infer_platform,
    line_flex,
    line_quick_reply,
)
from app.tmsupport.store import account_role, now, staff_role

log = get_logger(__name__)
MAX_OUTBOX_ATTEMPTS = 15


# ------------------------------------------------------------------ channels
@dataclass
class Channels:
    telegram: TelegramClient | None = None
    line: LineClient | None = None


_channels: Channels | None = None


def get_channels() -> Channels:
    global _channels
    if _channels is None:
        s = get_settings()
        _channels = Channels(
            telegram=TelegramClient(s.tmsupport_telegram_bot_token) if s.tmsupport_telegram_bot_token else None,
            line=LineClient(s.tmsupport_line_channel_access_token) if s.tmsupport_line_channel_access_token else None,
        )
    return _channels


def set_channels(channels: Channels | None) -> None:
    """Tests replace the platform clients."""
    global _channels
    _channels = channels


# ------------------------------------------------------------------ menus
CLIENT_NEW = "🎫 New ticket / 新規チケット"
CLIENT_MESSAGE = "✉️ Add message / メッセージ追加"
CLIENT_TICKETS = "📋 My tickets / チケット一覧"
CLIENT_VIEW = "🔎 View ticket / チケット確認"
CLIENT_REGISTER = "📝 Request access / 利用申請"
STAFF_TICKETS = "🎫 Tickets"
STAFF_REPLY = "💬 Reply"
STAFF_CLOSE = "✅ Close ticket"
STAFF_REOPEN = "♻️ Reopen ticket"
ADMIN_ASSIGN = "📌 Assign ticket"
ADMIN_STAFF = "👥 Specialists"
ADMIN_ADD = "➕ Add specialist"
SHORT_LABEL = {CLIENT_NEW: "🎫 New ticket", CLIENT_MESSAGE: "✉️ Add message", CLIENT_TICKETS: "📋 My tickets",
               CLIENT_VIEW: "🔎 View ticket", CLIENT_REGISTER: "📝 Request access", STAFF_CLOSE: "✅ Close",
               STAFF_REOPEN: "♻️ Reopen", ADMIN_ASSIGN: "📌 Assign", ADMIN_ADD: "➕ Add spec."}


def menu_rows(role: str | None) -> list[list[str]]:
    """The persistent shortcut menu (Telegram reply keyboard / LINE Quick Reply) for a role."""
    if staff_role(role):
        rows = [[STAFF_TICKETS, STAFF_REPLY], [STAFF_CLOSE, STAFF_REOPEN]]
        if role == "admin":
            rows += [[ADMIN_ASSIGN, ADMIN_STAFF], [ADMIN_ADD]]
        return rows
    if role:
        return [[CLIENT_NEW, CLIENT_TICKETS], [CLIENT_MESSAGE, CLIENT_VIEW]]
    return [[CLIENT_REGISTER]]


def _line_menu(role: str | None) -> dict[str, Any]:
    items = [{"type": "action", "action": {"type": "message", "label": SHORT_LABEL.get(label, label)[:20], "text": label}}
             for row in menu_rows(role) for label in row]
    return {"items": items}


# ------------------------------------------------------------------ sending
async def send_text(user_id: str, text: str, *, keyboard: Keyboard | None = None, role: str | None = None,
                    show_menu: bool = False, reply_token: str | None = None) -> None:
    """Send to one bot user. Raises PlatformError when the platform is not configured or the call fails.

    LINE: the role's Quick Reply menu rides on the last message (no persistent keyboard exists).
    Telegram: inline keyboards render as buttons; the reply-keyboard menu is sent only with ``show_menu``.
    """
    ch = get_channels()
    if infer_platform(user_id) == "telegram":
        if ch.telegram is None:
            raise PlatformError("telegram is not configured")
        await ch.telegram.send_message(user_id, text, keyboard=keyboard, menu=menu_rows(role) if show_menu else None)
        return
    if ch.line is None:
        raise PlatformError("line is not configured")
    messages: list[dict[str, Any]] = [{"type": "text", "text": part} for part in chunks(text, LINE_TEXT_LIMIT)]
    if keyboard is not None and keyboard.quick_reply:
        messages[-1]["quickReply"] = line_quick_reply(keyboard)
    elif keyboard is not None:
        messages.append(line_flex(keyboard))
    messages[-1].setdefault("quickReply", _line_menu(role))
    if reply_token:
        try:
            await ch.line.reply(reply_token, messages[:5])
            if len(messages) > 5:
                await ch.line.push(user_id, messages[5:])
            return
        except PlatformError as exc:
            log.warning("tmsupport_line_reply_failed", error=str(exc)[:200])
    await ch.line.push(user_id, messages)


async def _role_of(user_id: str) -> str | None:
    if infer_platform(user_id) != "line":
        return None  # Telegram keeps its persistent keyboard; no role needed
    try:
        async with session_scope() as db:
            return await account_role(db, user_id)
    except Exception:
        return None


async def notify(user_id: str | None, text: str, keyboard: Keyboard | None = None) -> None:
    """Best-effort message to any bot user (either platform). Never raises: a failed send is queued."""
    if not user_id:
        return
    user_id = str(user_id)
    platform = infer_platform(user_id)
    ch = get_channels()
    if (platform == "telegram" and ch.telegram is None) or (platform == "line" and ch.line is None):
        log.warning("tmsupport_notify_platform_unconfigured", platform=platform)
        return
    try:
        await send_text(user_id, text, keyboard=keyboard, role=await _role_of(user_id))
    except Exception as exc:
        log.warning("tmsupport_notify_failed", platform=platform, error=str(exc)[:200])
        await queue_notification(user_id, text, keyboard, delay_seconds=5)


async def queue_notification(user_id: str, text: str, keyboard: Keyboard | None = None, delay_seconds: int = 0) -> None:
    try:
        async with session_scope() as db:
            db.add(TmOutbox(platform=infer_platform(user_id), user_id=str(user_id), text=text,
                            keyboard=keyboard.to_json() if keyboard else None, status="pending", attempts=0,
                            available_at=now() + timedelta(seconds=delay_seconds), created_at=now()))
    except Exception:
        log.exception("tmsupport_outbox_queue_failed")


async def deliver_attachment(user_id: str, att: TmAttachment, caption: str | None = None) -> None:
    """Send a stored ticket attachment to a bot user. Raises on failure."""
    ch = get_channels()
    caption = att.caption if caption is None else caption
    if infer_platform(user_id) == "telegram":
        if ch.telegram is None:
            raise PlatformError("telegram is not configured")
        if att.platform == "telegram" and att.file_id:
            await ch.telegram.send_media(user_id, att.media_type, file_id=att.file_id, caption=caption)
        elif att.media_token:
            data = await media.load(att.media_token)
            await ch.telegram.send_media(user_id, att.media_type, content=data, filename=att.media_token,
                                         content_type=att.content_type, caption=caption)
        else:
            raise PlatformError("attachment has no stored content")
        return
    if ch.line is None:
        raise PlatformError("line is not configured")
    if not att.media_token:
        raise PlatformError("attachment is not stored for LINE (no media token)")
    url = media.public_url(att.media_token)
    message: dict[str, Any]
    if att.media_type == "image":
        message = {"type": "image", "originalContentUrl": url, "previewImageUrl": url}
    elif att.media_type in {"video", "video_note"}:
        preview = media.public_url(att.thumbnail_token) if att.thumbnail_token else url
        message = {"type": "video", "originalContentUrl": url, "previewImageUrl": preview}
    elif att.media_type in {"voice", "audio"}:
        message = {"type": "audio", "originalContentUrl": url, "duration": att.duration_ms or 1000}
    else:
        raise PlatformError(f"unsupported media type for LINE: {att.media_type}")
    messages = ([{"type": "text", "text": caption[:LINE_TEXT_LIMIT]}] if caption else []) + [message]
    await ch.line.push(user_id, messages)


# ------------------------------------------------------------------ outbox
async def _claim() -> TmOutbox | None:
    async with session_scope() as db:
        row = (await db.execute(
            select(TmOutbox).where(TmOutbox.status == "pending", TmOutbox.available_at <= now())
            .order_by(TmOutbox.id).limit(1).with_for_update(skip_locked=True))).scalar_one_or_none()
        if row is None:
            return None
        row.attempts += 1
        row.locked_at = now()
        # Lease: if this process dies mid-send the message becomes due again in two minutes.
        row.available_at = now() + timedelta(minutes=2)
        return row


async def _finish(row_id: int, error: str | None) -> None:
    async with session_scope() as db:
        row = await db.get(TmOutbox, row_id)
        if row is None:
            return
        row.locked_at = None
        if error is None:
            row.status, row.delivered_at, row.last_error = "delivered", now(), None
        else:
            row.last_error = error[:1000]
            if row.attempts >= MAX_OUTBOX_ATTEMPTS:
                row.status = "failed"
            else:
                row.available_at = now() + timedelta(seconds=min(3600, 2 ** min(row.attempts, 11)))


async def deliver_outbox_once() -> bool:
    """Deliver one due notification. Returns False when nothing is due."""
    row = await _claim()
    if row is None:
        return False
    try:
        await send_text(row.user_id, row.text, keyboard=Keyboard.from_json(row.keyboard), role=await _role_of(row.user_id))
        await _finish(row.id, None)
    except Exception as exc:
        log.warning("tmsupport_outbox_delivery_failed", platform=row.platform, attempts=row.attempts, error=str(exc)[:200])
        await _finish(row.id, str(exc))
    return True


async def outbox_loop(stop: asyncio.Event, poll_interval: float = 1.0) -> None:
    while not stop.is_set():
        try:
            if await deliver_outbox_once():
                continue
        except Exception:
            log.exception("tmsupport_outbox_loop_error")
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_interval)
        except TimeoutError:
            pass


# ------------------------------------------------------------------ background work
_tasks: set[asyncio.Task[Any]] = set()
_locks: dict[str, asyncio.Lock] = {}


def spawn(coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
    task = asyncio.create_task(coro)
    _tasks.add(task)

    def _done(t: asyncio.Task[Any]) -> None:
        _tasks.discard(t)
        if not t.cancelled() and t.exception():
            log.error("tmsupport_background_task_failed", error=repr(t.exception())[:300])

    task.add_done_callback(_done)
    return task


async def drain_background() -> None:
    """Wait for spawned work (tests, shutdown)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


def user_lock(user_id: str) -> asyncio.Lock:
    """Events of one user are handled in order (guided inputs are stateful)."""
    if len(_locks) > 5000:
        for key in [k for k, lock in _locks.items() if not lock.locked()]:
            _locks.pop(key, None)
    return _locks.setdefault(str(user_id), asyncio.Lock())
