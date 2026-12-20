"""Project members, invite links and shared-area publishing."""

from __future__ import annotations

import logging
from typing import Literal

from core.filesystem.quota import StorageQuotaExceededError
from core.notifications.models import (
    EVENT_PROJECT_JOIN_DECIDED,
    EVENT_PROJECT_JOIN_REQUESTED,
    EVENT_PROJECT_MEMBER_JOINED,
)
from core.projects.invites import InviteUnavailableError, ProjectInviteService
from core.projects.lifecycle import ProjectLifecycleError, ProjectLifecycleService
from core.projects.markdown_assets import AssetWarning, PlannedAsset
from core.projects.models import (
    JoinMode,
    ProjectCleanupJob,
    ProjectInviteSettings,
    ProjectJoinRequest,
    ProjectMember,
    SharedFile,
)
from core.projects.repository import ProjectRepository
from core.projects.shared_copy import WorkspaceCopyFile
from core.projects.shared_files import (
    PublishPreview,
    SharedFileConflictError,
    SharedFileError,
    SharedFileForbiddenError,
    SharedFileLimitError,
    SharedFileNotFoundError,
    SharedFileService,
    SharedFileVersionError,
    shared_virtual_path,
)
from core.tools.paths import PathEscapeError
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from apps.web_api.routes.projects import (
    get_projects,
    invite_owner_label,
    lifecycle_http_error,
    require_project_member,
    user_labels,
)
from apps.web_api.routes.sessions import require_user
from apps.web_api.routes.storage_quota import quota_http_error

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/projects", tags=["project-members"])
invite_router = APIRouter(prefix="/api/project-invites", tags=["project-members"])

_SHARED_ERROR_STATUS: dict[type[SharedFileError], int] = {
    SharedFileConflictError: 409,
    SharedFileForbiddenError: 403,
    SharedFileNotFoundError: 404,
    SharedFileVersionError: 409,
    SharedFileLimitError: 400,
}


class InviteSettingsRequest(BaseModel):
    join_mode: Literal["direct", "approval"]


class SharedPublishRequest(BaseModel):
    source: str = Field(min_length=1)
    target: str | None = None
    overwrite: bool = False
    expected_version: int | None = Field(default=None, ge=1)
    include_assets: bool = False


class SharedFolderPublishRequest(BaseModel):
    source: str = Field(min_length=1)
    target: str | None = None
    overwrite: bool = False
    include_assets: bool = False


class SharedCopyToWorkspaceRequest(BaseModel):
    source: str = Field(min_length=1)
    target: str | None = None
    overwrite: bool = False
    include_assets: bool = False


def get_invites(request: Request) -> ProjectInviteService:
    return request.app.state.container.project_invites


def get_shared_files(request: Request) -> SharedFileService:
    return request.app.state.container.shared_files


def _member_payload(member: ProjectMember, label: dict, *, me: str) -> dict:
    return {
        **label,
        "role": member.role.value,
        "added_at": member.added_at.isoformat(),
        "is_me": member.user_id == me,
    }


def _shared_payload(entry: SharedFile, labels: dict[str, dict]) -> dict:
    return {
        "id": entry.id,
        "path": shared_virtual_path(entry.path),
        "version": entry.version,
        "sha256": entry.sha256,
        "size_bytes": entry.size_bytes,
        "created_at": entry.created_at.isoformat(),
        "updated_at": entry.updated_at.isoformat(),
        "owner": labels.get(entry.owner_user_id, {"user_id": entry.owner_user_id}),
        "published_by": labels.get(
            entry.published_by_user_id, {"user_id": entry.published_by_user_id}
        ),
    }


def _warning_payload(item: AssetWarning) -> dict:
    return {"ref": item.ref, "reason": item.reason}


def _planned_payload(asset: PlannedAsset) -> dict:
    return {"source": asset.source, "target": asset.target, "rewrite_to": asset.rewrite_to}


def _preview_payload(preview: PublishPreview) -> dict:
    return {
        "source": preview.source,
        "target": preview.target,
        "markdown": preview.markdown,
        "assets": [_planned_payload(asset) for asset in preview.assets],
        "warnings": [_warning_payload(item) for item in preview.warnings],
    }


