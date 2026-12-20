"""Fake redis pub/sub for distributed fan-out tests."""

from __future__ import annotations

import asyncio
from collections import defaultdict

from tests.fakes.memory_kv_store import InMemoryKvStore


class FakePubSub:
    def __init__(self, client: FakeRedisClient) -> None:
        self._client = client
        self._queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self._channels: set[str] = set()

    async def subscribe(self, *channels: str) -> None:
        for channel in channels:
            self._channels.add(channel)
            self._client._register_subscriber(channel, self._queue)

    async def unsubscribe(self, *channels: str) -> None:
        for channel in channels:
            self._channels.discard(channel)
            self._client._unregister_subscriber(channel, self._queue)

    async def close(self) -> None:
        await self._queue.put(None)

    async def get_message(self, *, ignore_subscribe_messages: bool = True, timeout: float = 1.0):
        del ignore_subscribe_messages
        try:
            return await asyncio.wait_for(self._queue.get(), timeout=timeout)
        except TimeoutError:
            return None


class FakeRedisClient:
    def __init__(self, store: InMemoryKvStore | None = None) -> None:
        self.store = store or InMemoryKvStore()
        self._subscribers: dict[str, list[asyncio.Queue[dict | None]]] = defaultdict(list)

    async def ping(self) -> bool:
        return True

    async def set(
        self, key: str, value: str, *, nx: bool = False, ex: int | None = None
    ) -> bool | None:
        if nx:
            if ex is None:
                raise ValueError("ex required for nx set in fake redis")
            return await self.store.set_nx(key, value, ex=ex)
        await self.store.set(key, value, ex=ex)
        return True

    async def get(self, key: str) -> str | None:
        return await self.store.get(key)

    async def delete(self, key: str) -> int:
        return await self.store.delete(key)

    async def incrby(self, key: str, amount: int) -> int:
        return await self.store.incrby(key, amount)

    async def decrby(self, key: str, amount: int) -> int:
        return await self.store.decrby(key, amount)

    async def expire(self, key: str, seconds: int) -> bool:
        return await self.store.expire(key, seconds)

    async def eval(self, script: str, _numkeys: int, key: str, *args: object) -> int:
        if "INCRBY" in script and len(args) >= 2:
            return await self.store.incrby(key, int(args[0]), ttl_seconds=int(args[1]))
        token = str(args[0]) if args else ""
        current = await self.store.get(key)
        if current == token:
            return await self.store.delete(key)
        return 0

    def pubsub(self) -> FakePubSub:
        return FakePubSub(self)

    async def publish(self, channel: str, message: str) -> int:
        payload = {"type": "message", "data": message}
        receivers = 0
        for queue in self._subscribers.get(channel, []):
            await queue.put(payload)
            receivers += 1
        return receivers

    def _register_subscriber(self, channel: str, queue: asyncio.Queue[dict | None]) -> None:
        self._subscribers[channel].append(queue)

    def _unregister_subscriber(self, channel: str, queue: asyncio.Queue[dict | None]) -> None:
        subscribers = self._subscribers.get(channel, [])
        if queue in subscribers:
            subscribers.remove(queue)

    async def aclose(self) -> None:
        return None
