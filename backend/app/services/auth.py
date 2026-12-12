# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/services/auth.py)
#   Purpose   : Resolves bearer tokens to Principals: verifies Rails assertions and syncs
#               user/roles/sites, or local access tokens; local login.
#   Data flow : DF-1
#   Input     : Authorization header
#   Output    : Principal
#   Used by   : api/deps.py, api/v1/auth.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Authentication: resolves bearer tokens (local access tokens or Rails assertions) to Principals."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import AuthenticationError
from app.models import Role, User, UserSiteAccess
from app.security.passwords import verify_password
from app.security.permissions import Principal
from app.security.tokens import (
    RailsAssertion,
    decode_access_token,
    decode_rails_assertion,
    peek_issuer,
)


def principal_from_user(user: User) -> Principal:
    roles = frozenset(r.name for r in user.roles)
    permissions = frozenset(p.code for r in user.roles for p in r.permissions)
    sites = None if (user.all_sites or "admin" in roles) else frozenset(a.site_id for a in user.site_access)
    return Principal(
        user_id=user.id,
        email=user.email,
        display_name=user.display_name or user.email,
        roles=roles,
        permissions=permissions,
        site_ids=sites,
        auth_source=user.auth_source,
    )


async def load_user(db: AsyncSession, user_id: uuid.UUID) -> User | None:
    return (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()


async def _sync_rails_user(db: AsyncSession, assertion: RailsAssertion) -> User:
    # Resolve every row we need *before* creating/modifying objects so no autoflush can force an
    # implicit lazy load (not possible with AsyncSession).
    roles = list((await db.execute(select(Role).where(Role.name.in_(assertion.roles or ["viewer"])))).scalars())
    if not roles:
        roles = list((await db.execute(select(Role).where(Role.name == "viewer"))).scalars())
    user = (
        await db.execute(select(User).where(User.external_id == assertion.external_id))
    ).scalar_one_or_none()
    wanted = set(assertion.site_ids or [])
    if user is None:
        existing = (await db.execute(select(User).where(User.email == assertion.email))).scalar_one_or_none()
        if existing is not None and existing.auth_source != "rails":
            raise AuthenticationError("Email already bound to a non-Rails account")
        user = User(external_id=assertion.external_id, email=assertion.email, auth_source="rails", roles=roles,
                    site_access=[UserSiteAccess(site_id=s) for s in sorted(wanted)])
        db.add(user)
    else:
        # Rails is the source of truth for roles & site access of Rails users.
        user.roles = roles
        current = {a.site_id: a for a in user.site_access}
        for site_id, access in list(current.items()):
            if site_id not in wanted:
                user.site_access.remove(access)
        for site_id in sorted(wanted - set(current)):
            user.site_access.append(UserSiteAccess(site_id=site_id))
    user.display_name = assertion.name or user.display_name
    user.last_login_at = datetime.now(UTC)
    user.all_sites = assertion.site_ids is None
    await db.flush()
    return user


async def authenticate_token(db: AsyncSession, token: str) -> Principal:
    settings = get_settings()
    issuer = peek_issuer(token)
    if issuer == settings.rails_assertion_issuer:
        assertion = decode_rails_assertion(token)
        user = await _sync_rails_user(db, assertion)
    else:
        claims = decode_access_token(token)
        try:
            user_id = uuid.UUID(claims["sub"])
        except ValueError as exc:
            raise AuthenticationError("Invalid subject") from exc
        found = await load_user(db, user_id)
        if found is None:
            raise AuthenticationError("Unknown user")
        user = found
    if not user.is_active:
        raise AuthenticationError("User is disabled")
    return principal_from_user(user)


async def login_local(db: AsyncSession, email: str, password: str) -> User:
    user = (await db.execute(select(User).where(User.email == email.lower()))).scalar_one_or_none()
    if user is None or user.auth_source != "local" or not verify_password(password, user.password_hash):
        if user is None:
            verify_password(password, None)
        raise AuthenticationError("Invalid email or password")
    if not user.is_active:
        raise AuthenticationError("User is disabled")
    user.last_login_at = datetime.now(UTC)
    return user
