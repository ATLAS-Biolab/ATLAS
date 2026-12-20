"""Web BFF compatibility facade over headless ``core.runtime.turn_executor`` (RT-3.2)."""

from __future__ import annotations

from core.runtime.snapshot import _anchored_subagent_run_ids
from core.runtime.turn_executor import TurnExecutor
from core.runtime.turn_preparer import _is_command_only, _strip_query_slash_prefix

QueryHandler = TurnExecutor

__all__ = [
    "QueryHandler",
    "TurnExecutor",
    "_anchored_subagent_run_ids",
    "_is_command_only",
    "_strip_query_slash_prefix",
]
