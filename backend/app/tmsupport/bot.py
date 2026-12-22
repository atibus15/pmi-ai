# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/bot.py)
#   Purpose   : The support bot conversation (same for Telegram and LINE): access requests,
#               tickets, guided inputs (shortcut menus), staff commands, attachments and
#               transcripts, recovery buttons. Ported from tmsupport's ticketing.py/bot.py/line_bot.py.
#   Data flow : DF-10
#   Input     : one bot event (text, button press, media, follow) from telegram.py / line.py
#   Output    : replies, deferred notifications, tmsupport_* rows
#   Used by   : tmsupport/telegram.py, tmsupport/line.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Each event is handled under a per-user lock in one transaction; notifications to other people,
attachment forwarding, transcription and automatic guidance run after the commit (``Deferred``)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import session_scope
from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import TmAccount, TmAssessment, TmAttachment, TmChatState, TmMessage, TmRegistration, TmTicket
from app.security.ratelimit import check_rate_limit
from app.services.audit import audit
from app.tmsupport import actions, linking, media, pod_buttons
from app.tmsupport.actions import Actor, Deferred
from app.tmsupport.delivery import (
    ADMIN_ADD,
    ADMIN_ASSIGN,
    ADMIN_STAFF,
    CLIENT_MESSAGE,
    CLIENT_NEW,
    CLIENT_REGISTER,
    CLIENT_TICKETS,
    CLIENT_VIEW,
    STAFF_CLOSE,
    STAFF_REOPEN,
    STAFF_REPLY,
    STAFF_TICKETS,
    deliver_attachment,
    get_channels,
    notify,
    send_text,
    user_lock,
)
from app.tmsupport.guidance import bilingual, recovery_keyboard, recovery_step, run_guidance, stop_recovery_on_confirmation
from app.tmsupport.platforms import Button, Keyboard, PlatformError, infer_platform, valid_user_id
from app.tmsupport.store import (
    TICKET_ROLES,
    account_role,
    accounts_with_roles,
    assignable_roles,
    can_view_all_tickets,
    chat_state,
    effective_role,
    get_ticket,
    is_configured_admin,
    manager_role,
    now,
    remove_account,
    staff_role,
    sync_configured_admins,
    ticket_for_user,
    ticket_header,
    ticket_recipients,
    upsert_account,
)
from app.tmsupport.store import add_message as store_message
from app.tmsupport.translation import contains_japanese, transcribe, translate_for_target, translate_text

log = get_logger(__name__)

WELCOME = ("Welcome! Send a message in Japanese or English and I’ll automatically translate it into the other language. "
           "Text, voice messages, audio files, videos, and video notes are supported.\n\n"
           "Client: /new to open a ticket, /tickets to view tickets.\n"
           "Vendor: /tickets, /reply, /assign, /close ID resolution, /addspecialist.\n"
           "Dashboard users: /link CODE connects this chat to your PMIJ AI account.\n\n"
           "ようこそ！日本語または英語のメッセージを送信すると、もう一方の言語へ自動的に翻訳します。"
           "テキスト、音声、音声ファイル、動画に対応しています。")
NOT_REGISTERED = ("Your account is not registered for support tickets. Please ask an admin or operator admin to register you.\n"
                  "サポートチケットを作成するには登録が必要です。管理者またはオペレータ管理者に登録を依頼してください。")
ASK_NAME = ("To request access, enter your full name in your next message. An administrator must assign your role and "
            "approve the request before you can use support.\n利用申請のため、次のメッセージでお名前を入力してください。"
            "管理者が役割を設定して承認するまで、サポート機能は利用できません。")
UNSUPPORTED = "Please send Japanese or English text, audio, or video.\n日本語または英語のテキスト、音声、動画を送信してください。"
ERROR = "Something went wrong. Please try again. / エラーが発生しました。もう一度お試しください。"
PENDING_KEYS = ("awaiting_ticket", "awaiting_view_ticket", "awaiting_message_ticket", "awaiting_message_text",
                "staff_reply_ticket", "staff_reply_text", "staff_close", "staff_close_resolution", "staff_reopen",
                "staff_assign", "staff_add")
CLIENT_KEYS = PENDING_KEYS[:4]
STAFF_KEYS = PENDING_KEYS[4:]
MEDIA_LABEL = {"image": "Image", "video": "Video", "video_note": "Video", "voice": "Voice", "audio": "Audio"}


@dataclass
class IncomingMedia:
    media_type: str  # image|video|video_note|voice|audio
    data: bytes
    suffix: str
    caption: str | None = None
    file_id: str | None = None  # Telegram file_id (re-send without upload)
    content_type: str | None = None


@dataclass
class Chat:
    """One bot user during one event."""

    db: AsyncSession
    user_id: str
    display_name: str | None
    role: str | None
    state: TmChatState
    reply_token: str | None = None  # LINE: free reply for the first message
    callback_id: str | None = None  # Telegram: callback query to answer
    later: Deferred = field(default_factory=Deferred)

    @property
    def platform(self) -> str:
        return infer_platform(self.user_id)

    @property
    def staff(self) -> bool:
        return staff_role(self.role) is not None

    def actor(self) -> Actor:
        return Actor(id=self.user_id, name=self.display_name or self.user_id, role=self.role)

    async def reply(self, text: str, keyboard: Keyboard | None = None, show_menu: bool = False) -> None:
        token, self.reply_token = self.reply_token, None
        await send_text(self.user_id, text, keyboard=keyboard, role=self.role, show_menu=show_menu, reply_token=token)

    async def answer(self, text: str | None = None, alert: bool = False) -> None:
        """Acknowledge a button press (Telegram toast/alert; LINE has none, so text becomes a message)."""
        channels = get_channels()
        if self.callback_id and channels.telegram is not None:
            cid, self.callback_id = self.callback_id, None
            try:
                await channels.telegram.answer_callback(cid, text, alert)
            except PlatformError as exc:
                log.warning("tmsupport_answer_callback_failed", error=str(exc)[:200])
        elif text:
            await self.reply(text)

    def notify(self, user_id: str | None, text: str, keyboard: Keyboard | None = None) -> None:
        if user_id:
            self.later.add(notify, user_id, text, keyboard)

    # guided-input state (survives restarts; one step at a time)
    def pending(self, key: str) -> Any:
        return (self.state.pending or {}).get(key)

    def set_pending(self, key: str, value: Any) -> None:
        self.state.pending = {**(self.state.pending or {}), key: value}

    def pop_pending(self, key: str) -> Any:
        current = dict(self.state.pending or {})
        value = current.pop(key, None)
        if value is not None:
            self.state.pending = current
        return value

    def clear_pending(self, keys: tuple[str, ...] = PENDING_KEYS) -> None:
        current = dict(self.state.pending or {})
        if any(k in current for k in keys):
            self.state.pending = {k: v for k, v in current.items() if k not in keys}


