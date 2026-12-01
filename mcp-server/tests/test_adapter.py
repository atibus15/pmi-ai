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
    monkeypatch.delenv("CMS_BASE_URL", raising=False)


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
    assert first.headers["X-API-Key"] == "secret-key"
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


async def test_tools_require_user_assertion() -> None:
    os.environ.setdefault("MCP_USER_ASSERTION_SECRET", "x" * 32)
    from mcp import Client

    from pmij_mcp.server import mcp

    async with Client(mcp) as client:
        tools = await client.list_tools()
        assert len(tools.tools) == 14
        result = await client.call_tool("list_sites", {})
        assert result.is_error
        assert "forbidden" in "".join(getattr(c, "text", "") for c in result.content)
