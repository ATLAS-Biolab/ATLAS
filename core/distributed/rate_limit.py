"""Distributed fixed-window rate limiter."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from core.distributed.coordinator import DistributedCoordinator


class DistributedRateLimiter:
    _PRUNE_THRESHOLD = 4096
    _MAX_BUCKETS = 8192

    def __init__(
        self,
        coordinator: DistributedCoordinator,
        *,
        max_requests: int = 600,
        window_seconds: float = 60.0,
    ) -> None:
        self._coordinator = coordinator
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._memory_hits: dict[str, list[float]] = {}
        self._last_prune: float = 0.0

    async def allow(self, key: str) -> bool:
        if self._coordinator.mode == "memory":
            return self._allow_memory(key)
        return await self._allow_redis(key)

    def _allow_memory(self, key: str) -> bool:
        now = time.monotonic()
        if len(self._memory_hits) > self._PRUNE_THRESHOLD and (
            now - self._last_prune >= self._window_seconds / 2.0
        ):
            self._last_prune = now
            stale = [
                bucket
                for bucket, stamps in self._memory_hits.items()
                if not stamps or now - stamps[-1] >= self._window_seconds
            ]
            for bucket in stale:
                self._memory_hits.pop(bucket, None)
        existing = self._memory_hits.pop(key, None) or []
        window = [stamp for stamp in existing if now - stamp < self._window_seconds]
        if len(window) >= self._max_requests:
            self._memory_hits[key] = window
            return False
        window.append(now)
        self._memory_hits[key] = window
        if len(self._memory_hits) > self._MAX_BUCKETS:
            oldest = next(iter(self._memory_hits))
            if oldest != key:
                self._memory_hits.pop(oldest, None)
        return True

    async def _allow_redis(self, key: str) -> bool:
        try:
            window_id = int(time.time() // self._window_seconds)
            counter = self._coordinator.counter(f"ratelimit:{key}:{window_id}")
            ttl = max(2, int(self._window_seconds * 2))
            current = await counter.incr(ttl_seconds=ttl)
            return current <= self._max_requests
        except Exception:
            # Fail open: never freeze HTTP because Redis is slow/deadlocked.
            return True


def build_rate_limiter(
    coordinator: DistributedCoordinator,
    *,
    max_requests: int = 600,
    window_seconds: float = 60.0,
) -> DistributedRateLimiter:
    return DistributedRateLimiter(
        coordinator,
        max_requests=max_requests,
        window_seconds=window_seconds,
    )


RateLimitCheck = Callable[[str], Awaitable[bool]]