# ------------------------------------------------------------------ entry point
async def handle_event(user_id: str, display_name: str | None = None, *, text: str | None = None,
                       callback: str | None = None, incoming: IncomingMedia | None = None, follow: bool = False,
                       reply_token: str | None = None, callback_id: str | None = None) -> None:
    """Handle one event from either platform. Errors are logged and the user gets a short apology."""
    user_id = str(user_id)
    async with user_lock(user_id):
        later = Deferred()
        try:
            async with session_scope() as db:
                chat = Chat(db=db, user_id=user_id, display_name=display_name, role=await account_role(db, user_id),
                            state=await chat_state(db, user_id), reply_token=reply_token, callback_id=callback_id,
                            later=later)
                if follow:
                    await cmd_start(chat)
                elif callback is not None:
                    await on_callback(chat, callback)
                elif incoming is not None:
                    await on_media(chat, incoming)
                else:
                    await on_text(chat, (text or "").strip())
        except Exception:
            log.exception("tmsupport_event_failed", platform=infer_platform(user_id))
            later.jobs.clear()
            try:
                await send_text(user_id, ERROR, reply_token=reply_token)
            except Exception:
                log.warning("tmsupport_error_reply_failed")
            return
        later.start()


# ------------------------------------------------------------------ text
COMMAND = re.compile(r"^/([A-Za-z_]+)(?:@\w+)?(?:\s+(.*))?$", re.DOTALL)


def _args(rest: str, n: int) -> list[str]:
    """Split off the first n whitespace-separated arguments; the remainder (newlines kept) is last."""
    parts = re.split(r"\s+", rest.strip(), maxsplit=n) if rest.strip() else []
    return parts


async def on_text(chat: Chat, text: str) -> None:
    match = COMMAND.match(text)
    if match:
        await run_command(chat, match.group(1).casefold(), match.group(2) or "")
        return
    if text == CLIENT_REGISTER:
        await cmd_register(chat)
        return
    if not chat.role:
        await registration_message(chat, text)
        return
    if await staff_shortcut(chat, text) or await client_shortcut(chat, text):
        return
    if text:
        await route_content(chat, text)


async def run_command(chat: Chat, cmd: str, rest: str) -> None:
    if cmd in {"start", "help"}:
        await cmd_start(chat)
    elif cmd == "id":
        await chat.reply(chat.user_id)
    elif cmd == "register":
        await cmd_register(chat)
    elif cmd == "link":
        await cmd_link(chat, rest.strip())
    elif cmd == "unlink":
        await cmd_unlink(chat)
    elif cmd == "cancel":
        chat.clear_pending()
        await chat.reply("Cancelled. / キャンセルしました。")
    elif cmd == "new":
        await cmd_new(chat, rest.strip())
    elif cmd == "message":
        a = _args(rest, 1)
        if len(a) < 2 or not a[0].isdigit():
            await chat.reply("Usage: /message TICKET_ID message")
        else:
            await client_message(chat, int(a[0]), a[1])
    elif cmd == "tickets":
        a = _args(rest, 1)
        await list_tickets(chat, int(a[0]) if a and a[0].isdigit() else 0)
    elif cmd == "ticket":
        a = _args(rest, 1)
        if not a or not a[0].isdigit():
            await chat.reply("Usage: /ticket ID")
        else:
            await show_ticket(chat, int(a[0]))
    elif cmd == "reply":
        a = _args(rest, 1)
        if not chat.staff:
            await chat.reply("Only vendor support staff can reply.")
        elif len(a) < 2 or not a[0].isdigit():
            await chat.reply("Usage: /reply ID message")
        else:
            await staff_reply(chat, int(a[0]), a[1])
    elif cmd in {"close", "resolve"}:
        a = _args(rest, 1)
        if chat.staff and (not a or not a[0].isdigit()):
            await chat.reply("Usage: /close TICKET_ID resolution details")
        else:
            await close_ticket(chat, int(a[0]) if a and a[0].isdigit() else 0, a[1] if len(a) > 1 else "")
    elif cmd == "reopen":
        a = _args(rest, 1)
        await reopen_ticket(chat, a[0] if a else "")
    elif cmd == "assign":
        await assign_ticket(chat, rest.split())
    elif cmd == "addspecialist":
        await add_specialist(chat, rest.split())
    elif cmd == "specialists":
        await list_specialists(chat)
    elif cmd == "addoperator":
        await add_operator(chat, rest.split())
    elif cmd == "removeoperator":
        await remove_operator(chat, rest.split())
    elif cmd == "listoperators":
        await list_operators(chat)
    else:
        await chat.reply("Unknown command. Send /help. / 不明なコマンドです。/help を送信してください。")


