"""Web BFF compatibility facade over headless ``core.runtime.job_supervisor`` (RT-3.2)."""

from __future__ import annotations

from core.runtime.job_supervisor import (
    DEFAULT_BARRIER_MAX_HOLD_SECONDS,
    DEFAULT_BARRIER_STALL_SECONDS,
    DEFAULT_MAX_TOTAL_WAKES,
    DEFAULT_MAX_WAKE_CHAIN_DEPTH,
    JobSupervisor,
    JobWakeService,
)

__all__ = [
    "DEFAULT_BARRIER_MAX_HOLD_SECONDS",
    "DEFAULT_BARRIER_STALL_SECONDS",
    "DEFAULT_MAX_TOTAL_WAKES",
    "DEFAULT_MAX_WAKE_CHAIN_DEPTH",
    "JobSupervisor",
    "JobWakeService",
]
