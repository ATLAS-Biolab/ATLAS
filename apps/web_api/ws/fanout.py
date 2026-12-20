"""Backward-compatible re-export of EventStreamBus (formerly WsFanoutHub)."""

from __future__ import annotations

from apps.web_api.stream.bus import (
    AUTH_TOPIC_PREFIX,
    EventStreamBus,
    EventSubscription,
    SendFn,
    auth_topic,
    user_topic,
)

WsFanoutHub = EventStreamBus

__all__ = [
    "AUTH_TOPIC_PREFIX",
    "EventStreamBus",
    "EventSubscription",
    "SendFn",
    "WsFanoutHub",
    "auth_topic",
    "user_topic",
]
