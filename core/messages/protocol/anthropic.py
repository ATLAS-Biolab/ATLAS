"""Anthropic tool-use protocol skeleton."""

from __future__ import annotations

from typing import Any

from core.messages.models import MessageType, UnifiedMessage
from core.messages.parsed import ParsedOutput, RawResponse, ToolCall
from core.messages.protocol.openai import openai_wire_history
from core.messages.protocol.tool_args import parse_function_arguments


class AnthropicRenderer:
    def render(self, messages: list[UnifiedMessage]) -> list[dict[str, Any]]:
        return openai_wire_history(messages)


class AnthropicParser:
    def parse(self, *, session_id: str, raw: RawResponse) -> ParsedOutput:
        tool_calls = [_anthropic_block(item) for item in raw.tool_calls or []]
        persist: list[UnifiedMessage] = []
        metadata: dict[str, Any] = {}
        if raw.model_id:
            metadata["model_id"] = raw.model_id
        if raw.reasoning_content:
            metadata["reasoning_content"] = raw.reasoning_content
        if raw.content.strip() or tool_calls:
            persist.append(
                UnifiedMessage(
                    session_id=session_id,
                    message_type=MessageType.ASSISTANT_RESPONSE,
                    content=raw.content,
                    display_content=raw.content,
                    tool_calls=[call.to_wire() for call in tool_calls] or None,
                    llm_mode="anthropic",
                    llm_call_seq=raw.llm_call_seq,
                    metadata=metadata,
                )
            )
        return ParsedOutput(
            persist=persist,
            tool_calls=tool_calls,
            finish_reason=raw.finish_reason or ("tool_calls" if tool_calls else "stop"),
        )


def _anthropic_block(item: dict[str, Any]) -> ToolCall:
    extra = item.get("extra_content")
    google = extra.get("google") if isinstance(extra, dict) else None
    signature = google.get("thought_signature") if isinstance(google, dict) else None
    thought_sig = signature if isinstance(signature, str) else None
    if "function" in item:
        fn = item.get("function", {})
        args_raw = fn.get("arguments", "{}")
        parameters, incomplete, raw = parse_function_arguments(args_raw)
        return ToolCall(
            tool_name=str(fn.get("name", "")),
            parameters=parameters,
            tool_call_id=str(item.get("id", "call_anthropic")),
            is_incomplete=incomplete,
            raw=raw,
            google_thought_signature=thought_sig,
        )
    payload = item.get("input", item.get("arguments", {}))
    parameters, incomplete, raw = parse_function_arguments(payload)
    return ToolCall(
        tool_name=str(item.get("name", "")),
        parameters=parameters,
        tool_call_id=str(item.get("id", "call_anthropic")),
        is_incomplete=incomplete,
        raw=raw,
        google_thought_signature=thought_sig,
    )