async def cmd_start(chat: Chat) -> None:
    if not chat.role:
        await cmd_register(chat)
        return
    await chat.reply(WELCOME, show_menu=True)
    manager = manager_role(chat.role)
    if manager == "admin":
        await chat.reply("Admin actions:", Keyboard([[Button("📌 Assign ticket", "admin:assign")],
                                                     [Button("👥 Specialists", "admin:specialists")],
                                                     [Button("➕ Add specialist", "admin:add")],
                                                     [Button("👥 Operators", "admin:operators")]]))
    elif manager == "operator_admin":
        await chat.reply("Operator admin: /tickets shows all tickets (read-only), /addoperator USER_ID operator [name], "
                         "/removeoperator USER_ID.", Keyboard([[Button("👥 Operators", "admin:operators")]]))
    active = chat.state.active_staff_ticket_id if chat.staff else chat.state.active_ticket_id
    if active and await get_ticket(chat.db, active):
        await chat.reply(await ticket_header(chat.db, active, chat.staff))


# ------------------------------------------------------------------ dashboard account binding
LINK_HELP = ("To link this chat to your PMIJ AI dashboard account, open Support desk → Link my bot account, "
             "create a code and send /link CODE here within 10 minutes.")


async def cmd_link(chat: Chat, code: str) -> None:
    if not code:
        await chat.reply(LINK_HELP)
        return
    try:
        await check_rate_limit(f"tmsupport:link:{chat.user_id}", 5)
    except AppError:
        await chat.reply("Too many link attempts. Please wait a minute and try again.")
        return
    linked = await linking.redeem(chat.db, code, chat.user_id)
    if linked is None:
        await chat.reply("This link code is invalid or has expired. Create a new one in the dashboard.")
        return
    user, acct = linked
    chat.role = await effective_role(chat.db, acct)
    chat.later.add(_audit_link, user.id, chat.user_id)
    await chat.reply(f"This {chat.platform.upper() if chat.platform == 'line' else 'Telegram'} account is now linked to "
                     f"{user.display_name or user.email}. Your bot role: {chat.role}. Send /start to see your menu. "
                     "Send /unlink to remove the link.", show_menu=True)


async def _audit_link(app_user_id: Any, bot_user_id: str) -> None:
    async with session_scope() as db:
        await audit(db, action="tmsupport.link", resource_type="tmsupport_account",
                    resource_id=f"{infer_platform(bot_user_id)}:{bot_user_id}", actor_id=app_user_id)


async def cmd_unlink(chat: Chat) -> None:
    if not await linking.unlink(chat.db, bot_user_id=chat.user_id):
        await chat.reply("This chat is not linked to a dashboard account.")
        return
    chat.role = await account_role(chat.db, chat.user_id)
    await chat.reply("The link to your dashboard account was removed.", show_menu=True)


# ------------------------------------------------------------------ access requests
async def _registration(db: AsyncSession, user_id: str) -> TmRegistration | None:
    return (await db.execute(select(TmRegistration).where(
        TmRegistration.platform == infer_platform(user_id), TmRegistration.user_id == user_id))).scalar_one_or_none()


async def _begin_registration(chat: Chat) -> TmRegistration:
    reg = await _registration(chat.db, chat.user_id)
    if reg is None:
        reg = TmRegistration(platform=chat.platform, user_id=chat.user_id, status="awaiting_name", requested_at=now())
        chat.db.add(reg)
    elif reg.status not in {"awaiting_name", "pending"}:
        reg.name, reg.status, reg.assigned_role, reg.requested_at = None, "awaiting_name", None, now()
        reg.reviewed_by = reg.reviewed_at = None
    await chat.db.flush()
    return reg


async def cmd_register(chat: Chat) -> None:
    if chat.role:
        await chat.reply(f"Your account is already approved with the {chat.role} role.")
        return
    reg = await _begin_registration(chat)
    if reg.status == "pending":
        await chat.reply("Your access request is waiting for administrator approval.")
        return
    await chat.reply(ASK_NAME, show_menu=True)


def registration_keyboard(request_id: int, approver_role: str) -> Keyboard:
    rows = [[Button(f"Approve: {role}", f"registration:approve:{request_id}:{role}")]
            for role in assignable_roles(approver_role)]
    return Keyboard([*rows, [Button("Reject", f"registration:reject:{request_id}")]])


async def registration_message(chat: Chat, text: str) -> None:
    reg = await _registration(chat.db, chat.user_id)
    if reg is not None and reg.status == "awaiting_name":
        name = " ".join(text.split())
        if not name or len(name) > 120:
            await chat.reply("Please enter a name between 1 and 120 characters.")
            return
        reg.name, reg.status, reg.requested_at = name, "pending", now()
        await chat.db.flush()
        notice = (f"New support access request\nName: {name}\nPlatform: {chat.platform}\nUser ID: {chat.user_id}\n"
                  "Choose the role to assign when approving.")
        await sync_configured_admins(chat.db)
        for approver, approver_role in await accounts_with_roles(chat.db, {"admin", "operator_admin"}):
            chat.notify(approver.user_id, notice, registration_keyboard(reg.id, approver_role))
        await chat.reply("Your request has been sent to the support administrators. You can use the bot after your role "
                         "is assigned and the request is approved.\n申請を管理者に送信しました。役割の設定と承認後に利用できます。")
        return
    if reg is not None and reg.status == "pending":
        await chat.reply("Your access request is waiting for administrator approval.")
        return
    if reg is not None and reg.status == "rejected":
        await chat.reply("Your previous access request was declined. Send /register to submit a new request.")
        return
    await _begin_registration(chat)
    await chat.reply("Before using support, send your full name for administrator reference. Then an administrator will "
                     "assign your role and approve access.\nサポートを利用するには、管理者確認用のお名前を入力してください。",
                     show_menu=True)


