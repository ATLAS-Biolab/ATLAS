"""Project and minimal task REST routes."""

from __future__ import annotations

from typing import Any, Literal

from core.projects.creation import ProjectCreateError
from core.projects.creation import create_project as create_owned_project
from core.projects.lifecycle import (
    ConfirmationMismatchError,
    NotProjectMemberError,
    NotProjectOwnerError,
    OwnerMustTransferError,
    ProjectLifecycleError,
)
from core.projects.models import (
    ProjectAccessPolicy,
    ProjectMember,
    ProjectUnreadSummary,
    UserProjectActivity,
)
from core.projects.repository import ProjectRepository
from core.projects.tasks import TaskRepository
from core.runtime.port import RuntimePort
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from apps.web_api.auth_deps import require_admin
from apps.web_api.i18n import request_locale
from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/projects", tags=["projects"])
admin_router = APIRouter(prefix="/api/admin/projects", tags=["admin-projects"])

_ALLOWED_PROJECT_SETTINGS = frozenset({"description", "team_defaults"})

_LIFECYCLE_STATUS: dict[type[ProjectLifecycleError], int] = {
    OwnerMustTransferError: 409,
    NotProjectMemberError: 404,
    NotProjectOwnerError: 403,
    ConfirmationMismatchError: 400,
}


def lifecycle_http_error(exc: ProjectLifecycleError) -> HTTPException:
    status = _LIFECYCLE_STATUS.get(type(exc), 400)
    return HTTPException(status_code=status, detail={"code": exc.code, "message": str(exc)})


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=20)
    # 兼容旧客户端；服务端忽略并生成带 id 后缀的内部 slug
    slug: str | None = None
    description: str = ""


class TaskCreateRequest(BaseModel):
    title: str = Field(min_length=1)
    description: str = ""


class TaskDispatchRequest(BaseModel):
    agent_id: str = "general"


class ProjectUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=20)
    description: str | None = None


class ProjectSettingsPatch(BaseModel):
    settings: dict[str, Any] = Field(default_factory=dict)


class AdminTransferRequest(BaseModel):
    user_id: str = Field(min_length=1)


def get_projects(request: Request) -> ProjectRepository:
    return request.app.state.container.projects


def get_tasks(request: Request) -> TaskRepository:
    return request.app.state.container.tasks


def get_runtime(request: Request) -> RuntimePort:
    return request.app.state.container.runtime


def mask_identifier(value: str) -> str:
    """脱敏登录标识，供成员弹窗防同名伪装而不直接暴露完整账号/邮箱。"""
    raw = (value or "").strip()
    if not raw or raw == "[deleted]":
        return ""
    if "@" in raw:
        local, domain = raw.split("@", 1)
        if not local or not domain:
            return "***"
        prefix = local[0] if len(local) <= 2 else local[:2]
        return f"{prefix}***@{domain}"
    if len(raw) <= 2:
        return f"{raw[0]}*"
    if len(raw) <= 4:
        return f"{raw[0]}**{raw[-1]}"
    return f"{raw[:2]}***{raw[-2:]}"


def public_user_label(label: dict) -> dict:
    """匿名公开快照视图：仅返回昵称，不暴露 user_id / username / 头像。"""
    return {"nickname": label.get("nickname") or ""}


def invite_owner_label(label: dict) -> dict:
    """邀请链接预览：仅返回所有者昵称与头像，不暴露 user_id / username。"""
    return {
        "nickname": label.get("nickname") or "",
        "avatar_url": label.get("avatar_url"),
    }


async def user_labels(request: Request, user_ids: set[str]) -> dict[str, dict]:
    if not user_ids:
        return {}
    users = request.app.state.container.users
    if hasattr(users, "find_by_ids"):
        found = await users.find_by_ids(user_ids)
    else:
        found = {}
        for uid in user_ids:
            user = await users.find_by_id(uid)
            if user is not None:
                found[uid] = user
    labels: dict[str, dict] = {}
    for user_id in user_ids:
        user = found.get(user_id)
        if user and user.account_state != "active":
            labels[user_id] = {
                "user_id": user_id,
                "username": "[deleted]",
                "nickname": "[deleted]",
                "display_identifier": "",
                "avatar_url": None,
            }
            continue
        username = user.username if user else ""
        labels[user_id] = {
            "user_id": user_id,
            "username": username,
            "nickname": (user.nickname if user else "") or "",
            "display_identifier": mask_identifier(username),
            "avatar_url": user.avatar_url if user else None,
        }
    return labels


