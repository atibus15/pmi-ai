# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mcp-server/tests/test_session_cache.py)
#   Purpose   : Session history cache: fresh hits, stale-while-revalidate, single-flight, stale
#               fallback when the CMS fails, file copy across restarts, per-CMS keys.
#   Data flow : tests for DF-3 (ScentXP sessions)
#   Input     : fake fetch coroutines
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from pmij_mcp.session_cache import SessionCache


class Cms:
    def __init__(self) -> None:
        self.calls = 0
        self.fail = False
        self.delay = 0.0

    async def fetch(self) -> tuple[list[dict[str, Any]], bool]:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("cms down")
        return [{"id": self.calls}], False


def _age(cache: SessionCache, key: str, seconds: float) -> None:
    cache._mem[key].fetched_at = time.time() - seconds


async def test_fresh_data_is_served_without_calling_the_cms(tmp_path: Path) -> None:
    cms, cache = Cms(), SessionCache(ttl=600, max_stale=3600, fallback_max_age=86400, directory=str(tmp_path))
    e1, i1 = await cache.get("https://cms", cms.fetch)
    e2, i2 = await cache.get("https://cms", cms.fetch)
    assert cms.calls == 1 and i1["status"] == "refreshed" and i2["status"] == "fresh" and e2.rows == [{"id": 1}]


async def test_stale_data_is_served_at_once_and_refreshed_in_the_background(tmp_path: Path) -> None:
    cms, cache = Cms(), SessionCache(ttl=600, max_stale=3600, fallback_max_age=86400, directory=str(tmp_path))
    await cache.get("k", cms.fetch)
    _age(cache, "k", 900)
    entry, info = await cache.get("k", cms.fetch)
    assert info["status"] == "stale_revalidating" and entry.rows == [{"id": 1}]  # no waiting for the CMS
    await asyncio.sleep(0.05)
    assert cms.calls == 2
    entry, info = await cache.get("k", cms.fetch)
    assert info["status"] == "fresh" and entry.rows == [{"id": 2}]


async def test_concurrent_callers_share_one_cms_call() -> None:
    cms, cache = Cms(), SessionCache(ttl=600, max_stale=3600, fallback_max_age=86400, directory="")
    cms.delay = 0.05
    results = await asyncio.gather(*(cache.get("k", cms.fetch) for _ in range(5)))
    assert cms.calls == 1 and {r[0].rows[0]["id"] for r in results} == {1}


async def test_cms_failure_falls_back_to_cached_data_then_raises() -> None:
    cms, cache = Cms(), SessionCache(ttl=600, max_stale=3600, fallback_max_age=86400, directory="")
    await cache.get("k", cms.fetch)
    _age(cache, "k", 7200)  # too old for stale-while-revalidate
    cms.fail = True
    entry, info = await cache.get("k", cms.fetch)
    assert info["status"] == "stale_fallback" and entry.rows == [{"id": 1}]
    _age(cache, "k", 90000)  # older than the fallback limit
    with pytest.raises(RuntimeError):
        await cache.get("k", cms.fetch)


async def test_file_copy_survives_a_restart_and_is_per_cms(tmp_path: Path) -> None:
    cms = Cms()
    await SessionCache(ttl=600, max_stale=3600, fallback_max_age=86400, directory=str(tmp_path)).get("https://a", cms.fetch)
    assert len(list(tmp_path.glob("sessions-*.json.gz"))) == 1
    restarted = SessionCache(ttl=600, max_stale=3600, fallback_max_age=86400, directory=str(tmp_path))
    entry, info = await restarted.get("https://a", cms.fetch)
    assert cms.calls == 1 and info["status"] == "fresh" and entry.rows == [{"id": 1}]
    _, info = await restarted.get("https://b", cms.fetch)  # another CMS never gets a's data
    assert cms.calls == 2 and info["status"] == "refreshed"
