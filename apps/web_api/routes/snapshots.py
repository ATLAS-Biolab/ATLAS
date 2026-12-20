"""Conversation snapshots.

两套读取入口共用同一份负载：``/api/snapshots/{id}`` 供创建者和指定账号（需登录），
``/api/snapshot-links/{token}`` 供「任何持链接者」受众（公开，无需登录）。快照
token 只在这里被接受，文件、WS、项目邀请 API 都不认它。
"""

from __future__ import annotations

from core.config.models import DEFAULT_SNAPSHOT_MAX_FILES, DEFAULT_SNAPSHOT_MAX_TOTAL_MB
from core.filesystem.quota import StorageQuotaExceededError
from core.projects.repository import ProjectRepository
from core.session.ids import as_chat_session_id
from core.session.repository import SessionRepository
from core.snapshots.models import ConversationSnapshot, SnapshotAudience, SnapshotResourceKind
from core.snapshots.service import (
    SnapshotAuthRequiredError,
    SnapshotError,
    SnapshotForbiddenError,
    SnapshotLimitError,
    SnapshotLimits,
    SnapshotNotFoundError,
    SnapshotRevokedError,
    SnapshotService,
    SnapshotSourceError,
)
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from apps.web_api.auth_deps import require_admin, resolve_optional_user_id
from apps.web_api.routes.filesystem import _scope_for_request
from apps.web_api.routes.projects import get_projects, public_user_label, user_labels
from apps.web_api.routes.sessions import get_sessions, require_user
from apps.web_api.routes.storage_quota import quota_http_error

router = APIRouter(prefix="/api/snapshots", tags=["snapshots"])
link_router = APIRouter(prefix="/api/snapshot-links", tags=["snapshots"])
admin_router = APIRouter(prefix="/api/admin/snapshots", tags=["admin-snapshots"])

_ERROR_STATUS: dict[type[SnapshotError], int] = {
    SnapshotNotFoundError: 404,
    SnapshotRevokedError: 410,
    SnapshotForbiddenError: 403,
    SnapshotAuthRequiredError: 401,
    SnapshotLimitError: 400,
    SnapshotSourceError: 400,
}
_LINK_AUDIENCES = frozenset({SnapshotAudience.LINK, SnapshotAudience.AUTHENTICATED})
_LINK_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Robots-Tag": "noindex, nofollow",
}
_MAX_VIEWERS = 50


class SnapshotCreateRequest(BaseModel):
    session_id: str = Field(min_length=1)
    audience: SnapshotAudience = SnapshotAudience.LINK
    usernames: list[str] = Field(default_factory=list, max_length=_MAX_VIEWERS)
    files: list[str] = Field(default_factory=list)
    title: str | None = Field(default=None, max_length=200)
    # 勾选的条 id（见 GET /api/snapshots/preview）；缺省为整段会话。
    turn_ids: list[str] | None = Field(default=None, max_length=2000)


def get_snapshots(request: Request) -> SnapshotService:
    service = request.app.state.container.snapshots
    if service is None:
        raise HTTPException(status_code=503, detail="snapshots are not available")
    return service


def _http_error(exc: SnapshotError) -> HTTPException:
    status = _ERROR_STATUS.get(type(exc), 400)
    return HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)})


def _summary(snapshot: ConversationSnapshot, labels: dict[str, dict]) -> dict:
    return {
        "id": snapshot.id,
        "title": snapshot.title,
        "audience": snapshot.audience.value,
        "message_count": snapshot.message_count,
        "created_at": snapshot.created_at.isoformat(),
        "revoked_at": snapshot.revoked_at.isoformat() if snapshot.revoked_at else None,
        "creator": labels.get(snapshot.created_by, {"user_id": snapshot.created_by}),
    }


async def _resolve_viewers(request: Request, usernames: list[str]) -> list[str]:
    users = request.app.state.container.users
    ids: list[str] = []
    unknown: list[str] = []
    for raw in dict.fromkeys(name.strip() for name in usernames if name.strip()):
        user = await users.find_by_username(raw)
        if user is None or user.account_state != "active" or not user.is_active or user.is_banned:
            unknown.append(raw)
        else:
            ids.append(user.id)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "unknown_users",
                "message": "one or more specified users cannot be added",
            },
        )
    return ids