# 项目卡片最多展示的成员头像数；其余在“成员与邀请”里查看。
_MEMBER_PREVIEW_LIMIT = 5


async def _with_member_previews(
    request: Request,
    projects: ProjectRepository,
    page: list[UserProjectActivity],
    *,
    unread_by_project: dict[str, ProjectUnreadSummary] | None = None,
) -> list[dict]:
    """Hydrate member counts + preview avatars for a whole page in 2 batched SQL queries."""
    if not page:
        return []
    project_ids = [item.project.id for item in page]
    if hasattr(projects, "list_members_for_projects"):
        members_by_project = await projects.list_members_for_projects(project_ids)
    else:
        members_by_project = {pid: await projects.list_members(pid) for pid in project_ids}
    shown_by_project: dict[str, list[str]] = {}
    all_shown_ids: set[str] = set()
    for item in page:
        project = item.project
        members = members_by_project.get(project.id, [])
        ordered = sorted(members, key=lambda m: (m.user_id != project.owner_id, m.added_at))
        shown = [m.user_id for m in ordered[:_MEMBER_PREVIEW_LIMIT]]
        shown_by_project[project.id] = shown
        all_shown_ids.update(shown)
    labels = await user_labels(request, all_shown_ids)
    unread_map = unread_by_project or {}
    results: list[dict] = []
    for item in page:
        project = item.project
        unread = unread_map.get(project.id)
        results.append(
            {
                **project.model_dump(mode="json"),
                "member_count": len(members_by_project.get(project.id, [])),
                "members_preview": [labels[uid] for uid in shown_by_project[project.id]],
                "last_activity_at": item.last_activity_at.isoformat(),
                "last_task_completed_at": (
                    item.last_task_completed_at.isoformat()
                    if item.last_task_completed_at is not None
                    else None
                ),
                "last_session_updated_at": (
                    item.last_session_updated_at.isoformat()
                    if item.last_session_updated_at is not None
                    else None
                ),
                "unread_session_count": unread.unread_session_count if unread is not None else 0,
                "unread_tone": unread.unread_tone if unread is not None else None,
            }
        )
    return results


