"""Idle gates on a source chat: fork and review both require it to be between turns."""

from __future__ import annotations

from typing import Any

from core.runtime.models import AgentRunState
from core.session.review import ReviewSessionService


def is_locally_busy(container: Any, session_id: str) -> bool:
    return container.active_queries.is_running(
        session_id
    ) or container.permission_bridge.has_pending_for_session(session_id)


async def is_session_busy(container: Any, session_id: str) -> bool:
    if is_locally_busy(container, session_id):
        return True
    run = await container.agent_runs.latest_for_session(session_id)
    if run is not None and AgentRunState.is_active(run.state):
        return True
    # 现有首版只支持单执行进程；Redis 聚合不可确认时不猜测源空闲。
    if container.distributed.mode == "redis":
        from apps.web_api.runtime_view import current_aggregate

        aggregate = await current_aggregate(container)
        if aggregate.degraded or any(item.session_id == session_id for item in aggregate.runs):
            return True
    return False


def review_service(container: Any) -> ReviewSessionService:
    return ReviewSessionService(
        container.sessions,
        runs=container.agent_runs,
        is_busy=lambda source_id: is_session_busy(container, source_id),
        review_running=lambda source_id: (
            container.active_queries.review_holder(source_id) is not None
        ),
        projects=getattr(container, "projects", None),
    )
