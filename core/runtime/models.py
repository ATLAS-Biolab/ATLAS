"""Run/event-log contracts for agent execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum


class AgentRunState(StrEnum):
    """Canonical lifecycle state for both main-agent and sub-agent runs.

    Matches the frozen ``run.state`` contract (``contracts/stream/types/run_state.schema.json``)
    and the ``agent_runs.state`` column.
    """

    ACCEPTED = "accepted"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    # Backward-compatible enum alias for callers referencing RunState.SUCCEEDED.
    SUCCEEDED = "done"

    def is_active(self) -> bool:
        return self in {AgentRunState.ACCEPTED, AgentRunState.RUNNING}

    def is_terminal(self) -> bool:
        return not self.is_active()


# Single canonical state enum (no parallel RunState vs AgentRunState translation).
RunState = AgentRunState


@dataclass(frozen=True)
class RunSpec:
    kind: str
    input: str
    agent_id: str | None = None
    parent_run_id: str | None = None
    metadata: dict = field(default_factory=dict)


@dataclass
class Run:
    run_id: str
    spec: RunSpec
    state: AgentRunState
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    output: str = ""
    error: str | None = None


@dataclass(frozen=True)
class RunEvent:
    run_id: str
    event_type: str
    payload: dict
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class AgentRunResult:
    run: Run
    output: str
