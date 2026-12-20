"""Distributed integer counter."""

from __future__ import annotations

from core.distributed.kv import AsyncKvStore


class MemoryCounter:
    def __init__(self) -> None:
        self._value = 0

    async def incr(self, amount: int = 1, *, ttl_seconds: int | None = None) -> int:
        del ttl_seconds
        self._value += amount
        return self._value

    async def decr(self, amount: int = 1) -> int:
        self._value -= amount
        return self._value

    async def get(self) -> int:
        return self._value


class DistributedCounter:
    def __init__(self, *, store: AsyncKvStore, key: str) -> None:
        self._store = store
        self._key = key

    async def incr(self, amount: int = 1, *, ttl_seconds: int | None = None) -> int:
        if ttl_seconds is None:
            return await self._store.incrby(self._key, amount)
        ttl = max(1, int(ttl_seconds))
        try:
            return await self._store.incrby(self._key, amount, ttl_seconds=ttl)
        except TypeError:
            value = await self._store.incrby(self._key, amount)
            if value == amount:
                await self._store.expire(self._key, ttl)
            return value

    async def decr(self, amount: int = 1) -> int:
        return await self._store.decrby(self._key, amount)

    async def get(self) -> int:
        raw = await self._store.get(self._key)
        return int(raw or 0)
