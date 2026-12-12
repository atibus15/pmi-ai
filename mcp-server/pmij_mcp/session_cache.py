# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mcp-server/pmij_mcp/session_cache.py)
#   Purpose   : Cache for the ScentXP session history (the CMS endpoint has no filters, so every
#               call downloads the full history): memory + gzip file, stale-while-revalidate,
#               single-flight refresh, stale fallback when the CMS is unreachable.
#   Data flow : DF-3 (ScentXP sessions)
#   Input     : cache key (CMS base URL) + fetch coroutine
#   Output    : cached rows + cache status
#   Used by   : pmij_mcp/server.py (list_table_sessions)
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Session history cache.

Freshness (seconds, env):
* ``SESSIONS_CACHE_SECONDS`` (default 600): served from cache without calling the CMS.
* ``SESSIONS_CACHE_MAX_STALE_SECONDS`` (default 3600): older data is still served immediately while one
  background refresh runs (stale-while-revalidate).
* ``SESSIONS_CACHE_FALLBACK_SECONDS`` (default 86400): if a refresh fails, data up to this age is served
  and marked ``stale_fallback`` (reports show a data-quality note).

The cache holds the slimmed rows (labels only, no signed URLs or credentials). The optional file copy
(``SESSIONS_CACHE_DIR``) survives restarts; it is written atomically and is keyed by a hash of the CMS
base URL, so switching CMS never serves another CMS's data.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("pmij_mcp.session_cache")

Fetch = Callable[[], Awaitable[tuple[list[dict[str, Any]], bool]]]


@dataclass
class Entry:
    rows: list[dict[str, Any]]
    is_mock: bool
    fetched_at: float  # epoch seconds

    def info(self, status: str) -> dict[str, Any]:
        return {"status": status, "fetched_at": datetime.fromtimestamp(self.fetched_at, UTC).isoformat(),
                "age_seconds": round(max(0.0, time.time() - self.fetched_at), 1)}


class SessionCache:
    def __init__(self, *, ttl: float | None = None, max_stale: float | None = None, fallback_max_age: float | None = None,
                 directory: str | None = None) -> None:
        env = os.environ.get
        self.ttl = float(env("SESSIONS_CACHE_SECONDS", "600")) if ttl is None else ttl
        self.max_stale = float(env("SESSIONS_CACHE_MAX_STALE_SECONDS", "3600")) if max_stale is None else max_stale
        self.fallback_max_age = (float(env("SESSIONS_CACHE_FALLBACK_SECONDS", "86400"))
                                 if fallback_max_age is None else fallback_max_age)
        self.directory = (env("SESSIONS_CACHE_DIR", "") if directory is None else directory) or None
        self._mem: dict[str, Entry] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self.fetches = 0  # CMS calls made (for tests and metrics)

    @staticmethod
    def _digest(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()[:24]

    def _path(self, key: str) -> Path | None:
        return Path(self.directory) / f"sessions-{self._digest(key)}.json.gz" if self.directory else None

    def _load(self, key: str) -> Entry | None:
        path = self._path(key)
        if path is None or not path.is_file():
            return None
        try:
            with gzip.open(path, "rt", encoding="utf-8") as fh:
                doc = json.load(fh)
            if doc.get("key") != self._digest(key):
                return None
            entry = Entry(rows=list(doc["rows"]), is_mock=bool(doc.get("is_mock")), fetched_at=float(doc["fetched_at"]))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning(json.dumps({"event": "session_cache_load_failed", "error": type(exc).__name__}))
            return None
        self._mem[key] = entry
        return entry

    def _save(self, key: str, entry: Entry) -> None:
        path = self._path(key)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".tmp{os.getpid()}")
            with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as fh:
                json.dump({"key": self._digest(key), "fetched_at": entry.fetched_at, "is_mock": entry.is_mock,
                           "rows": entry.rows}, fh, separators=(",", ":"))
            os.replace(tmp, path)  # atomic: readers never see a partial file
        except OSError as exc:
            log.warning(json.dumps({"event": "session_cache_save_failed", "error": type(exc).__name__}))

    def _lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    async def _refresh(self, key: str, fetch: Fetch, *, newer_than: float) -> Entry:
        """Single-flight: concurrent callers wait for one CMS call and share its result."""
        async with self._lock(key):
            current = self._mem.get(key)
            if current is not None and current.fetched_at > newer_than:
                return current  # refreshed by someone else while we waited
            started = time.perf_counter()
            rows, is_mock = await fetch()
            self.fetches += 1
            entry = Entry(rows=rows, is_mock=is_mock, fetched_at=time.time())
            self._mem[key] = entry
            await asyncio.to_thread(self._save, key, entry)
            log.info(json.dumps({"event": "session_cache_refreshed", "rows": len(rows),
                                 "seconds": round(time.perf_counter() - started, 2)}))
            return entry

    def _refresh_in_background(self, key: str, fetch: Fetch, newer_than: float) -> None:
        task = self._tasks.get(key)
        if task is not None and not task.done():
            return

        async def run() -> None:
            try:
                await self._refresh(key, fetch, newer_than=newer_than)
            except Exception as exc:  # keep serving the cached copy
                log.warning(json.dumps({"event": "session_cache_background_refresh_failed", "error": type(exc).__name__}))

        self._tasks[key] = asyncio.create_task(run())

    async def get(self, key: str, fetch: Fetch) -> tuple[Entry, dict[str, Any]]:
        entry = self._mem.get(key) or await asyncio.to_thread(self._load, key)
        now = time.time()
        if entry is not None:
            age = now - entry.fetched_at
            if age < self.ttl:
                return entry, entry.info("fresh")
            if age < self.max_stale:
                self._refresh_in_background(key, fetch, entry.fetched_at)
                return entry, entry.info("stale_revalidating")
        try:
            fresh = await self._refresh(key, fetch, newer_than=entry.fetched_at if entry else 0.0)
            return fresh, fresh.info("refreshed")
        except Exception:
            if entry is not None and now - entry.fetched_at < self.fallback_max_age:
                log.warning(json.dumps({"event": "session_cache_stale_fallback"}))
                return entry, entry.info("stale_fallback")
            raise

    def clear(self) -> None:
        self._mem.clear()
        for task in self._tasks.values():
            task.cancel()
        self._tasks.clear()
