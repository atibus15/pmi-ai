# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/v1/auth.py)
#   Purpose   : Auth endpoints: local login, session renewal, /auth/me, dev-only demo token.
#   Data flow : DF-1
#   Input     : credentials / persona
#   Output    : access tokens, identity
#   Used by   : admin dashboard, demo page
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, EMAIL_PATTERN, CurrentUser, client_ip
from app.core.config import get_settings
from app.core.errors import AuthenticationError, NotFoundError, PermissionDeniedError
from app.models import Role, User, UserSiteAccess
from app.security.ratelimit import check_rate_limit
from app.security.tokens import create_access_token
from app.services.audit import audit
from app.services.auth import login_local

router = APIRouter(tags=["auth"])


class LoginIn(BaseModel):
    email: str = Field(pattern=EMAIL_PATTERN, max_length=255)
    password: str = Field(min_length=1, max_length=256)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


@router.post("/auth/login", response_model=TokenOut)
async def login(body: LoginIn, request: Request, db: DB) -> TokenOut:
    ip = client_ip(request) or "unknown"
    await check_rate_limit(f"login:{ip}", 10)
    await check_rate_limit(f"login:{body.email.lower()}", 10)
    try:
        user = await login_local(db, body.email, body.password)
    except AuthenticationError:
        await audit(db, action="auth.login", resource_type="user", outcome="failure", ip_address=ip,
                    details={"email": body.email.lower()})
        await db.commit()
        raise
    await audit(db, action="auth.login", resource_type="user", resource_id=user.id, actor_id=user.id, ip_address=ip)
    s = get_settings()
    return TokenOut(access_token=create_access_token(user.id), expires_in=s.access_token_ttl_seconds)


@router.post("/auth/refresh", response_model=TokenOut)
async def refresh(principal: CurrentUser) -> TokenOut:
    """Renew a dashboard session: the dashboard calls this on user activity, so it ends 2 days after the last one.

    Local users only: a Rails assertion (minutes) must never be exchanged for a long-lived access token.
    """
    if principal.auth_source != "local":
        raise PermissionDeniedError("Only local sessions can be renewed")
    return TokenOut(access_token=create_access_token(principal.user_id),
                    expires_in=get_settings().access_token_ttl_seconds)


@router.get("/auth/me")
async def me(principal: CurrentUser) -> dict[str, Any]:
    return {
        "id": str(principal.user_id),
        "email": principal.email,
        "display_name": principal.display_name,
        "roles": sorted(principal.roles),
        "permissions": sorted(principal.permissions),
        "site_ids": principal.site_list(),
        "auth_source": principal.auth_source,
    }


class DevTokenIn(BaseModel):
    persona: str = Field(default="operator", pattern=r"^(admin|operator|support|viewer|site-restricted)$")


DEV_PERSONAS: dict[str, tuple[str, str, list[str] | None]] = {
    "admin": ("demo.admin@pmij.local", "admin", None),
    "operator": ("demo.operator@pmij.local", "operator", None),
    "support": ("demo.support@pmij.local", "support", None),
    # PMI-GINZA is the only location for now (SCENTXP_LOCATION).
    "viewer": ("demo.viewer@pmij.local", "viewer", ["PMI-GINZA"]),
    "site-restricted": ("demo.north@pmij.local", "operator", ["PMI-GINZA"]),
}


@router.post("/auth/dev-token", response_model=TokenOut)
async def dev_token(body: DevTokenIn, db: DB) -> TokenOut:
    """Development-only demo login (used by the widget demo page). Disabled unless explicitly enabled."""
    s = get_settings()
    if not (s.enable_dev_auth and s.mock_allowed()):
        raise NotFoundError("Not found")
    email, role_name, sites = DEV_PERSONAS[body.persona]
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    role = (await db.execute(select(Role).where(Role.name == role_name))).scalar_one()
    if user is None:
        user = User(email=email, display_name=f"Demo {body.persona.title()}", auth_source="dev")
        db.add(user)
    user.roles = [role]
    user.all_sites = sites is None
    user.site_access = [UserSiteAccess(site_id=sid) for sid in (sites or [])]
    await db.flush()
    await audit(db, action="auth.dev_token", resource_type="user", resource_id=user.id, actor_id=user.id,
                details={"persona": body.persona})
    return TokenOut(access_token=create_access_token(user.id, ttl=8 * 3600), expires_in=8 * 3600)
