"""Contract for sending an instruction into a project session."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

ASSISTANT_DISPATCH_PORT = "assistant_dispatch"

DispatchStatus = Literal["started", "busy", "failed"]


@dataclass(frozen=True)
class DispatchRequest:
    user_id: str
    project_id: str
    instruction: str
    # 二选一：续写已有会话，或用 new_title 新开一条。
    session_id: str | None
    new_title: str | None
    origin_session_id: str
    origin_message_id: str


@dataclass(frozen=True)
class DispatchResult:
    status: DispatchStatus
    session_id: str
    message_id: str | None = None


class SessionDispatchPort(Protocol):
    async def dispatch(self, request: DispatchRequest) -> DispatchResult:
        """Run ``instruction`` as a user turn in the background.

        A busy target returns ``busy`` with nothing written and the running turn
        left alone. Return ``started`` only after the instruction is persisted,
        or ``failed`` if the turn ends before persistence.
        """
        ...
