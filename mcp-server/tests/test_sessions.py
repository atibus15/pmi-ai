# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mcp-server/tests/test_sessions.py)
#   Purpose   : list_table_sessions: window / Pod / state filters, slim steps (labels only, no
#               signed URLs), site-restricted users refused, short cache.
#   Data flow : tests for DF-3 (ScentXP sessions)
#   Input     : fake CMS rows
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import os
from typing import Any

import pytest

os.environ.setdefault("MCP_USER_ASSERTION_SECRET", "x" * 32)

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

from pmij_mcp import server  # noqa: E402
from pmij_mcp.auth import UserContext  # noqa: E402


def _row(i: int, pod: str, started: str, state: str = "incomplete") -> dict[str, Any]:
    return {
        "id": i, "pod_type": "Menthol", "table_id": pod[0], "table_type": pod[1], "state": state, "language": "jp",
        "started_at": started, "updated_at": started, "steps_count": 3,
        "steps": [
            {"table_state": "start_session", "action": "", "created_at": "2026-12-01T01:00:00Z"},
            {"table_state": "flavour_selection", "info_content": {"id": 31, "label": "Frosty Pear"},
             "created_at": "2026-12-01T01:00:10Z", "puck_info": None},
            {"table_state": "release_scent", "intensity": "icy", "info_content": {"id": 31, "label": "Frosty Pear"},
             "recommended_sku": {"id": 1, "en_name": "TEREA BLACK MENTHOL", "jan_code": "1"},
             "created_at": "2026-12-01T01:00:20Z"},
        ],
    }


ROWS = [
    _row(1, "1A", "2026-12-01T10:00:00+08:00"),
    _row(2, "3B", "2026-12-01T11:00:00+08:00", "completed"),
    _row(3, "3B", "2026-12-05T11:00:00+08:00"),
    _row(4, "4A", "2026-12-01T12:00:00+08:00"),
]


def _user(site_ids: frozenset[str] | None = None) -> UserContext:
    return UserContext(user_id="u1", roles=frozenset({"support"}), permissions=frozenset({"cms:read"}),
                       site_ids=site_ids, request_id=None)


@pytest.fixture
def fake_cms(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    calls = {"n": 0}

    async def all_sessions(_adapter: Any) -> tuple[list[dict[str, Any]], bool, dict[str, Any]]:
        calls["n"] += 1
        return [server._session_row(r) for r in ROWS], False, {"status": "fresh", "fetched_at": "2026-12-11T00:00:00+00:00"}

    async def adapter() -> object:
        return object()

    monkeypatch.setattr(server, "_all_sessions", all_sessions)
    monkeypatch.setattr(server, "_adapter", adapter)
    monkeypatch.setattr(server, "_user", lambda ctx: _user())
    return calls


async def test_window_pod_and_state_filters(fake_cms: dict[str, int]) -> None:
    res = await server.list_table_sessions(None, start="2026-12-01", end="2026-12-02")  # type: ignore[arg-type]
    assert [r["id"] for r in res["data"]] == [1, 2, 4] and res["meta"]["total_in_window"] == 3
    res = await server.list_table_sessions(None, start="2026-12-01", end="2026-12-31", pods=["3B"])  # type: ignore[arg-type]
    assert [r["id"] for r in res["data"]] == [2, 3]
    res = await server.list_table_sessions(None, start="2026-12-01", end="2026-12-31", state="completed")  # type: ignore[arg-type]
    assert [r["id"] for r in res["data"]] == [2]
    res = await server.list_table_sessions(None, start="2026-12-01", end="2026-12-31", limit=2)  # type: ignore[arg-type]
    assert len(res["data"]) == 2 and res["meta"]["truncated"]
    assert res["meta"]["cache"]["status"] == "fresh"


async def test_rows_are_slim(fake_cms: dict[str, int]) -> None:
    res = await server.list_table_sessions(None, start="2026-12-01", end="2026-12-02", include_steps=True)  # type: ignore[arg-type]
    row = res["data"][0]
    assert row["pod"] == "1A" and "steps" in row and "file_url" not in row
    sel, fire = row["steps"][1], row["steps"][2]
    assert sel == {"state": "flavor_selection", "at": "2026-12-01T01:00:10Z", "flavor": "Frosty Pear"}  # spelling normalised
    assert fire["intensity"] == "icy" and fire["skus"] == {"recommended": "TEREA BLACK MENTHOL"}
    no_steps = await server.list_table_sessions(None, start="2026-12-01", end="2026-12-02")  # type: ignore[arg-type]
    assert "steps" not in no_steps["data"][0]


async def test_sessions_belong_to_the_configured_location(fake_cms: dict[str, int],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    res = await server.list_table_sessions(None, start="2026-12-01", end="2026-12-02")  # type: ignore[arg-type]
    assert {r["location"] for r in res["data"]} == {"PMI-GINZA"} and res["meta"]["default_location"] == "PMI-GINZA"
    res = await server.list_table_sessions(None, start="2026-12-01", end="2026-12-02", location="pmi-ginza")  # type: ignore[arg-type]
    assert len(res["data"]) == 3
    res = await server.list_table_sessions(None, start="2026-12-01", end="2026-12-02", location="SITE-02")  # type: ignore[arg-type]
    assert res["data"] == []


async def test_site_restricted_users_need_the_location(fake_cms: dict[str, int], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_user", lambda ctx: _user(frozenset({"SITE-01"})))
    with pytest.raises(ToolError, match="forbidden"):
        await server.list_table_sessions(None)  # type: ignore[arg-type]
    with pytest.raises(ToolError, match="forbidden"):
        await server.list_table_sessions(None, location="PMI-GINZA")  # type: ignore[arg-type]
    assert fake_cms["n"] == 0
    monkeypatch.setattr(server, "_user", lambda ctx: _user(frozenset({"PMI-GINZA"})))
    res = await server.list_table_sessions(None, start="2026-12-01", end="2026-12-02", location="PMI-GINZA")  # type: ignore[arg-type]
    assert len(res["data"]) == 3


async def test_full_history_is_fetched_once_and_slimmed(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    from pmij_mcp.adapter import CmsResult
    from pmij_mcp.session_cache import SessionCache

    class Adapter:
        class config:  # noqa: N801
            class connection:  # noqa: N801
                base_url = "https://cms.test"

        calls = 0

        async def call(self, op: str) -> CmsResult:
            Adapter.calls += 1
            return CmsResult(data=ROWS)

    monkeypatch.setattr(server, "SESSION_CACHE", SessionCache(ttl=600, max_stale=3600, fallback_max_age=86400,
                                                              directory=str(tmp_path)))
    rows, _, info = await server._all_sessions(Adapter())  # type: ignore[arg-type]
    rows2, _, info2 = await server._all_sessions(Adapter())  # type: ignore[arg-type]
    assert Adapter.calls == 1 and info["status"] == "refreshed" and info2["status"] == "fresh"
    assert rows[0]["steps"][1] == {"state": "flavor_selection", "at": "2026-12-01T01:00:10Z", "flavor": "Frosty Pear"}
    assert "file_url" not in rows[0]
