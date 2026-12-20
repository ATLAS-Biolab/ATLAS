"""In-memory verification code store for tests and single-instance dev."""

from __future__ import annotations

import time

# 同一 key 连续 verify 失败达到上限即作废该码，防爆破
_MAX_VERIFY_FAILURES = 5


class InMemoryVerificationCodeStore:
    def __init__(self) -> None:
        self._entries: dict[str, tuple[str, float]] = {}
        self._failures: dict[str, int] = {}

    async def put(self, *, key: str, code: str, ttl_seconds: int) -> None:
        self._entries[key] = (code, time.monotonic() + ttl_seconds)
        self._failures.pop(key, None)

    async def verify(self, *, key: str, code: str) -> bool:
        entry = self._entries.get(key)
        if entry is None:
            return False
        stored_code, expires_at = entry
        if time.monotonic() > expires_at:
            self._invalidate(key)
            return False
        if stored_code != code:
            failures = self._failures.get(key, 0) + 1
            if failures >= _MAX_VERIFY_FAILURES:
                self._invalidate(key)
            else:
                self._failures[key] = failures
            return False
        self._invalidate(key)
        return True

    def _invalidate(self, key: str) -> None:
        self._entries.pop(key, None)
        self._failures.pop(key, None)