async def registration_callback(chat: Chat, action: str, request_id: int, role: str | None) -> None:
    manager = manager_role(chat.role)
    if not manager:
        await chat.answer("Only admins and operator admins can approve registrations.", alert=True)
        return
    reg = await actions.pending_registration(chat.db, request_id)
    if reg is None:
        await chat.answer("Registration request is no longer pending.", alert=True)
        return
    try:
        if action == "approve" and role:
            await actions.approve_registration(chat.db, reg, role, f"{chat.platform}:{chat.user_id}", manager, chat.later)
            result = f"approved as {role}"
        else:
            await actions.reject_registration(chat.db, reg, f"{chat.platform}:{chat.user_id}", chat.later)
            result = "rejected"
    except PermissionError as exc:
        await chat.answer(str(exc), alert=True)
        return
    await chat.answer(f"Request {result}.")
    await chat.reply(f"Registration for {reg.name} ({reg.platform}:{reg.user_id}) {result}.")


# ------------------------------------------------------------------ tickets (client side)
async def cmd_new(chat: Chat, text: str) -> None:
    if chat.staff:
        await chat.reply("Admin and specialist accounts should use the support desk workflow instead of opening client tickets.")
        return
    if chat.role not in TICKET_ROLES:
        await chat.reply(NOT_REGISTERED)
        return
    if not text:
        chat.set_pending("awaiting_ticket", True)
        await chat.reply("Please send your support question in Japanese or English.\n"
                         "サポートへのお問い合わせ内容を日本語または英語で送信してください。\n\nSend /cancel to cancel.")
        return
    await create_ticket(chat, text)


async def create_ticket(chat: Chat, text: str, run_assessment: bool = True) -> TmTicket | None:
    if chat.role not in TICKET_ROLES:
        await chat.reply(NOT_REGISTERED)
        return None
    await chat.reply("Creating your ticket… / チケットを作成しています…")
    try:
        english = await translate_for_target(text, "English")
    except Exception:
        log.exception("tmsupport_ticket_translation_failed")
        await chat.reply("Could not create the ticket. Please try again.\nチケットを作成できませんでした。もう一度お試しください。")
        return None
    name = (chat.display_name or chat.user_id)[:255]
    ticket = TmTicket(platform=chat.platform, client_id=chat.user_id, client_name=name, status="open",
                      created_at=now(), updated_at=now())
    chat.db.add(ticket)
    await chat.db.flush()
    msg = await store_message(chat.db, ticket, sender_id=chat.user_id, sender_role="client", original=text,
                              translated=english, sender_name=name)
    chat.state.active_ticket_id = ticket.id
    await chat.reply(f"{await ticket_header(chat.db, ticket.id)}\n\nTicket #{ticket.id} opened. We’ll notify you when "
                     f"support replies.\nチケット #{ticket.id} を作成しました。返信が届き次第お知らせします。")
    notice = (f"{await ticket_header(chat.db, ticket.id, True)}\n🆕 From {name} ({chat.user_id})\n\n{english}\n\n"
              f"Reply: /reply {ticket.id} your message")
    for staff_id in await ticket_recipients(chat.db, ticket):
        chat.notify(staff_id, notice)
    if run_assessment:
        chat.later.add(run_guidance, ticket.id, msg.id, english)
    return ticket


async def client_message(chat: Chat, ticket_id: int, text: str) -> None:
    if chat.staff:
        await chat.reply("Staff should use /reply ID message.")
        return
    ticket = await ticket_for_user(chat.db, ticket_id, chat.user_id, chat.role)
    if ticket is None:
        await chat.reply("Ticket not found or access denied.")
        return
    if ticket.status == "closed":
        await chat.reply("This ticket is closed. Please open a new ticket with /new.")
        return
    chat.state.active_ticket_id = ticket.id
    try:
        english = await translate_for_target(text, "English")
    except Exception:
        log.exception("tmsupport_message_translation_failed")
        await chat.reply("Could not add the message. Please try again.")
        return
    msg = await store_message(chat.db, ticket, sender_id=chat.user_id, sender_role="client", original=text,
                              translated=english, sender_name=chat.display_name or "")
    await chat.reply(f"{await ticket_header(chat.db, ticket.id)}\nMessage added. / メッセージを追加しました。")
    staff_header = await ticket_header(chat.db, ticket.id, True)
    recipients = await ticket_recipients(chat.db, ticket)
    for staff_id in recipients:
        chat.notify(staff_id, f"{staff_header}\n\nClient update:\n{english}")
    confirmation = await stop_recovery_on_confirmation(chat.db, ticket, english)
    if confirmation:
        await chat.reply(confirmation)
        for staff_id in recipients:
            chat.notify(staff_id, f"{staff_header}\n\nClient confirmed the issue is working now. "
                                  "The automatic recovery workflow has stopped.")
        return
    chat.later.add(run_guidance, ticket.id, msg.id, english)


async def list_tickets(chat: Chat, page: int = 0) -> None:
    page_size = 8 if chat.platform == "line" else 20
    q = select(TmTicket, TmAccount.name).outerjoin(TmAccount, TmAccount.user_id == TmTicket.assigned_to)
    if not can_view_all_tickets(chat.role):
        q = q.where(TmTicket.client_id == chat.user_id)
    rows = (await chat.db.execute(q.order_by(TmTicket.updated_at.desc(), TmTicket.id.desc())
                                  .limit(page_size + 1).offset(page * page_size))).all()
    if not rows:
        if page:
            await list_tickets(chat, 0)
        else:
            await chat.reply("No tickets found. / チケットはありません。")
        return
    has_next = len(rows) > page_size
    keyboard: list[list[Button]] = []
    for ticket, assignee in rows[:page_size]:
        header = await ticket_header(chat.db, ticket.id, chat.staff)
        label = f"🎫 Ticket #{ticket.id} — {ticket.status} — {header.splitlines()[1][2:].strip()[:36]}"
        if chat.staff and assignee:
            label += f" — {assignee}"
        keyboard.append([Button(label, f"ticket:{ticket.id}", f"/ticket {ticket.id}")])
    nav = []
    if page:
        nav.append(Button("← Previous", f"tickets:page:{page - 1}", f"/tickets {page - 1}"))
    if has_next:
        nav.append(Button("Next →", f"tickets:page:{page + 1}", f"/tickets {page + 1}"))
    if nav:
        keyboard.append(nav)
    heading = "Select a ticket:" if chat.staff else "Select a ticket / チケットを選択してください:"
    if page or has_next:
        heading += f" (Page {page + 1})"
    await chat.reply(heading, Keyboard(keyboard, quick_reply=chat.platform == "line"))


