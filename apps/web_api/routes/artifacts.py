"""Artifact index REST routes."""

from __future__ import annotations

from pathlib import Path

from core.artifacts.models import ArtifactRecord
from core.artifacts.service import ArtifactService
from core.projects.repository import ProjectRepository
from core.session.repository import SessionRepository
from core.tools.paths import (
    PathEscapeError,
    WorkspaceScope,
    resolve_workspace_path,
    session_scope,
)
from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from apps.web_api.i18n import api_text, request_locale
from apps.web_api.routes.filesystem import (
    _chat_session_scope_for_request,
    get_projects,
    get_sessions,
)
from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/artifacts", tags=["artifacts"])


def get_artifacts(request: Request) -> ArtifactService:
    return request.app.state.container.artifacts


def _artifact_payload(
    record: ArtifactRecord,
    *,
    storage_root: str,
    scope: WorkspaceScope,
) -> dict[str, object]:
    payload = record.to_dict()
    size = 0
    try:
        target = resolve_workspace_path(storage_root, scope, record.path)
        if target.is_file():
            size = target.stat().st_size
    except (PathEscapeError, OSError):
        size = 0
    payload["size"] = size
    payload["filename"] = Path(record.path).name or record.title
    return payload


def _collect_my_artifact_groups(
    *,
    artifacts: ArtifactService,
    storage_root: str,
    user_id: str,
    daily_sessions: list[tuple[str, str]],
    project_entries: list[tuple[str, str, WorkspaceScope, list[tuple[str, str]]]],
    assistant_label: str,
    untitled_label: str,
    project_default_label: str,
) -> list[dict[str, object]]:
    """Run all synchronous NAS index reads and file stats off the asyncio event loop."""
    groups: list[dict[str, object]] = []

    assistant_sessions: list[dict[str, object]] = []
    assistant_count = 0
    for sid, raw_title in daily_sessions:
        scope = session_scope(user_id, sid)
        items = artifacts.list(scope)
        if not items:
            continue
        title = raw_title.strip() or untitled_label
        assistant_sessions.append(
            {
                "session_id": sid,
                "title": title,
                "artifact_count": len(items),
                "artifacts": [
                    _artifact_payload(item, storage_root=storage_root, scope=scope)
                    for item in items
                ],
            }
        )
        assistant_count += len(items)
    if assistant_sessions:
        groups.append(
            {
                "kind": "assistant",
                "label": assistant_label,
                "artifact_count": assistant_count,
                "sessions": assistant_sessions,
                "artifacts": [],
            }
        )

    for project_id, project_name, file_scope, proj_sessions in project_entries:
        session_nodes: list[dict[str, object]] = []
        project_count = 0
        for sid, raw_title in proj_sessions:
            index_scope = session_scope(user_id, sid)
            items = artifacts.list(index_scope)
            if not items:
                continue
            title = raw_title.strip() or untitled_label
            session_nodes.append(
                {
                    "session_id": sid,
                    "title": title,
                    "artifact_count": len(items),
                    "artifacts": [
                        _artifact_payload(item, storage_root=storage_root, scope=file_scope)
                        for item in items
                    ],
                }
            )
            project_count += len(items)
        # 兼容旧数据 / team 写入的 project-scope 索引（非会话 emit 路径）。
        legacy_items = artifacts.list(file_scope)
        if legacy_items:
            session_nodes.append(
                {
                    "session_id": "",
                    "title": project_default_label,
                    "artifact_count": len(legacy_items),
                    "artifacts": [
                        _artifact_payload(item, storage_root=storage_root, scope=file_scope)
                        for item in legacy_items
                    ],
                }
            )
            project_count += len(legacy_items)
        if not session_nodes:
            continue
        groups.append(
            {
                "kind": "project",
                "project_id": project_id,
                "label": project_name,
                "artifact_count": project_count,
                "sessions": session_nodes,
                "artifacts": [],
            }
        )

    return groups


@router.get("/mine")
async def list_my_artifacts(
    request: Request,
    artifacts: ArtifactService = Depends(get_artifacts),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """Aggregate artifacts across assistant sessions and projects for the portal."""
    _, user = auth_ctx
    locale = request_locale(request)
    storage_root = artifacts._storage_root  # noqa: SLF001

    all_sessions = await sessions.list_sessions(user.id, filter_by_project=False)
    daily_pairs: list[tuple[str, str]] = []
    sessions_by_project: dict[str, list[tuple[str, str]]] = {}
    for session in all_sessions:
        pair = (str(session.id), session.title)
        if session.project_id is None:
            daily_pairs.append(pair)
        else:
            sessions_by_project.setdefault(session.project_id, []).append(pair)

    memberships = await projects.list_memberships(user.id)
    project_entries: list[tuple[str, str, WorkspaceScope, list[tuple[str, str]]]] = [
        (
            project.id,
            project.name,
            member.workspace_scope(),
            sessions_by_project.get(project.id, []),
        )
        for project, member in memberships
    ]

    groups = await run_in_threadpool(
        _collect_my_artifact_groups,
        artifacts=artifacts,
        storage_root=storage_root,
        user_id=user.id,
        daily_sessions=daily_pairs,
        project_entries=project_entries,
        assistant_label=api_text("artifacts.assistantGroup", locale),
        untitled_label=api_text("session.untitled", locale),
        project_default_label=api_text("artifacts.projectDefault", locale),
    )
    return {"groups": groups}


@router.get("")
async def list_artifacts(
    session_id: str | None = None,
    artifacts: ArtifactService = Depends(get_artifacts),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """List artifacts for the current chat session (not the project workspace)."""
    _, user = auth_ctx
    scope = await _chat_session_scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        session_id=session_id,
        write=False,
    )
    records = await run_in_threadpool(artifacts.list, scope)
    return {"items": [record.to_dict() for record in records]}
