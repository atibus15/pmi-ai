# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/mcp/client.py)
#   Purpose   : MCP 2.x client over Streamable HTTP: tool discovery (cached) and tool calls
#               carrying the service token and a signed user assertion; maps tool errors to codes.
#   Data flow : DF-3
#   Input     : tool name, arguments, Principal
#   Output    : structured tool results / McpToolError
#   Used by   : agents/tools.py, services/chat.py, reporting/collector.py, workers/tasks.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""MCP client (official Python SDK, Streamable HTTP transport).

Each call opens a short-lived session to the stateless MCP server, authenticating with the service
token and forwarding a signed user assertion so the server can enforce permissions and site access.
Discovered tool definitions are cached.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Protocol

from app.core.config import get_settings
from app.core.logging import get_logger, request_id_var
from app.security.permissions import Principal
from app.security.tokens import create_mcp_user_assertion

log = get_logger(__name__)

CMS_TOOL_NAMES = (
    "list_devices",
    "get_device",
    "get_device_status",
    "get_device_logs",
    "get_device_metrics",
    "get_offline_devices",
    "list_sites",
    "get_site",
    "list_incidents",
    "get_incident",
    "get_incident_statistics",
    "get_system_health",
    "get_availability_metrics",
    "get_historical_metrics",
    "list_table_sessions",  # ScentXP sessions: report engine / analytics only, not an LLM tool
)


@dataclass
class McpToolInfo:
    name: str
    description: str
    input_schema: dict[str, Any]


class McpToolError(Exception):
    def __init__(self, message: str, code: str = "tool_error") -> None:
        super().__init__(message)
        self.code = code


class McpClientProtocol(Protocol):
    async def list_tools(self, principal: Principal | None = None) -> list[McpToolInfo]: ...

    async def call_tool(self, name: str, arguments: dict[str, Any], principal: Principal) -> dict[str, Any]: ...


_ERROR_CODE_RE = re.compile(
    r"\b(forbidden|not_found|timeout|invalid_argument|host_not_allowed|cms_auth_error|cms_error|not_configured|"
    r"rate_limited|unavailable|knx_error)\s*:", re.IGNORECASE
)


def _error_code(message: str) -> str:
    """Tools raise ``"<code>: <message>"``; the SDK may prefix it with ``Error executing tool X:``."""
    match = _ERROR_CODE_RE.search(message or "")
    if match:
        return match.group(1).lower()
    if "validation error" in (message or "").lower() or "input validation" in (message or "").lower():
        return "invalid_argument"
    return "tool_error"


class McpClient:
    _tools_cache: tuple[float, list[McpToolInfo]] | None = None
    audience = "pmij-mcp-server"
    allowed_tools: tuple[str, ...] = CMS_TOOL_NAMES

    def __init__(self, url: str | None = None, timeout: float | None = None) -> None:
        s = get_settings()
        self.url = url or s.mcp_server_url
        self.timeout = timeout or s.mcp_timeout_seconds
        self.service_token = s.mcp_service_token

    def _headers(self, principal: Principal | None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.service_token}"}
        if principal is not None:
            headers["X-PMIJ-User-Assertion"] = create_mcp_user_assertion(
                user_id=str(principal.user_id),
                roles=sorted(principal.roles),
                site_ids=principal.site_list(),
                permissions=sorted(principal.permissions),
                request_id=request_id_var.get(),
                audience=self.audience,
            )
        rid = request_id_var.get()
        if rid:
            headers["X-Request-ID"] = rid
        return headers

    async def _session_call(self, principal: Principal | None, fn: Any) -> Any:
        """Open a short-lived MCP 2.x client session (Streamable HTTP) and run ``fn(client)``."""
        import httpx2
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        timeout = httpx2.Timeout(self.timeout, connect=5.0)
        async with httpx2.AsyncClient(headers=self._headers(principal), timeout=timeout) as http:
            transport = streamable_http_client(self.url, http_client=http, terminate_on_close=False)
            async with Client(transport, read_timeout_seconds=self.timeout) as client:
                return await fn(client)

    async def list_tools(self, principal: Principal | None = None, *, refresh: bool = False) -> list[McpToolInfo]:
        cached = McpClient._tools_cache
        if cached and not refresh and time.monotonic() - cached[0] < 300:
            return cached[1]

        async def fn(client: Any) -> list[McpToolInfo]:
            result = await client.list_tools()
            return [
                McpToolInfo(name=t.name, description=t.description or "", input_schema=dict(t.input_schema or {}))
                for t in result.tools
            ]

        tools = await asyncio.wait_for(self._session_call(principal, fn), timeout=self.timeout + 5)
        McpClient._tools_cache = (time.monotonic(), tools)
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any], principal: Principal) -> dict[str, Any]:
        if name not in self.allowed_tools:
            raise McpToolError(f"Tool {name} is not on the MCP allowlist", code="forbidden")

        async def fn(client: Any) -> Any:
            return await client.call_tool(name, arguments)

        try:
            result = await asyncio.wait_for(self._session_call(principal, fn), timeout=self.timeout + 5)
        except TimeoutError as exc:
            raise McpToolError("MCP tool timed out", code="timeout") from exc
        except McpToolError:
            raise
        except Exception as exc:
            # anyio wraps errors in ExceptionGroups; surface the first meaningful one.
            inner = exc
            while isinstance(inner, BaseExceptionGroup) and inner.exceptions:
                inner = inner.exceptions[0]  # type: ignore[assignment]
            log.error("mcp_call_failed", tool=name, error=repr(inner)[:300])
            raise McpToolError(f"MCP server unavailable: {type(inner).__name__}", code="unavailable") from exc

        text = "".join(getattr(c, "text", "") for c in (result.content or []))
        if result.is_error:
            raise McpToolError(text or "tool error", code=_error_code(text))
        structured = getattr(result, "structured_content", None)
        if isinstance(structured, dict):
            # FastMCP wraps non-object returns in {"result": ...}
            if set(structured) == {"result"} and isinstance(structured["result"], dict):
                return structured["result"]
            return structured
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return {"data": text, "meta": {}}
        return parsed if isinstance(parsed, dict) else {"data": parsed, "meta": {}}


def get_mcp_client() -> McpClientProtocol:
    return McpClient()


KNX_TOOL_NAMES = ("pod_action",)


class KnxMcpClient(McpClient):
    """Client for the separate KNX control MCP service (Pod actions).

    Only ``app.services.pod_actions`` uses it, after a user confirmed an action button. It is never
    registered with the agent's tool registry, so the LLM cannot reach it.
    """

    audience = "pmij-knx-mcp"
    allowed_tools = KNX_TOOL_NAMES

    def __init__(self, url: str | None = None, timeout: float | None = None) -> None:
        s = get_settings()
        super().__init__(url or s.knx_mcp_url, timeout)
        self.service_token = s.knx_mcp_service_token

    async def list_tools(self, principal: Principal | None = None, *, refresh: bool = False) -> list[McpToolInfo]:
        raise McpToolError("Tool discovery is not used for the KNX service", code="forbidden")


def get_knx_client() -> KnxMcpClient:
    return KnxMcpClient()