async def show_ticket(chat: Chat, ticket_id: int) -> None:
    ticket = await ticket_for_user(chat.db, ticket_id, chat.user_id, chat.role)
    overseeing = False
    if ticket is None and chat.role == "operator_admin":
        ticket = await get_ticket(chat.db, ticket_id)  # read-only oversight; posting stays limited to own tickets
        overseeing = ticket is not None
    if ticket is None:
        await chat.reply("Ticket not found or access denied.")
        return
    if chat.staff:
        chat.state.active_staff_ticket_id = ticket.id
    elif not overseeing:
        chat.state.active_ticket_id = ticket.id
    messages = list((await chat.db.execute(select(TmMessage).where(TmMessage.ticket_id == ticket.id)
                                           .order_by(TmMessage.id))).scalars())
    attachments = list((await chat.db.execute(select(TmAttachment).where(TmAttachment.ticket_id == ticket.id)
                                              .order_by(TmAttachment.id))).scalars())
    heading = await ticket_header(chat.db, ticket.id, chat.staff)
    lines = [heading, f"Status: {ticket.status}"]
    for m in messages:
        label = {"client": "Client", "assistant": "Support Assistant"}.get(m.sender_role, "Support")
        body = m.original_text
        if chat.staff and m.sender_role == "client" and contains_japanese(m.original_text):
            body = m.translated_text
        if not chat.staff and m.sender_role in {"staff", "assistant"}:
            body = f"Original / 原文:\n{m.original_text}\n\nTranslation / 翻訳:\n{m.translated_text}"
        lines.append(f"\n{label}:\n{body}")
    if attachments:
        lines.append(f"\nAttachments: {len(attachments)}")
    text = "\n".join(lines)
    for start in range(0, len(text), 4000):
        await chat.reply(text[start:start + 4000])
    for att in attachments:
        caption = f"{heading}\n{att.caption}"[:1024] if att.caption else heading
        try:
            await deliver_attachment(chat.user_id, att, caption)
            if att.original_transcript:
                await chat.reply(f"{heading}\n\nOriginal transcript / 原文文字起こし:\n{att.original_transcript}\n\n"
                                 f"Translation / 翻訳:\n{att.translated_transcript or 'Pending'}")
        except Exception as exc:
            log.warning("tmsupport_attachment_display_failed", ticket_id=ticket.id, error=str(exc)[:200])
            await chat.reply(f"A stored {att.media_type} attachment could not be displayed.")


# ------------------------------------------------------------------ staff
async def staff_reply(chat: Chat, ticket_id: int, text: str) -> None:
    ticket = await ticket_for_user(chat.db, ticket_id, chat.user_id, chat.role)
    if ticket is None:
        await chat.reply("Ticket not found.")
        return
    if ticket.status == "closed":
        await chat.reply("This ticket is closed. Use /reopen ID first.")
        return
    try:
        await actions.staff_reply(chat.db, ticket, chat.actor(), text, chat.later)
    except Exception:
        log.exception("tmsupport_staff_reply_failed")
        await chat.reply("The reply could not be translated or delivered.")
        return
    await chat.reply(f"{await ticket_header(chat.db, ticket.id, True)}\nReply sent.")


async def close_ticket(chat: Chat, ticket_id: int, resolution: str) -> None:
    if not chat.staff:
        await chat.reply("Only vendor support staff can close tickets.")
        return
    ticket = await ticket_for_user(chat.db, ticket_id, chat.user_id, chat.role)
    if ticket is None:
        await chat.reply("Ticket not found.")
        return
    if not resolution.strip():
        chat.set_pending("staff_close_resolution", str(ticket.id))
        await chat.reply(f"Describe how ticket #{ticket.id} was resolved. "
                         "This verified resolution will help the AI with similar future incidents.")
        return
    try:
        await actions.close_ticket(chat.db, ticket, chat.actor(), resolution.strip(), chat.later)
    except Exception:
        log.exception("tmsupport_close_failed", ticket_id=ticket.id)
        await chat.reply("Could not save the resolution or close the ticket. Please try again.")
        return
    await chat.reply(f"{await ticket_header(chat.db, ticket.id, True)}\n"
                     "Ticket closed and its verified resolution was added to AI guidance.")


async def reopen_ticket(chat: Chat, arg: str) -> None:
    if not chat.staff:
        await chat.reply("Only vendor support staff can change ticket status.")
        return
    if not arg.isdigit():
        await chat.reply("Usage: /reopen ID")
        return
    ticket = await ticket_for_user(chat.db, int(arg), chat.user_id, chat.role)
    if ticket is None:
        await chat.reply("Ticket not found.")
        return
    await actions.reopen_ticket(chat.db, ticket, chat.later)
    await chat.reply(f"Ticket #{ticket.id} is now open.")


async def assign_ticket(chat: Chat, args: list[str]) -> None:
    if chat.role != "admin":
        await chat.reply("Only admins can assign tickets.")
        return
    if len(args) != 2 or not args[0].isdigit():
        await chat.reply("Usage: /assign TICKET_ID SPECIALIST_ID")
        return
    ticket = await get_ticket(chat.db, int(args[0]))
    assignee = await actions.staff_account(chat.db, args[1])
    if ticket is None or assignee is None:
        await chat.reply("Ticket or specialist not found.")
        return
    await actions.assign_ticket(chat.db, ticket, assignee, chat.later)
    await chat.reply(f"Ticket #{ticket.id} assigned to {assignee.name}.")


