# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mcp-server/pmij_mcp/auth.py)
#   Purpose   : Service-token ASGI middleware and verification of backend-signed user assertions
#               (UserContext with permissions/sites).
#   Data flow : DF-1 -> DF-3
#   Input     : Authorization + assertion headers
#   Output    : UserContext or 401/forbidden
#   Used by   : pmij_mcp/server.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""MCP server authentication and authorization.

Two layers:
1. ``ServiceAuthMiddleware`` - every /mcp request must carry the backend's service bearer token.
2. ``UserContext`` - a short-lived JWT (``X-PMIJ-User-Assertion``) identifies the end user on whose
   behalf the tool runs. Tools enforce permissions and site access with it.
"""

from __future__ import annotations

import hmac
import os
from dataclasses import dataclass
from typing import Any

import jwt
from starlette.types import ASGIApp, Receive, Scope, Send


class ToolAuthError(Exception):
    code = "forbidden"


@dataclass(frozen=True)
class UserContext:
    user_id: str
    roles: frozenset[str]
    permissions: frozenset[str]
    site_ids: frozenset[str] | None  # None => all sites
    request_id: str | None

    def require(self, permission: str) -> None:
        if permission not in self.permissions:
            raise ToolAuthError(f"missing permission {permission}")

    def can_access_site(self, site_id: str | None) -> bool:
        return self.site_ids is None or (site_id is not None and str(site_id) in self.site_ids)

    def require_site(self, site_id: str | None) -> None:
        if not self.can_access_site(site_id):
            raise ToolAuthError("no access to this site")

    @property
    def restricted(self) -> bool:
        return self.site_ids is not None


def decode_user_assertion(token: str | None, audience: str = "pmij-mcp-server") -> UserContext:
    """Verify a backend-signed assertion. Each MCP service checks its own audience, so an assertion
    minted for the read-only CMS server cannot be replayed against the KNX control server."""
    if not token:
        raise ToolAuthError("missing user assertion")
    secret = os.environ.get("MCP_USER_ASSERTION_SECRET", "")
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience=audience,
            issuer="pmij-ai-backend",
            options={"require": ["exp", "iat", "sub"]},
            leeway=5,
        )
    except jwt.PyJWTError as exc:
        raise ToolAuthError("invalid user assertion") from exc
    sites = claims.get("site_ids")
    return UserContext(
        user_id=str(claims["sub"]),
        roles=frozenset(claims.get("roles") or []),
        permissions=frozenset(claims.get("permissions") or []),
        site_ids=None if sites == "*" else frozenset(str(s) for s in (sites or [])),
        request_id=claims.get("request_id"),
    )


class ServiceAuthMiddleware:
    """Pure ASGI middleware (keeps streaming responses intact)."""

    def __init__(self, app: ASGIApp, token: str, protected_prefix: str = "/mcp") -> None:
        self.app = app
        self.token = token
        self.prefix = protected_prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"].startswith(self.prefix):
            headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            auth = headers.get("authorization", "")
            supplied = auth[7:] if auth.lower().startswith("bearer ") else ""
            if not supplied or not hmac.compare_digest(supplied, self.token):
                await send(
                    {"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"application/json")]}
                )
                await send({"type": "http.response.body", "body": b'{"error":"unauthorized"}'})
                return
        await self.app(scope, receive, send)
