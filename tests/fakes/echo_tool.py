"""Standalone EchoTool test fake (not registered in production)."""

from __future__ import annotations

from collections.abc import AsyncIterator

from core.tools.base import ToolExecutionContext, ToolOutput


class EchoTool:
    name = "echo"
    description = "Echo input text back as tool output."

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to echo"},
            },
            "required": ["text"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(
        self,
        parameters: dict,
        ctx: ToolExecutionContext,
    ) -> AsyncIterator[ToolOutput]:
        del ctx
        text = str(parameters.get("text", ""))
        yield ToolOutput(summary=text[:120] or "echo", details=text, details_format="text")


__all__ = ["EchoTool"]