async def add_specialist(chat: Chat, args: list[str]) -> None:
    if chat.role != "admin":
        await chat.reply("Only admins can add specialists.")
        return
    if not args:
        await chat.reply("Usage: /addspecialist USER_ID [name]")
        return
    user_id = args[0]
    if not valid_user_id(infer_platform(user_id), user_id):
        await chat.reply("That is not a Telegram numeric ID or a LINE U... ID.")
        return
    name = " ".join(args[1:]).strip() or f"Specialist {user_id}"
    await upsert_account(chat.db, user_id, name, "specialist")
    await chat.reply(f"Added {name} ({user_id}) as a support specialist.")
    chat.notify(user_id, "You have been added as a support specialist. Use /help.")


async def list_specialists(chat: Chat) -> None:
    if not manager_role(chat.role):
        await chat.reply("Only admins and operator admins can list specialists.")
        return
    rows = await accounts_with_roles(chat.db, {"admin", "specialist"})
    await chat.reply("\n".join(f"{r.name} — {role}{' (linked)' if r.app_user_id else ''} — {r.platform}:{r.user_id}"
                               for r, role in rows) or "No staff configured.")


async def add_operator(chat: Chat, args: list[str]) -> None:
    manager = manager_role(chat.role)
    if not manager:
        await chat.reply("Only admins and operator admins can add operators.")
        return
    if len(args) < 2:
        await chat.reply("Usage: /addoperator USER_ID role [name]\nRoles: operator or operator_admin")
        return
    user_id, role = args[0], args[1].strip().lower()
    if role not in {"operator", "operator_admin"}:
        await chat.reply("Operator roles must be either operator or operator_admin.")
        return
    if role not in assignable_roles(manager):
        await chat.reply("Only admins can add operator admins.")
        return
    if not valid_user_id(infer_platform(user_id), user_id):
        await chat.reply("That is not a Telegram numeric ID or a LINE U... ID.")
        return
    existing = await account_role(chat.db, user_id)
    if existing in {"admin", "specialist"}:
        await chat.reply(f"{user_id} is a staff account and cannot be changed here.")
        return
    name = " ".join(args[2:]).strip() or f"Operator {user_id}"
    await upsert_account(chat.db, user_id, name, role)
    await chat.reply(f"Added {name} ({user_id}) as {role}.")
    chat.notify(user_id, "You have been added as a support operator. Use /help.")


async def remove_operator(chat: Chat, args: list[str]) -> None:
    manager = manager_role(chat.role)
    if not manager:
        await chat.reply("Only admins and operator admins can remove operators.")
        return
    if not args:
        await chat.reply("Usage: /removeoperator USER_ID")
        return
    user_id = args[0]
    allowed = {"operator"} if manager == "operator_admin" else {"operator", "operator_admin"}
    if is_configured_admin(user_id) or await account_role(chat.db, user_id) not in allowed:
        await chat.reply(f"{user_id} is not an operator account you can remove.")
        return
    await remove_account(chat.db, user_id)
    await chat.reply(f"Removed operator account {user_id}.")


async def list_operators(chat: Chat) -> None:
    if not manager_role(chat.role):
        await chat.reply("Only admins and operator admins can view operators.")
        return
    rows = (await chat.db.execute(select(TmAccount).where(TmAccount.role.in_(("operator", "operator_admin")))
                                  .order_by(TmAccount.role, TmAccount.name))).scalars()
    await chat.reply("\n".join(f"{r.name} — {r.role} — {r.platform}:{r.user_id}" for r in rows) or "No operators configured.")


# ------------------------------------------------------------------ shortcut menus (guided inputs)
async def staff_shortcut(chat: Chat, text: str) -> bool:
    if not chat.staff:
        return False
    buttons = {STAFF_TICKETS, STAFF_REPLY, STAFF_CLOSE, STAFF_REOPEN, ADMIN_ASSIGN, ADMIN_STAFF, ADMIN_ADD}
    if text in buttons:
        chat.clear_pending(STAFF_KEYS)
    admin = chat.role == "admin"
    if text == STAFF_TICKETS:
        await list_tickets(chat)
        return True
    prompts = {STAFF_REPLY: ("staff_reply_ticket", "Enter the ticket number to reply to."),
               STAFF_CLOSE: ("staff_close", "Enter the ticket number to close."),
               STAFF_REOPEN: ("staff_reopen", "Enter the ticket number to reopen.")}
    if text in prompts:
        key, prompt = prompts[text]
        chat.set_pending(key, True)
        await chat.reply(prompt)
        return True
    if text == ADMIN_STAFF and admin:
        await list_specialists(chat)
        return True
    if text == ADMIN_ASSIGN and admin:
        chat.set_pending("staff_assign", True)
        await chat.reply("Enter: TICKET_ID SPECIALIST_ID")
        return True
    if text == ADMIN_ADD and admin:
        chat.set_pending("staff_add", True)
        await chat.reply("Enter: USER_ID Specialist name")
        return True
    resolution_ticket = chat.pop_pending("staff_close_resolution")
    if resolution_ticket:
        if not text:
            chat.set_pending("staff_close_resolution", resolution_ticket)
            await chat.reply("Please describe the verified resolution.")
        else:
            await close_ticket(chat, int(resolution_ticket), text)
        return True
    if chat.pop_pending("staff_reply_ticket"):
        if not text.isdigit():
            chat.set_pending("staff_reply_ticket", True)
            await chat.reply("Enter a numeric ticket ID.")
        else:
            chat.set_pending("staff_reply_text", text)
            await chat.reply(f"Send your reply for ticket #{text}.")
        return True
    reply_ticket = chat.pop_pending("staff_reply_text")
    if reply_ticket:
        await staff_reply(chat, int(reply_ticket), text)
        return True
    if chat.pop_pending("staff_close"):
        if text.isdigit():
            await close_ticket(chat, int(text), "")
        else:
            await chat.reply("Usage: /close TICKET_ID resolution details")
        return True
    if chat.pop_pending("staff_reopen"):
        await reopen_ticket(chat, text)
        return True
    if chat.pop_pending("staff_assign"):
        await assign_ticket(chat, text.split())
        return True
    if chat.pop_pending("staff_add"):
        await add_specialist(chat, text.split())
        return True
    return False


