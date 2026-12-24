"""Sliding-window rate limiting.

In-memory by default (correct for a single API process and for tests). Set
``KOSHAI_REDIS_URL`` to share limits across processes; the Redis variant uses a sorted
set per key and one atomic pipeline per check.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from typing import Protocol


class RateLimiter(Protocol):
    async def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """Record one hit. Returns (allowed, retry_after_seconds)."""
        ...


class MemoryRateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()
        self._last_sweep = time.monotonic()

    async def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        async with self._lock:
            bucket = self._hits[key]
            cutoff = now - window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                return False, max(1, int(bucket[0] + window_seconds - now) + 1)
            bucket.append(now)
            if now - self._last_sweep > 300:
                self._sweep(now)
            return True, 0

    def _sweep(self, now: float) -> None:
        self._last_sweep = now
        for key in [k for k, v in self._hits.items() if not v or v[-1] < now - 3600]:
            del self._hits[key]

    def reset(self) -> None:
        self._hits.clear()


class RedisRateLimiter:
    def __init__(self, url: str) -> None:
        import redis.asyncio as redis  # optional dependency: pip install koshai-api[redis]

        self._redis = redis.from_url(url, decode_responses=True)

    async def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.time()
        name = f"rl:{key}"
        member = f"{now:.6f}:{id(object())}"
        pipe = self._redis.pipeline(transaction=True)
        pipe.zremrangebyscore(name, 0, now - window_seconds)
        pipe.zadd(name, {member: now})
        pipe.zcard(name)
        pipe.zrange(name, 0, 0, withscores=True)
        pipe.expire(name, window_seconds + 1)
        _, _, count, oldest, _ = await pipe.execute()
        if count > limit:
            await self._redis.zrem(name, member)
            first = oldest[0][1] if oldest else now
            return False, max(1, int(first + window_seconds - now) + 1)
        return True, 0


def build_rate_limiter(redis_url: str | None) -> RateLimiter:
    return RedisRateLimiter(redis_url) if redis_url else MemoryRateLimiter()