@router.get("")
async def list_projects(
    request: Request,
    q: str = Query("", max_length=100),
    scope: Literal["all", "owned", "joined"] = Query("all"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    """``scope``：``owned`` 我创建（所有者）的，``joined`` 我加入的别人的项目。"""
    _, user = auth_ctx
    items = await projects.list_for_user_with_activity(user.id, scope=scope)
    needle = q.strip().lower()
    if needle:
        items = [item for item in items if needle in item.project.name.lower()]
    total = len(items)
    page = items[offset : offset + limit]
    active_queries = getattr(request.app.state.container, "active_queries", None)
    active_session_ids = (
        {entry.chat_id for entry in active_queries.list_for_user(user.id)}
        if active_queries is not None
        else set()
    )
    unread_by_project = await projects.unread_session_summaries(
        user.id,
        [item.project.id for item in page],
        active_session_ids=active_session_ids,
    )
    return {
        "items": await _with_member_previews(
            request,
            projects,
            page,
            unread_by_project=unread_by_project,
        ),
        "total": total,
    }


@router.post("")
async def create_project(
    body: ProjectCreateRequest,
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    try:
        project = await create_owned_project(
            projects, owner_id=user.id, name=body.name, description=body.description
        )
    except ProjectCreateError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"project": project.model_dump(mode="json")}


@router.put("/{project_id}")
async def update_project(
    project_id: str,
    body: ProjectUpdateRequest,
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, manage=True)
    settings_patch: dict[str, Any] = {}
    if body.description is not None:
        settings_patch["description"] = body.description.strip()
    project = await projects.update_project(
        project_id,
        name=body.name,
        settings_patch=settings_patch or None,
    )
    return {"project": project.model_dump(mode="json")}


@router.delete("/{project_id}")
async def delete_project(
    project_id: str,
    request: Request,
    confirm_name: str = Query(..., min_length=1),
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, manage=True)
    lifecycle = request.app.state.container.project_lifecycle
    try:
        job = await lifecycle.delete_project(project_id, user.id, confirm_name=confirm_name)
    except ProjectLifecycleError as exc:
        raise lifecycle_http_error(exc) from exc
    finished = await lifecycle.job(job.id) or job
    return {"deleted": True, "id": project_id, "cleanup": {"id": job.id, "status": finished.status}}


@router.get("/{project_id}")
async def get_project(
    project_id: str,
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, write=False)
    project = await projects.find_by_id(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    return {"project": project.model_dump(mode="json")}


@router.patch("/{project_id}")
async def patch_project(
    project_id: str,
    body: ProjectSettingsPatch,
    projects: ProjectRepository = Depends(get_projects),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, manage=True)
    unknown = sorted(set(body.settings) - _ALLOWED_PROJECT_SETTINGS)
    if unknown:
        raise HTTPException(
            status_code=400, detail=f"unsupported project settings: {', '.join(unknown)}"
        )
    if "description" in body.settings and not isinstance(body.settings["description"], str):
        raise HTTPException(status_code=400, detail="description must be a string")
    if (
        "team_defaults" in body.settings
        and body.settings["team_defaults"] is not None
        and not isinstance(body.settings["team_defaults"], dict)
    ):
        raise HTTPException(status_code=400, detail="team_defaults must be an object or null")
    try:
        project = await projects.update_settings(project_id, body.settings)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"project": project.model_dump(mode="json")}


@router.get("/{project_id}/tasks")
async def list_tasks(
    project_id: str,
    projects: ProjectRepository = Depends(get_projects),
    tasks: TaskRepository = Depends(get_tasks),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, write=False)
    items = await tasks.list_for_project(project_id)
    # 任务结果来自发起人个人盘上的运行，仅本人可见。
    return {"items": [_task_payload(item) for item in items if item.created_by == user.id]}


@router.post("/{project_id}/tasks")
async def create_task(
    project_id: str,
    body: TaskCreateRequest,
    projects: ProjectRepository = Depends(get_projects),
    tasks: TaskRepository = Depends(get_tasks),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await require_project_member(projects, project_id, user.id, write=True)
    task = await tasks.create_task(
        project_id=project_id,
        title=body.title,
        description=body.description,
        created_by=user.id,
    )
    return {"task": _task_payload(task)}


@router.post("/{project_id}/tasks/{task_id}/dispatch")
async def dispatch_task(
    project_id: str,
    task_id: str,
    body: TaskDispatchRequest,
    request: Request,
    projects: ProjectRepository = Depends(get_projects),
    tasks: TaskRepository = Depends(get_tasks),
    runtime: RuntimePort = Depends(get_runtime),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    member = await require_project_member(projects, project_id, user.id, write=True)
    task = await tasks.find_by_id(task_id)
    if task is None or task.project_id != project_id or task.created_by != user.id:
        raise HTTPException(status_code=404, detail="task not found")
    container = request.app.state.container
    catalog = getattr(container, "agent_catalog", None)
    if catalog is not None:
        from core.agents.models import MAIN_AGENT_ID
        from core.agents.policy import PolicyEvaluator

        primary = await catalog.resolve(MAIN_AGENT_ID, user_id=None)
        if primary is not None:
            primary_policy = PolicyEvaluator(
                role_kind="primary", rules=primary.permission_rules, depth=0
            )
            if not primary_policy.is_delegate_allowed(body.agent_id):
                raise HTTPException(
                    status_code=403,
                    detail="delegation is disabled by platform policy",
                )
        agent = await catalog.resolve(body.agent_id, user_id=user.id)
        if agent is None:
            raise HTTPException(status_code=404, detail=f"agent not found: {body.agent_id}")
        if not agent.is_directly_delegatable:
            raise HTTPException(
                status_code=400,
                detail=f"agent '{body.agent_id}' is not directly dispatchable",
            )
    await container.platform_config.refresh()
    turn_orch = container.effective_orchestration_config()
    await tasks.mark_running(task.id, agent_id=body.agent_id, run_id="pending")
    dispatch_context: dict[str, Any] = {
        "user_id": user.id,
        "username": user.username,
        "project_id": project_id,
        "task_id": task.id,
        "language": request_locale(request),
        "approval_policy_override": "auto_deny",
        "orchestration_config": turn_orch,
        "caller_role_kind": "primary",
    }
    try:
        result = await runtime.run_subagent(
            agent_id=body.agent_id,
            task=f"{task.title}\n\n{task.description}".strip(),
            scope=member.workspace_scope(),
            depth=1,
            context=dispatch_context,
        )
    except Exception as exc:
        if await projects.get_member(project_id, user.id) is not None:
            failed_run_id = str(dispatch_context.get("subagent_run_id") or "").strip() or None
            await tasks.mark_blocked(
                task.id,
                reason=f"dispatch failed: {exc}",
                run_id=failed_run_id,
            )
        raise HTTPException(status_code=502, detail=f"agent dispatch failed: {exc}") from exc
    finally:
        lifecycle = getattr(container, "project_lifecycle", None)
        if lifecycle is not None:
            await lifecycle.reap_revoked_member_disk(member.workspace_scope())
    if await projects.get_member(project_id, user.id) is None:
        raise HTTPException(status_code=403, detail="project access denied")
    await tasks.mark_running(task.id, agent_id=body.agent_id, run_id=result.run.run_id)
    updated = await tasks.complete(task.id, result=result.output)
    return {"task": _task_payload(updated), "run_id": result.run.run_id}


@admin_router.post("/{project_id}/transfer")
async def admin_transfer_project(
    project_id: str,
    body: AdminTransferRequest,
    request: Request,
    _admin=Depends(require_admin),
) -> dict:
    """管理员应急转让项目所有权（例如原所有者被封禁/离职时）。"""
    del _admin
    lifecycle = request.app.state.container.project_lifecycle
    try:
        project = await lifecycle.admin_transfer(project_id, body.user_id)
    except ProjectLifecycleError as exc:
        raise lifecycle_http_error(exc) from exc
    return {"project": project.model_dump(mode="json")}


@admin_router.delete("/{project_id}")
async def admin_delete_project(
    project_id: str,
    request: Request,
    _admin=Depends(require_admin),
) -> dict:
    """管理员应急删除项目。"""
    del _admin
    lifecycle = request.app.state.container.project_lifecycle
    try:
        job = await lifecycle.admin_delete_project(project_id)
    except ProjectLifecycleError as exc:
        raise lifecycle_http_error(exc) from exc
    finished = await lifecycle.job(job.id) or job
    return {"deleted": True, "id": project_id, "cleanup": {"id": job.id, "status": finished.status}}


async def require_project_member(
    projects: ProjectRepository,
    project_id: str,
    user_id: str,
    *,
    write: bool = False,
    manage: bool = False,
) -> ProjectMember:
    member = await projects.get_member(project_id, user_id)
    if manage:
        allowed = ProjectAccessPolicy.can_manage(member)
    elif write:
        allowed = ProjectAccessPolicy.can_write(member)
    else:
        allowed = ProjectAccessPolicy.can_read(member)
    if member is None or not allowed:
        raise HTTPException(status_code=403, detail="project access denied")
    return member


def _task_payload(task) -> dict:
    return {
        "id": task.id,
        "project_id": task.project_id,
        "title": task.title,
        "description": task.description,
        "state": task.state.value,
        "created_by": task.created_by,
        "assigned_agent_id": task.assigned_agent_id,
        "run_id": task.run_id,
        "result": task.result,
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
        "metadata": task.metadata,
    }
