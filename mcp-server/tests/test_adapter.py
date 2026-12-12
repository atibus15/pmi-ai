# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mcp-server/tests/test_adapter.py)
#   Purpose   : Verifies field mapping, pagination/auth/param mapping, retries, path injection and
#               redirect blocking, host allowlist, config validation and tool auth.
#   Data flow : tests for DF-3
#   Input     : httpx MockTransport
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

from pmij_mcp.adapter import CmsAdapter, CmsError, CmsForbiddenHostError, CmsNotFoundError, get_path, map_entity
from pmij_mcp.cms_config import CmsConfig, load_yaml_config

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "cms_mapping.yaml"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CMS_ALLOWED_HOSTS", "mock-cms")
    monkeypatch.setenv("CMS_API_KEY", "secret-key")
    for name in ("CMS_BASE_URL", "CMS_NAME", "CMS_AUTH_TYPE", "CMS_AUTH_PARAM", "CMS_IS_MOCK"):
        monkeypatch.delenv(name, raising=False)


def _config() -> CmsConfig:
    return load_yaml_config(CONFIG_PATH)


def _device(i: int) -> dict:
    return {"device_id": f"DEV-{i:04d}", "device_name": f"n{i}", "site": {"id": "SITE-01", "name": "North"},
            "kind": "kiosk", "hardware": {"model": "K", "serial": "S"}, "network": {"ip": "10.0.0.1"},
            "firmware": "1", "state": "online", "last_heartbeat": "2026-01-01T00:00:00Z", "last_error_code": None,
            "labels": [], "_mock": True}


def test_field_mapping_dot_paths() -> None:
    assert get_path({"a": {"b": 1}}, "a.b") == 1
    assert get_path({"a": 1}, "a.b") is None
    mapped = map_entity(_device(1), _config().fields["device"])
    assert mapped["id"] == "DEV-0001" and mapped["site_id"] == "SITE-01" and mapped["status"] == "online"


