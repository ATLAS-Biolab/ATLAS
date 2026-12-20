"""Todo list REST routes."""

from __future__ import annotations

from core.projects.repository import ProjectRepository
from core.session.repository import SessionRepository
from core.todos.service import TodoService
from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from apps.web_api.routes.filesystem import (
    _chat_session_scope_for_request,
    get_projects,
    get_sessions,
)
from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/todos", tags=["todos"])


def get_todos(request: Request) -> TodoService:
    return request.app.state.container.todos


@router.get("")
async def list_todos(
    session_id: str | None = None,
    todos: TodoService = Depends(get_todos),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """List todos for the current chat session (not the project workspace)."""
    _, user = auth_ctx
    scope = await _chat_session_scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        session_id=session_id,
        write=False,
    )
    items = await run_in_threadpool(todos.read, scope)
    return {"items": [item.to_dict() for item in items]}
