# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mcp-server/tests/test_knx.py)
#   Purpose   : Verifies the KNX control server: allowlists, host allowlist, dry run, no redirects,
#               error mapping, cooldown, audience separation and production configuration checks.
#   Data flow : tests for DF-3 (Pod actions)
#   Input     : httpx MockTransport
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import time

import httpx
import jwt
import pytest

from pmij_mcp import knx_server
from pmij_mcp.auth import ToolAuthError, decode_user_assertion
from pmij_mcp.knx_server import KnxError, action_url, send_pod_action

SECRET = "test-assertion-secret-0123456789"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNX_API_BASE_URL", "http://knx-api:9000/v1")
    monkeypatch.setenv("KNX_ALLOWED_HOSTS", "knx-api")
    monkeypatch.setenv("MCP_USER_ASSERTION_SECRET", SECRET)
    monkeypatch.delenv("KNX_DRY_RUN", raising=False)
    monkeypatch.delenv("KNX_API_TOKEN", raising=False)
    knx_server._last_sent.clear()


def test_action_url_uses_placeholder_path() -> None:
    assert action_url("1A", "restart_pc") == "http://knx-api:9000/v1/pods/1A/actions/restart_pc"


@pytest.mark.parametrize(("pod", "function"), [("4A", "reload_app"), ("1A", "rm_rf"), ("1A/../x", "reload_app")])
def test_action_url_rejects_values_off_the_allowlist(pod: str, function: str) -> None:
    with pytest.raises(KnxError) as exc:
        action_url(pod, function)
    assert exc.value.code == "invalid_argument"


@pytest.mark.parametrize(("pod", "function", "allowed"), [
    ("1A", "load_tobacco", True), ("2B", "load_menthol", True), ("3B", "load_aromatic", True),
    ("2A", "load_tobacco", False), ("2A", "load_aromatic", False),  # menthol Pods
    ("1A", "load_aromatic", False), ("1B", "load_menthol", False), ("3A", "load_tobacco", False),
    ("3B", "load_menthol", False), ("1A", "load_regular", False),  # load_regular no longer exists
    ("2B", "reload_app", True), ("2A", "volume_up", True),  # other functions exist on every Pod
])
async def test_load_functions_only_on_the_matching_pod_type(monkeypatch: pytest.MonkeyPatch, pod: str, function: str,
                                                            allowed: bool) -> None:
    if allowed:
        assert action_url(pod, function).endswith(f"/pods/{pod}/actions/{function}")
    else:
        with pytest.raises(KnxError) as exc:
            action_url(pod, function)
        assert exc.value.code == "invalid_argument"
        monkeypatch.setenv("KNX_DRY_RUN", "true")  # the dry run checks the same allowlist
        with pytest.raises(KnxError):
            await send_pod_action(pod, function)


def test_action_url_requires_allowed_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNX_API_BASE_URL", "http://evil.example/v1")
    with pytest.raises(KnxError) as exc:
        action_url("1A", "reload_app")
    assert exc.value.code == "host_not_allowed"


def test_action_url_requires_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KNX_API_BASE_URL")
    with pytest.raises(KnxError) as exc:
        action_url("1A", "reload_app")
    assert exc.value.code == "not_configured"


async def test_send_posts_once_with_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNX_API_TOKEN", "knx-token")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202, json={"accepted": True})

    result = await send_pod_action("2B", "reload_app", request_id="rid-1", transport=httpx.MockTransport(handler))
    assert result["status"] == "sent" and result["http_status"] == 202 and result["response"] == {"accepted": True}
    assert len(seen) == 1
    assert seen[0].method == "POST" and seen[0].url.path == "/v1/pods/2B/actions/reload_app"
    assert seen[0].headers["authorization"] == "Bearer knx-token" and seen[0].headers["x-request-id"] == "rid-1"


async def test_send_does_not_follow_redirects_or_retry() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(302, headers={"location": "http://evil.example/"})

    with pytest.raises(KnxError) as exc:
        await send_pod_action("1A", "restart_pc", transport=httpx.MockTransport(handler))
    assert exc.value.code == "knx_error" and calls == 1


async def test_send_maps_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(KnxError) as exc:
        await send_pod_action("1A", "restart_pc", transport=httpx.MockTransport(handler))
    assert exc.value.code == "timeout"


async def test_dry_run_sends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNX_DRY_RUN", "true")

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not be called
        raise AssertionError("dry run must not call the KNX API")

    result = await send_pod_action("3A", "restart_pc", transport=httpx.MockTransport(handler))
    assert result["status"] == "dry_run" and result["dry_run"] is True


async def test_cooldown_blocks_repeat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNX_COOLDOWN_SECONDS", "60")
    await knx_server._check_cooldown("1A", "restart_pc")
    with pytest.raises(KnxError) as exc:
        await knx_server._check_cooldown("1A", "restart_pc")
    assert exc.value.code == "rate_limited"
    await knx_server._check_cooldown("1B", "restart_pc")  # other Pods are independent


async def test_volume_steps_use_a_short_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KNX_COOLDOWN_SECONDS", "60")
    monkeypatch.setenv("KNX_STEP_COOLDOWN_SECONDS", "0")
    for _ in range(3):  # one step per press, pressed repeatedly
        await knx_server._check_cooldown("2A", "volume_up")
    await knx_server._check_cooldown("3A", "load_aromatic")
    with pytest.raises(KnxError):  # load_* keeps the normal cooldown
        await knx_server._check_cooldown("3A", "load_aromatic")
    monkeypatch.setenv("KNX_STEP_COOLDOWN_SECONDS", "2")
    with pytest.raises(KnxError):
        await knx_server._check_cooldown("2A", "volume_up")


def _assertion(aud: str, permissions: list[str]) -> str:
    now = int(time.time())
    return jwt.encode({"iss": "pmij-ai-backend", "aud": aud, "sub": "u1", "iat": now, "exp": now + 60,
                       "permissions": permissions, "site_ids": "*"}, SECRET, algorithm="HS256")


def test_cms_assertion_is_rejected_by_knx_audience() -> None:
    with pytest.raises(ToolAuthError):
        decode_user_assertion(_assertion("pmij-mcp-server", ["pod:control"]), audience=knx_server.AUDIENCE)
    user = decode_user_assertion(_assertion(knx_server.AUDIENCE, ["pod:control"]), audience=knx_server.AUDIENCE)
    user.require(knx_server.P_POD_CONTROL)


def test_production_rejects_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("KNX_MCP_SERVICE_TOKEN", "x" * 40)
    monkeypatch.setenv("KNX_DRY_RUN", "true")
    with pytest.raises(RuntimeError, match="KNX_DRY_RUN"):
        knx_server.check_configuration()


def test_tool_schema_is_a_closed_allowlist() -> None:
    import asyncio

    tools = asyncio.run(knx_server.mcp.list_tools())
    assert [t.name for t in tools] == ["pod_action"]
    props = tools[0].input_schema["properties"]
    assert set(props["pod"]["enum"]) == set(knx_server.PODS)
    assert set(props["function"]["enum"]) == set(knx_server.FUNCTIONS)
    assert "shutdown_pc" in knx_server.FUNCTIONS and len(knx_server.FUNCTIONS) == 8
    assert set(knx_server.FUNCTION_PODS) <= set(knx_server.FUNCTIONS)
    assert all(set(pods) <= set(knx_server.PODS) for pods in knx_server.FUNCTION_PODS.values())
