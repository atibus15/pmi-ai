# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/actions.py)
#   Purpose   : Ticket and account actions shared by the bots and the dashboard's Support desk:
#               staff reply, close with verified resolution, reopen, assign, approve/reject access.
#               Notifications are deferred until the database transaction has committed.
#   Data flow : DF-10
#   Input     : AsyncSession, ticket/registration rows, acting staff member
#   Output    : updated rows + deferred notifications
#   Used by   : tmsupport/bot.py, api/v1/tmsupport.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.models import TmAccount, TmRegistration, TmTicket
from app.tmsupport.delivery import notify, spawn
from app.tmsupport.guidance import learn_resolution
from app.tmsupport.platforms import infer_platform
from app.tmsupport.store import (
    add_message,
    assignable_roles,
    effective_role,
    is_configured_admin,
    manager_role,
    now,
    ticket_header,
    upsert_account,
)
from app.tmsupport.translation import translate_for_target

log = get_logger(__name__)


@dataclass
class Actor:
    id: str  # bot user id, or "web:<dashboard user uuid>"
    name: str
    role: str | None  # bot role; Support desk users act with their dashboard permissions (role None)


@dataclass
class Deferred:
    """Work to run after commit (in order, in the background): notifications, attachments, guidance."""

    jobs: list[tuple[Callable[..., Awaitable[Any]], tuple[Any, ...]]] = field(default_factory=list)

    def add(self, fn: Callable[..., Awaitable[Any]], *args: Any) -> None:
        self.jobs.append((fn, args))

    async def run(self) -> None:
        for fn, args in self.jobs:
            try:
                await fn(*args)
            except Exception:
                log.exception("tmsupport_deferred_job_failed", job=getattr(fn, "__name__", "job"))

    def start(self) -> None:
        if self.jobs:
            spawn(self.run())


async def staff_reply(db: AsyncSession, ticket: TmTicket, actor: Actor, text: str, later: Deferred) -> None:
    japanese = await translate_for_target(text, "Japanese")
    await add_message(db, ticket, sender_id=actor.id, sender_role="staff", original=text, translated=japanese,
                      sender_name=actor.name)
    header = await ticket_header(db, ticket.id)
    later.add(notify, ticket.client_id, f"{header}\n\nOriginal / 原文:\n{text}\n\nTranslation / 翻訳:\n{japanese}")


async def close_ticket(db: AsyncSession, ticket: TmTicket, actor: Actor, resolution: str, later: Deferred) -> None:
    """Close with the verified resolution; it becomes a precedent for similar future reports."""
    english = await translate_for_target(resolution, "English")
    japanese = await translate_for_target(english, "Japanese")
    await learn_resolution(db, ticket, english, actor.id)
    ticket.status, ticket.updated_at = "closed", now()
    header = await ticket_header(db, ticket.id)
    later.add(notify, ticket.client_id, f"{header}\n\nTicket #{ticket.id} is now closed.\n"
                                        f"Original resolution:\n{english}\n\nTranslation:\n{japanese}")


async def reopen_ticket(db: AsyncSession, ticket: TmTicket, later: Deferred) -> None:
    ticket.status, ticket.updated_at = "open", now()
    later.add(notify, ticket.client_id, f"Ticket #{ticket.id} is now open.\nチケット #{ticket.id} は現在 open です。")


async def staff_account(db: AsyncSession, user_id: str) -> TmAccount | None:
    """An admin/specialist account (stored role, configured admin or bound dashboard user) tickets can go to."""
    row = (await db.execute(select(TmAccount).where(
        TmAccount.platform == infer_platform(user_id), TmAccount.user_id == str(user_id)))).scalar_one_or_none()
    if row is None:
        return None
    role = "admin" if is_configured_admin(row.user_id) else await effective_role(db, row)
    return row if role in {"admin", "specialist"} else None


async def assign_ticket(db: AsyncSession, ticket: TmTicket, assignee: TmAccount | None, later: Deferred) -> None:
    ticket.assigned_to, ticket.updated_at = (assignee.user_id if assignee else None), now()
    if assignee:
        later.add(notify, assignee.user_id, f"Ticket #{ticket.id} was assigned to you. /ticket {ticket.id}")


async def pending_registration(db: AsyncSession, request_id: int) -> TmRegistration | None:
    return (await db.execute(select(TmRegistration).where(
        TmRegistration.id == request_id, TmRegistration.status == "pending").with_for_update())).scalar_one_or_none()


async def approve_registration(db: AsyncSession, reg: TmRegistration, role: str, reviewer: str,
                               reviewer_manager_role: str | None, later: Deferred) -> None:
    if role not in assignable_roles(reviewer_manager_role):
        raise PermissionError("This reviewer cannot assign the selected role.")
    await upsert_account(db, reg.user_id, reg.name or f"User {reg.user_id}", role)
    reg.status, reg.assigned_role, reg.reviewed_by, reg.reviewed_at = "approved", role, reviewer[:128], now()
    later.add(notify, reg.user_id, f"Your support access was approved as {role}. Send /start to begin.")


async def reject_registration(db: AsyncSession, reg: TmRegistration, reviewer: str, later: Deferred) -> None:
    reg.status, reg.reviewed_by, reg.reviewed_at = "rejected", reviewer[:128], now()
    later.add(notify, reg.user_id,
              "Your support access request was not approved. Contact the support administrator for details.")


def can_review(role: str | None) -> bool:
    return manager_role(role) is not None
