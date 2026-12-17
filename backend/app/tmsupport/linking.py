# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/linking.py)
#   Purpose   : Binding a LINE/Telegram bot account to a dashboard user: one-time link codes
#               (hashed, 10 minutes, single use) issued in the Support desk and redeemed with
#               /link CODE in the bot; unlinking.
#   Data flow : DF-10, DF-1
#   Input     : dashboard user id, code sent to the bot
#   Output    : tmsupport_accounts.app_user_id, tmsupport_link_codes rows
#   Used by   : tmsupport/bot.py, api/v1/tmsupport.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""The code proves both sides: only the signed-in dashboard user sees it, and only the chat account that sends
it gets bound. Codes are stored hashed; failed attempts are rate limited per bot user."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import TmAccount, TmLinkCode, TmRegistration, User
from app.tmsupport.platforms import infer_platform
from app.tmsupport.store import account, effective_role, now

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
CODE_LENGTH = 8
CODE_TTL = timedelta(minutes=10)


def normalize(code: str) -> str:
    return "".join(ch for ch in code.upper() if ch.isalnum())


def code_hash(code: str) -> str:
    return hashlib.sha256(normalize(code).encode()).hexdigest()


async def create_code(db: AsyncSession, app_user_id: uuid.UUID, platform: str) -> tuple[str, TmLinkCode]:
    """A fresh code for this user and platform (older unused codes are revoked). Shown once, stored hashed."""
    await db.execute(delete(TmLinkCode).where(TmLinkCode.app_user_id == app_user_id, TmLinkCode.platform == platform,
                                              TmLinkCode.used_at.is_(None)))
    raw = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
    row = TmLinkCode(code_hash=code_hash(raw), app_user_id=app_user_id, platform=platform,
                     expires_at=now() + CODE_TTL, created_at=now())
    db.add(row)
    await db.flush()
    return f"{raw[:4]}-{raw[4:]}", row


async def redeem(db: AsyncSession, code: str, bot_user_id: str) -> tuple[User, TmAccount] | None:
    """Bind the bot account to the code's dashboard user. None when the code is unknown, used, expired or
    meant for the other platform, or the user is deactivated."""
    if len(normalize(code)) != CODE_LENGTH:
        return None
    platform = infer_platform(bot_user_id)
    row = (await db.execute(select(TmLinkCode).where(
        TmLinkCode.code_hash == code_hash(code), TmLinkCode.platform == platform, TmLinkCode.used_at.is_(None),
        TmLinkCode.expires_at > now()).with_for_update())).scalar_one_or_none()
    if row is None:
        return None
    row.used_at = now()
    user = await db.get(User, row.app_user_id)
    if user is None or not user.is_active:
        return None
    # One bot account per platform per dashboard user: a new link replaces the previous one.
    await db.execute(update(TmAccount).where(TmAccount.platform == platform, TmAccount.app_user_id == user.id,
                                             TmAccount.user_id != bot_user_id).values(app_user_id=None))
    acct = await account(db, bot_user_id)
    if acct is None:
        # "operator" is the baseline (may open tickets); staff roles come from the dashboard permissions.
        acct = TmAccount(platform=platform, user_id=bot_user_id, name=(user.display_name or user.email)[:120],
                         role="operator")
        db.add(acct)
    acct.app_user_id = user.id
    await db.flush()
    reg = (await db.execute(select(TmRegistration).where(
        TmRegistration.platform == platform, TmRegistration.user_id == bot_user_id,
        TmRegistration.status.in_(("awaiting_name", "pending"))))).scalar_one_or_none()
    if reg is not None:
        reg.status, reg.assigned_role = "approved", await effective_role(db, acct)
        reg.reviewed_by, reg.reviewed_at = f"link:{user.id}", now()
    return user, acct


async def unlink(db: AsyncSession, *, bot_user_id: str | None = None, app_user_id: uuid.UUID | None = None,
                 platform: str | None = None) -> int:
    """Remove bindings by bot account, or by dashboard user (optionally one platform). Returns rows changed."""
    stmt = update(TmAccount).where(TmAccount.app_user_id.is_not(None))
    if bot_user_id is not None:
        stmt = stmt.where(TmAccount.platform == infer_platform(bot_user_id), TmAccount.user_id == bot_user_id)
    elif app_user_id is not None:
        stmt = stmt.where(TmAccount.app_user_id == app_user_id)
        if platform:
            stmt = stmt.where(TmAccount.platform == platform)
    else:
        raise ValueError("unlink needs a bot account or a dashboard user")
    result = await db.execute(stmt.values(app_user_id=None))
    return int(result.rowcount or 0)  # type: ignore[attr-defined]
