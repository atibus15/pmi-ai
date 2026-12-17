# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mcp-server/pmij_mcp/knx_server.py)
#   Purpose   : KNX control MCP server (separate service from the read-only CMS server): one
#               allowlisted tool, pod_action, that sends a Pod function to the KNX API.
#   Data flow : DF-3 (Pod actions)
#   Input     : MCP tool call + X-PMIJ-User-Assertion (audience pmij-knx-mcp)
#   Output    : {data, meta} result / tool error
#   Used by   : backend app/mcp/client.py (KnxMcpClient) after a user confirms an action button
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""PMIJ KNX MCP server: Pod control actions over Streamable HTTP.

This is a deliberate, scoped exception to the read-only rule of the CMS MCP server (see AGENTS.md):

* it runs as its own service with its own service token and assertion audience,
* Pods and functions are closed allowlists (schema enums, re-checked at runtime),
* the end user must hold ``pod:control`` (checked again here; the backend checks it first),
* the backend only calls it after the user clicked an action button and confirmed it - the LLM
  has no access to this server,
* a per-Pod/function cooldown limits repeated triggers, requests are never retried, redirects are
  not followed, the KNX host must be on ``KNX_ALLOWED_HOSTS``,
* every call is audit logged.

The KNX API is not published yet: ``POST {KNX_API_BASE_URL}/pods/{pod}/actions/{function}`` is a
placeholder. With ``KNX_DRY_RUN=true`` (not allowed in production) nothing is sent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import time
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import JSONResponse

from pmij_mcp.auth import ToolAuthError, UserContext, decode_user_assertion

logging.basicConfig(stream=sys.stdout, level=os.environ.get("LOG_LEVEL", "INFO"), format="%(message)s")
log = logging.getLogger("pmij_knx_mcp")

AUDIENCE = "pmij-knx-mcp"
P_POD_CONTROL = "pod:control"
PODS = ("1A", "1B", "2A", "2B", "3A", "3B")
FUNCTIONS = ("reload_app", "restart_pc", "shutdown_pc", "load_aromatic", "load_tobacco", "load_menthol", "volume_up",
             "volume_down")
Pod = Literal["1A", "1B", "2A", "2B", "3A", "3B"]
Function = Literal["reload_app", "restart_pc", "shutdown_pc", "load_aromatic", "load_tobacco", "load_menthol", "volume_up",
                   "volume_down"]
# Pod types (project owner, 2026-12-12): 1A/1B tobacco (regular is the same), 2A/2B menthol, 3A/3B aromatic.
# The load functions exist only on Pods of the matching type; every other function exists on every Pod.
FUNCTION_PODS: dict[str, tuple[str, ...]] = {
    "load_tobacco": ("1A", "1B"),
    "load_menthol": ("2A", "2B"),
    "load_aromatic": ("3A", "3B"),
}


def check_allowed(pod: str, function: str) -> None:
    """Closed allowlist: known Pod, known function, and the function exists on that Pod's type."""
    if pod not in PODS or function not in FUNCTIONS or pod not in FUNCTION_PODS.get(function, PODS):
        raise KnxError("pod or function is not on the allowlist", code="invalid_argument")

_last_sent: dict[tuple[str, str], float] = {}
_lock = asyncio.Lock()

mcp = MCPServer(
    "pmij-knx",
    instructions="Pod control actions (KNX). Only called by the backend after explicit user confirmation.",
    version="1.0.0",
)


class KnxError(Exception):
    def __init__(self, message: str, code: str = "knx_error") -> None:
        super().__init__(message)
        self.code = code


def _env_bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def _audit(**fields: Any) -> None:
    log.info(json.dumps({"event": "knx_tool_execution", "ts": datetime.now(UTC).isoformat(), **fields}, default=str))


def _user(ctx: Context) -> UserContext:
    try:
        headers = ctx.headers
    except ValueError:
        headers = None
    token = headers.get("x-pmij-user-assertion") if headers is not None else None
    return decode_user_assertion(token, audience=AUDIENCE)


def action_url(pod: str, function: str) -> str:
    """Build and validate the KNX API URL for one Pod action."""
    check_allowed(pod, function)
    base = os.environ.get("KNX_API_BASE_URL", "").strip().rstrip("/")
    if not base:
        raise KnxError("KNX_API_BASE_URL is not configured", code="not_configured")
    parsed = urlparse(base)
    allowed = {h.strip().lower() for h in os.environ.get("KNX_ALLOWED_HOSTS", "").split(",") if h.strip()}
    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in allowed:
        raise KnxError("KNX host is not on KNX_ALLOWED_HOSTS", code="host_not_allowed")
    return f"{base}/pods/{pod}/actions/{function}"


