# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/telegram.py)
#   Purpose   : Telegram long polling (getUpdates) and conversion of updates into bot events
#               (private chats only; text, buttons, photos, voice/audio, video/video notes).
#   Data flow : DF-10
#   Input     : Telegram updates
#   Output    : bot.handle_event calls
#   Used by   : tmsupport/runtime.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from app.core.config import get_settings
from app.core.logging import get_logger
from app.tmsupport.bot import UNSUPPORTED, IncomingMedia, handle_event
from app.tmsupport.delivery import send_text
from app.tmsupport.platforms import PlatformError, TelegramClient, TelegramConflict

log = get_logger(__name__)


def _name(user: dict[str, Any]) -> str | None:
    full = " ".join(p for p in (user.get("first_name"), user.get("last_name")) if p).strip()
    return full or user.get("username") or None


def _media(msg: dict[str, Any]) -> tuple[str, dict[str, Any], str] | None:
    """(media_type, Telegram file object, suffix) for supported attachments."""
    if msg.get("photo"):
        return "image", msg["photo"][-1], ".jpg"
    if msg.get("voice"):
        return "voice", msg["voice"], ".ogg"
    if msg.get("audio"):
        audio = msg["audio"]
        return "audio", audio, (Path(audio.get("file_name") or "").suffix.lower() or ".mp3")
    if msg.get("video"):
        return "video", msg["video"], ".mp4"
    if msg.get("video_note"):
        return "video_note", msg["video_note"], ".mp4"
    return None


async def handle_update(client: TelegramClient, update: dict[str, Any]) -> None:
    if cq := update.get("callback_query"):
        user = cq.get("from") or {}
        if not user.get("id") or user.get("is_bot"):
            return
        await handle_event(str(user["id"]), _name(user), callback=str(cq.get("data") or ""), callback_id=cq.get("id"))
        return
    msg = update.get("message")
    if not msg or (msg.get("chat") or {}).get("type") != "private":
        return  # groups and channels are out of scope for this 1:1 support desk
    user = msg.get("from") or {}
    if not user.get("id") or user.get("is_bot"):
        return
    user_id, name = str(user["id"]), _name(user)
    if msg.get("text") is not None:
        await handle_event(user_id, name, text=msg["text"])
        return
    found = _media(msg)
    if found is None:
        await send_text(user_id, UNSUPPORTED)
        return
    media_type, file_obj, suffix = found
    max_bytes = get_settings().tmsupport_max_media_bytes
    if int(file_obj.get("file_size") or 0) > max_bytes:
        await send_text(user_id, "Sorry, that file is too large. / ファイルが大きすぎます。")
        return
    await client.send_typing(user_id)
    try:
        data = await client.download(file_obj["file_id"], max_bytes)
    except PlatformError as exc:
        log.warning("tmsupport_telegram_download_failed", error=str(exc)[:200])
        await send_text(user_id, "Sorry, I could not save that attachment. / 添付ファイルを保存できませんでした。")
        return
    await handle_event(user_id, name, incoming=IncomingMedia(media_type=media_type, data=data, suffix=suffix,
                                                             caption=msg.get("caption"), file_id=file_obj["file_id"],
                                                             content_type=file_obj.get("mime_type")))


async def poll_forever(client: TelegramClient, stop: asyncio.Event) -> None:
    offset: int | None = None
    log.info("tmsupport_telegram_polling_started")
    while not stop.is_set():
        try:
            updates = await client.get_updates(offset, long_poll_seconds=25)
        except TelegramConflict:
            log.warning("tmsupport_telegram_conflict",
                        hint="another process polls with this bot token (stop the old standalone tmsupport bot)")
            await _sleep(stop, 30)
            continue
        except Exception as exc:
            log.warning("tmsupport_telegram_poll_failed", error=str(exc)[:200])
            await _sleep(stop, 5)
            continue
        for update in updates:
            offset = int(update["update_id"]) + 1
            try:
                await handle_update(client, update)
            except Exception:
                log.exception("tmsupport_telegram_update_failed")


async def _sleep(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        pass
