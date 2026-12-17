# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/security/tokens.py)
#   Purpose   : JWT handling: local access tokens, verification of Rails user assertions, and
#               signing of MCP user assertions.
#   Data flow : DF-1, DF-3
#   Input     : Bearer tokens, user identity
#   Output    : verified claims / signed assertions
#   Used by   : services/auth.py, api/v1/auth.py, mcp/client.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""JWT handling.

Three token types are used:

* ``access``      - issued by this service to admin dashboard users (local login).
* rails assertion - short-lived (<= 5 min) HS256 tokens signed by the Rails CMS for the current
                    session user; contains roles and permitted site ids.
* mcp assertion   - short-lived token the backend signs for the MCP server describing the user on
                    whose behalf a tool runs (user id, roles, permitted sites).
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import jwt

from app.core.config import get_settings
from app.core.errors import AuthenticationError

ALGORITHM = "HS256"


@dataclass(frozen=True)
class RailsAssertion:
    external_id: str
    email: str
    name: str
    roles: list[str]
    site_ids: list[str] | None  # None = all sites
    jti: str
    raw: dict[str, Any] = field(default_factory=dict)


def create_access_token(user_id: uuid.UUID, *, ttl: int | None = None, extra: dict[str, Any] | None = None) -> str:
    s = get_settings()
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": s.jwt_issuer,
        "aud": s.jwt_audience,
        "sub": str(user_id),
        "iat": now,
        "nbf": now,
        "exp": now + (ttl or s.access_token_ttl_seconds),
        "jti": uuid.uuid4().hex,
        "typ": "access",
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, s.jwt_secret, algorithm=ALGORITHM)


PREVIEW_AUDIENCE = "pmij-report-preview"
PREVIEW_TTL_SECONDS = 120


def create_preview_ticket(user_id: uuid.UUID, report_id: uuid.UUID, file_id: uuid.UUID,
                          *, ttl: int = PREVIEW_TTL_SECONDS) -> str:
    """Short-lived ticket for one report file, put in an iframe URL (iframes cannot send a bearer header).

    It has its own audience and type, so it is never accepted as an access token, and it is bound to the
    user, the report and the file.
    """
    s = get_settings()
    now = int(time.time())
    payload = {"iss": s.jwt_issuer, "aud": PREVIEW_AUDIENCE, "sub": str(user_id), "iat": now, "nbf": now,
               "exp": now + ttl, "jti": uuid.uuid4().hex, "typ": "report_preview",
               "rid": str(report_id), "fid": str(file_id)}
    return jwt.encode(payload, s.jwt_secret, algorithm=ALGORITHM)


def decode_preview_ticket(token: str, report_id: uuid.UUID, file_id: uuid.UUID) -> uuid.UUID:
    """Returns the user id of a valid ticket for exactly this report file."""
    s = get_settings()
    try:
        claims = jwt.decode(token, s.jwt_secret, algorithms=[ALGORITHM], audience=PREVIEW_AUDIENCE,
                            issuer=s.jwt_issuer, options={"require": ["exp", "iat", "sub", "iss", "aud"]})
        user_id = uuid.UUID(claims["sub"])
    except (jwt.PyJWTError, ValueError) as exc:
        raise AuthenticationError("Invalid or expired preview link") from exc
    if claims.get("typ") != "report_preview" or claims.get("rid") != str(report_id) or claims.get("fid") != str(file_id):
        raise AuthenticationError("Invalid preview link")
    return user_id


def decode_access_token(token: str) -> dict[str, Any]:
    s = get_settings()
    try:
        claims = jwt.decode(
            token,
            s.jwt_secret,
            algorithms=[ALGORITHM],
            audience=s.jwt_audience,
            issuer=s.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "iss", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid access token") from exc
    if claims.get("typ") != "access":
        raise AuthenticationError("Invalid token type")
    return claims


def decode_rails_assertion(token: str) -> RailsAssertion:
    s = get_settings()
    try:
        claims = jwt.decode(
            token,
            s.rails_assertion_secret,
            algorithms=[ALGORITHM],
            audience=s.jwt_audience,
            issuer=s.rails_assertion_issuer,
            options={"require": ["exp", "iat", "sub", "iss", "aud", "jti"]},
            leeway=10,
        )
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid user assertion") from exc
    if int(claims["exp"]) - int(claims["iat"]) > s.rails_assertion_max_ttl_seconds:
        raise AuthenticationError("User assertion lifetime too long")
    site_ids = claims.get("site_ids")
    if site_ids == "*" or site_ids == ["*"]:
        site_ids = None
    elif not isinstance(site_ids, list):
        site_ids = []
    return RailsAssertion(
        external_id=str(claims["sub"]),
        email=str(claims.get("email") or f"{claims['sub']}@rails.local"),
        name=str(claims.get("name") or ""),
        roles=[str(r) for r in claims.get("roles", []) if isinstance(r, str)],
        site_ids=[str(x) for x in site_ids] if site_ids is not None else None,
        jti=str(claims["jti"]),
        raw=claims,
    )


def peek_issuer(token: str) -> str | None:
    try:
        return jwt.decode(token, options={"verify_signature": False}).get("iss")
    except jwt.PyJWTError:
        return None


def create_mcp_user_assertion(
    *, user_id: str, roles: list[str], site_ids: list[str] | None, permissions: list[str], request_id: str | None,
    audience: str = "pmij-mcp-server",
) -> str:
    s = get_settings()
    now = int(time.time())
    payload = {
        "iss": "pmij-ai-backend",
        "aud": audience,
        "sub": user_id,
        "iat": now,
        "exp": now + 120,
        "roles": roles,
        "site_ids": site_ids if site_ids is not None else "*",
        "permissions": permissions,
        "request_id": request_id,
    }
    return jwt.encode(payload, s.mcp_user_assertion_secret, algorithm=ALGORITHM)
