"""RuntimePort adapter — BFF boundary for headless agent runs."""

from __future__ import annotations

from typing import Any

from core.agents import AgentManager
from core.runtime.models import AgentRunResult
from core.runtime.port import RuntimePort
from core.tools.paths import WorkspaceScope


class AgentManagerRuntimeAdapter(RuntimePort):
    """Delegates to AgentManager behind the RuntimePort abstraction."""

    def __init__(self, manager: AgentManager) -> None:
        self._manager = manager

    @property
    def manager(self) -> AgentManager:
        return self._manager

    async def run_subagent(
        self,
        *,
        agent_id: str,
        task: str,
        scope: WorkspaceScope,
        parent_run_id: str | None = None,
        depth: int = 1,
        context: dict[str, Any] | None = None,
    ) -> AgentRunResult:
        return await self._manager.run_subagent(
            agent_id=agent_id,
            task=task,
            scope=scope,
            parent_run_id=parent_run_id,
            depth=depth,
            context=context,
        )
