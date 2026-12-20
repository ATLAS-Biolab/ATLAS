"""Paged chat history for session restore (MSG-HIST-1)."""

from __future__ import annotations

from dataclasses import dataclass

from core.messages.models import UnifiedMessage

HISTORY_PAGE_SIZE = 300
# Extra rows fetched so the window can snap back to a visible user_input turn boundary.
TURN_ALIGN_PAD = 40
# Cap when extending the initial page back to keep a single long multi-subagent turn whole.
MAX_LATEST_TURN_ALIGN_ROWS = 600


@dataclass(frozen=True)
class HistoryPage:
    messages: list[UnifiedMessage]
    total: int
    has_more: bool
    oldest_index: int | None

    @classmethod
    def from_messages(cls, messages: list[UnifiedMessage]) -> HistoryPage:
        oldest = messages[0].message_index if messages else None
        return cls(
            messages=list(messages),
            total=len(messages),
            has_more=False,
            oldest_index=oldest,
        )
