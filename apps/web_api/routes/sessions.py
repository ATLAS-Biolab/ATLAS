"""Session REST routes."""

from __future__ import annotations

import asyncio

from core.auth.errors import AuthError
from core.auth.service import AuthService
from core.messages.history import HISTORY_PAGE_SIZE
from core.messages.models import DisplayMessage, is_user_visible, to_history_display
from core.projects.models import ProjectAccessPolicy
from core.projects.repository import ProjectRepository
from core.runtime.activity import (
    pending_interactive_kind,
    pending_interactive_kind_from_rows,
    resolve_session_activity,
)
from core.session.cleanup import delete_session_workspace, prune_git_worktrees
from core.session.fork import SessionForkError, SessionForkRequest, SessionForkService
from core.session.ids import as_chat_session_id
from core.session.repository import SessionRepository, new_chat_session_id
from core.session.review import ReviewRequest, ReviewSessionError
from core.session.seen import finished_run_seen
from core.tools.paths import session_scope
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from apps.web_api.auth_deps import require_user
from apps.web_api.history_projection import project_history_messages
from apps.web_api.runtime_view import runtime_state_payload
from apps.web_api.session_gate import is_locally_busy, is_session_busy, review_service
from apps.web_api.ws.activity_seen import publish_activity_seen

router = APIRouter(prefix="/api/sessions", tags=["sessions"])
assistant_router = APIRouter(prefix="/api/assistant", tags=["assistant"])


class CreateSessionRequest(BaseModel):
    title: str = ""
    project_id: str | None = None


class RenameSessionRequest(BaseModel):
    title: str = ""


_TITLE_MAX = 120


def get_container(request: Request):
    return request.app.state.container


def get_auth(request: Request) -> AuthService:
    return request.app.state.container.auth


def get_sessions(request: Request) -> SessionRepository:
    return request.app.state.container.sessions


def get_projects(request: Request) -> ProjectRepository:
    return request.app.state.container.projects


async def resolve_session_or_subagent_alias(
    session_id: str,
    *,
    sessions: SessionRepository,
    agent_runs,
):
    """Resolve *session_id*; map resumed ``web_sub_<run_id>`` aliases via ``agent_runs``."""
    try:
        chat_id = as_chat_session_id(session_id)
    except (TypeError, ValueError):
        return session_id, None
    session = await sessions.find_by_id(str(chat_id))
    if session is not None or agent_runs is None or not str(chat_id).startswith("web_sub_"):
        return chat_id, session
    run_id = str(chat_id).removeprefix("web_sub_")
    if not run_id:
        return chat_id, None
    run_row = await agent_runs.find_by_id(run_id)
    target_sid = (
        str(getattr(run_row, "session_id", "") or "").strip() if run_row is not None else ""
    )
    if not target_sid or target_sid == str(chat_id):
        return chat_id, None
    try:
        resolved_id = as_chat_session_id(target_sid)
    except (TypeError, ValueError):
        return chat_id, None
    return resolved_id, await sessions.find_by_id(str(resolved_id))


async def _can_access_session(
    *, session, user_id: str, projects: ProjectRepository, write: bool = False
) -> bool:
    # 项目会话默认私人：仅创建者本人、且仍是项目成员时可访问。
    if session is None or session.user_id != user_id:
        return False
    if session.project_id is None:
        return True
    member = await projects.get_member(session.project_id, user_id)
    return ProjectAccessPolicy.can_write(member) if write else ProjectAccessPolicy.can_read(member)


