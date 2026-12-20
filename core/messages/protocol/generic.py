"""Generic text protocol renderer and parser."""

from __future__ import annotations

import re
from typing import Any

from core.messages.models import MessageType, UnifiedMessage
from core.messages.parsed import ParsedOutput, RawResponse, ToolCall
from core.messages.protocol.tool_args import parse_function_arguments
from core.prompts.directives import wrap_system_reminder

_TOOL_BLOCK = re.compile(
    r"<tool_call>\s*(\{.*?\})\s*</tool_call>",
    re.DOTALL,
)


class GenericRenderer:
    def render(self, messages: list[UnifiedMessage]) -> list[dict[str, Any]]:
        # 纯文本协议没有图片块的位置；``content`` 已是 parts 的文本投影，附件由
        # 编排层的降级路径负责，这里不静默假装图片存在。
        wire: list[dict[str, Any]] = []
        for message in messages:
            role = _role_for(message)
            content = (
                wrap_system_reminder(message.content)
                if message.message_type == MessageType.SYSTEM and message.content
                else message.content
            )
            wire.append({"role": role, "content": content})
        return wire


class GenericParser:
    def parse(self, *, session_id: str, raw: RawResponse) -> ParsedOutput:
        tool_calls = _parse_tool_calls(raw.content, raw.tool_calls)
        persist: list[UnifiedMessage] = []
        if raw.content.strip():
            persist.append(
                UnifiedMessage(
                    session_id=session_id,
                    message_type=MessageType.ASSISTANT_RESPONSE,
                    content=raw.content,
                    display_content=raw.content,
                    llm_call_seq=raw.llm_call_seq,
                    metadata={"model_id": raw.model_id} if raw.model_id else {},
                )
            )
        if tool_calls:
            persist.append(
                UnifiedMessage(
                    session_id=session_id,
                    message_type=MessageType.TOOL_CALL,
                    content=raw.content,
                    display_content=raw.content,
                    tool_calls=[call.to_wire() for call in tool_calls],
                    llm_call_seq=raw.llm_call_seq,
                )
            )
        return ParsedOutput(
            persist=persist,
            tool_calls=tool_calls,
            finish_reason=raw.finish_reason,
        )


def _role_for(message: UnifiedMessage) -> str:
    if message.message_type in {MessageType.USER_INPUT, MessageType.VISION_ANALYSIS}:
        return "user"
    if message.message_type == MessageType.TOOL_RESULT:
        return "tool"
    if message.message_type == MessageType.SYSTEM:
        return "user"
    return "assistant"


def _parse_tool_calls(content: str, wire_calls: list[dict] | None) -> list[ToolCall]:
    if wire_calls:
        return [_wire_to_tool_call(item) for item in wire_calls]
    calls: list[ToolCall] = []
    for match in _TOOL_BLOCK.finditer(content):
        payload, incomplete, _raw = parse_function_arguments(match.group(1))
        if incomplete:
            calls.append(
                ToolCall(
                    tool_name="",
                    parameters={},
                    tool_call_id=f"call_{len(calls)}",
                    is_incomplete=True,
                    raw=match.group(1),
                )
            )
            continue
        calls.append(
            ToolCall(
                tool_name=str(payload.get("name", "")),
                parameters=dict(payload.get("arguments") or {}),
                tool_call_id=str(payload.get("id", f"call_{len(calls)}")),
                raw=match.group(0),
            )
        )
    return calls


def _wire_to_tool_call(item: dict[str, Any]) -> ToolCall:
    fn = item.get("function", {})
    args_raw = fn.get("arguments", "{}")
    parameters, incomplete, raw = parse_function_arguments(args_raw)
    return ToolCall(
        tool_name=str(fn.get("name", "")),
        parameters=parameters,
        tool_call_id=str(item.get("id", "call_unknown")),
        is_incomplete=incomplete,
        raw=raw,
    )
