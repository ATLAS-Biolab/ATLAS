"""Interrupted run recovery: persist canonical notice for reclaimed AgentRun rows.

Shared by startup reclaim, periodic heartbeat-expiry sweep, graceful shutdown
fallback, and idle-session subagent reclaim so every interrupted main, assistant,
review, and subagent run leaves one idempotent canonical transcript notice.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from core.messages.run_errors import persist_run_error, reason_to_error_code
from core.messages.store import MessageStore
from core.runtime.runs import AgentRun, AgentRunRepository

logger = logging.getLogger(__name__)


async def reclaim_interrupted_runs(
    agent_runs: AgentRunRepository,
    store: MessageStore,
    *,
    runs: list[AgentRun],
    reason: str,
    session_exists: Callable[[str], Awaitable[bool]] | None = None,
) -> int:
    """Persist canonical interruption notices for already-claimed ``runs``.

    Returns the number of sessions that received a newly persisted notice.
    Skips deleted sessions or pre-first-message empty main sessions.
    """
    persisted = 0
    error_code = reason_to_error_code(reason)
    for run in runs:
        session_id = str(run.session_id or "").strip()
        if not session_id:
            continue
        try:
            if session_exists is not None and not await session_exists(session_id):
                continue
            # Avoid injecting a bare error into a brand-new main session that died
            # before even its first user message was persisted.
            next_idx = await store.next_index(session_id)
            if next_idx <= 0 and run.kind == "query":
                continue
            message = await persist_run_error(
                store,
                session_id=session_id,
                error_code=error_code,
                run_id=run.run_id,
                interrupt_reason=reason,
            )
            if message is not None:
                persisted += 1
                await agent_runs.update_last_message_index(run.run_id, message.message_index)
        except Exception:  # noqa: BLE001 — one bad session must not block other recoveries
            logger.warning(
                "runtime.recovery.persist_failed run_id=%s session_id=%s reason=%s",
                run.run_id,
                session_id,
                reason,
                exc_info=True,
            )
    return persisted