async def client_shortcut(chat: Chat, text: str) -> bool:
    if chat.staff:
        return False
    if text in {CLIENT_NEW, CLIENT_TICKETS, CLIENT_MESSAGE, CLIENT_VIEW}:
        chat.clear_pending(CLIENT_KEYS)
    if text == CLIENT_NEW:
        await cmd_new(chat, "")
        return True
    if text == CLIENT_TICKETS:
        await list_tickets(chat)
        return True
    if text == CLIENT_VIEW:
        chat.set_pending("awaiting_view_ticket", True)
        await chat.reply("Enter the ticket number. / チケット番号を入力してください。")
        return True
    if text == CLIENT_MESSAGE:
        active = chat.state.active_ticket_id
        if active:
            chat.set_pending("awaiting_message_text", str(active))
            await chat.reply(f"Send your follow-up for ticket #{active}. / 追加メッセージを送信してください。")
        else:
            chat.set_pending("awaiting_message_ticket", True)
            await chat.reply("Enter the ticket number. / チケット番号を入力してください。")
        return True
    if chat.pop_pending("awaiting_view_ticket"):
        if text.isdigit():
            await show_ticket(chat, int(text))
        else:
            await chat.reply("Usage: /ticket ID")
        return True
    if chat.pop_pending("awaiting_message_ticket"):
        if not text.isdigit():
            chat.set_pending("awaiting_message_ticket", True)
            await chat.reply("Please enter a numeric ticket ID. / 数字のチケット番号を入力してください。")
        else:
            chat.set_pending("awaiting_message_text", text)
            await chat.reply("Send your follow-up message. / 追加メッセージを送信してください。")
        return True
    message_ticket = chat.pop_pending("awaiting_message_text")
    if message_ticket:
        await client_message(chat, int(message_ticket), text)
        return True
    return False


async def route_content(chat: Chat, text: str) -> None:
    """Clients: every message goes to the active ticket (the first one opens a ticket).
    Staff: messages go to the selected ticket; without one they are just translated."""
    if chat.staff:
        active = chat.state.active_staff_ticket_id
        if active:
            await staff_reply(chat, active, text)
        else:
            try:
                await chat.reply(await translate_text(text))
            except Exception:
                log.exception("tmsupport_translation_failed")
                await chat.reply("Sorry, I couldn't translate that message. Please try again.\n"
                                 "申し訳ありません。翻訳できませんでした。もう一度お試しください。")
        return
    if chat.pop_pending("awaiting_ticket"):
        await create_ticket(chat, text)
        return
    if chat.state.active_ticket_id:
        await client_message(chat, chat.state.active_ticket_id, text)
        return
    await create_ticket(chat, text)


# ------------------------------------------------------------------ buttons
CALLBACK = re.compile(r"^(?:ticket:(?P<ticket>\d+)|tickets:page:(?P<page>\d+)|recovery:(?P<decision>yes|no):(?P<aid>\d+)"
                      r"|registration:(?P<reg>approve|reject):(?P<rid>\d+)(?::(?P<role>operator|specialist|operator_admin))?"
                      r"|admin:(?P<admin>assign|specialists|add|operators)|" + pod_buttons.CALLBACK_RE + r")$")


async def on_callback(chat: Chat, data: str) -> None:
    m = CALLBACK.match(data or "")
    if m is None:
        await chat.answer("This button is no longer available.", alert=True)
        return
    if m["ticket"]:
        await chat.answer()
        await show_ticket(chat, int(m["ticket"]))
    elif m["page"]:
        await chat.answer()
        await list_tickets(chat, int(m["page"]))
    elif m["decision"]:
        await recovery_callback(chat, m["decision"], int(m["aid"]))
    elif m["pod_id"]:
        await pod_buttons.on_press(chat, int(m["pod_id"]), m["pod_op"], m["pod_sel"])
    elif m["reg"]:
        if m["reg"] == "approve" and not m["role"]:
            await chat.answer("Invalid registration action.", alert=True)
            return
        await registration_callback(chat, m["reg"], int(m["rid"]), m["role"])
    else:
        await admin_callback(chat, m["admin"])


async def recovery_callback(chat: Chat, decision: str, assessment_id: int) -> None:
    row = await chat.db.get(TmAssessment, assessment_id)
    ticket = await get_ticket(chat.db, row.ticket_id) if row else None
    if row is None or ticket is None or ticket.client_id != chat.user_id:
        await chat.answer("This recovery workflow is not available.", alert=True)
        return
    if row.recovery_complete:
        await chat.answer("This recovery workflow is already complete.", alert=True)
        return
    await chat.answer()
    english, ask_again = await recovery_step(chat.db, row, decision)
    japanese = await translate_for_target(english, "Japanese")
    await store_message(chat.db, ticket, sender_id="assistant", sender_role="assistant", original=english,
                        translated=japanese, sender_name="Support Assistant")
    pod_rows = (await pod_buttons.offer(chat.db, recipient_id=chat.user_id, ticket=ticket, assessment=row,
                                        step=row.actions[row.current_step]) if ask_again else [])
    await chat.reply(bilingual(await ticket_header(chat.db, ticket.id), english, japanese),
                     recovery_keyboard(assessment_id, pod_rows) if ask_again else None)


