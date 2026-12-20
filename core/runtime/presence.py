"""Cross-instance runtime presence for in-flight agent runs.

Each API instance periodically publishes a snapshot of what it is running to a
short-TTL key and registers itself in a set, so any instance can answer "how
many runs / users are active platform-wide" by reading the union. An instance
that dies simply stops refreshing and drops out of the aggregate.

Redis is optional. Without it (``kv=None``) the aggregate covers this process
only and is reported with ``degraded=True`` — a smaller number is never passed
off as the platform total.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from core.distributed.kv import AsyncKvStore
from core.monitoring import get_logger

logger = get_logger(__name__)

_DEFAULT_PREFIX = "atlas:runtime"


@dataclass(frozen=True)
class RunningRun:
    """One in-flight agent run as seen by the instance that owns its task."""

    run_id: str
    session_id: str
    user_id: str
    project_id: str | None = None
    phase: str = "running"
    iteration: int = 0
    started_at: str = ""
    instance_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "user_id": self.user_id,
            "project_id": self.project_id,
            "phase": self.phase,
            "iteration": self.iteration,
            "started_at": self.started_at,
            "instance_id": self.instance_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, instance_id: str = "") -> RunningRun:
        return cls(
            run_id=str(data.get("run_id") or ""),
            session_id=str(data.get("session_id") or ""),
            user_id=str(data.get("user_id") or ""),
            project_id=data.get("project_id") or None,
            phase=str(data.get("phase") or "running"),
            iteration=int(data.get("iteration") or 0),
            started_at=str(data.get("started_at") or ""),
            instance_id=str(data.get("instance_id") or instance_id),
        )

    def elapsed_seconds(self) -> float:
        try:
            started = datetime.fromisoformat(self.started_at)
        except (TypeError, ValueError):
            return 0.0
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        return max(0.0, (datetime.now(UTC) - started).total_seconds())


@dataclass(frozen=True)
class InstanceSnapshot:
    instance_id: str
    published_at: str = ""
    ws_connections: int = 0
    runs: tuple[RunningRun, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "published_at": self.published_at,
            "ws_connections": self.ws_connections,
            "runs": [run.to_dict() for run in self.runs],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InstanceSnapshot:
        instance_id = str(data.get("instance_id") or "")
        raw_runs = data.get("runs")
        runs = tuple(
            RunningRun.from_dict(item, instance_id=instance_id)
            for item in (raw_runs if isinstance(raw_runs, list) else [])
            if isinstance(item, dict)
        )
        return cls(
            instance_id=instance_id,
            published_at=str(data.get("published_at") or ""),
            ws_connections=int(data.get("ws_connections") or 0),
            runs=runs,
        )

    def active_user_count(self) -> int:
        return len({run.user_id for run in self.runs if run.user_id})


@dataclass(frozen=True)
class PresenceAggregate:
    instances: tuple[InstanceSnapshot, ...] = ()
    # True when cross-instance aggregation was unavailable (no Redis, or Redis
    # errored): the counts below cover this instance only.
    degraded: bool = False

    @property
    def runs(self) -> tuple[RunningRun, ...]:
        return tuple(run for snapshot in self.instances for run in snapshot.runs)

    @property
    def active_queries(self) -> int:
        return len(self.runs)

    @property
    def active_users(self) -> int:
        return len({run.user_id for run in self.runs if run.user_id})

    @property
    def ws_connections(self) -> int:
        return sum(snapshot.ws_connections for snapshot in self.instances)

    def longest_running_seconds(self) -> float:
        return max((run.elapsed_seconds() for run in self.runs), default=0.0)


@dataclass
class RuntimePresence:
    instance_id: str
    kv: AsyncKvStore | None = None
    ttl_seconds: int = 15
    prefix: str = _DEFAULT_PREFIX
    _local: InstanceSnapshot | None = field(default=None, init=False, repr=False)

    async def publish(
        self,
        *,
        runs: list[RunningRun],
        ws_connections: int = 0,
    ) -> InstanceSnapshot:
        snapshot = InstanceSnapshot(
            instance_id=self.instance_id,
            published_at=datetime.now(UTC).isoformat(),
            ws_connections=ws_connections,
            runs=tuple(runs),
        )
        self._local = snapshot
        if self.kv is None:
            return snapshot
        try:
            await self.kv.set(
                self._snapshot_key(self.instance_id),
                json.dumps(snapshot.to_dict()),
                ex=max(1, self.ttl_seconds),
            )
            await self.kv.sadd(self._members_key(), self.instance_id)
        except Exception as exc:  # noqa: BLE001 — presence 是观测面，不能拖垮请求路径
            logger.warning(
                "runtime.presence.publish_failed",
                instance_id=self.instance_id,
                error=str(exc),
            )
        return snapshot

    async def retract(self) -> None:
        """Leave the aggregate immediately instead of waiting out the TTL."""
        if self.kv is None:
            return
        try:
            await self.kv.delete(self._snapshot_key(self.instance_id))
            await self.kv.srem(self._members_key(), self.instance_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("runtime.presence.retract_failed", error=str(exc))

    async def aggregate(self) -> PresenceAggregate:
        local = self._local or InstanceSnapshot(instance_id=self.instance_id)
        if self.kv is None:
            return PresenceAggregate(instances=(local,), degraded=True)
        try:
            member_ids = await self.kv.smembers(self._members_key())
        except Exception as exc:  # noqa: BLE001
            logger.warning("runtime.presence.aggregate_failed", error=str(exc))
            return PresenceAggregate(instances=(local,), degraded=True)

        snapshots: list[InstanceSnapshot] = [local]
        stale: list[str] = []
        for member_id in sorted(member_ids):
            if member_id == self.instance_id:
                continue
            snapshot = await self._read_snapshot(member_id)
            if snapshot is None:
                stale.append(member_id)
                continue
            snapshots.append(snapshot)
        await self._forget(stale)
        return PresenceAggregate(instances=tuple(snapshots), degraded=False)

    async def _read_snapshot(self, member_id: str) -> InstanceSnapshot | None:
        assert self.kv is not None
        try:
            raw = await self.kv.get(self._snapshot_key(member_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("runtime.presence.read_failed", instance_id=member_id, error=str(exc))
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        return InstanceSnapshot.from_dict({**data, "instance_id": member_id})

    async def _forget(self, member_ids: list[str]) -> None:
        """Drop instances whose snapshot key expired — they are gone for good."""
        if not member_ids or self.kv is None:
            return
        try:
            await self.kv.srem(self._members_key(), *member_ids)
        except Exception as exc:  # noqa: BLE001
            logger.warning("runtime.presence.prune_failed", error=str(exc))

    def _members_key(self) -> str:
        return f"{self.prefix}:instances"

    def _snapshot_key(self, instance_id: str) -> str:
        return f"{self.prefix}:instance:{instance_id}"
