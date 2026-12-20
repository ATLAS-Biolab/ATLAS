"""Record that the user has opened a session's latest finished run."""

from __future__ import annotations

from core.runtime.runs import AgentRunRepository, AgentRunState
from core.session.repository import SessionRepository


async def finished_run_seen(
    sessions: SessionRepository,
    runs: AgentRunRepository,
    session_id: str,
) -> tuple[str | None, bool]:
    """Return ``(run_id, changed)`` for the latest run, when that run has ended.

    A run that is still going is left unread: the list keeps its spinner, and
    the finish path records the outcome if the user is still looking.
    """
    run = await runs.latest_for_session(session_id)
    if run is None or AgentRunState.is_active(run.state) or not run.run_id:
        return None, False
    changed = await sessions.mark_run_seen(session_id, run.run_id)
    return run.run_id, changed