@router.get("")
async def list_sessions(
    request: Request,
    project_id: str | None = Query(default=None),
    q: str = Query("", max_length=100),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    filter_by_project = project_id is not None
    normalized_project_id: str | None = None
    if project_id is not None and project_id.lower() not in {"null", "none", "daily"}:
        normalized_project_id = project_id
        member = await projects.get_member(normalized_project_id, user.id)
        if not ProjectAccessPolicy.can_read(member):
            raise HTTPException(status_code=403, detail="project access denied")
    page, total = await sessions.list_sessions_page(
        user.id,
        project_id=normalized_project_id,
        filter_by_project=filter_by_project,
        query=q,
        limit=limit,
        offset=offset,
    )
    activities = await _activities_for_sessions(
        request.app.state.container,
        [str(item.id) for item in page],
    )
    payload = [_session_item(item, activities) for item in page]
    return {"items": payload, "total": total}


def _session_item(item, activities: dict[str, tuple[str, str]]) -> dict:
    activity, run_id = activities.get(str(item.id), ("idle", ""))
    body = item.model_dump(mode="json")
    body["activity"] = activity
    body["activity_run_id"] = run_id or None
    body["activity_unseen"] = bool(run_id) and (item.seen_run_id or "") != run_id
    return body


@assistant_router.get("/session")
async def get_assistant_session(
    request: Request,
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """The caller's permanent assistant thread, created on first use."""
    _, user = auth_ctx
    session = await sessions.get_or_create_assistant(user.id)
    activities = await _activities_for_sessions(request.app.state.container, [str(session.id)])
    return _session_item(session, activities)


@router.post("")
async def create_session(
    body: CreateSessionRequest,
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    # 无项目的日常对话已由个人助手线程承接。
    if body.project_id is None:
        raise HTTPException(status_code=422, detail="project_required")
    member = await projects.get_member(body.project_id, user.id)
    if not ProjectAccessPolicy.can_write(member):
        raise HTTPException(status_code=403, detail="project access denied")
    chat_id = new_chat_session_id()
    session = await sessions.get_or_create(
        chat_id, user_id=user.id, title=body.title, project_id=body.project_id
    )
    return session.model_dump(mode="json")


@router.post("/{session_id}/fork")
async def fork_session(
    session_id: str,
    body: SessionForkRequest,
    request: Request,
    container=Depends(get_container),
    auth_ctx=Depends(require_user),
) -> JSONResponse:
    _, user = auth_ctx
    service = SessionForkService(
        sessions=container.sessions,
        users=container.users,
        projects=container.projects,
        storage_root=container.filesystem.storage_root,
        storage_quota=container.storage_quota,
        is_busy=lambda source_id: is_session_busy(container, source_id),
        is_locally_busy=lambda source_id: is_locally_busy(container, source_id),
        runs=container.agent_runs,
    )
    try:
        session, created = await service.fork(
            session_id,
            user.id,
            body,
            language=request.headers.get("accept-language", "zh-CN"),
        )
    except AuthError as exc:
        raise HTTPException(status_code=403, detail=exc.to_detail()) from exc
    except SessionForkError as exc:
        raise HTTPException(
            status_code=exc.status, detail={"code": exc.code, "message": exc.code}
        ) from exc
    payload = session.model_dump(
        mode="json",
        include={
            "id",
            "user_id",
            "project_id",
            "title",
            "is_active",
            "created_at",
            "updated_at",
            "fork_origin",
        },
    )
    return JSONResponse(
        {"session": payload, "created": created}, status_code=201 if created else 200
    )


def _review_session_payload(session) -> dict:
    return session.model_dump(
        mode="json",
        include={
            "id",
            "user_id",
            "project_id",
            "parent_session_id",
            "title",
            "is_active",
            "created_at",
            "updated_at",
            "review_origin",
        },
    )


@router.post("/{session_id}/review")
async def create_review_session(
    session_id: str,
    body: ReviewRequest,
    container=Depends(get_container),
    auth_ctx=Depends(require_user),
) -> JSONResponse:
    """Create a cold-start readonly review anchored on the source's latest answer."""
    _, user = auth_ctx
    try:
        chat_id = as_chat_session_id(session_id)
    except TypeError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc
    source = await container.sessions.find_by_id(str(chat_id))
    if not await _can_access_session(
        session=source, user_id=user.id, projects=container.projects, write=True
    ):
        raise HTTPException(status_code=404, detail="session not found")
    try:
        review = await review_service(container).create(
            str(chat_id), user_id=user.id, message_id=body.message_id
        )
    except ReviewSessionError as exc:
        raise HTTPException(
            status_code=exc.status, detail={"code": exc.code, "message": exc.code}
        ) from exc
    return JSONResponse({"session": _review_session_payload(review)}, status_code=201)


@router.get("/{session_id}/reviews")
async def list_review_results(
    session_id: str,
    container=Depends(get_container),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    try:
        chat_id = as_chat_session_id(session_id)
    except TypeError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc
    source = await container.sessions.find_by_id(str(chat_id))
    if not await _can_access_session(session=source, user_id=user.id, projects=container.projects):
        raise HTTPException(status_code=404, detail="session not found")
    results = await review_service(container).list_results(
        str(chat_id), user_id=user.id, is_running=container.active_queries.is_running
    )
    return {"items": [item.model_dump(mode="json") for item in results]}


@router.delete("/{session_id}")
async def delete_session(
    session_id: str,
    request: Request,
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict[str, str]:
    _, user = auth_ctx
    try:
        chat_id = as_chat_session_id(session_id)
    except TypeError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc
    session = await sessions.find_by_id(str(chat_id))
    if not await _can_access_session(
        session=session, user_id=user.id, projects=projects, write=True
    ):
        raise HTTPException(status_code=404, detail="session not found")
    assert session is not None
    if session.kind == "assistant":
        raise HTTPException(
            status_code=409,
            detail={"code": "assistant_session", "message": "assistant thread cannot be deleted"},
        )
    runtime = getattr(request.app.state.container, "session_runtime", None)
    if runtime is not None:
        await runtime.cancel_turn(str(chat_id), force=True, reason="session_deleted")
        if hasattr(runtime, "session_queue_guard"):
            async with runtime.session_queue_guard(str(chat_id)):
                await runtime.cancel_turn(str(chat_id), force=True, reason="session_deleted")
                # 硬删 DB 行（FK 级联 messages/team_runs/team_run_bindings/session_queued_messages）。
                await sessions.delete(chat_id)
        else:
            await sessions.delete(chat_id)
    else:
        await sessions.delete(chat_id)
    # 级联回收会话工作目录：.todos/.artifacts/.memory/.retrieval
    # 及团队运行 worktree 文件；并 best-effort 清理 git worktree 行政残留。
    # Same resolved root the filesystem API writes to (a relative config root would differ).
    storage_root = str(request.app.state.container.filesystem.storage_root)
    owner_id = session.user_id if session is not None else user.id
    # rmtree on NFS and the git subprocess both block; keep them off the event loop.
    removed_dir = await run_in_threadpool(
        delete_session_workspace, storage_root, owner_id, str(chat_id)
    )
    await run_in_threadpool(prune_git_worktrees, storage_root)
    await request.app.state.container.storage_quota.forget(session_scope(owner_id, str(chat_id)))
    request.app.state.container.permission_allowlist.clear_session(session_id=str(chat_id))
    return {"status": "ok", "removed_dir": "true" if removed_dir else "false"}


def _lazy_event_log_loader(container, chat_id):
    """Build a zero-cost lazy loader for legacy pre-0079 EventLog fallback on REST reads."""
    query_handler = getattr(container, "query_handler", None)
    if query_handler is None or not hasattr(query_handler, "_load_event_log_summaries"):
        return None

    async def _load() -> dict[str, dict]:
        rows = await query_handler._load_event_log_summaries(chat_id, limit=50)  # noqa: SLF001
        return {
            str(row.get("run_id") or "").strip(): row
            for row in rows
            if str(row.get("run_id") or "").strip()
        }

    return _load


@router.get("/{session_id}/messages")
async def get_messages(
    session_id: str,
    request: Request,
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
    before_index: int | None = Query(default=None),
    limit: int | None = Query(default=None),
    include_first_user: bool = Query(default=False),
) -> dict:
    _, user = auth_ctx
    agent_runs = getattr(request.app.state.container, "agent_runs", None)
    chat_id, session = await resolve_session_or_subagent_alias(
        session_id,
        sessions=sessions,
        agent_runs=agent_runs,
    )
    if not await _can_access_session(session=session, user_id=user.id, projects=projects):
        raise HTTPException(status_code=404, detail="session not found")
    container = request.app.state.container
    page_size = HISTORY_PAGE_SIZE if limit is None else max(1, min(int(limit), HISTORY_PAGE_SIZE))
    page = await sessions.get_history_page(
        chat_id,
        limit=page_size,
        before_index=before_index,
        for_display=True,
    )
    items, _ = await project_history_messages(
        page.messages,
        chat_id=str(chat_id),
        sessions=sessions,
        agent_runs=agent_runs,
        agent_manager=getattr(container, "agent_manager", None),
        active_queries=getattr(container, "active_queries", None),
        event_log_loader=_lazy_event_log_loader(container, chat_id),
        is_single_instance=getattr(
            getattr(container, "distributed", None), "is_single_instance", True
        ),
        include_pending_tools=before_index is None,
        tool_lookup=getattr(getattr(container, "tool_registry", None), "get", None),
    )
    payload: dict = {
        "items": items,
        "total": page.total,
        "has_more": page.has_more,
        "oldest_index": page.oldest_index,
    }
    if include_first_user:
        first_user = await sessions.get_first_message_of_types(
            chat_id,
            ("user_input",),
            for_display=True,
        )
        payload["first_user"] = (
            to_history_display(first_user).model_dump(mode="json")
            if first_user is not None and is_user_visible(first_user)
            else None
        )
    return payload


@router.get("/{session_id}/messages/{message_id}")
async def get_message(
    session_id: str,
    message_id: str,
    request: Request,
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    agent_runs = getattr(request.app.state.container, "agent_runs", None)
    chat_id, session = await resolve_session_or_subagent_alias(
        session_id,
        sessions=sessions,
        agent_runs=agent_runs,
    )
    if not await _can_access_session(session=session, user_id=user.id, projects=projects):
        raise HTTPException(status_code=404, detail="session not found")
    message = await sessions.get_message(chat_id, message_id)
    if message is None or not is_user_visible(message):
        raise HTTPException(status_code=404, detail="message not found")
    container = request.app.state.container
    projected, _ = await project_history_messages(
        [message],
        chat_id=str(chat_id),
        sessions=sessions,
        agent_runs=agent_runs,
        agent_manager=getattr(container, "agent_manager", None),
        active_queries=getattr(container, "active_queries", None),
        event_log_loader=_lazy_event_log_loader(container, chat_id),
        full_display=True,
        is_single_instance=getattr(
            getattr(container, "distributed", None), "is_single_instance", True
        ),
    )
    if projected:
        return projected[0]
    return DisplayMessage.from_unified(message).model_dump(mode="json")


_RECENT_FOR_ACTIVITY = 40
_NO_CARD_STATES = frozenset({"running", "failed", "cancelled", "interrupted"})


async def _activities_for_sessions(
    container,
    session_ids: list[str],
    *,
    latest_states: dict[str, tuple[str, str]] | None = None,
) -> dict[str, tuple[str, str]]:
    """One status and its run id per session on the picker page."""
    if not session_ids:
        return {}
    states = (
        latest_states
        if latest_states is not None
        else await container.agent_runs.latest_states_for_sessions(session_ids)
    )
    prepared: list[tuple[str, str | None, str, bool]] = []
    need_recent_ids: list[str] = []
    for session_id in session_ids:
        state_run = states.get(session_id)
        run_state = state_run[0] if state_run else None
        run_id = state_run[1] if state_run else ""
        if container.active_queries.get(session_id) is not None:
            run_state = "running"
        pending_permission = container.permission_bridge.has_pending_for_session(session_id)
        prepared.append((session_id, run_state, run_id, pending_permission))
        if not pending_permission and run_state not in _NO_CARD_STATES:
            need_recent_ids.append(session_id)

    # Single indexed Top-N batch query (PG LATERAL / SQLite UNION ALL) over 4 tiny columns,
    # avoiding N+1 pool starvation AND avoiding 800x Pydantic construction per /api/sessions call.
    pending_kind_by_sid: dict[str, str | None] = {}
    if need_recent_ids:
        if hasattr(container.sessions, "get_recent_activity_rows_for_sessions"):
            rows_by_sid = await container.sessions.get_recent_activity_rows_for_sessions(
                need_recent_ids,
                limit=_RECENT_FOR_ACTIVITY,
            )
            pending_kind_by_sid = {
                sid: pending_interactive_kind_from_rows(rows_by_sid.get(sid, []))
                for sid in need_recent_ids
            }
        elif hasattr(container.sessions, "get_recent_messages_for_sessions"):
            recent_by_sid = await container.sessions.get_recent_messages_for_sessions(
                need_recent_ids,
                limit=_RECENT_FOR_ACTIVITY,
                for_display=True,
            )
            pending_kind_by_sid = {
                sid: pending_interactive_kind(recent_by_sid.get(sid, [])) for sid in need_recent_ids
            }
        else:
            fetched = await asyncio.gather(
                *(
                    container.sessions.get_messages(
                        as_chat_session_id(sid),
                        limit=_RECENT_FOR_ACTIVITY,
                        for_display=True,
                    )
                    for sid in need_recent_ids
                )
            )
            pending_kind_by_sid = {
                sid: pending_interactive_kind(msgs)
                for sid, msgs in zip(need_recent_ids, fetched, strict=False)
            }

    activities: dict[str, tuple[str, str]] = {}
    for session_id, run_state, run_id, pending_permission in prepared:
        pending_kind = pending_kind_by_sid.get(session_id)
        activities[session_id] = (
            resolve_session_activity(
                run_state=run_state,
                pending_permission=pending_permission,
                pending_ui_kind=pending_kind,
            ),
            run_id,
        )
    return activities


activities_for_sessions = _activities_for_sessions


async def _session_activity(container, chat_id: str, *, querying: bool) -> str:
    """Outcome that survives a reload. In-memory query wins over a stale row."""
    run_state = "running" if querying else None
    if run_state is None:
        run = await container.agent_runs.latest_for_session(chat_id)
        if run is not None:
            run_state = run.state
    pending_permission = container.permission_bridge.has_pending_for_session(chat_id)
    pending_kind = None
    # A bad ending is the status. Only a clean stop needs the unanswered card.
    if not pending_permission and run_state not in {
        "running",
        "failed",
        "cancelled",
        "interrupted",
    }:
        recent = await container.sessions.get_messages(
            as_chat_session_id(chat_id),
            limit=_RECENT_FOR_ACTIVITY,
            for_display=True,
        )
        pending_kind = pending_interactive_kind(recent)
    return resolve_session_activity(
        run_state=run_state,
        pending_permission=pending_permission,
        pending_ui_kind=pending_kind,
    )


@router.post("/{session_id}/seen")
async def mark_session_seen(
    session_id: str,
    request: Request,
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    """The user opened this session. The server picks the latest finished run."""
    _, user = auth_ctx
    try:
        chat_id = as_chat_session_id(session_id)
    except TypeError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc
    session = await sessions.find_by_id(str(chat_id))
    if not await _can_access_session(session=session, user_id=user.id, projects=projects):
        raise HTTPException(status_code=404, detail="session not found")
    container = request.app.state.container
    run_id, changed = await finished_run_seen(sessions, container.agent_runs, str(chat_id))
    if changed and run_id:
        await publish_activity_seen(
            container.fanout,
            user_id=user.id,
            session_id=str(chat_id),
            run_id=run_id,
        )
    return {"session_id": session_id, "seen_run_id": run_id, "recorded": changed}


@router.patch("/{session_id}")
async def rename_session(
    session_id: str,
    body: RenameSessionRequest,
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    """Rename without moving the session in the recency list."""
    _, user = auth_ctx
    title = body.title.strip()
    if not title or len(title) > _TITLE_MAX:
        raise HTTPException(status_code=400, detail="invalid title")
    try:
        chat_id = as_chat_session_id(session_id)
    except TypeError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc
    session = await sessions.find_by_id(str(chat_id))
    if not await _can_access_session(
        session=session, user_id=user.id, projects=projects, write=True
    ):
        raise HTTPException(status_code=404, detail="session not found")
    updated = await sessions.rename(str(chat_id), title)
    return {
        "session": {
            "id": str(updated.id),
            "title": updated.title,
            "updated_at": updated.updated_at,
        }
    }


@router.post("/{session_id}/unseen")
async def mark_session_unseen(
    session_id: str,
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    """Clear the opened run so the list shows the session as unread again."""
    _, user = auth_ctx
    try:
        chat_id = as_chat_session_id(session_id)
    except TypeError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc
    session = await sessions.find_by_id(str(chat_id))
    if not await _can_access_session(
        session=session, user_id=user.id, projects=projects, write=False
    ):
        raise HTTPException(status_code=404, detail="session not found")
    cleared = await sessions.clear_run_seen(str(chat_id))
    return {"session_id": str(chat_id), "cleared": cleared}


@router.get("/{session_id}/runtime")
async def get_runtime(
    session_id: str,
    request: Request,
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    try:
        chat_id = as_chat_session_id(session_id)
    except TypeError as exc:
        raise HTTPException(status_code=404, detail="session not found") from exc
    session = await sessions.find_by_id(str(chat_id))
    if not await _can_access_session(session=session, user_id=user.id, projects=projects):
        raise HTTPException(status_code=404, detail="session not found")
    container = request.app.state.container
    active = container.active_queries.get(str(chat_id))
    runtime_state = runtime_state_payload(active)
    activity = await _session_activity(container, str(chat_id), querying=runtime_state["querying"])
    return {
        "session_id": session_id,
        "runtime_state": runtime_state,
        "activity": activity,
    }
