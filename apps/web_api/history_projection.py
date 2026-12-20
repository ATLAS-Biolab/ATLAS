"""Compatibility re-export of core.runtime.history_projection (RT-3.2)."""

from core.runtime.history_projection import (
    canonical_subagent_status,
    is_non_terminal_subagent_status,
    latest_subagent_progress_message,
    project_history_messages,
)

__all__ = [
    "canonical_subagent_status",
    "is_non_terminal_subagent_status",
    "latest_subagent_progress_message",
    "project_history_messages",
]
