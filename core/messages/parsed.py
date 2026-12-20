"""Parsed LLM output structures."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from core.messages.models import DisplayMessage, UnifiedMessage


@dataclass
class ToolCall:
    tool_name: str
    parameters: dict
    tool_call_id: str
    is_incomplete: bool = False
    raw: str | None = None
    google_thought_signature: str | None = None

    def to_wire(self) -> dict[str, Any]:
        """OpenAI-shaped tool_calls item. Echo the model's raw arguments.

        Arguments are a string on the wire, not necessarily valid JSON — keep
        whatever the model emitted so a truncated call can be paired with a
        synthetic tool_result, never rewritten to ``{}``.
        """
        arguments = self.raw if self.raw is not None else json.dumps(self.parameters)
        wire: dict[str, Any] = {
            "id": self.tool_call_id,
            "type": "function",
            "function": {"name": self.tool_name, "arguments": arguments},
        }
        if self.google_thought_signature:
            wire["extra_content"] = {"google": {"thought_signature": self.google_thought_signature}}
        return wire


@dataclass
class ParsedOutput:
    persist: list[UnifiedMessage] = field(default_factory=list)
    ephemeral: list[DisplayMessage] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None


@dataclass
class RawResponse:
    content: str = ""
    tool_calls: list[dict] | None = None
    finish_reason: str | None = "stop"
    llm_call_seq: int = 0
    # 实际调用的 catalog 模型 id（auto 时为路由解析结果），落库到消息 metadata
    model_id: str | None = None
    # DeepSeek thinking channel; pass back on the next assistant wire message.
    reasoning_content: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    latency_ms: int | None = None
    # Provider-anchored context snapshot persisted onto the assistant row's metadata.
    usage_anchor: dict[str, Any] | None = None
