"""HPC client provider contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

HpcErrorCode = Literal[
    "auth_failed",
    "not_found",
    "invalid_request",
    "quota_exceeded",
    "stage_failed",
    "collect_failed",
    "network_error",
    "unavailable",
]


class HpcError(RuntimeError):
    """Structured error raised by ``HpcClient`` / ``HpcAppCatalogPort`` implementations."""

    def __init__(
        self,
        code: HpcErrorCode,
        message: str,
        *,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code: HpcErrorCode = code
        self.retryable = retryable
        self.details: dict[str, Any] = dict(details or {})


class JobState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"

    def is_terminal(self) -> bool:
        return self in {
            JobState.COMPLETED,
            JobState.FAILED,
            JobState.CANCELLED,
            JobState.TIMEOUT,
        }


def _as_number(value: Any, cast):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return cast(value)


@dataclass(frozen=True)
class JobResources:
    """Portable resource request: a common core every backend can map, plus an
    ``extra`` escape hatch for facility-specific knobs (partition, gpu_type, qos…)."""

    cpus: int | None = None
    gpus: int | None = None
    mem_gb: float | None = None
    walltime_s: int | None = None
    queue: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> JobResources:
        data = data or {}
        known = {"cpus", "gpus", "mem_gb", "walltime_s", "queue"}
        extra = {k: v for k, v in data.items() if k not in known and k != "extra"}
        extra.update(data.get("extra") or {})
        return cls(
            cpus=_as_number(data.get("cpus"), int),
            gpus=_as_number(data.get("gpus"), int),
            mem_gb=_as_number(data.get("mem_gb"), float),
            walltime_s=_as_number(data.get("walltime_s"), int),
            queue=str(data["queue"]) if data.get("queue") else None,
            extra=extra,
        )


@dataclass(frozen=True)
class JobSpec:
    job_name: str
    script: str
    workdir: str
    resources: JobResources = field(default_factory=JobResources)
    env: dict[str, str] = field(default_factory=dict)
    script_args: list[str] = field(default_factory=list)
    container_image: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    idempotency_key: str | None = None


@dataclass(frozen=True)
class JobHandle:
    service: str
    job_id: str
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class QueueInfo:
    """Optional backend-agnostic queue position for a pending job.

    Backends that do not expose queue ranking leave ``JobStatus.queue`` as
    ``None``; UI degrades cleanly. Only reports 1-based ``position``.
    """

    position: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"position": self.position} if self.position is not None else {}

    @classmethod
    def from_dict(cls, data: Any) -> QueueInfo | None:
        if not isinstance(data, dict):
            return None
        pos = _as_number(data.get("position"), int)
        if pos is None or pos <= 0:
            return None
        return cls(position=pos)


@dataclass(frozen=True)
class JobStatus:
    state: JobState
    message: str = ""
    queue: QueueInfo | None = None
    started_at: str = ""
    finished_at: str = ""
    exit_code: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResourceUsage:
    cpu_core_hours: float = 0.0
    gpu_card_hours: float = 0.0
    memory_gb_hours: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class HpcClient(Protocol):
    name: str

    def owns_service(self, service: str) -> bool: ...

    async def submit(self, spec: JobSpec) -> JobHandle: ...

    async def poll(self, handle: JobHandle) -> JobStatus: ...

    async def cancel(self, handle: JobHandle) -> None: ...

    async def fetch_log(self, handle: JobHandle, *, tail_kb: int = 64) -> str: ...

    async def get_usage(self, handle: JobHandle) -> ResourceUsage | None: ...

    async def close(self) -> None: ...
