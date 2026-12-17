# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/store.py)
#   Purpose   : Data access for support tickets: roles (configured admins + accounts), chat state,
#               ticket header/description, staff lists, account changes, ticket messages.
#   Data flow : DF-10
#   Input     : AsyncSession, bot user ids
#   Output    : rows / role decisions
#   Used by   : tmsupport/bot.py, guidance.py, delivery.py, api/v1/tmsupport.py, import_sqlite.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Role model (unchanged from the standalone bot):

* ``admin`` and ``specialist`` are vendor staff: they reply to, close and reopen tickets; admins assign
  tickets and manage specialists. Ids in TMSUPPORT_*_ADMIN_IDS are always admins.
* ``client``, ``operator`` and ``operator_admin`` open and follow up on their own tickets; operator admins
  also approve/manage operators and can read every ticket.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import TmAccount, TmChatState, TmMessage, TmTicket, User
from app.tmsupport.platforms import infer_platform
from app.tmsupport.translation import contains_japanese

STAFF_ROLES = {"admin", "specialist"}
TICKET_ROLES = {"client", "operator", "operator_admin"}
SUPPORT_ROLES = {"admin", "operator_admin", "operator", "specialist"}
ACCOUNT_ROLES = {"client", *SUPPORT_ROLES}
GREETINGS = {"hi", "hello", "hey", "こんにちは", "おはよう", "こんばんは"}


def now() -> datetime:
    return datetime.now(UTC)


def configured_admins() -> set[tuple[str, str]]:
    s = get_settings()
    return ({("telegram", i) for i in s.tmsupport_telegram_admin_ids if i.isdigit()}
            | {("line", i) for i in s.tmsupport_line_admin_ids})


def is_configured_admin(user_id: str) -> bool:
    return (infer_platform(user_id), str(user_id)) in configured_admins()


async def account(db: AsyncSession, user_id: str) -> TmAccount | None:
    return (await db.execute(select(TmAccount).where(
        TmAccount.platform == infer_platform(user_id), TmAccount.user_id == str(user_id)))).scalar_one_or_none()


ROLE_RANK = {"client": 1, "operator": 2, "operator_admin": 3, "specialist": 4, "admin": 5}


def role_from_permissions(permissions: set[str]) -> str | None:
    """Bot role granted by dashboard permissions (for bot accounts bound to a dashboard user)."""
    if "tmsupport:manage" in permissions:
        return "admin"
    if "tmsupport:reply" in permissions:
        return "specialist"
    return None


async def linked_user(db: AsyncSession, row: TmAccount) -> User | None:
    return await db.get(User, row.app_user_id) if row.app_user_id else None


async def effective_role(db: AsyncSession, row: TmAccount) -> str | None:
    """Stored role, raised by the bound dashboard user's permissions. A deactivated user has no bot access."""
    if row.app_user_id is None:
        return row.role
    user = await linked_user(db, row)
    if user is None or not user.is_active:
        return None
    derived = role_from_permissions({p.code for r in user.roles for p in r.permissions})
    return max((r for r in (row.role, derived) if r), key=lambda r: ROLE_RANK.get(r, 0), default=None)


async def account_role(db: AsyncSession, user_id: str) -> str | None:
    if is_configured_admin(user_id):
        return "admin"
    row = await account(db, user_id)
    return await effective_role(db, row) if row else None


async def accounts_with_roles(db: AsyncSession, roles: set[str]) -> list[tuple[TmAccount, str]]:
    """Accounts whose effective role is in ``roles`` (stored role or derived from a bound dashboard user)."""
    rows = (await db.execute(select(TmAccount).where(or_(TmAccount.role.in_(roles), TmAccount.app_user_id.is_not(None)))
                             .order_by(TmAccount.role, TmAccount.name))).scalars()
    out = []
    for row in rows:
        role = "admin" if is_configured_admin(row.user_id) else await effective_role(db, row)
        if role in roles:
            out.append((row, role))
    return out


def staff_role(role: str | None) -> str | None:
    return role if role in STAFF_ROLES else None


def manager_role(role: str | None) -> str | None:
    return role if role in {"admin", "operator_admin"} else None


