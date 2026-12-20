"""Helpers to build long canonical sessions for compression tests."""

from __future__ import annotations

from core.messages.models import MessageType, UnifiedMessage


def long_user_messages(session_id: str, count: int, *, size: int = 200) -> list[UnifiedMessage]:
    messages: list[UnifiedMessage] = []
    for index in range(count):
        messages.append(
            UnifiedMessage(
                session_id=session_id,
                message_type=MessageType.USER_INPUT,
                content=f"user-{index}-" + ("x" * size),
                display_content=f"user-{index}-" + ("x" * size),
                message_index=index,
            )
        )
    return messages


def tool_group_messages(session_id: str, *, call_id: str = "call_1") -> list[UnifiedMessage]:
    return [
        UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="calling tool",
            tool_calls=[
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "echo", "arguments": '{"text":"hi"}'},
                }
            ],
            message_index=10,
        ),
        UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.TOOL_RESULT,
            content="hi",
            tool_call_id=call_id,
            tool_name="echo",
            message_index=11,
        ),
    ]
