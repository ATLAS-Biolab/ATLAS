"""User-scoped runtime state — "is an agent running somewhere else?".

`GET /api/sessions/{id}/runtime` is a point lookup that requires already knowing
which session to ask about. This route is the aggregate the UI needs to show a
running badge on sessions and projects the user is *not* currently looking at,
and it is what the frontend runtime store loads on connect and reconnect.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from apps.web_api.routes.sessions import require_user
from apps.web_api.runtime_view import current_aggregate, resolve_run_items

router = APIRouter(prefix="/api/runtime", tags=["runtime"])


def _get_container(request: Request):
    return request.app.state.container


@router.get("/active")
async def list_active_runs(
    limit: int = Query(50, ge=1, le=200),
    container=Depends(_get_container),
    identity: tuple = Depends(require_user),
) -> dict:
    _, user = identity
    aggregate = await current_aggregate(container)
    runs = [run for run in aggregate.runs if run.user_id == user.id]
    runs.sort(key=lambda run: run.started_at)
    items = await resolve_run_items(runs[:limit], sessions=container.sessions)
    return {"items": items, "total": len(runs), "degraded": aggregate.degraded}
