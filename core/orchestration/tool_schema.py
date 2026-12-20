"""Convert Tool instances to LLM function-calling wire format."""

from __future__ import annotations

from core.tools.base import Tool


def tools_to_llm_schema(tools: list[Tool]) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.get_schema(),
            },
        }
        for tool in sorted(tools, key=lambda item: item.name)
    ]
