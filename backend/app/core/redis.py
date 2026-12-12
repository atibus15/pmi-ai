# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/core/redis.py)
#   Purpose   : Shared async Redis client (rate limits, chat cancellation flags and owners).
#   Data flow : DF-2, DF-9
#   Input     : REDIS_URL
#   Output    : Redis connection
#   Used by   : security/ratelimit.py, services/chat.py, health
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

from redis.asyncio import Redis

from app.core.config import get_settings

_redis: Redis | None = None


def get_redis() -> Redis:
    global _redis
    if _redis is None:
        _redis = Redis.from_url(get_settings().redis_url, decode_responses=True)
    return _redis


async def close_redis() -> None:
    global _redis
    if _redis is not None:
        await _redis.aclose()  # type: ignore[attr-defined]
    _redis = None