def assignable_roles(manager: str | None) -> list[str]:
    if manager == "admin":
        return ["operator", "specialist", "operator_admin"]
    if manager == "operator_admin":
        return ["operator"]
    return []


def can_view_all_tickets(role: str | None) -> bool:
    return role in {"admin", "specialist", "operator_admin"}


async def upsert_account(db: AsyncSession, user_id: str, name: str, role: str) -> TmAccount:
    if role not in ACCOUNT_ROLES:
        raise ValueError(f"Unsupported role: {role}")
    row = await account(db, user_id)
    if row is None:
        row = TmAccount(platform=infer_platform(user_id), user_id=str(user_id), name=name[:120], role=role)
        db.add(row)
    else:
        row.name, row.role = name[:120] or row.name, role
    await db.flush()
    return row


async def remove_account(db: AsyncSession, user_id: str) -> None:
    await db.execute(delete(TmAccount).where(TmAccount.platform == infer_platform(user_id),
                                             TmAccount.user_id == str(user_id)))


async def sync_configured_admins(db: AsyncSession) -> None:
    """Configured admins get an account row so they appear in staff lists and receive notifications."""
    for platform, user_id in configured_admins():
        row = await account(db, user_id)
        if row is None:
            db.add(TmAccount(platform=platform, user_id=user_id, name=f"Admin {user_id}", role="admin"))
        elif row.role != "admin":
            row.role = "admin"
    await db.flush()


async def staff_ids(db: AsyncSession) -> list[str]:
    """Every admin/specialist on either platform (ticket notifications go to all staff)."""
    rows = [row.user_id for row, _ in await accounts_with_roles(db, STAFF_ROLES)]
    return list(dict.fromkeys([*rows, *(uid for _, uid in sorted(configured_admins()))]))


async def ticket_recipients(db: AsyncSession, ticket: TmTicket) -> list[str]:
    return [ticket.assigned_to] if ticket.assigned_to else await staff_ids(db)


async def chat_state(db: AsyncSession, user_id: str) -> TmChatState:
    platform = infer_platform(user_id)
    state = await db.get(TmChatState, (platform, str(user_id)))
    if state is None:
        state = TmChatState(platform=platform, user_id=str(user_id), pending={})
        db.add(state)
        await db.flush()
    return state


async def get_ticket(db: AsyncSession, ticket_id: int | None) -> TmTicket | None:
    return await db.get(TmTicket, ticket_id) if ticket_id else None


async def ticket_for_user(db: AsyncSession, ticket_id: int | None, user_id: str, role: str | None) -> TmTicket | None:
    """Staff see every ticket; everyone else only their own."""
    ticket = await get_ticket(db, ticket_id)
    if ticket and (staff_role(role) or ticket.client_id == str(user_id)):
        return ticket
    return None


async def describe(db: AsyncSession, ticket_id: int, for_staff: bool = False) -> str:
    rows = (await db.execute(select(TmMessage.original_text, TmMessage.translated_text).where(
        TmMessage.ticket_id == ticket_id, TmMessage.sender_role == "client").order_by(TmMessage.id).limit(20))).all()
    row = next((r for r in rows if r.original_text.strip(" .!！。").casefold() not in GREETINGS), rows[0] if rows else None)
    if row is None:
        return "No description / 説明なし"
    text = row.translated_text if for_staff and contains_japanese(row.original_text) else row.original_text
    text = " ".join(text.split())
    return text[:69].rstrip() + "…" if len(text) > 72 else text


async def ticket_header(db: AsyncSession, ticket_id: int, for_staff: bool = False) -> str:
    return f"📍 Active Ticket #{ticket_id}\n📝 {await describe(db, ticket_id, for_staff)}"


async def add_message(db: AsyncSession, ticket: TmTicket, *, sender_id: str, sender_role: str, original: str,
                      translated: str, sender_name: str = "") -> TmMessage:
    msg = TmMessage(ticket_id=ticket.id, sender_id=str(sender_id), sender_name=sender_name[:255], sender_role=sender_role,
                    original_text=original, translated_text=translated, created_at=now())
    db.add(msg)
    ticket.updated_at = now()
    await db.flush()
    return msg