def _copied_file_payload(item: WorkspaceCopyFile) -> dict:
    return {
        "source": item.source,
        "path": item.path,
        "size_bytes": item.size_bytes,
        "created": item.created,
    }


def _shared_http_error(
    exc: SharedFileError | PathEscapeError | StorageQuotaExceededError,
) -> HTTPException:
    if isinstance(exc, StorageQuotaExceededError):
        return quota_http_error(exc)
    if isinstance(exc, PathEscapeError):
        return HTTPException(status_code=400, detail=str(exc))
    status = _SHARED_ERROR_STATUS.get(type(exc), 400)
    return HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)})


# ── members ──────────────────────────────────────────────────────────────


@router.get("/{project_id}/members")
async def list_members(
    project_id: str,
    request: Request,
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    me = await require_project_member(projects, project_id, user.id, write=False)
    members = await projects.list_members(project_id)
    labels = await user_labels(request, {m.user_id for m in members})
    return {
        "items": [_member_payload(m, labels[m.user_id], me=user.id) for m in members],
        "my_role": me.role.value,
    }


# ── invite link, join mode and join requests (owner) ────────────────────


def _settings_payload(settings: ProjectInviteSettings, invites: ProjectInviteService) -> dict:
    return {"join_mode": settings.join_mode.value, "ttl_days": invites.ttl.days}


@router.get("/{project_id}/invite-settings")
async def get_invite_settings(
    project_id: str,
    projects: ProjectRepository = Depends(get_projects),
    invites: ProjectInviteService = Depends(get_invites),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, manage=True)
    return _settings_payload(await invites.settings(project_id), invites)


@router.put("/{project_id}/invite-settings")
async def update_invite_settings(
    project_id: str,
    body: InviteSettingsRequest,
    projects: ProjectRepository = Depends(get_projects),
    invites: ProjectInviteService = Depends(get_invites),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, manage=True)
    try:
        settings = await invites.set_join_mode(project_id, JoinMode(body.join_mode))
    except InviteUnavailableError as exc:
        raise HTTPException(status_code=404, detail="project not found") from exc
    return _settings_payload(settings, invites)


@router.post("/{project_id}/invites")
async def issue_invite_link(
    project_id: str,
    projects: ProjectRepository = Depends(get_projects),
    invites: ProjectInviteService = Depends(get_invites),
    auth_ctx=Depends(require_user),
) -> dict:
    """每次调用签发一条新链接，自此刻起有效 ``ttl_days`` 天；链接不落库。"""
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, manage=True)
    link = await invites.issue_link(project_id)
    settings = await invites.settings(project_id)
    return {
        "token": link.token,
        "path": f"/invite/{link.token}",
        "expires_at": link.expires_at.isoformat(),
        **_settings_payload(settings, invites),
    }


@router.post("/{project_id}/invites/reset")
async def reset_invite_link(
    project_id: str,
    projects: ProjectRepository = Depends(get_projects),
    invites: ProjectInviteService = Depends(get_invites),
    auth_ctx=Depends(require_user),
) -> dict:
    """轮换邀请签名密钥，立即作废此前签发的全部邀请链接。"""
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, manage=True)
    try:
        settings = await invites.reset_link(project_id)
    except InviteUnavailableError as exc:
        raise HTTPException(status_code=404, detail="project not found") from exc
    return {"reset": True, **_settings_payload(settings, invites)}


@router.get("/{project_id}/join-requests")
async def list_join_requests(
    project_id: str,
    request: Request,
    projects: ProjectRepository = Depends(get_projects),
    invites: ProjectInviteService = Depends(get_invites),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, manage=True)
    pending = await invites.pending_requests(project_id)
    labels = await user_labels(request, {item.user_id for item in pending})
    return {"items": [_join_request_payload(item, labels[item.user_id]) for item in pending]}


