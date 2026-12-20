"""Turns as the assistant sees them: a user question plus the final answer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from core.messages.models import (
    ASSISTANT_DREAM_SOURCE,
    JOB_CALLBACK_SOURCE,
    SUBAGENT_WAIT_META,
    DisplayStyle,
    MessageType,
    UnifiedMessage,
    is_model_only_metadata,
    is_superseded,
    is_user_visible,
)
from core.messages.parts import ImagePart

# 只需这三类行就能切出轮次与最终回答；工具调用 / 结果的大载荷不读。
TURN_MESSAGE_TYPES: tuple[str, ...] = (
    MessageType.USER_INPUT.value,
    MessageType.ASSISTANT_RESPONSE.value,
    MessageType.SYSTEM.value,
)

TurnTrigger = Literal["user", "job"]
TurnPart = Literal["question", "answer"]


@dataclass(frozen=True)
class Turn:
    turn_id: str
    start_index: int
    started_at: datetime
    trigger: TurnTrigger
    question: str
    answer: str | None

    def text(self, part: TurnPart) -> str:
        return self.question if part == "question" else self.answer or ""


def _is_question(message: UnifiedMessage) -> bool:
    return (
        message.message_type == MessageType.USER_INPUT
        and not is_model_only_metadata(message.metadata)
        and is_user_visible(message)
    )


def _is_job_trigger(message: UnifiedMessage) -> bool:
    return message.metadata.get("source") == JOB_CALLBACK_SOURCE


def _question_text(message: UnifiedMessage) -> str:
    text = (message.display_content or message.content).strip()
    images = sum(1 for part in message.content_parts or [] if isinstance(part, ImagePart))
    if images:
        text = f"{text} [+{images} image(s)]".strip()
    return text


def _final_answer(reply: UnifiedMessage | None) -> str | None:
    """The turn's last reply counts only if it ended the turn cleanly."""
    if (
        reply is None
        or reply.tool_calls
        or reply.is_error
        or reply.display_style != DisplayStyle.DEFAULT.value
        or not is_user_visible(reply)
    ):
        return None
    text = (reply.display_content or reply.content).strip()
    return text or None


def extract_turns(messages: list[UnifiedMessage]) -> list[Turn]:
    """Split an ordered transcript into turns, oldest first.

    A turn opens on a user-visible input (model-only rows such as memory
    snapshots and skill restores never open one) or on a job callback, whose
    question stays empty. Its answer is the last ``assistant_response`` of the
    turn when that reply has no tool calls and no error; a cancelled or failed
    turn keeps only the question.
    """
    opened: list[tuple[UnifiedMessage, UnifiedMessage | None]] = []
    for message in messages:
        if is_superseded(message):
            continue
        if _is_question(message) or _is_job_trigger(message):
            opened.append((message, None))
        elif opened and message.message_type == MessageType.SYSTEM and message.is_error:
            # A persisted run error ends the turn without a final answer.
            opened[-1] = (opened[-1][0], None)
        elif (
            opened
            and message.message_type == MessageType.ASSISTANT_RESPONSE
            and message.metadata.get("source") != ASSISTANT_DREAM_SOURCE
            and not message.metadata.get(SUBAGENT_WAIT_META)
        ):
            opened[-1] = (opened[-1][0], message)
    return [
        Turn(
            turn_id=start.id,
            start_index=start.message_index,
            started_at=start.created_at,
            trigger="job" if _is_job_trigger(start) else "user",
            question="" if _is_job_trigger(start) else _question_text(start),
            answer=_final_answer(reply),
        )
        for start, reply in opened
    ]


def last_question(messages: list[UnifiedMessage]) -> str | None:
    """Newest user-visible question among rows given newest first."""
    for message in messages:
        if is_superseded(message):
            continue
        if _is_question(message):
            return _question_text(message)
    return None


def page_text(text: str, offset: int, size: int) -> tuple[str, int | None]:
    """One page of ``text`` from ``offset``; the second value is the next offset, if any."""
    start = max(0, offset)
    end = start + max(1, size)
    return text[start:end], (end if end < len(text) else None)