async def send_pod_action(
    pod: str, function: str, *, request_id: str | None = None, transport: httpx.AsyncBaseTransport | None = None
) -> dict[str, Any]:
    """Send one action to the KNX API (or simulate it in dry-run mode). Never retried."""
    if _env_bool("KNX_DRY_RUN"):
        check_allowed(pod, function)
        return {"pod": pod, "function": function, "status": "dry_run", "dry_run": True,
                "message": "Dry run: KNX_DRY_RUN=true, nothing was sent to the KNX API."}
    url = action_url(pod, function)
    headers = {"Accept": "application/json"}
    token = os.environ.get("KNX_API_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if request_id:
        headers["X-Request-ID"] = request_id
    timeout = httpx.Timeout(float(os.environ.get("KNX_API_TIMEOUT_SECONDS", "10")), connect=5.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, transport=transport) as client:
        try:
            resp = await client.post(url, json={"pod": pod, "function": function}, headers=headers)
        except httpx.TimeoutException as exc:
            raise KnxError("the KNX API did not respond in time; the action may or may not have run", code="timeout") from exc
        except httpx.HTTPError as exc:
            raise KnxError(f"KNX API unreachable: {type(exc).__name__}", code="unavailable") from exc
    if resp.status_code >= 300:
        raise KnxError(f"KNX API returned HTTP {resp.status_code}", code="knx_error")
    try:
        body = resp.json()
    except ValueError:
        body = None
    return {"pod": pod, "function": function, "status": "sent", "dry_run": False,
            "http_status": resp.status_code, "response": body if isinstance(body, (dict, list)) else None}


STEP_FUNCTIONS = ("volume_up", "volume_down")  # one step per press: short cooldown


def _cooldown_seconds(function: str) -> float:
    if function in STEP_FUNCTIONS:
        return float(os.environ.get("KNX_STEP_COOLDOWN_SECONDS", "2"))
    return float(os.environ.get("KNX_COOLDOWN_SECONDS", "60"))


async def _check_cooldown(pod: str, function: str) -> None:
    cooldown = _cooldown_seconds(function)
    async with _lock:
        now = time.monotonic()
        last = _last_sent.get((pod, function))
        if last is not None and now - last < cooldown:
            raise KnxError(f"{function} was sent to Pod {pod} {int(now - last)}s ago; wait {int(cooldown)}s between triggers",
                           code="rate_limited")
        _last_sent[(pod, function)] = now


@mcp.tool(description="Send one KNX control function to one Pod. Requires pod:control and prior user confirmation.")
async def pod_action(ctx: Context, pod: Pod, function: Function) -> dict[str, Any]:
    started = time.perf_counter()
    user: UserContext | None = None
    status, error = "success", None
    try:
        user = _user(ctx)
        user.require(P_POD_CONTROL)
        check_allowed(pod, function)  # before the cooldown, so a rejected call does not start one
        await _check_cooldown(pod, function)
        data = await send_pod_action(pod, function, request_id=user.request_id)
        status = data["status"]
        return {"data": data, "meta": {"source": "knx", "retrieved_at": datetime.now(UTC).isoformat()}}
    except ToolAuthError as exc:
        status, error = "denied", str(exc)
        raise ToolError(f"forbidden: {exc}") from exc
    except KnxError as exc:
        status, error = "error", str(exc)
        if exc.code not in {"timeout", "rate_limited", "knx_error"}:
            _last_sent.pop((pod, function), None)  # nothing reached the KNX API: allow a retry
        raise ToolError(f"{exc.code}: {exc}") from exc
    finally:
        _audit(tool="pod_action", user_id=user.user_id if user else None, request_id=user.request_id if user else None,
               arguments={"pod": pod, "function": function}, status=status, error=error,
               latency_ms=round((time.perf_counter() - started) * 1000, 1))


@mcp.custom_route("/health", methods=["GET"], include_in_schema=False)
async def health(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "tools": len(await mcp.list_tools()), "dry_run": _env_bool("KNX_DRY_RUN")})


def check_configuration() -> str:
    token = os.environ.get("KNX_MCP_SERVICE_TOKEN", "")
    if len(token) < 16:
        raise RuntimeError("KNX_MCP_SERVICE_TOKEN must be configured (>= 16 chars)")
    if len(os.environ.get("MCP_USER_ASSERTION_SECRET", "")) < 16:
        raise RuntimeError("MCP_USER_ASSERTION_SECRET must be configured (>= 16 chars)")
    if os.environ.get("ENVIRONMENT") == "production":
        if re.search(r"(?i)dev-|change-me", token) or len(token) < 32:
            raise RuntimeError("Insecure production configuration: KNX_MCP_SERVICE_TOKEN")
        if _env_bool("KNX_DRY_RUN"):
            raise RuntimeError("KNX_DRY_RUN is not allowed in production")
    return token


def build_app() -> Any:
    from pmij_mcp.auth import ServiceAuthMiddleware

    token = check_configuration()
    app = mcp.streamable_http_app(json_response=True, stateless_http=True, host="0.0.0.0")  # bound to the internal network; the service token guards /mcp
    return ServiceAuthMiddleware(app, token)


def main() -> None:
    import uvicorn

    uvicorn.run(build_app(), host="0.0.0.0", port=int(os.environ.get("KNX_MCP_PORT", "8002")), log_level="info")


if __name__ == "__main__":
    main()
