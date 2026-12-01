"""Fixed-window rate limiting backed by Redis (falls back to in-memory if Redis is unavailable)."""

from __future__ import annotations

import time
from collections import defaultdict

from app.core.errors import RateLimitedError
from app.core.logging import get_logger
from app.core.redis import get_redis

log = get_logger(__name__)
_memory: dict[str, tuple[int, int]] = defaultdict(lambda: (0, 0))


async def check_rate_limit(key: str, limit: int, window_seconds: int = 60) -> None:
    if limit <= 0:
        return
    window = int(time.time() // window_seconds)
    redis_key = f"rl:{key}:{window}"
    try:
        redis = get_redis()
        count = await redis.incr(redis_key)
        if count == 1:
            await redis.expire(redis_key, window_seconds + 1)
    except Exception as exc:  # degrade gracefully
        log.warning("rate_limit_redis_unavailable", error=str(exc))
        w, c = _memory[key]
        count = c + 1 if w == window else 1
        _memory[key] = (window, count)
    if count > limit:
        raise RateLimitedError("Too many requests, please slow down")