@router.post("/{project_id}/join-requests/{request_id}/{decision}")
async def decide_join_request(
    project_id: str,
    request_id: str,
    decision: str,
    request: Request,
    projects: ProjectRepository = Depends(get_projects),
    invites: ProjectInviteService = Depends(get_invites),
    auth_ctx=Depends(require_user),
) -> dict:
    if decision not in {"approve", "reject"}:
        raise HTTPException(status_code=404, detail="unknown decision")
    _, user = auth_ctx
    decided, member = await decide_join_request_as(
        request,
        projects,
        invites,
        user_id=user.id,
        project_id=project_id,
        request_id=request_id,
        approve=decision == "approve",
    )
    labels = await user_labels(request, {decided.user_id})
    return {
        "request": _join_request_payload(decided, labels[decided.user_id]),
        "member": member is not None,
    }


async def decide_join_request_as(
    request: Request,
    projects: ProjectRepository,
    invites: ProjectInviteService,
    *,
    user_id: str,
    project_id: str,
    request_id: str,
    approve: bool,
) -> tuple[ProjectJoinRequest, ProjectMember | None]:
    """成员弹窗与通知内操作共用：校验管理权限 → 处理申请 → 通知申请人。"""
    await require_project_member(projects, project_id, user_id, manage=True)
    result = await invites.decide(
        project_id=project_id, request_id=request_id, approve=approve, decided_by=user_id
    )
    if result is None:
        raise HTTPException(status_code=404, detail="join request not found or already handled")
    decided, member = result
    project = await projects.find_by_id(project_id)
    if project is not None:
        await _notify_applicant(request, decided, project.id, project.name, approved=approve)
    await _mark_join_request_notified_read(request, request_id)
    return decided, member


def _join_request_payload(item: ProjectJoinRequest, label: dict) -> dict:
    return {
        "id": item.id,
        "status": item.status.value,
        "created_at": item.created_at.isoformat(),
        "user": label,
    }


# ── invite redemption (any signed-in user) ───────────────────────────────


