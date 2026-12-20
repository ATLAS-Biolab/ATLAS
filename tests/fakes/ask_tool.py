"""Test tool that requires RBAC ask permission."""

from __future__ import annotations

from collections.abc import AsyncIterator

from core.tools.base import ToolExecutionContext, ToolOutput


class AskTool:
    name = "ask_tool"
    description = "Side-effect tool requiring user confirmation (test double)."

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {"action": {"type": "string"}},
            "required": ["action"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return True

    async def call(
        self,
        parameters: dict,
        ctx: ToolExecutionContext,
    ) -> AsyncIterator[ToolOutput]:
        del ctx
        action = str(parameters.get("action", "run"))
        yield ToolOutput(summary=f"did {action}", details=action, details_format="text")