async def _detail(
    request: Request,
    service: SnapshotService,
    snapshot: ConversationSnapshot,
    viewer_id: str | None,
    *,
    anonymous: bool = False,
) -> dict:
    is_creator = viewer_id is not None and snapshot.created_by == viewer_id
    viewer_ids = await service.viewers(snapshot) if is_creator else []
    labels = await user_labels(request, {snapshot.created_by, *viewer_ids})
    resources = await service.resources(snapshot)
    payload = _summary(snapshot, labels)
    if anonymous:
        payload["creator"] = public_user_label(payload["creator"])
    payload.update(
        {
            "is_creator": is_creator,
            "messages": await service.messages(snapshot),
            "files": [
                {
                    "id": item.id,
                    "name": item.name,
                    "mime_type": item.mime_type,
                    "size_bytes": item.size_bytes,
                    "sha256": item.sha256,
                }
                for item in resources
                if item.kind == SnapshotResourceKind.FILE
            ],
        }
    )
    if is_creator:
        payload["viewers"] = [labels[uid] for uid in viewer_ids]
    return payload


_SAFE_INLINE_ATTACHMENT_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_SANDBOX_CSP = "default-src 'none'; sandbox"


def _file_response(path, name: str, mime_type: str) -> FileResponse:
    # 产物可能是 HTML/SVG：一律以附件下载，禁止同源内联渲染。
    return FileResponse(
        path,
        media_type=mime_type,
        filename=name.rsplit("/", 1)[-1],
        content_disposition_type="attachment",
        headers={
            **_LINK_HEADERS,
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": _SANDBOX_CSP,
        },
    )


def _attachment_response(path, name: str, mime_type: str) -> FileResponse:
    normalized_mime = (mime_type or "").split(";", 1)[0].strip().lower()
    if normalized_mime in _SAFE_INLINE_ATTACHMENT_MIMES:
        disposition = "inline"
        effective_mime = normalized_mime
    else:
        disposition = "attachment"
        effective_mime = "application/octet-stream"
    return FileResponse(
        path,
        media_type=effective_mime,
        filename=name.rsplit("/", 1)[-1],
        content_disposition_type=disposition,
        headers={
            **_LINK_HEADERS,
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": _SANDBOX_CSP,
        },
    )


@router.post("")
async def create_snapshot(
    body: SnapshotCreateRequest,
    request: Request,
    service: SnapshotService = Depends(get_snapshots),
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    if (
        body.audience == SnapshotAudience.LINK
        and not request.app.state.container.settings.auth.allow_public_snapshots
    ):
        raise HTTPException(
            status_code=403,
            detail={
                "code": "public_snapshots_disabled",
                "message": "public snapshot links are disabled by administrator",
            },
        )
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=None,
        session_id=body.session_id,
        write=False,
    )
    session = await sessions.find_by_id(str(as_chat_session_id(body.session_id)))
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    viewer_ids = (
        await _resolve_viewers(request, body.usernames)
        if body.audience == SnapshotAudience.USERS
        else []
    )
    limits = SnapshotLimits(
        max_files=DEFAULT_SNAPSHOT_MAX_FILES,
        max_total_bytes=DEFAULT_SNAPSHOT_MAX_TOTAL_MB * 1024 * 1024,
    )
    try:
        snapshot, token = await service.create(
            creator_id=user.id,
            session=session,
            scope=scope,
            audience=body.audience,
            viewer_ids=viewer_ids,
            files=body.files,
            limits=limits,
            title=body.title,
            turn_ids=body.turn_ids,
        )
    except StorageQuotaExceededError as exc:
        raise quota_http_error(exc) from exc
    except SnapshotError as exc:
        raise _http_error(exc) from exc
    labels = await user_labels(request, {user.id})
    return {
        "snapshot": _summary(snapshot, labels),
        "path": f"/snapshots/{snapshot.id}",
        "token": token,
        "link_path": f"/s/{token}" if token else None,
    }


@router.get("/preview")
async def preview_snapshot(
    request: Request,
    session_id: str = Query(min_length=1),
    service: SnapshotService = Depends(get_snapshots),
    sessions: SessionRepository = Depends(get_sessions),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    """创建前的勾选预览：每条 ``{id, role, selectable, messages}``，只有 ``selectable`` 的可勾选。"""
    _, user = auth_ctx
    # 与创建同一套访问校验（项目会话须仍是成员）。
    await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=None,
        session_id=session_id,
        write=False,
    )
    session = await sessions.find_by_id(str(as_chat_session_id(session_id)))
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    try:
        turns = await service.preview(creator_id=user.id, session=session)
    except SnapshotError as exc:
        raise _http_error(exc) from exc
    return {
        "turns": turns,
        "allow_public_snapshots": request.app.state.container.settings.auth.allow_public_snapshots,
    }


