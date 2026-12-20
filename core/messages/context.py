"""In-session message context for LLM assembly."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from core.messages.active_history import slice_active_history
from core.messages.models import UnifiedMessage, without_superseded


@runtime_checkable
class MessageContext(Protocol):
    def append(self, message: UnifiedMessage) -> None: ...

    def get_all(self, session_id: str) -> list[UnifiedMessage]: ...

    def get_for_llm(
        self,
        session_id: str,
        *,
        active_only: bool = False,
    ) -> list[UnifiedMessage]: ...

    def clear(self, session_id: str) -> None: ...


class InMemoryMessageContext:
    def __init__(self) -> None:
        self._messages: dict[str, list[UnifiedMessage]] = {}

    def append(self, message: UnifiedMessage) -> None:
        self._messages.setdefault(message.session_id, []).append(message)

    def get_all(self, session_id: str) -> list[UnifiedMessage]:
        return list(self._messages.get(session_id, []))

    def get_for_llm(
        self,
        session_id: str,
        *,
        active_only: bool = False,
    ) -> list[UnifiedMessage]:
        messages = without_superseded(self.get_all(session_id))
        if active_only:
            return slice_active_history(messages)
        return messages

    def clear(self, session_id: str) -> None:
        self._messages.pop(session_id, None)

    def restore(self, session_id: str, messages: list[UnifiedMessage]) -> None:
        self._messages[session_id] = list(messages)
