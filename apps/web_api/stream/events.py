"""Web SSE framing adapter + re-exports of the canonical StreamEvent contract (RT-3.1)."""

from __future__ import annotations

import json
from typing import Any

from core.runtime.events import (
    SUPPORTED_LANGUAGES,
    StreamEvent,
    StreamEventBuilder,
    StreamEventType,
    StreamPublisher,
    new_event_id,
)


def format_sse(event: dict[str, Any], *, epoch: str | None = None) -> str:
    """Serialize a StreamEvent dict into a standard SSE frame."""
    seq = event.get("seq")
    etype = str(event.get("type") or "message")
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    lines: list[str] = []
    seq_id: int | None = None
    if isinstance(seq, int) and seq > 0:
        seq_id = seq
    elif etype == StreamEventType.STREAM_SNAPSHOT.value:
        snap_seq = (event.get("payload") or {}).get("snapshot_seq")
        if isinstance(snap_seq, int) and snap_seq > 0:
            seq_id = snap_seq
    if seq_id is not None:
        lines.append(f"id: {epoch}:{seq_id}" if epoch else f"id: {seq_id}")
    lines.append(f"event: {etype}")
    lines.append(f"data: {data}")
    return "\n".join(lines) + "\n\n"


__all__ = [
    "SUPPORTED_LANGUAGES",
    "StreamEvent",
    "StreamEventBuilder",
    "StreamEventType",
    "StreamPublisher",
    "format_sse",
    "new_event_id",
]