@router.get("")
async def list_snapshots(
    request: Request,
    scope: str = Query("mine", pattern="^(mine|shared)$"),
    service: SnapshotService = Depends(get_snapshots),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    items = (
        await service.list_mine(user.id)
        if scope == "mine"
        else await service.list_shared_with(user.id)
    )
    labels = await user_labels(request, {item.created_by for item in items})
    payload = []
    for item in items:
        summary = _summary(item, labels)
        if scope == "mine" and item.audience in _LINK_AUDIENCES and not item.revoked:
            token = service.decrypt_share_token(item)
            summary["link_path"] = f"/s/{token}" if token else None
        payload.append(summary)
    return {"items": payload}


@router.get("/{snapshot_id}")
async def read_snapshot(
    snapshot_id: str,
    request: Request,
    service: SnapshotService = Depends(get_snapshots),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    try:
        snapshot = await service.open_by_id(snapshot_id, user.id)
        return await _detail(request, service, snapshot, user.id)
    except SnapshotError as exc:
        raise _http_error(exc) from exc


@router.get("/{snapshot_id}/files/{resource_id}")
async def read_snapshot_file(
    snapshot_id: str,
    resource_id: str,
    service: SnapshotService = Depends(get_snapshots),
    auth_ctx=Depends(require_user),
) -> FileResponse:
    _, user = auth_ctx
    try:
        snapshot = await service.open_by_id(snapshot_id, user.id)
        resource, path = await service.file(snapshot, resource_id)
    except SnapshotError as exc:
        raise _http_error(exc) from exc
    return _file_response(path, resource.name, resource.mime_type)


@router.get("/{snapshot_id}/attachments/{resource_id}")
async def read_snapshot_attachment(
    snapshot_id: str,
    resource_id: str,
    service: SnapshotService = Depends(get_snapshots),
    auth_ctx=Depends(require_user),
) -> FileResponse:
    _, user = auth_ctx
    try:
        snapshot = await service.open_by_id(snapshot_id, user.id)
        resource, path = await service.attachment(snapshot, resource_id)
    except SnapshotError as exc:
        raise _http_error(exc) from exc
    return _attachment_response(path, resource.name, resource.mime_type)


@router.delete("/{snapshot_id}")
async def revoke_snapshot(
    snapshot_id: str,
    request: Request,
    service: SnapshotService = Depends(get_snapshots),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    try:
        snapshot = await service.revoke(snapshot_id, user.id)
    except SnapshotError as exc:
        raise _http_error(exc) from exc
    labels = await user_labels(request, {user.id})
    return {"snapshot": _summary(snapshot, labels)}


async def _open_link(
    request: Request, service: SnapshotService, token: str
) -> tuple[ConversationSnapshot, str | None]:
    viewer_id = await resolve_optional_user_id(request)
    allow_public = request.app.state.container.settings.auth.allow_public_snapshots
    snapshot = await service.open_by_token(token, viewer_id=viewer_id, allow_public=allow_public)
    return snapshot, viewer_id


@link_router.get("/{token}")
async def read_snapshot_link(
    token: str,
    request: Request,
    service: SnapshotService = Depends(get_snapshots),
) -> JSONResponse:
    try:
        snapshot, viewer_id = await _open_link(request, service, token)
        payload = await _detail(
            request, service, snapshot, viewer_id, anonymous=viewer_id != snapshot.created_by
        )
    except SnapshotError as exc:
        raise _http_error(exc) from exc
    return JSONResponse(content=payload, headers=_LINK_HEADERS)


@link_router.get("/{token}/files/{resource_id}")
async def read_snapshot_link_file(
    token: str,
    resource_id: str,
    request: Request,
    service: SnapshotService = Depends(get_snapshots),
) -> FileResponse:
    try:
        snapshot, _ = await _open_link(request, service, token)
        resource, path = await service.file(snapshot, resource_id)
    except SnapshotError as exc:
        raise _http_error(exc) from exc
    return _file_response(path, resource.name, resource.mime_type)


@link_router.get("/{token}/attachments/{resource_id}")
async def read_snapshot_link_attachment(
    token: str,
    resource_id: str,
    request: Request,
    service: SnapshotService = Depends(get_snapshots),
) -> FileResponse:
    try:
        snapshot, _ = await _open_link(request, service, token)
        resource, path = await service.attachment(snapshot, resource_id)
    except SnapshotError as exc:
        raise _http_error(exc) from exc
    return _attachment_response(path, resource.name, resource.mime_type)


@admin_router.delete("/{snapshot_id}")
async def admin_revoke_snapshot(
    snapshot_id: str,
    request: Request,
    service: SnapshotService = Depends(get_snapshots),
    admin=Depends(require_admin),
) -> dict:
    """管理员应急撤销任意快照。"""
    try:
        snapshot = await service.revoke(snapshot_id, admin.id, as_admin=True)
    except SnapshotError as exc:
        raise _http_error(exc) from exc
    labels = await user_labels(request, {snapshot.created_by})
    return {"snapshot": _summary(snapshot, labels)}
