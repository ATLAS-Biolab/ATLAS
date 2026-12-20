"""Distributed lock, claim, leader, and counter coordinator."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import uuid4

from core.config.models import RedisConfig
from core.distributed.counter import DistributedCounter, MemoryCounter
from core.distributed.kv import AsyncKvStore
from core.distributed.leader import LeaderElector, MemoryLeaderElector
from core.distributed.redis_store import RedisKvStore
from core.monitoring import get_logger

logger = get_logger(__name__)

_RELEASE_LOCK_SCRIPT = """
if redis.call("get", KEYS[1]) == ARGV[1] then
  return redis.call("del", KEYS[1])
else
  return 0
end
"""


class DistributedLockError(RuntimeError):
    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(f"failed to acquire distributed lock: {key}")


@dataclass
class _MemoryClaim:
    expires_at: float


@dataclass
class DistributedCoordinator:
    mode: Literal["memory", "redis"]
    instance_id: str
    single_instance: bool = True
    _store: AsyncKvStore | None = None
    _redis_client: Any | None = None
    redis_url: str | None = None
    redis_config: RedisConfig | None = None
    _locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    _claims: dict[str, _MemoryClaim] = field(default_factory=dict)
    _counters: dict[str, MemoryCounter] = field(default_factory=dict)
    _prefix: str = "atlas"

    @classmethod
    def memory(
        cls,
        *,
        instance_id: str | None = None,
        single_instance: bool = True,
    ) -> DistributedCoordinator:
        return cls(
            mode="memory",
            instance_id=instance_id or uuid4().hex[:12],
            single_instance=single_instance,
        )

    @classmethod
    def redis(
        cls,
        *,
        client: Any,
        instance_id: str | None = None,
        redis_url: str | None = None,
        redis_config: RedisConfig | None = None,
        single_instance: bool = True,
    ) -> DistributedCoordinator:
        return cls(
            mode="redis",
            instance_id=instance_id or uuid4().hex[:12],
            single_instance=single_instance,
            _store=RedisKvStore(client),
            _redis_client=client,
            redis_url=redis_url,
            redis_config=redis_config,
        )

    @property
    def is_single_instance(self) -> bool:
        """Whether this deployment runs as a single API instance (decoupled from Redis mode)."""
        return self.single_instance

    @asynccontextmanager
    async def lock(self, key: str, ttl: float = 60.0) -> AsyncIterator[None]:
        namespaced = self._namespaced(f"lock:{key}")
        if self.mode == "memory":
            lock = self._locks.setdefault(namespaced, asyncio.Lock())
            if lock.locked():
                raise DistributedLockError(key)
            await lock.acquire()
            try:
                yield
            finally:
                lock.release()
            return

        assert self._store is not None and self._redis_client is not None
        token = uuid4().hex
        acquired = await self._store.set_nx(namespaced, token, ex=max(1, int(ttl)))
        if not acquired:
            raise DistributedLockError(key)
        try:
            yield
        finally:
            try:
                await self._redis_client.eval(_RELEASE_LOCK_SCRIPT, 1, namespaced, token)
            except Exception as exc:  # noqa: BLE001 — TTL guarantees eventual lock release
                logger.warning("failed to release distributed lock %s: %s", key, exc)

    async def once_claim(self, key: str, ttl: float = 300.0) -> bool:
        namespaced = self._namespaced(f"claim:{key}")
        if self.mode == "memory":
            now = time.monotonic()
            record = self._claims.get(namespaced)
            if record is not None and record.expires_at > now:
                return False
            self._claims[namespaced] = _MemoryClaim(expires_at=now + ttl)
            return True

        assert self._store is not None
        return await self._store.set_nx(namespaced, self.instance_id, ex=max(1, int(ttl)))

    def leader(self, name: str) -> LeaderElector | MemoryLeaderElector:
        if self.mode == "memory":
            return MemoryLeaderElector()
        assert self._store is not None
        return LeaderElector(
            store=self._store,
            key=self._namespaced(f"leader:{name}"),
            instance_id=self.instance_id,
        )

    def counter(self, name: str) -> DistributedCounter | MemoryCounter:
        if self.mode == "memory":
            return self._counters.setdefault(name, MemoryCounter())
        assert self._store is not None
        return DistributedCounter(store=self._store, key=self._namespaced(f"counter:{name}"))

    async def close(self) -> None:
        if self._redis_client is not None:
            await self._redis_client.aclose()

    @property
    def redis_client(self) -> Any | None:
        return self._redis_client

    @property
    def kv_store(self) -> AsyncKvStore | None:
        return self._store

    def namespaced(self, key: str) -> str:
        return self._namespaced(key)

    def _namespaced(self, key: str) -> str:
        return f"{self._prefix}:{key}"


def build_redis_client(
    url: str,
    *,
    socket_timeout: float,
    socket_connect_timeout: float,
    max_connections: int,
    retry_attempts: int,
    decode_responses: bool = True,
) -> Any:
    """Construct an async Redis client with bounded pool + transient retry.

    Centralizes redis-py wiring so the shared command pool and the dedicated
    WS fan-out pool share identical retry/health-check semantics. Timeouts
    prevent a stuck Redis from freezing the uvicorn event loop; the retry
    absorbs transient ConnectionError/TimeoutError (e.g. a momentary socket
    write stall) instead of surfacing them to callers.
    """
    from redis.asyncio import Redis
    from redis.asyncio.retry import Retry
    from redis.backoff import ExponentialBackoff

    retry = Retry(ExponentialBackoff(cap=0.5, base=0.05), max(0, retry_attempts))
    return Redis.from_url(
        url,
        decode_responses=decode_responses,
        socket_connect_timeout=socket_connect_timeout,
        socket_timeout=socket_timeout,
        health_check_interval=30,
        max_connections=max_connections,
        retry=retry,
        retry_on_timeout=True,
    )


async def build_distributed_coordinator(
    config: RedisConfig,
    *,
    instance_id: str | None = None,
    single_instance: bool = True,
) -> DistributedCoordinator:
    resolved_id = instance_id or uuid4().hex[:12]
    if not config.enabled:
        return DistributedCoordinator.memory(
            instance_id=resolved_id,
            single_instance=single_instance,
        )

    try:
        client = build_redis_client(
            config.url,
            socket_timeout=config.socket_timeout,
            socket_connect_timeout=config.socket_connect_timeout,
            max_connections=config.max_connections,
            retry_attempts=config.retry_attempts,
        )
        await client.ping()
        logger.info("distributed.redis.connected", url=_redacted_url(config.url))
        return DistributedCoordinator.redis(
            client=client,
            instance_id=resolved_id,
            redis_url=config.url,
            redis_config=config,
            single_instance=single_instance,
        )
    except Exception as exc:
        logger.warning(
            "distributed.redis.degraded_to_memory",
            url=_redacted_url(config.url),
            single_instance=single_instance,
            error=str(exc),
        )
        return DistributedCoordinator.memory(
            instance_id=resolved_id,
            single_instance=single_instance,
        )


def _redacted_url(url: str) -> str:
    """去掉 userinfo 里的密码——连接日志会进日志聚合，不能带凭证。"""
    scheme, sep, rest = url.partition("://")
    if not sep or "@" not in rest:
        return url
    userinfo, _, host = rest.rpartition("@")
    user, has_password, _ = userinfo.partition(":")
    masked = f"{user}:***" if has_password else user
    return f"{scheme}://{masked}@{host}"
