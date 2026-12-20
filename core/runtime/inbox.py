"""Narrow-waist primitive 2: two-lane RunInbox (steer & followup)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class InboxMessage:
    sender: str
    content: str


@runtime_checkable
class RunInbox(Protocol):
    """Bidirectional control channel for a live agent run."""

    def post_steer(self, message: str, *, sender: str = "parent") -> None: ...

    def post_followup(self, message: str, *, sender: str = "parent") -> None: ...

    def drain_steer(self) -> list[InboxMessage]: ...

    def drain_followup(self) -> list[InboxMessage]: ...


class InMemoryRunInbox:
    """Lightweight in-process two-lane inbox (zero external deps)."""

    def __init__(self) -> None:
        self._steer: deque[InboxMessage] = deque()
        self._followup: deque[InboxMessage] = deque()

    def post_steer(self, message: str, *, sender: str = "parent") -> None:
        text = str(message or "").strip()
        if text:
            self._steer.append(InboxMessage(sender=sender, content=text))

    def post_followup(self, message: str, *, sender: str = "parent") -> None:
        text = str(message or "").strip()
        if text:
            self._followup.append(InboxMessage(sender=sender, content=text))

    def drain_steer(self) -> list[InboxMessage]:
        items = list(self._steer)
        self._steer.clear()
        return items

    def drain_followup(self) -> list[InboxMessage]:
        items = list(self._followup)
        self._followup.clear()
        return items
