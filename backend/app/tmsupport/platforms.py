# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/platforms.py)
#   Purpose   : Minimal Telegram Bot API and LINE Messaging API clients (httpx), neutral
#               button/keyboard objects and their per-platform rendering, LINE signature check.
#   Data flow : DF-10
#   Input     : bot tokens (settings), outgoing texts/keyboards/media
#   Output    : HTTPS calls to api.telegram.org / api.line.me
#   Used by   : tmsupport/delivery.py, telegram.py, line.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Platform clients.

Tokens are part of Telegram URLs, so httpx errors (whose text contains the URL) are never logged or
re-raised as-is: every failure becomes a ``PlatformError`` naming only the API method.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

Platform = Literal["telegram", "line"]
TELEGRAM_API = "https://api.telegram.org"
LINE_API = "https://api.line.me/v2/bot"
LINE_DATA_API = "https://api-data.line.me/v2/bot"
LINE_USER_ID = re.compile(r"^U[0-9a-f]{32}$")
TELEGRAM_TEXT_LIMIT = 4096
LINE_TEXT_LIMIT = 5000


def infer_platform(user_id: str | int) -> Platform:
    """Telegram user ids are numeric; LINE user ids are 'U' + 32 hex characters."""
    return "telegram" if str(user_id).isdigit() else "line"


def valid_user_id(platform: str, user_id: str) -> bool:
    if platform == "telegram":
        return user_id.isdigit() and len(user_id) <= 20
    return platform == "line" and bool(LINE_USER_ID.match(user_id))


def chunks(text: str, size: int) -> list[str]:
    text = text or " "
    return [text[i:i + size] for i in range(0, len(text), size)]


class PlatformError(Exception):
    """A platform API call failed (message never contains a token)."""


class TelegramConflict(PlatformError):
    """Another process is polling with the same bot token (e.g. the old standalone bot)."""


@dataclass(frozen=True)
class Button:
    label: str
    data: str  # Telegram callback_data / LINE postback data (<= 64 bytes)
    text: str | None = None  # LINE: send this text instead of a postback (e.g. "/ticket 12")


@dataclass
class Keyboard:
    rows: list[list[Button]] = field(default_factory=list)
    # LINE: render as the Quick Reply bar (message actions) instead of a Flex bubble of buttons.
    quick_reply: bool = False

    def to_json(self) -> list:
        return [[{"label": b.label, "data": b.data, "text": b.text} for b in row] for row in self.rows]

    @classmethod
    def from_json(cls, rows: list | None) -> Keyboard | None:
        if not rows:
            return None
        return cls([[Button(b["label"], b["data"], b.get("text")) for b in row] for row in rows])


# ------------------------------------------------------------------ Telegram
def telegram_inline(keyboard: Keyboard) -> dict[str, Any]:
    return {"inline_keyboard": [[{"text": b.label[:64], "callback_data": b.data[:64]} for b in row]
                                for row in keyboard.rows]}


def telegram_menu(rows: list[list[str]]) -> dict[str, Any]:
    return {"keyboard": [[{"text": label} for label in row] for row in rows], "resize_keyboard": True,
            "is_persistent": True}


TELEGRAM_MEDIA = {  # media_type -> (method, field)
    "image": ("sendPhoto", "photo"), "video": ("sendVideo", "video"), "video_note": ("sendVideoNote", "video_note"),
    "voice": ("sendVoice", "voice"), "audio": ("sendAudio", "audio"),
}


