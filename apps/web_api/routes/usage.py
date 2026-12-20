"""Token usage REST routes."""

from __future__ import annotations

from typing import Any

from core.auth.models import is_admin_role
from core.projects.models import ProjectAccessPolicy
from core.usage import validate_group_by, validate_tz_offset
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from apps.web_api.auth_deps import require_user

router = APIRouter(prefix="/api/usage", tags=["usage"])


@router.get("")
async def user_usage(
    request: Request,
    start: str | None = Query(None, description="Start date/time (ISO-8601)"),
    end: str | None = Query(None, description="End date/time (ISO-8601)"),
    group_by: str = Query("day", description="Grouping: day | week | month"),
    tz_offset: int = Query(0, description="Client UTC offset in minutes (-840..840)"),
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    """Current user token usage summary (bucketed when start or end is supplied)."""
    _, user = auth_ctx
    meter = request.app.state.container.usage_meter
    try:
        validate_group_by(group_by)
        validate_tz_offset(tz_offset)
        if start or end:
            return await meter.summary_by_time_range(
                user.username,
                start=start,
                end=end,
                group_by=group_by,
                tz_offset_minutes=tz_offset,
            )
        return await meter.summary_for_user(user.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/session/{session_id}")
async def usage_by_session(
    session_id: str,
    request: Request,
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    """Single-session token usage (owner or admin; project sessions also verify read membership)."""
    _, user = auth_ctx
    container = request.app.state.container
    session = await container.sessions.find_by_id(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if session.user_id != user.id and not is_admin_role(user.role):
        raise HTTPException(status_code=404, detail="session not found")
    if session.project_id is not None and not is_admin_role(user.role):
        member = await container.projects.get_member(session.project_id, user.id)
        if not ProjectAccessPolicy.can_read(member):
            raise HTTPException(status_code=403, detail="project access denied")
    return await container.usage_meter.summary_by_session(session_id)


@router.get("/project/{project_id}")
async def usage_by_project(
    project_id: str,
    request: Request,
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    """Single-project token usage (project member with read access or admin)."""
    _, user = auth_ctx
    container = request.app.state.container
    if not is_admin_role(user.role):
        member = await container.projects.get_member(project_id, user.id)
        if not ProjectAccessPolicy.can_read(member):
            raise HTTPException(status_code=403, detail="project access denied")
    return await container.usage_meter.summary_by_project(project_id)


@router.get("/model")
async def usage_by_model(
    request: Request,
    start: str | None = Query(None, description="Start date/time (ISO-8601)"),
    end: str | None = Query(None, description="End date/time (ISO-8601)"),
    tz_offset: int = Query(0, description="Client UTC offset in minutes (-840..840)"),
    auth_ctx=Depends(require_user),
) -> list[dict[str, Any]]:
    """Current user token usage grouped by catalog model."""
    _, user = auth_ctx
    try:
        return await request.app.state.container.usage_meter.summary_by_model(
            user.username, start=start, end=end, tz_offset_minutes=tz_offset
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
