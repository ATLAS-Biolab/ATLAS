"""Distributed coordination primitives with Redis or in-memory fallback."""

from core.distributed.coordinator import (
    DistributedCoordinator,
    DistributedLockError,
    build_distributed_coordinator,
)
from core.distributed.counter import DistributedCounter
from core.distributed.leader import LeaderElector

__all__ = [
    "DistributedCoordinator",
    "DistributedCounter",
    "DistributedLockError",
    "LeaderElector",
    "build_distributed_coordinator",
]
