"""Leave / remove / transfer / delete for projects.

撤权 = 事务内删除成员关系行：会话、文件、WS、工具、团队运行的 ACL 都以成员身份为准，
行一删访问立即失效。随后执行可重试的物理清理作业（``project_cleanup_jobs``）：

- 成员作业删除该成员的项目会话、任务、媒体授权与 ``members/<uid>/`` 目录；
- 项目作业先把项目置为 ``closing``（从所有列表消失、拒绝兑换邀请），清完再删行。

共享文件在成员离开时转给项目所有者；项目删除则连同 ``/shared`` 一并删除。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.filesystem.quota import StorageQuotaService
from core.projects.models import (
    Project,
    ProjectCleanupJob,
    ProjectMember,
    ProjectRole,
    ProjectState,
)
from core.projects.repository import (
    ProjectCleanupJobRepository,
    ProjectRepository,
    SharedFileRepository,
)
from core.retrieval.unified import purge_scope_indexes
from core.session.cleanup import delete_session_workspace, prune_git_worktrees
from core.session.repository import SessionRepository
from core.tools.paths import (
    WorkspaceScope,
    member_root,
    member_scope,
    project_scope,
    session_scope,
    storage_base,
)

logger = logging.getLogger(__name__)

RevocationHook = Callable[[str, list[str]], Awaitable[None]]
"""(project_id, user_ids) → 停止这些用户在该项目内的运行中查询与团队运行。"""

Notifier = Callable[[list[str], str, dict[str, Any]], Awaitable[None]]
"""(user_ids, event_type, data) → 结构化账号通知。"""


class ProjectLifecycleError(Exception):
    code = "lifecycle_error"


class OwnerMustTransferError(ProjectLifecycleError):
    code = "owner_must_transfer"


class NotProjectMemberError(ProjectLifecycleError):
    code = "not_member"


class NotProjectOwnerError(ProjectLifecycleError):
    code = "not_owner"


class ConfirmationMismatchError(ProjectLifecycleError):
    code = "confirmation_mismatch"


@dataclass(frozen=True)
class DepartureImpact:
    session_count: int
    owned_shared_files: int
    owned_shared_bytes: int = 0


@dataclass(frozen=True)
class DeletionImpact:
    member_count: int
    session_count: int
    shared_file_count: int


class ProjectLifecycleService:
    def __init__(
        self,
        *,
        storage_root: str,
        projects: ProjectRepository,
        jobs: ProjectCleanupJobRepository,
        shared: SharedFileRepository,
        sessions: SessionRepository,
        on_revoked: RevocationHook | None = None,
        notify: Notifier | None = None,
        storage_quota: StorageQuotaService | None = None,
    ) -> None:
        self._storage_root = storage_root
        self._projects = projects
        self._jobs = jobs
        self._shared = shared
        self._sessions = sessions
        self._on_revoked = on_revoked
        self._notify = notify
        self._quota = storage_quota

    # ── previews ──────────────────────────────────────────────────────────

    async def departure_impact(self, project_id: str, user_id: str) -> DepartureImpact:
        sessions = await self._jobs.session_rows(project_id, user_id)
        owned = [
            f for f in await self._shared.list_for_project(project_id) if f.owner_user_id == user_id
        ]
        return DepartureImpact(
            session_count=len(sessions),
            owned_shared_files=len(owned),
            owned_shared_bytes=sum(f.size_bytes for f in owned),
        )

    async def deletion_impact(self, project_id: str) -> DeletionImpact:
        return DeletionImpact(
            member_count=len(await self._projects.list_members(project_id)),
            session_count=len(await self._jobs.session_rows(project_id)),
            shared_file_count=len(await self._shared.list_for_project(project_id)),
        )

    # ── membership changes ────────────────────────────────────────────────

    async def leave(self, project_id: str, user_id: str) -> ProjectCleanupJob:
        member = await self._require_member(project_id, user_id)
        if member.role == ProjectRole.OWNER:
            raise OwnerMustTransferError("transfer ownership before leaving the project")
        return await self._depart(member, reason="left")

    async def remove(self, project_id: str, actor_id: str, user_id: str) -> ProjectCleanupJob:
        await self._require_owner(project_id, actor_id)
        if user_id == actor_id:
            raise OwnerMustTransferError("the owner cannot remove themselves")
        member = await self._require_member(project_id, user_id)
        return await self._depart(member, reason="removed")

    async def transfer(self, project_id: str, actor_id: str, new_owner_id: str) -> Project:
        await self._require_owner(project_id, actor_id)
        if new_owner_id == actor_id:
            raise ProjectLifecycleError("already the owner")
        await self._require_member(project_id, new_owner_id)
        return await self._commit_transfer(project_id, actor_id, new_owner_id)

    async def admin_transfer(self, project_id: str, new_owner_id: str) -> Project:
        """管理员应急转让：绕过原所有者身份校验，仍复用同一事务与成员校验。"""
        project = await self._projects.find_by_id(project_id)
        if project is None or project.state != ProjectState.ACTIVE:
            raise NotProjectMemberError("project not found")
        if new_owner_id == project.owner_id:
            raise ProjectLifecycleError("already the owner")
        await self._require_member(project_id, new_owner_id)
        return await self._commit_transfer(project_id, project.owner_id, new_owner_id)

    async def _commit_transfer(
        self, project_id: str, from_user_id: str, new_owner_id: str
    ) -> Project:
        try:
            await self._projects.transfer_ownership(project_id, from_user_id, new_owner_id)
        except ValueError as exc:
            if "not a project member" in str(exc):
                raise NotProjectMemberError(str(exc)) from exc
            raise NotProjectOwnerError("project owner changed") from exc
        project = await self._projects.find_by_id(project_id)
        assert project is not None
        await self._send(
            [new_owner_id],
            "project.owner_transferred",
            {"project_id": project.id, "project_name": project.name},
        )
        return project

    async def delete_project(
        self, project_id: str, actor_id: str, *, confirm_name: str
    ) -> ProjectCleanupJob:
        await self._require_owner(project_id, actor_id)
        return await self._delete_project(project_id, actor_id=actor_id, confirm_name=confirm_name)

    async def admin_delete_project(self, project_id: str) -> ProjectCleanupJob:
        """管理员应急删除项目：复用同一事务与异步清理作业。"""
        return await self._delete_project(project_id, actor_id=None, confirm_name=None)

    async def _delete_project(
        self, project_id: str, *, actor_id: str | None, confirm_name: str | None
    ) -> ProjectCleanupJob:
        async with self._projects.guard_project(project_id, for_update=True) as project:
            if project is None:
                if actor_id is None:
                    raise NotProjectMemberError("project not found")
                raise NotProjectOwnerError("only the project owner can do this")
            if actor_id is not None:
                if project.owner_id != actor_id:
                    raise NotProjectOwnerError("only the project owner can do this")
                if confirm_name is None or confirm_name.strip() != project.name.strip():
                    raise ConfirmationMismatchError("type the project name to confirm deletion")
            if not await self._projects.begin_closing(project_id):
                if actor_id is None:
                    raise NotProjectMemberError("project is already closing")
                raise NotProjectOwnerError("project is already closing")
            members = await self._projects.list_members(project_id)
            affected = [m.user_id for m in members]
            job = self._new_job(
                project_id,
                kind="project",
                payload={"name": project.name, "members": affected},
            )
            await self._projects.remove_all_members(project_id)
            await self._jobs.create(job)
        await self._revoke(project_id, affected)
        await self.run_job(job)
        others = [uid for uid in affected if uid != actor_id]
        await self._send(
            others,
            "project.deleted",
            {"project_id": project.id, "project_name": project.name},
        )
        return job

    # ── cleanup ───────────────────────────────────────────────────────────

    async def reap_revoked_member_disk(self, scope: WorkspaceScope) -> bool:
        """成员已不在项目时回收迟到写入；返回该成员是否已离开。

        撤权会取消进行中的查询，但取消后的收尾（会话摘要、后台记忆维护、
        取消前已发出的工具写入）可能晚于清理作业落盘，把已删的成员目录重新建出来。
        """
        if scope.kind != "member":
            return False
        project_id, user_id = scope.id.split("/")
        if await self._projects.get_member(project_id, user_id) is not None:
            return False
        await self._remove_member_dir(scope)
        return True

    async def job(self, job_id: str) -> ProjectCleanupJob | None:
        return await self._jobs.find_by_id(job_id)

    async def run_pending(self, *, min_pending_age_seconds: int = 0) -> int:
        """重试未完成作业（启动时立即执行，后台巡检带宽限期）；返回成功条数。"""
        done = 0
        for job in await self._jobs.list_unfinished(
            min_pending_age_seconds=min_pending_age_seconds
        ):
            done += int(await self.run_job(job))
        return done

    async def run_job(self, job: ProjectCleanupJob) -> bool:
        if not await self._jobs.claim(job.id):
            return False
        try:
            if job.kind == "member":
                await self._cleanup_member(job.project_id, str(job.user_id))
            elif job.kind == "project":
                for user_id in job.payload.get("members") or []:
                    await self._cleanup_member(job.project_id, str(user_id))
                await self._cleanup_project(job.project_id)
            else:
                raise ProjectLifecycleError(f"unknown cleanup kind: {job.kind}")
        except Exception as exc:
            logger.warning("project cleanup job %s failed", job.id, exc_info=True)
            await self._jobs.mark(job.id, status="failed", error=str(exc)[:500])
            return False
        await self._jobs.mark(job.id, status="done")
        return True

    async def _depart(self, member: ProjectMember, *, reason: str) -> ProjectCleanupJob:
        job = self._new_job(
            member.project_id,
            kind="member",
            user_id=member.user_id,
            payload={"reason": reason},
        )
        async with self._projects.guard_project(member.project_id) as project:
            if project is None:
                raise NotProjectMemberError("project is no longer active")
            current = await self._projects.get_member(member.project_id, member.user_id)
            if current is None:
                raise NotProjectMemberError("not a member of this project")
            if current.role == ProjectRole.OWNER:
                raise OwnerMustTransferError("transfer ownership before leaving the project")
            # 与 AccountRetirement._commit 保持相同的表锁顺序（先 shared_files 后 members）。
            await self._shared.transfer_owner(member.project_id, member.user_id, project.owner_id)
            await self._projects.remove_member(member.project_id, member.user_id)
            await self._jobs.create(job)
        await self._revoke(member.project_id, [member.user_id])
        await self.run_job(job)
        if reason == "removed":
            await self._send(
                [member.user_id],
                "project.member_removed",
                {"project_id": project.id, "project_name": project.name},
            )
        return job

    async def _cleanup_member(self, project_id: str, user_id: str) -> None:
        if await self._projects.get_member(project_id, user_id) is not None:
            raise ProjectLifecycleError("membership is still active; refusing to clean up")
        for row in await self._jobs.session_rows(project_id, user_id):
            await self._delete_session(user_id, str(row["id"]))
        await self._jobs.delete_member_tasks(project_id, user_id)
        await self._remove_member_dir(member_scope(project_id, user_id))

    async def _cleanup_project(self, project_id: str) -> None:
        for row in await self._jobs.session_rows(project_id):
            await self._delete_session(str(row["user_id"]), str(row["id"]))
        await asyncio.to_thread(
            _remove_tree, storage_base(self._storage_root) / "projects" / project_id
        )
        await asyncio.to_thread(purge_scope_indexes, self._storage_root, project_scope(project_id))
        if self._quota is not None:
            await self._quota.forget_project(project_id)
        await self._jobs.delete_project_rows(project_id)
        prune_git_worktrees(self._storage_root)

    # ── helpers ───────────────────────────────────────────────────────────

    async def _delete_session(self, user_id: str, session_id: str) -> None:
        await self._sessions.delete(session_id)
        delete_session_workspace(self._storage_root, user_id, session_id)
        if self._quota is not None:
            await self._quota.forget(session_scope(user_id, session_id))

    async def _remove_member_dir(self, scope: WorkspaceScope) -> None:
        await asyncio.to_thread(_remove_tree, member_root(self._storage_root, scope))
        await asyncio.to_thread(purge_scope_indexes, self._storage_root, scope)
        if self._quota is not None:
            await self._quota.forget(scope)

    async def _require_member(self, project_id: str, user_id: str) -> ProjectMember:
        member = await self._projects.get_member(project_id, user_id)
        if member is None:
            raise NotProjectMemberError("not a member of this project")
        return member

    async def _require_owner(self, project_id: str, user_id: str) -> Project:
        project = await self._projects.find_by_id(project_id)
        member = await self._projects.get_member(project_id, user_id)
        if project is None or member is None or member.role != ProjectRole.OWNER:
            raise NotProjectOwnerError("only the project owner can do this")
        return project

    async def _revoke(self, project_id: str, user_ids: list[str]) -> None:
        if self._on_revoked is None or not user_ids:
            return
        try:
            await self._on_revoked(project_id, user_ids)
        except Exception:
            logger.warning("project revocation hook failed", exc_info=True)

    async def _send(self, user_ids: list[str], event_type: str, data: dict[str, Any]) -> None:
        if self._notify is None or not user_ids:
            return
        try:
            await self._notify(user_ids, event_type, data)
        except Exception:
            logger.warning("project lifecycle notification failed", exc_info=True)

    @staticmethod
    def _new_job(
        project_id: str,
        *,
        kind: str,
        user_id: str | None = None,
        payload: dict | None = None,
    ) -> ProjectCleanupJob:
        now = datetime.now(UTC)
        return ProjectCleanupJob(
            id=f"pcj_{uuid4().hex[:12]}",
            project_id=project_id,
            kind=kind,
            user_id=user_id,
            payload=payload or {},
            created_at=now,
            updated_at=now,
        )


def _remove_tree(path: Path) -> None:
    if path.is_symlink():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)
