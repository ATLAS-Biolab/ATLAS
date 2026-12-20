"""Tool registry — single source of truth for tool catalog."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from core.messages.parsed import ToolCall
from core.tools.base import Tool, ToolExecutionContext, ToolOutput, ToolResult


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def retain(self, names: set[str]) -> None:
        """Drop tools whose names are not in *names* (in-place)."""
        self._tools = {name: tool for name, tool in self._tools.items() if name in names}

    def clone(self) -> ToolRegistry:
        cloned = ToolRegistry()
        cloned._tools = dict(self._tools)
        return cloned

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def list(self) -> list[Tool]:
        return sorted(self._tools.values(), key=lambda tool: tool.name)

    def llm_schema(self, names: list[str] | None = None) -> list[dict[str, Any]]:
        tools = self.list()
        if names is not None:
            allowed = set(names)
            tools = [tool for tool in tools if tool.name in allowed]
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.get_schema(),
                },
            }
            for tool in tools
        ]

    async def execute(self, call: ToolCall, ctx: ToolExecutionContext) -> ToolResult:
        final: ToolResult | None = None
        async for result in self.execute_each(call, ctx):
            final = result
        assert final is not None
        return final

    async def execute_each(
        self, call: ToolCall, ctx: ToolExecutionContext
    ) -> AsyncIterator[ToolResult]:
        tool = self.get(call.tool_name)
        if tool is None:
            yield ToolResult(
                tool_call_id=call.tool_call_id,
                content=f"Unknown tool: {call.tool_name}",
                summary=f"Unknown tool: {call.tool_name}",
                is_error=True,
            )
            return
        outputs: list[ToolOutput] = []
        async for output in tool.call(call.parameters, ctx):
            outputs.append(output)
            yield ToolResult(
                tool_call_id=call.tool_call_id,
                content=output.details or output.summary,
                summary=output.summary,
                details_format=output.details_format,
                metrics=output.metrics,
                artifacts=output.artifacts,
                is_error=output.is_error,
                extra_data=output.extra_data,
                await_input=output.await_input,
                content_parts=list(output.content_parts),
            )
        if not outputs:
            yield ToolResult(
                tool_call_id=call.tool_call_id,
                content="Tool produced no output",
                summary="Tool produced no output",
                is_error=True,
            )
