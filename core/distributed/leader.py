"""Leader election helper."""

from __future__ import annotations

from core.distributed.kv import AsyncKvStore


class MemoryLeaderElector:
    async def is_leader(self) -> bool:
        return True


class LeaderElector:
    def __init__(
        self,
        *,
        store: AsyncKvStore,
        key: str,
        instance_id: str,
        ttl_seconds: int = 30,
    ) -> None:
        self._store = store
        self._key = key
        self._instance_id = instance_id
        self._ttl = ttl_seconds

    async def is_leader(self) -> bool:
        current = await self._store.get(self._key)
        if current == self._instance_id:
            await self._store.expire(self._key, self._ttl)
            return True
        return await self._store.set_nx(self._key, self._instance_id, ex=self._ttl)
