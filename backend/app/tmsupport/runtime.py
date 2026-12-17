# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/runtime.py)
#   Purpose   : Background runtime inside the api process: syncs configured admins, then (as the
#               single leader, Redis lock) long-polls Telegram and delivers the notification outbox.
#   Data flow : DF-10
#   Input     : settings (TMSUPPORT_*), Redis
#   Output    : running poller/outbox tasks
#   Used by   : main.py lifespan
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Only one process may call Telegram getUpdates per bot token (a second poller gets HTTP 409), so the
poller and the outbox run in whichever api process holds the ``tmsupport:leader`` lock."""

from __future__ import annotations

import asyncio
import contextlib
import secrets

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.logging import get_logger
from app.core.redis import get_redis
from app.tmsupport.delivery import drain_background, get_channels, outbox_loop
from app.tmsupport.store import sync_configured_admins
from app.tmsupport.telegram import poll_forever

log = get_logger(__name__)
LEADER_KEY = "tmsupport:leader"
LEASE_SECONDS = 60


class Runtime:
    def __init__(self) -> None:
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._me = secrets.token_hex(8)

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        with contextlib.suppress(Exception):
            await asyncio.wait_for(drain_background(), timeout=20)
        with contextlib.suppress(Exception):
            redis = get_redis()
            if await redis.get(LEADER_KEY) == self._me:
                await redis.delete(LEADER_KEY)

    async def _lead(self) -> bool:
        try:
            redis = get_redis()
            if await redis.set(LEADER_KEY, self._me, nx=True, ex=LEASE_SECONDS):
                return True
            if await redis.get(LEADER_KEY) == self._me:
                await redis.expire(LEADER_KEY, LEASE_SECONDS)
                return True
            return False
        except Exception as exc:
            log.warning("tmsupport_leader_lock_unavailable", error=str(exc)[:200])
            return False

    async def _run(self) -> None:
        try:
            async with session_scope() as db:
                await sync_configured_admins(db)
        except Exception:
            log.exception("tmsupport_admin_sync_failed")
        while not self._stop.is_set():
            if not await self._lead():
                await self._wait(15)
                continue
            log.info("tmsupport_runtime_leader")
            workers = [asyncio.create_task(outbox_loop(self._stop))]
            telegram = get_channels().telegram
            if telegram is not None:
                workers.append(asyncio.create_task(poll_forever(telegram, self._stop)))
            try:
                while not self._stop.is_set() and await self._lead():
                    await self._wait(LEASE_SECONDS / 3)
            finally:
                for w in workers:
                    w.cancel()
                await asyncio.gather(*workers, return_exceptions=True)

    async def _wait(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)


_runtime: Runtime | None = None


async def start_runtime() -> None:
    global _runtime
    s = get_settings()
    if not s.tmsupport_enabled or s.environment == "test" or _runtime is not None:
        return
    _runtime = Runtime()
    _runtime.start()
    log.info("tmsupport_runtime_started", telegram=bool(s.tmsupport_telegram_bot_token),
             line=bool(s.tmsupport_line_channel_access_token))


async def stop_runtime() -> None:
    global _runtime
    if _runtime is not None:
        await _runtime.stop()
        _runtime = None