async def test_pagination_auth_and_param_mapping() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        page = int(request.url.params["page"])
        return httpx.Response(200, json={"data": [_device(page * 10 + i) for i in range(3)],
                                         "meta": {"total_pages": 3}}, headers={"X-PMIJ-Mock-Data": "true"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await CmsAdapter(_config(), client).call(
            "list_devices", params={"status": "offline", "site_id": "SITE-01", "unmapped": "x"}, fetch_all=True)
    assert len(res.data) == 9 and res.pages_fetched == 3 and res.is_mock
    first = seen[0]
    # Default auth (CMS_AUTH_TYPE unset): the key as ?api_key=, like the PMIJ CMS API.
    assert first.url.params["api_key"] == "secret-key" and "X-API-Key" not in first.headers
    assert first.url.params["state"] == "offline" and "unmapped" not in first.url.params
    assert first.url.path == "/api/v1/devices"


async def test_retry_then_success_and_not_found() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if request.url.path.endswith("DEV-9999"):
            return httpx.Response(404, json={"error": "nf"})
        if calls["n"] == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": _device(1)})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = CmsAdapter(_config(), client)
        res = await adapter.call("get_device", path_params={"device_id": "DEV-0001"})
        assert res.data["id"] == "DEV-0001" and calls["n"] == 2
        with pytest.raises(CmsNotFoundError):
            await adapter.call("get_device", path_params={"device_id": "DEV-9999"})


async def test_path_injection_and_redirects_blocked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = CmsAdapter(_config(), client)
        with pytest.raises(CmsError):
            await adapter.call("get_device", path_params={"device_id": "../../admin"})
        with pytest.raises(CmsError, match="redirect"):
            await adapter.call("get_device", path_params={"device_id": "DEV-0001"})
        with pytest.raises(CmsError, match="not mapped"):
            await adapter.call("delete_everything")


def test_host_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _config()
    cfg.connection.base_url = "http://169.254.169.254"
    with pytest.raises(CmsForbiddenHostError):
        CmsAdapter(cfg)
    monkeypatch.setenv("CMS_ALLOWED_HOSTS", "")
    with pytest.raises(CmsForbiddenHostError):
        CmsAdapter(_config())


def test_config_validation_rejects_unsafe_values() -> None:
    data = _config().model_dump()
    data["connection"]["auth"]["secret_env"] = "MCP_SERVICE_TOKEN"
    with pytest.raises(ValueError):
        CmsConfig.model_validate(data)
    data = _config().model_dump()
    data["endpoints"]["list_devices"]["path"] = "/api/../../etc"
    with pytest.raises(ValueError):
        CmsConfig.model_validate(data)
    data = _config().model_dump()
    data["endpoints"]["list_devices"]["method"] = "DELETE"
    with pytest.raises(ValueError):
        CmsConfig.model_validate(data)
    data = _config().model_dump()
    data["connection"]["base_url"] = "http://user:pass@mock-cms"
    with pytest.raises(ValueError):
        CmsConfig.model_validate(data)


def test_connection_comes_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # Defaults: bundled mock CMS, flagged as mock, ?api_key= auth, allowlist only from CMS_ALLOWED_HOSTS.
    cfg = _config()
    assert cfg.connection.base_url == "http://mock-cms:8090" and cfg.connection.is_mock
    assert cfg.connection.auth.type == "query" and cfg.connection.auth.param == "api_key"
    assert cfg.connection.allowed_hosts == []
    # The real CMS from .env: not mock, allowed through CMS_ALLOWED_HOSTS alone.
    monkeypatch.setenv("CMS_BASE_URL", "https://pmijdev.conversar.net")
    monkeypatch.setenv("CMS_ALLOWED_HOSTS", "pmijdev.conversar.net")
    monkeypatch.setenv("CMS_NAME", "pmij-dev")
    monkeypatch.setenv("CMS_AUTH_TYPE", "api_key")
    cfg = _config()
    assert cfg.connection.base_url == "https://pmijdev.conversar.net" and not cfg.connection.is_mock
    assert cfg.connection.name == "pmij-dev" and cfg.connection.auth.type == "api_key"
    CmsAdapter(cfg)  # host allowed
    assert "list_table_sessions" in cfg.endpoints and cfg.fields["table_session"]["steps"] == "session_details"
    monkeypatch.setenv("CMS_IS_MOCK", "true")
    assert _config().connection.is_mock


def test_mapping_cannot_interpolate_secrets(tmp_path: Path) -> None:
    for ref in ("${CMS_API_KEY}", "${MCP_SERVICE_TOKEN}", "${OPENAI_API_KEY:-x}"):
        f = tmp_path / "m.yaml"
        f.write_text(f"connection:\n  base_url: http://mock-cms:8090\n  name: '{ref}'\nendpoints: {{}}\n")
        with pytest.raises(ValueError):
            load_yaml_config(f)


async def test_query_auth_key_stays_out_of_errors_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    os.environ.setdefault("MCP_USER_ASSERTION_SECRET", "x" * 32)
    import pmij_mcp.server  # noqa: F401  (configures the httpx loggers)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["api_key"] == "secret-key"
        return httpx.Response(500, json={"error": "boom"})

    caplog.set_level(logging.DEBUG)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CmsError) as err:
            await CmsAdapter(_config(), client).call("list_table_sessions")
    assert "secret-key" not in str(err.value)
    assert logging.getLogger("httpx").level == logging.WARNING
    assert "secret-key" not in caplog.text


async def test_tools_require_user_assertion() -> None:
    os.environ.setdefault("MCP_USER_ASSERTION_SECRET", "x" * 32)
    from mcp import Client

    from pmij_mcp.server import mcp

    async with Client(mcp) as client:
        tools = await client.list_tools()
        assert len(tools.tools) == 15
        result = await client.call_tool("list_sites", {})
        assert result.is_error
        assert "forbidden" in "".join(getattr(c, "text", "") for c in result.content)
