"""Admin runtime observability — platform-wide agent run visibility.

Answers the question that blocks every deploy: "is anyone in the middle of
something right now?". Read-only by design, so nothing here can affect a
running agent.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from core.runtime.presence import PresenceAggregate
from fastapi import APIRouter, Depends, Query, Request

from apps.web_api.auth_deps import require_admin
from apps.web_api.runtime_view import current_aggregate, resolve_run_items

router = APIRouter(prefix="/api/auth/admin/runtime", tags=["admin-runtime"])

_PREFLIGHT_WINDOW = timedelta(minutes=15)


def _get_container(request: Request):
    return request.app.state.container


def _instance_rows(aggregate: PresenceAggregate) -> list[dict]:
    return [
        {
            "instance_id": snapshot.instance_id,
            "last_heartbeat": snapshot.published_at,
            "active_queries": len(snapshot.runs),
            "active_users": snapshot.active_user_count(),
            "ws_connections": snapshot.ws_connections,
        }
        for snapshot in aggregate.instances
    ]


@router.get("/overview")
async def runtime_overview(
    container=Depends(_get_container),
    _admin=Depends(require_admin),
) -> dict:
    """实时并发总览：平台合计 + 每实例分解。"""
    del _admin
    aggregate = await current_aggregate(container)
    return {
        "totals": {
            "active_queries": aggregate.active_queries,
            "active_users": aggregate.active_users,
            "ws_connections": aggregate.ws_connections,
        },
        "instances": _instance_rows(aggregate),
        # degraded=true 表示无法跨实例聚合，数字只覆盖当前实例。
        "degraded": aggregate.degraded,
    }


@router.get("/active")
async def runtime_active(
    limit: int = Query(50, ge=1, le=200),
    container=Depends(_get_container),
    _admin=Depends(require_admin),
) -> dict:
    """在跑明细（跨用户）。"""
    del _admin
    aggregate = await current_aggregate(container)
    runs = sorted(aggregate.runs, key=lambda run: run.elapsed_seconds(), reverse=True)[:limit]
    items = await resolve_run_items(
        runs,
        sessions=container.sessions,
        users=container.users,
        include_user=True,
    )
    return {
        "items": items,
        "total": aggregate.active_queries,
        "degraded": aggregate.degraded,
    }


@router.get("/preflight")
async def runtime_preflight(
    container=Depends(_get_container),
    _admin=Depends(require_admin),
) -> dict:
    """发布前排查：现在更新会影响多少人、打断多长的任务。

    只读：不拒绝新请求、不中断在跑任务。
    """
    del _admin
    aggregate = await current_aggregate(container)
    since = datetime.now(UTC) - _PREFLIGHT_WINDOW
    try:
        recent_starts = await container.agent_runs.count_started_since(since)
    except Exception:  # noqa: BLE001 — 排查页不能因为一个统计查询整页失败
        recent_starts = 0
    return {
        "active_queries": aggregate.active_queries,
        "affected_users": aggregate.active_users,
        "longest_running_seconds": round(aggregate.longest_running_seconds(), 1),
        "recent_start_rate_15m": recent_starts,
        "window_minutes": int(_PREFLIGHT_WINDOW.total_seconds() // 60),
        "instances": _instance_rows(aggregate),
        "degraded": aggregate.degraded,
    }
