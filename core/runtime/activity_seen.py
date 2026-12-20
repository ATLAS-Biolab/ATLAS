"""Tell every subscriber of one account that a session's outcome was opened (RT-3.2)."""

from __future__ import annotations

import contextlib
from typing import Any

from core.runtime.bus import user_topic
from core.runtime.events import StreamPublisher


async def publish_activity_seen(
    fanout: Any,
    *,
    user_id: str,
    session_id: str,
    run_id: str,
    publisher: StreamPublisher | None = None,
) -> None:
    if fanout is None or not user_id or not session_id or not run_id:
        return
    envelope = (publisher or StreamPublisher()).activity_seen(
        session_id=session_id,
        run_id=run_id,
    )
    with contextlib.suppress(Exception):
        await fanout.publish(user_topic(user_id), envelope.model_dump(mode="json"))
