"""RuntimePort & narrow-waist orchestration ports."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from core.runtime.inbox import RunInbox
from core.runtime.models import AgentRunResult
from core.tools.paths import WorkspaceScope

if TYPE_CHECKING:
    from core.agents.models import DelegateResult, SpawnRequest


@runtime_checkable
class RuntimePort(Protocol):
    """Legacy-compatible headless run execution boundary."""

    async def run_subagent(
        self,
        *,
        agent_id: str,
        task: str,
        scope: WorkspaceScope,
        parent_run_id: str | None = None,
        depth: int = 1,
        context: dict[str, Any] | None = None,
    ) -> AgentRunResult: ...


@runtime_checkable
class RunHandle(Protocol):
    """Narrow-waist primitive 1: live handle for a local or remote agent run."""

    run_id: str
    session_id: str
    agent_id: str
    parent_run_id: str | None
    inbox: RunInbox

    async def await_result(self) -> DelegateResult: ...

    def interrupt(self, reason: str = "cancelled by parent") -> None: ...


@runtime_checkable
class AgentOrchestratorPort(Protocol):
    """Narrow-waist orchestration facade shared by delegate, Workflow, Team & Swarm."""

    async def spawn(
        self,
        request: SpawnRequest,
        *,
        ctx_ports: dict[str, Any] | None = None,
    ) -> RunHandle: ...

    async def list_active_tree(self, root_session_id: str) -> list[dict[str, Any]]: ...

    async def send_message(
        self,
        *,
        run_id: str,
        message: str,
        sender: str = "parent",
        mode: Literal["steer", "followup"] = "steer",
    ) -> bool: ...

    async def interrupt(self, *, run_id: str, reason: str = "") -> bool: ...


@runtime_checkable
class SharedStatePort(Protocol):
    """Narrow-waist primitive 5 (v2): pluggable Blackboard / TaskBoard state seam."""

    async def read(self, namespace: str, key: str | None = None) -> Any: ...

    async def write(
        self,
        namespace: str,
        key: str,
        value: Any,
        *,
        actor: str,
        expected_rev: int | None = None,
    ) -> int: ...
