"""熔断状态的跨实例共享。

## 为什么不把 Redis 读写放进决策路径

``ModelRouter.resolve()`` 是同步方法，被 QuerySession、Compactor、REST 路由多处调用；
改成 async 会波及整条编排链。所以这里用「本地决策 + 后台收敛」：

- 本地内存熔断器照旧同步决策，请求路径零额外延迟；
- 后台 worker 每 tick 把 ``local_open_keys()`` 推到 Redis，再把其他实例熔断的键
  通过 ``set_remote_blocked()`` 灌回本地快照。

传播延迟约 1~2 个 tick（默认 1s），相对 45s 冷却窗口可忽略；换来的是一个实例踩到
的故障立刻让全部实例受益，不必每个实例各自付一遍学习代价。

## 为什么每 tick 推全量而不是推跃迁事件

ZADD 幂等：丢一个 tick 下一个自动补上，不需要重传队列，也不会因为 Redis 抖动漏掉
一次 open。成员写成 ``<circuit_key>|<instance_id>``，让每个实例只增删自己的成员——
否则 A 恢复时的 ZREM 会把仍然认为该模型有故障的 B 一起解除。

## 失败语义

Redis 不可用时只记日志，本地熔断照常工作，退化成改造前的按实例行为。绝不让 Redis
慢查询卡住对话（fail-open）。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any, Protocol

from core.llm.circuit import ModelCircuitBreaker
from core.monitoring import get_logger

logger = get_logger(__name__)

# 成员分隔符。circuit_key 形如 ``model_id@user:42``，instance_id 是 hex，
# 两侧都不含 "|"，因此 rsplit 一定切在正确位置。
_MEMBER_SEP = "|"


class CircuitStateSync(Protocol):
    async def publish(self, open_keys: Mapping[str, float]) -> None:
        """声明「本实例当前认为这些键熔断中」，值为剩余冷却秒数。"""
        ...

    async def fetch_open_keys(self) -> frozenset[str]:
        """所有实例（含自己）当前熔断中的键。"""
        ...


class RedisCircuitStateSync:
    """基于 Redis zset 的实现：score 是绝对到期时间，天然自带过期语义。

    用绝对到期时间而不是 TTL，是因为一个 zset 里装着所有键；成员级过期只能靠
    score 比较。代价是依赖各实例的墙钟大致同步（NTP 足够，窗口是几十秒级）。
    """

    def __init__(self, client: Any, *, key: str, instance_id: str) -> None:
        self._client = client
        self._key = key
        self._instance_id = instance_id
        self._published: set[str] = set()

    async def publish(self, open_keys: Mapping[str, float]) -> None:
        now = time.time()
        want = {self._member(key): now + max(0.0, ttl) for key, ttl in open_keys.items()}
        stale = self._published - set(want)
        pipe = self._client.pipeline()
        if stale:
            pipe.zrem(self._key, *stale)
        if want:
            pipe.zadd(self._key, want)
        # 顺手清掉已过期成员，包括退出的实例遗留的，避免 zset 无界增长。
        pipe.zremrangebyscore(self._key, "-inf", now)
        await pipe.execute()
        self._published = set(want)

    async def fetch_open_keys(self) -> frozenset[str]:
        members = await self._client.zrangebyscore(self._key, time.time(), "+inf")
        return frozenset(_circuit_key_of(member) for member in members)

    def _member(self, circuit_key: str) -> str:
        return f"{circuit_key}{_MEMBER_SEP}{self._instance_id}"


def _circuit_key_of(member: Any) -> str:
    text = member.decode() if isinstance(member, bytes) else str(member)
    return text.rsplit(_MEMBER_SEP, 1)[0]


class CircuitSyncWorker:
    """把本地熔断状态与共享存储双向收敛的后台循环。"""

    def __init__(
        self,
        *,
        breaker: ModelCircuitBreaker,
        sync: CircuitStateSync,
        interval_seconds: float = 1.0,
    ) -> None:
        self._breaker = breaker
        self._sync = sync
        self._interval = max(0.05, interval_seconds)
        self._consecutive_failures = 0

    async def tick(self) -> None:
        await self._sync.publish(self._breaker.local_open_keys())
        self._breaker.set_remote_blocked(await self._sync.fetch_open_keys())

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
                self._consecutive_failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._on_failure(exc)
            await asyncio.sleep(self._interval)

    def _on_failure(self, exc: Exception) -> None:
        """Redis 抖动不该刷屏：首次失败必报，之后按分钟量级降频。"""
        self._consecutive_failures += 1
        every = max(1, int(60.0 / self._interval))
        if self._consecutive_failures == 1 or self._consecutive_failures % every == 0:
            logger.warning(
                "llm.circuit.sync_failed",
                consecutive_failures=self._consecutive_failures,
                error=str(exc),
            )
