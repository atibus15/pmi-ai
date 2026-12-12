# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/integration/test_live_mcp.py)
#   Purpose   : Optional live test against the running mcp-server/mock-cms containers.
#   Data flow : tests for DF-3
#   Input     : PMIJ_LIVE_MCP_URL
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Optional live test against the running mcp-server + mock-cms containers (real MCP over Streamable HTTP)."""

from __future__ import annotations

import os
import uuid

import pytest

from app.mcp.client import McpClient, McpToolError
from app.security.permissions import DEFAULT_ROLES, Principal

LIVE_URL = os.environ.get("PMIJ_LIVE_MCP_URL")
pytestmark = [pytest.mark.live, pytest.mark.skipif(not LIVE_URL, reason="PMIJ_LIVE_MCP_URL not set")]


def _principal(sites: frozenset[str] | None, role: str = "operator") -> Principal:
    return Principal(uuid.uuid4(), "live@test", "Live", frozenset({role}), frozenset(DEFAULT_ROLES[role][1]), sites)


async def _reachable(client: McpClient) -> bool:
    try:
        await client.list_tools(_principal(None), refresh=True)
        return True
    except Exception:
        return False


async def test_live_discovery_and_site_enforcement() -> None:
    client = McpClient(url=LIVE_URL)
    if not await _reachable(client):
        pytest.skip("mcp-server not reachable")
    names = {t.name for t in await client.list_tools(_principal(None))}
    assert {"list_devices", "get_device_logs", "get_availability_metrics"} <= names
    north = _principal(frozenset({"SITE-01"}))
    try:
        devices = await client.call_tool("list_devices", {"limit": 500}, north)
    except McpToolError as exc:
        if exc.code == "not_found":
            pytest.skip("the running MCP server is connected to a CMS without the mock device endpoints "
                        "(CMS_BASE_URL is not the mock CMS)")
        raise
    assert devices["meta"]["mock_data"] is True
    assert devices["data"] and {d["site_id"] for d in devices["data"]} == {"SITE-01"}
    with pytest.raises(McpToolError) as err:
        await client.call_tool("get_site", {"site_id": "SITE-02"}, north)
    assert err.value.code == "not_found"
    with pytest.raises(McpToolError) as err:
        await client.call_tool("get_device_logs", {"device_id": "DEV-0006"}, _principal(None, "viewer"))
    assert err.value.code == "forbidden"
