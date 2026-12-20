"""Redis-backed AsyncKvStore adapter."""

from __future__ import annotations

from typing import Any

_INCRBY_WITH_TTL_LUA = """
local v = redis.call("INCRBY", KEYS[1], ARGV[1])
if redis.call("TTL", KEYS[1]) < 0 then
    redis.call("EXPIRE", KEYS[1], ARGV[2])
end
return v
"""


class RedisKvStore:
    def __init__(self, client: Any) -> None:
        self._client = client

    async def set_nx(self, key: str, value: str, *, ex: int) -> bool:
        return bool(await self._client.set(key, value, nx=True, ex=ex))

    async def get(self, key: str) -> str | None:
        raw = await self._client.get(key)
        if raw is None:
            return None
        if isinstance(raw, bytes):
            return raw.decode()
        return str(raw)

    async def set(self, key: str, value: str, *, ex: int | None = None) -> None:
        await self._client.set(key, value, ex=ex)

    async def delete(self, key: str) -> int:
        return int(await self._client.delete(key))

    async def incrby(self, key: str, amount: int = 1, *, ttl_seconds: int | None = None) -> int:
        if ttl_seconds is not None:
            ttl = max(1, int(ttl_seconds))
            if hasattr(self._client, "eval"):
                return int(await self._client.eval(_INCRBY_WITH_TTL_LUA, 1, key, amount, ttl))
            value = int(await self._client.incrby(key, amount))
            if value == amount:
                await self._client.expire(key, ttl)
            return value
        return int(await self._client.incrby(key, amount))

    async def decrby(self, key: str, amount: int = 1) -> int:
        return int(await self._client.decrby(key, amount))

    async def expire(self, key: str, seconds: int) -> bool:
        return bool(await self._client.expire(key, seconds))

    async def sadd(self, key: str, *values: str) -> int:
        if not values:
            return 0
        return int(await self._client.sadd(key, *values))

    async def srem(self, key: str, *values: str) -> int:
        if not values:
            return 0
        return int(await self._client.srem(key, *values))

    async def smembers(self, key: str) -> set[str]:
        raw = await self._client.smembers(key)
        return {item.decode() if isinstance(item, bytes) else str(item) for item in raw or ()}
