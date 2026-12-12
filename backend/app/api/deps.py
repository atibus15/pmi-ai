# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/api/deps.py)
#   Purpose   : FastAPI dependencies: DB session, current Principal (authentication + per-user
#               rate limit), permission guards, internal-token check.
#   Data flow : DF-1
#   Input     : request headers
#   Output    : DB session, Principal
#   Used by   : all routers
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import hmac
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_db
from app.core.errors import AuthenticationError
from app.core.logging import user_id_var
from app.security.permissions import Principal
from app.security.ratelimit import check_rate_limit
from app.services.auth import authenticate_token

DB = Annotated[AsyncSession, Depends(get_db)]
# Permissive on purpose: internal domains such as .local are valid in enterprise directories.
EMAIL_PATTERN = r"^[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}$"


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AuthenticationError("Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise AuthenticationError("Missing bearer token")
    return token


async def get_principal(
    request: Request,
    db: DB,
    authorization: Annotated[str | None, Header()] = None,
) -> Principal:
    token = _bearer(authorization)
    principal = await authenticate_token(db, token)
    user_id_var.set(str(principal.user_id))
    request.state.principal = principal
    await check_rate_limit(f"user:{principal.user_id}", get_settings().rate_limit_per_minute)
    return principal


CurrentUser = Annotated[Principal, Depends(get_principal)]


def require(*permissions: str) -> Callable[..., Coroutine[Any, Any, Principal]]:
    async def _dep(principal: CurrentUser) -> Principal:
        for perm in permissions:
            principal.require(perm)
        return principal

    return _dep


async def require_internal_token(x_internal_token: Annotated[str | None, Header()] = None) -> None:
    expected = get_settings().internal_api_token
    if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
        raise AuthenticationError("Invalid internal token")


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None
