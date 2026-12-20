"""Shared runtime-observability projections.

`ActiveQueryRegistry` holds live asyncio state; `RuntimePresence` holds the
shareable cross-instance view. This module is the single place that converts
between them and shapes the REST rows, so the user-scoped and admin endpoints
can never drift apart.
"""

from __future__ import annotations

from typing import Any

from core.auth.repository import UserRepository
from core.runtime.presence import PresenceAggregate, RunningRun
from core.session.repository import SessionRepository

from apps.web_api.ws.active_queries import ActiveQueryRegistry


def runtime_state_payload(active: Any) -> dict[str, Any]:
    """Single REST shape for a session's in-process live query state."""
    if active is None or getattr(active, "ownership_revoked", False):
        return {"querying": False}
    payload: dict[str, Any] = {
        "querying": True,
        "correlation_id": active.correlation_id,
        "phase": active.phase,
        "iteration": active.iteration,
    }
    if active.tool_name:
        payload["tool_name"] = active.tool_name
    return payload


def collect_running_runs(
    active_queries: ActiveQueryRegistry,
    *,
    instance_id: str,
) -> list[RunningRun]:
    return [
        RunningRun(
            run_id=entry.run_id,
            session_id=entry.chat_id,
            user_id=entry.user_id,
            project_id=entry.project_id,
            phase=entry.phase,
            iteration=entry.iteration,
            started_at=entry.started_at.isoformat(),
            instance_id=instance_id,
        )
        for entry in active_queries.snapshot()
        if not entry.ownership_revoked
    ]


async def current_aggregate(container: Any) -> PresenceAggregate:
    """Aggregate after refreshing this instance's slice.

    Reading the aggregate alone would return whatever the heartbeat last wrote —
    up to one interval stale, which is the wrong answer for a page an operator
    refreshes to decide whether it is safe to deploy.
    """
    await container.runtime_presence.publish(
        runs=collect_running_runs(
            container.active_queries,
            instance_id=container.distributed.instance_id,
        ),
        ws_connections=container.fanout.connection_count(),
    )
    return await container.runtime_presence.aggregate()


async def resolve_run_items(
    runs: list[RunningRun],
    *,
    sessions: SessionRepository,
    users: UserRepository | None = None,
    include_user: bool = False,
) -> list[dict]:
    """Serialize in-flight runs, resolving session titles for display.

    Titles matter: a list of opaque session ids is not something an operator or
    a user can act on. Lookups are bounded by the caller's ``limit``.
    """
    items: list[dict] = []
    titles: dict[str, str] = {}
    user_names: dict[str, tuple[str, str]] = (
        await users.find_names_by_ids(run.user_id for run in runs)
        if include_user and users is not None
        else {}
    )
    for run in runs:
        if run.session_id not in titles:
            session = await sessions.find_by_id(run.session_id)
            titles[run.session_id] = session.title if session is not None else ""
        item = {
            "run_id": run.run_id,
            "session_id": run.session_id,
            "session_title": titles[run.session_id],
            "project_id": run.project_id,
            "phase": run.phase,
            "iteration": run.iteration,
            "started_at": run.started_at,
            "elapsed_seconds": round(run.elapsed_seconds(), 1),
            "instance_id": run.instance_id,
        }
        if include_user:
            username, nickname = user_names.get(run.user_id, ("", ""))
            item["user_id"] = run.user_id
            item["username"] = username
            item["nickname"] = nickname
        items.append(item)
    return items