async def admin_callback(chat: Chat, action: str) -> None:
    manager = manager_role(chat.role)
    if not manager or (manager != "admin" and action != "operators"):
        await chat.answer("Admin access required", alert=True)
        return
    await chat.answer()
    if action == "specialists":
        await list_specialists(chat)
    elif action == "operators":
        await list_operators(chat)
    elif action == "assign":
        chat.set_pending("staff_assign", True)
        await chat.reply("Enter: TICKET_ID SPECIALIST_ID")
    else:
        chat.set_pending("staff_add", True)
        await chat.reply("Enter: USER_ID Specialist name")


# ------------------------------------------------------------------ attachments
async def on_media(chat: Chat, incoming: IncomingMedia) -> None:
    if not chat.role:
        await chat.reply(NOT_REGISTERED)
        return
    if chat.staff:
        ticket = await ticket_for_user(chat.db, chat.state.active_staff_ticket_id, chat.user_id, chat.role)
        if ticket is None:
            await chat.reply("Select a ticket first using 🎫 Tickets.")
            return
        if ticket.status == "closed":
            await chat.reply("The selected ticket is closed.")
            return
    else:
        ticket = await ticket_for_user(chat.db, chat.state.active_ticket_id, chat.user_id, chat.role)
        if ticket is None or ticket.status == "closed":
            opening = incoming.caption or f"{MEDIA_LABEL.get(incoming.media_type, 'File')} attachment"
            # A spoken report is assessed once its transcript exists, not on the placeholder text.
            ticket = await create_ticket(chat, opening, run_assessment=incoming.media_type == "image" or bool(incoming.caption))
            if ticket is None:
                return
    stored = await media.store(incoming.media_type, incoming.data, incoming.suffix, incoming.content_type)
    att = TmAttachment(ticket_id=ticket.id, sender_id=chat.user_id, platform=chat.platform,
                       media_type=incoming.media_type, file_id=incoming.file_id, storage_key=stored.storage_key,
                       media_token=stored.media_token, thumbnail_token=stored.thumbnail_token,
                       content_type=stored.content_type, size_bytes=stored.size_bytes, duration_ms=stored.duration_ms,
                       caption=incoming.caption, created_at=now())
    chat.db.add(att)
    ticket.updated_at = now()
    await chat.db.flush()
    if chat.staff:
        caption = incoming.caption or ""
        notice = f"{await ticket_header(chat.db, ticket.id)}\nSupport attachment:"
        if caption:
            try:
                translated = await translate_for_target(caption, "Japanese")
            except Exception:
                translated = caption
            notice += f"\n\nOriginal / 原文:\n{caption}\n\nTranslation / 翻訳:\n{translated}"
        chat.notify(ticket.client_id, notice)
        chat.later.add(_forward_attachment, ticket.client_id, att, caption)
        await chat.reply(f"{await ticket_header(chat.db, ticket.id, True)}\nAttachment sent.")
    else:
        chat.state.active_ticket_id = ticket.id
        staff_header = await ticket_header(chat.db, ticket.id, True)
        for staff_id in await ticket_recipients(chat.db, ticket):
            chat.later.add(_forward_attachment, staff_id, att, incoming.caption)
            chat.notify(staff_id, f"{staff_header}\nAttachment added ({incoming.media_type}).")
        await chat.reply(f"{await ticket_header(chat.db, ticket.id)}\nAttachment saved. / 添付ファイルを保存しました。")
    if incoming.media_type in {"voice", "audio", "video", "video_note"}:
        chat.later.add(transcribe_attachment, att.id, chat.user_id, chat.staff, incoming)


async def _forward_attachment(user_id: str, att: TmAttachment, caption: str | None) -> None:
    try:
        await deliver_attachment(user_id, att, caption)
    except Exception as exc:
        log.warning("tmsupport_attachment_forward_failed", error=str(exc)[:200])


async def transcribe_attachment(attachment_id: int, sender_id: str, sender_is_staff: bool, incoming: IncomingMedia) -> None:
    """Transcribe and translate a voice/audio/video attachment, then treat it like a typed message."""
    try:
        audio, filename = incoming.data, f"audio{incoming.suffix}"
        if incoming.media_type in {"video", "video_note"}:
            audio, filename = await media.extract_audio(incoming.data, incoming.suffix), "audio.wav"
        transcript = await transcribe(audio, filename)
        if incoming.media_type in {"voice", "audio"} and incoming.caption:
            transcript = f"{incoming.caption}\n\n{transcript}"
        translation = await translate_text(transcript)
    except Exception as exc:
        log.info("tmsupport_attachment_without_transcript", attachment_id=attachment_id, reason=str(exc)[:200])
        return
    english = translation if contains_japanese(transcript) else transcript
    async with session_scope() as db:
        att = await db.get(TmAttachment, attachment_id)
        ticket = await get_ticket(db, att.ticket_id) if att else None
        if att is None or ticket is None:
            return
        att.original_transcript, att.translated_transcript = transcript, translation
        msg = None
        if not sender_is_staff:
            msg = await store_message(db, ticket, sender_id=sender_id, sender_role="client", original=transcript,
                                      translated=english)
        body = f"Original transcript / 原文文字起こし:\n{transcript}\n\nTranslation / 翻訳:\n{translation}"
        client_text = f"{await ticket_header(db, ticket.id)}\n\n{body}"
        staff_text = f"{await ticket_header(db, ticket.id, True)}\n\n{body}"
        recipients = await ticket_recipients(db, ticket)
        ticket_id, client_id, msg_id = ticket.id, ticket.client_id, msg.id if msg else None
    if sender_is_staff:
        await notify(client_id, client_text)
        await notify(sender_id, staff_text)
        return
    await notify(sender_id, client_text)
    for staff_id in recipients:
        await notify(staff_id, staff_text)
    if msg_id is not None:
        await run_guidance(ticket_id, msg_id, english)


__all__ = ["Chat", "IncomingMedia", "handle_event"]