class TelegramClient:
    def __init__(self, token: str, http: httpx.AsyncClient | None = None) -> None:
        self._token = token
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(40.0, connect=10.0))

    async def call(self, method: str, data: dict[str, Any] | None = None, files: dict[str, Any] | None = None,
                   request_seconds: float = 40.0) -> Any:
        url = f"{TELEGRAM_API}/bot{self._token}/{method}"
        try:
            if files:
                resp = await self._http.post(url, data={k: str(v) for k, v in (data or {}).items()}, files=files,
                                             timeout=request_seconds)
            else:
                resp = await self._http.post(url, json=data or {}, timeout=request_seconds)
            payload = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PlatformError(f"telegram {method}: {type(exc).__name__}") from None
        if not payload.get("ok"):
            description = str(payload.get("description", ""))[:200].replace(self._token, "***")
            if resp.status_code == 409:
                raise TelegramConflict(f"telegram {method}: {description}")
            raise PlatformError(f"telegram {method}: HTTP {resp.status_code} {description}")
        return payload.get("result")

    async def send_message(self, chat_id: str, text: str, *, keyboard: Keyboard | None = None,
                           menu: list[list[str]] | None = None) -> None:
        parts = chunks(text, TELEGRAM_TEXT_LIMIT)
        for i, part in enumerate(parts):
            data: dict[str, Any] = {"chat_id": chat_id, "text": part}
            if i == len(parts) - 1:
                if keyboard is not None:
                    data["reply_markup"] = telegram_inline(keyboard)
                elif menu is not None:
                    data["reply_markup"] = telegram_menu(menu)
            await self.call("sendMessage", data)

    async def send_media(self, chat_id: str, media_type: str, *, file_id: str | None = None,
                         content: bytes | None = None, filename: str = "file", content_type: str = "",
                         caption: str | None = None) -> None:
        method, field_name = TELEGRAM_MEDIA.get(media_type, ("sendDocument", "document"))
        data: dict[str, Any] = {"chat_id": chat_id}
        if caption and media_type != "video_note":
            data["caption"] = caption[:1024]
        if file_id:
            await self.call(method, {**data, field_name: file_id})
        elif content is not None:
            await self.call(method, data, files={field_name: (filename, content, content_type or "application/octet-stream")},
                            request_seconds=120.0)
        else:
            raise PlatformError("telegram media: nothing to send")

    async def send_typing(self, chat_id: str) -> None:
        try:
            await self.call("sendChatAction", {"chat_id": chat_id, "action": "typing"}, request_seconds=10.0)
        except PlatformError:
            pass

    async def answer_callback(self, callback_id: str, text: str | None = None, alert: bool = False) -> None:
        data: dict[str, Any] = {"callback_query_id": callback_id}
        if text:
            data |= {"text": text[:200], "show_alert": alert}
        await self.call("answerCallbackQuery", data, request_seconds=10.0)

    async def get_updates(self, offset: int | None, long_poll_seconds: int = 25) -> list[dict[str, Any]]:
        data: dict[str, Any] = {"timeout": long_poll_seconds, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            data["offset"] = offset
        return list(await self.call("getUpdates", data, request_seconds=long_poll_seconds + 15) or [])

    async def download(self, file_id: str, max_bytes: int) -> bytes:
        info = await self.call("getFile", {"file_id": file_id})
        path = (info or {}).get("file_path")
        if not path:
            raise PlatformError("telegram getFile: no file path")
        if int((info or {}).get("file_size") or 0) > max_bytes:
            raise PlatformError("telegram getFile: file too large")
        try:
            resp = await self._http.get(f"{TELEGRAM_API}/file/bot{self._token}/{path}", timeout=120.0)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise PlatformError(f"telegram file download: {type(exc).__name__}") from None
        if len(resp.content) > max_bytes:
            raise PlatformError("telegram file download: file too large")
        return resp.content


# ------------------------------------------------------------------ LINE
def verify_line_signature(channel_secret: str, body: bytes, signature: str | None) -> bool:
    if not signature or not channel_secret:
        return False
    expected = base64.b64encode(hmac.new(channel_secret.encode(), body, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(expected, signature)


def line_quick_reply(keyboard: Keyboard) -> dict[str, Any]:
    items = [{"type": "action", "action": {"type": "message", "label": b.label[:20], "text": (b.text or b.label)[:300]}}
             for row in keyboard.rows for b in row]
    return {"items": items[:13]}


def line_flex(keyboard: Keyboard, alt_text: str = "Select an option") -> dict[str, Any]:
    buttons = []
    for row in keyboard.rows:
        for b in row:
            if b.text:
                action = {"type": "message", "label": b.label[:20], "text": b.text[:300]}
            else:
                action = {"type": "postback", "label": b.label[:20], "data": b.data[:300], "displayText": b.label[:300]}
            buttons.append({"type": "button", "style": "secondary", "height": "sm", "action": action})
    return {"type": "flex", "altText": alt_text[:400],
            "contents": {"type": "bubble", "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                                                   "contents": buttons}}}


class LineClient:
    def __init__(self, access_token: str, http: httpx.AsyncClient | None = None) -> None:
        self._headers = {"Authorization": f"Bearer {access_token}"}
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0))

    async def _post(self, path: str, body: dict[str, Any]) -> None:
        try:
            resp = await self._http.post(f"{LINE_API}{path}", json=body, headers=self._headers)
        except httpx.HTTPError as exc:
            raise PlatformError(f"line {path}: {type(exc).__name__}") from None
        if resp.status_code >= 400:
            raise PlatformError(f"line {path}: HTTP {resp.status_code} {resp.text[:200]}")

    async def reply(self, reply_token: str, messages: list[dict[str, Any]]) -> None:
        await self._post("/message/reply", {"replyToken": reply_token, "messages": messages[:5]})

    async def push(self, to: str, messages: list[dict[str, Any]]) -> None:
        for start in range(0, len(messages), 5):
            await self._post("/message/push", {"to": to, "messages": messages[start:start + 5]})

    async def content(self, message_id: str, max_bytes: int) -> bytes:
        try:
            resp = await self._http.get(f"{LINE_DATA_API}/message/{message_id}/content", headers=self._headers,
                                        timeout=120.0)
        except httpx.HTTPError as exc:
            raise PlatformError(f"line content: {type(exc).__name__}") from None
        if resp.status_code >= 400:
            raise PlatformError(f"line content: HTTP {resp.status_code}")
        if len(resp.content) > max_bytes:
            raise PlatformError("line content: file too large")
        return resp.content

    async def profile_name(self, user_id: str) -> str | None:
        try:
            resp = await self._http.get(f"{LINE_API}/profile/{user_id}", headers=self._headers, timeout=10.0)
            if resp.status_code >= 400:
                return None
            return str(resp.json().get("displayName") or "") or None
        except (httpx.HTTPError, ValueError):
            return None
