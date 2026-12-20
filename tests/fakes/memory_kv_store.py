"""In-memory AsyncKvStore for distributed redis-mode tests."""

from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass
class _Entry:
    value: str
    expires_at: float | None


class InMemoryKvStore:
    def __init__(self) -> None:
        self._entries: dict[str, _Entry] = {}

    def _purge_expired(self, key: str) -> None:
        entry = self._entries.get(key)
        if entry is None:
            return
        if entry.expires_at is not None and entry.expires_at <= time.monotonic():
            del self._entries[key]

    async def set_nx(self, key: str, value: str, *, ex: int) -> bool:
        self._purge_expired(key)
        if key in self._entries:
            return False
        self._entries[key] = _Entry(value=value, expires_at=time.monotonic() + ex)
        return True

    async def get(self, key: str) -> str | None:
        self._purge_expired(key)
        entry = self._entries.get(key)
        return None if entry is None else entry.value

    async def set(self, key: str, value: str, *, ex: int | None = None) -> None:
        expires_at = None if ex is None else time.monotonic() + ex
        self._entries[key] = _Entry(value=value, expires_at=expires_at)

    async def delete(self, key: str) -> int:
        if key in self._entries:
            del self._entries[key]
            return 1
        return 0

    async def incrby(self, key: str, amount: int = 1, *, ttl_seconds: int | None = None) -> int:
        self._purge_expired(key)
        entry = self._entries.get(key)
        current = int(entry.value) if entry is not None else 0
        current += amount
        expires_at = entry.expires_at if entry else None
        if ttl_seconds is not None and expires_at is None:
            expires_at = time.monotonic() + max(1, int(ttl_seconds))
        self._entries[key] = _Entry(value=str(current), expires_at=expires_at)
        return current

    async def decrby(self, key: str, amount: int = 1) -> int:
        return await self.incrby(key, -amount)

    async def expire(self, key: str, seconds: int) -> bool:
        entry = self._entries.get(key)
        if entry is None:
            return False
        entry.expires_at = time.monotonic() + seconds
        return True
