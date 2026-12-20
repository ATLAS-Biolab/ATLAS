"""Active history slicing for LLM semantic compaction."""

from __future__ import annotations

from typing import Any

from core.messages.models import MessageType, UnifiedMessage


def last_compaction_index(messages: list[UnifiedMessage]) -> int:
    """Return list index of the latest compaction summary, or -1."""
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].message_type == MessageType.COMPACTION_SUMMARY:
            return index
    return -1


def slice_active_history(messages: list[UnifiedMessage]) -> list[UnifiedMessage]:
    """Return the LLM-visible slice after the latest compaction summary.

    New summaries record ``retained_from_index``: the prefix through
    ``covers_until_index`` is replaced by the summary, but the verbatim tail
    (already in the transcript, before the summary row) stays on the wire.
    Legacy summaries without that key keep the old behaviour — summary onward.
    """
    start = last_compaction_index(messages)
    if start < 0:
        return list(messages)
    summary = messages[start]
    after = list(messages[start + 1 :])
    retained_from = _retained_from_index(summary)
    if retained_from is None:
        return [summary, *after]
    tail = [
        item
        for item in messages[:start]
        if item.message_index >= retained_from
        and item.message_type != MessageType.COMPACTION_SUMMARY
    ]
    return [summary, *tail, *after]


def active_load_start(summary: UnifiedMessage) -> int:
    """Lowest ``message_index`` :func:`slice_active_history` can return for ``summary``.

    Loading the transcript from here and slicing gives the same active view as
    slicing the full history, so a cold start does not have to read the prefix.
    """
    retained_from = _retained_from_index(summary)
    if retained_from is None or retained_from > summary.message_index:
        return summary.message_index
    return retained_from


def _retained_from_index(summary: UnifiedMessage) -> int | None:
    payload = summary.metadata.get("compaction")
    if not isinstance(payload, dict):
        return None
    value: Any = payload.get("retained_from_index")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value