@invite_router.get("/{token}")
async def preview_invite(
    token: str,
    request: Request,
    invites: ProjectInviteService = Depends(get_invites),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    try:
        preview = await invites.preview(token, user_id=user.id)
    except InviteUnavailableError as exc:
        raise HTTPException(status_code=404, detail="invite not found") from exc
    if preview.status == "expired":
        return {"status": "expired"}
    labels = await user_labels(request, {preview.project.owner_id})
    return {
        "project": {"id": preview.project.id, "name": preview.project.name},
        "owner": invite_owner_label(labels[preview.project.owner_id]),
        "status": preview.status,
        "expires_at": preview.expires_at.isoformat(),
        "join_mode": preview.join_mode.value,
        "already_member": preview.member is not None,
        "request_status": preview.request.status.value if preview.request else None,
    }


@invite_router.post("/{token}/accept")
async def accept_invite(
    token: str,
    request: Request,
    invites: ProjectInviteService = Depends(get_invites),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    try:
        outcome = await invites.accept(token, user_id=user.id)
    except InviteUnavailableError as exc:
        status = 404 if exc.status == "invalid" else 410
        raise HTTPException(
            status_code=status, detail={"code": f"invite_{exc.status}", "message": str(exc)}
        ) from exc
    project = outcome.project
    if project is None:
        raise HTTPException(
            status_code=404, detail={"code": "invite_invalid", "message": "invalid"}
        )
    if outcome.request is not None:
        if outcome.created_request:
            await _notify_owner(
                request,
                project.owner_id,
                user.id,
                event_type=EVENT_PROJECT_JOIN_REQUESTED,
                data={
                    "project_id": project.id,
                    "project_name": project.name,
                    "request_id": outcome.request.id,
                    "actor_id": user.id,
                    "actor_name": _display_name(user),
                },
            )
        return {
            "project": {"id": project.id, "name": project.name},
            "role": None,
            "joined": False,
            "request_status": outcome.request.status.value,
        }
    assert outcome.member is not None
    if outcome.joined:
        await _notify_owner(
            request,
            project.owner_id,
            user.id,
            event_type=EVENT_PROJECT_MEMBER_JOINED,
            data={
                "project_id": project.id,
                "project_name": project.name,
                "actor_id": user.id,
                "actor_name": _display_name(user),
            },
        )
    fresh = await projects.find_by_id(project.id)
    return {
        "project": fresh.model_dump(mode="json") if fresh else None,
        "role": outcome.member.role.value,
        "joined": outcome.joined,
        "request_status": None,
    }


def _display_name(user) -> str:
    return user.nickname or user.username


async def _notify_owner(
    request: Request,
    owner_id: str,
    actor_id: str,
    *,
    event_type: str,
    data: dict,
) -> None:
    notifications = getattr(request.app.state.container, "notifications", None)
    if notifications is None or owner_id == actor_id:
        return
    try:
        await notifications.notify_users(user_ids=[owner_id], event_type=event_type, data=data)
    except Exception:
        logger.warning("project owner notification failed", exc_info=True)


async def _notify_applicant(
    request: Request,
    item: ProjectJoinRequest,
    project_id: str,
    project_name: str,
    *,
    approved: bool,
) -> None:
    notifications = getattr(request.app.state.container, "notifications", None)
    if notifications is None or item.decided_by is None:
        return
    try:
        await notifications.notify_users(
            user_ids=[item.user_id],
            event_type=EVENT_PROJECT_JOIN_DECIDED,
            data={
                "project_id": project_id,
                "project_name": project_name,
                "approved": approved,
            },
        )
    except Exception:
        logger.warning("join request notification failed", exc_info=True)


async def _mark_join_request_notified_read(request: Request, request_id: str) -> None:
    notifications = getattr(request.app.state.container, "notifications", None)
    if notifications is None:
        return
    try:
        await notifications.mark_join_request_read(request_id)
    except Exception:
        logger.warning("mark join request notification read failed", exc_info=True)


# ── shared area ──────────────────────────────────────────────────────────


@router.get("/{project_id}/shared/files")
async def list_shared_files(
    project_id: str,
    request: Request,
    projects: ProjectRepository = Depends(get_projects),
    shared: SharedFileService = Depends(get_shared_files),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, write=False)
    entries = await shared.list(project_id)
    ids = {e.owner_user_id for e in entries} | {e.published_by_user_id for e in entries}
    labels = await user_labels(request, ids)
    project = await projects.find_by_id(project_id)
    return {
        "items": [_shared_payload(entry, labels) for entry in entries],
        "project_owner_id": project.owner_id if project else None,
    }


@router.post("/{project_id}/shared/publish")
async def publish_shared_file(
    project_id: str,
    body: SharedPublishRequest,
    request: Request,
    projects: ProjectRepository = Depends(get_projects),
    shared: SharedFileService = Depends(get_shared_files),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    member = await require_project_member(projects, project_id, user.id, write=True)
    try:
        result = await shared.publish_document(
            member,
            source=body.source,
            target=body.target,
            overwrite=body.overwrite,
            expected_version=body.expected_version,
            include_assets=body.include_assets,
        )
    except (SharedFileError, PathEscapeError, StorageQuotaExceededError) as exc:
        raise _shared_http_error(exc) from exc
    ids = {result.file.owner_user_id, result.file.published_by_user_id}
    for entry, _ in result.assets:
        ids.add(entry.owner_user_id)
        ids.add(entry.published_by_user_id)
    labels = await user_labels(request, ids)
    return {
        "file": _shared_payload(result.file, labels),
        "created": result.created,
        "assets": [_shared_payload(entry, labels) for entry, _ in result.assets],
        "warnings": [_warning_payload(item) for item in result.warnings],
    }


@router.post("/{project_id}/shared/publish-preview")
async def preview_shared_publish(
    project_id: str,
    body: SharedFolderPublishRequest,
    projects: ProjectRepository = Depends(get_projects),
    shared: SharedFileService = Depends(get_shared_files),
    auth_ctx=Depends(require_user),
) -> dict:
    """只读：Markdown 将一并发布的本地图片，以及不会复制的引用。"""
    _, user = auth_ctx
    member = await require_project_member(projects, project_id, user.id, write=True)
    try:
        preview = await shared.preview_publish(member, source=body.source, target=body.target)
    except (SharedFileError, PathEscapeError) as exc:
        raise _shared_http_error(exc) from exc
    return _preview_payload(preview)


@router.post("/{project_id}/shared/publish-folder")
async def publish_shared_folder(
    project_id: str,
    body: SharedFolderPublishRequest,
    request: Request,
    projects: ProjectRepository = Depends(get_projects),
    shared: SharedFileService = Depends(get_shared_files),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    member = await require_project_member(projects, project_id, user.id, write=True)
    try:
        results = await shared.publish_folder(
            member,
            source=body.source,
            target=body.target,
            overwrite=body.overwrite,
            include_assets=body.include_assets,
        )
    except (SharedFileError, PathEscapeError, StorageQuotaExceededError) as exc:
        raise _shared_http_error(exc) from exc
    entries = [entry for entry, _ in results]
    labels = await user_labels(
        request, {e.owner_user_id for e in entries} | {e.published_by_user_id for e in entries}
    )
    return {
        "files": [_shared_payload(entry, labels) for entry in entries],
        "created": sum(1 for _, created in results.files if created),
        "warnings": [_warning_payload(item) for item in results.warnings],
    }


@router.post("/{project_id}/shared/copy-preview")
async def preview_shared_copy(
    project_id: str,
    body: SharedCopyToWorkspaceRequest,
    projects: ProjectRepository = Depends(get_projects),
    shared: SharedFileService = Depends(get_shared_files),
    auth_ctx=Depends(require_user),
) -> dict:
    """只读：检查共享区 Markdown / 目录复制到工作区时将一并带回的图片与告警。"""
    _, user = auth_ctx
    member = await require_project_member(projects, project_id, user.id, write=True)
    try:
        preview = await shared.preview_copy_to_workspace(
            member, source=body.source, target=body.target
        )
    except (SharedFileError, PathEscapeError) as exc:
        raise _shared_http_error(exc) from exc
    return _preview_payload(preview)


@router.post("/{project_id}/shared/copy-to-workspace")
async def copy_shared_to_workspace(
    project_id: str,
    body: SharedCopyToWorkspaceRequest,
    request: Request,
    projects: ProjectRepository = Depends(get_projects),
    shared: SharedFileService = Depends(get_shared_files),
    auth_ctx=Depends(require_user),
) -> dict:
    """将共享区单文件或目录复制为本人 ``/workspace`` 的独立副本，可一并带回 Markdown 配图。"""
    _, user = auth_ctx
    member = await require_project_member(projects, project_id, user.id, write=True)
    lifecycle = request.app.state.container.project_lifecycle
    try:
        result = await shared.copy_to_workspace(
            member,
            source=body.source,
            target=body.target,
            overwrite=body.overwrite,
            include_assets=body.include_assets,
        )
    except (SharedFileError, PathEscapeError, StorageQuotaExceededError) as exc:
        raise _shared_http_error(exc) from exc
    finally:
        if lifecycle is not None:
            await lifecycle.reap_revoked_member_disk(member.workspace_scope())
    all_copied = [*result.files, *result.assets]
    return {
        "source": result.source,
        "target": result.target,
        "is_dir": result.is_dir,
        "files": [_copied_file_payload(item) for item in result.files],
        "assets": [_copied_file_payload(item) for item in result.assets],
        "created": sum(1 for item in all_copied if item.created),
        "warnings": [_warning_payload(item) for item in result.warnings],
    }


@router.delete("/{project_id}/shared/files")
async def delete_shared_file(
    project_id: str,
    path: str = Query(..., min_length=1),
    projects: ProjectRepository = Depends(get_projects),
    shared: SharedFileService = Depends(get_shared_files),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    member = await require_project_member(projects, project_id, user.id, write=True)
    try:
        await shared.delete(member, path)
    except (SharedFileError, PathEscapeError) as exc:
        raise _shared_http_error(exc) from exc
    return {"deleted": True, "path": path}


# ── lifecycle: leave / remove / transfer  ──────────────────


class TransferRequest(BaseModel):
    user_id: str = Field(min_length=1)


class ConfirmRequest(BaseModel):
    confirm: bool = False


def get_lifecycle(request: Request) -> ProjectLifecycleService:
    return request.app.state.container.project_lifecycle


def _job_payload(job: ProjectCleanupJob) -> dict:
    return {"id": job.id, "kind": job.kind, "status": job.status}


@router.get("/{project_id}/members/{user_id}/departure-impact")
async def departure_impact(
    project_id: str,
    user_id: str,
    projects: ProjectRepository = Depends(get_projects),
    lifecycle: ProjectLifecycleService = Depends(get_lifecycle),
    auth_ctx=Depends(require_user),
) -> dict:
    """本人退出或所有者移除前的影响预览：将删除的会话数、将转给所有者的共享文件数。"""
    _, user = auth_ctx
    if user_id == user.id:
        await require_project_member(projects, project_id, user.id)
    else:
        await require_project_member(projects, project_id, user.id, manage=True)
    target = await projects.get_member(project_id, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="member not found")
    impact = await lifecycle.departure_impact(project_id, user_id)
    return {
        "session_count": impact.session_count,
        "owned_shared_files": impact.owned_shared_files,
        "owned_shared_bytes": impact.owned_shared_bytes,
        "is_owner": target.role.value == "owner",
    }


@router.post("/{project_id}/leave")
async def leave_project(
    project_id: str,
    body: ConfirmRequest,
    lifecycle: ProjectLifecycleService = Depends(get_lifecycle),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    if not body.confirm:
        raise HTTPException(status_code=400, detail="confirm=true is required")
    try:
        job = await lifecycle.leave(project_id, user.id)
    except ProjectLifecycleError as exc:
        raise lifecycle_http_error(exc) from exc
    return {"left": True, "cleanup": _job_payload(await _reload_job(lifecycle, job))}


@router.delete("/{project_id}/members/{user_id}")
async def remove_member(
    project_id: str,
    user_id: str,
    confirm: bool = Query(False),
    lifecycle: ProjectLifecycleService = Depends(get_lifecycle),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    if not confirm:
        raise HTTPException(status_code=400, detail="confirm=true is required")
    try:
        job = await lifecycle.remove(project_id, user.id, user_id)
    except ProjectLifecycleError as exc:
        raise lifecycle_http_error(exc) from exc
    return {"removed": True, "cleanup": _job_payload(await _reload_job(lifecycle, job))}


@router.post("/{project_id}/transfer")
async def transfer_ownership(
    project_id: str,
    body: TransferRequest,
    request: Request,
    lifecycle: ProjectLifecycleService = Depends(get_lifecycle),
    invites: ProjectInviteService = Depends(get_invites),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    try:
        project = await lifecycle.transfer(project_id, user.id, body.user_id)
    except ProjectLifecycleError as exc:
        raise lifecycle_http_error(exc) from exc
    await _forward_pending_join_requests(
        request, invites, project.id, project.name, body.user_id, old_owner_id=user.id
    )
    return {"project": project.model_dump(mode="json")}


async def _forward_pending_join_requests(
    request: Request,
    invites: ProjectInviteService,
    project_id: str,
    project_name: str,
    new_owner_id: str,
    *,
    old_owner_id: str,
) -> None:
    notifications = getattr(request.app.state.container, "notifications", None)
    if notifications is None:
        return
    try:
        pending = await invites.pending_requests(project_id)
        if not pending:
            return
        labels = await user_labels(request, {item.user_id for item in pending})
        payloads = []
        for item in pending:
            if item.user_id == new_owner_id:
                continue
            label = labels.get(item.user_id) or {}
            actor_name = label.get("nickname") or label.get("username") or item.user_id
            payloads.append(
                {
                    "project_id": project_id,
                    "project_name": project_name,
                    "request_id": item.id,
                    "actor_id": item.user_id,
                    "actor_name": actor_name,
                }
            )
        await notifications.forward_project_join_requests(
            project_id,
            old_owner_id=old_owner_id,
            new_owner_id=new_owner_id,
            payloads=payloads,
        )
    except Exception:
        logger.warning("forward pending join requests failed", exc_info=True)


@router.get("/{project_id}/deletion-impact")
async def deletion_impact(
    project_id: str,
    projects: ProjectRepository = Depends(get_projects),
    lifecycle: ProjectLifecycleService = Depends(get_lifecycle),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, manage=True)
    impact = await lifecycle.deletion_impact(project_id)
    return {
        "member_count": impact.member_count,
        "session_count": impact.session_count,
        "shared_file_count": impact.shared_file_count,
    }


async def _reload_job(
    lifecycle: ProjectLifecycleService, job: ProjectCleanupJob
) -> ProjectCleanupJob:
    return await lifecycle.job(job.id) or job
