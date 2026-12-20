"""Project repository and membership queries."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Collection, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from core.auth.repository import UserRepository
from core.projects.models import (
    JoinMode,
    JoinRequestStatus,
    Project,
    ProjectCleanupJob,
    ProjectInviteSettings,
    ProjectJoinRequest,
    ProjectMember,
    ProjectRole,
    ProjectState,
    ProjectUnreadSummary,
    SharedFile,
    UserProjectActivity,
)
from core.providers.storage import DatabaseAdapter
from core.storage.repository import BaseRepository


def _now() -> datetime:
    return datetime.now(UTC)


def _dt_to_str(value: datetime) -> str:
    return value.isoformat()


def _str_to_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _utc_dt(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


_LIST_FOR_USER_ACTIVITY_SQL = """
SELECT
    p.*,
    pm.added_at AS member_added_at,
    (
        SELECT ar.ended_at
        FROM agent_runs ar
        JOIN chat_sessions cs ON cs.id = ar.session_id
        WHERE ar.user_id = pm.user_id
          AND ar.project_id = p.id
          AND ar.state = 'done'
          AND ar.kind = 'query'
          AND ar.ended_at IS NOT NULL
          AND ar.ended_at <> ''
          AND cs.is_active = 1
          AND cs.parent_session_id IS NULL
          AND cs.kind = 'chat'
          AND cs.id NOT LIKE 'web\\_sub\\_%' ESCAPE '\\'
          AND cs.id NOT LIKE 'web\\_review\\_%' ESCAPE '\\'
          AND cs.id NOT LIKE 'web\\_coord\\_%' ESCAPE '\\'
        ORDER BY ar.ended_at DESC
        LIMIT 1
    ) AS last_task_completed_at,
    (
        SELECT cs.updated_at
        FROM chat_sessions cs
        WHERE cs.user_id = pm.user_id
          AND cs.project_id = p.id
          AND cs.is_active = 1
          AND cs.parent_session_id IS NULL
          AND cs.kind = 'chat'
          AND (cs.history_revision > 0 OR cs.title <> '')
          AND cs.id NOT LIKE 'web\\_sub\\_%' ESCAPE '\\'
          AND cs.id NOT LIKE 'web\\_review\\_%' ESCAPE '\\'
          AND cs.id NOT LIKE 'web\\_coord\\_%' ESCAPE '\\'
        ORDER BY cs.updated_at DESC
        LIMIT 1
    ) AS last_session_updated_at
FROM projects p
JOIN project_members pm ON pm.project_id = p.id
WHERE pm.user_id = ? AND COALESCE(p.state, 'active') = 'active'
"""


_UNREAD_BAD_STATES = frozenset({"failed", "cancelled", "interrupted"})


def _list_for_user_activity_sql(scope: str) -> str:
    if scope == "owned":
        return f"{_LIST_FOR_USER_ACTIVITY_SQL} AND p.owner_id = pm.user_id"
    if scope == "joined":
        return f"{_LIST_FOR_USER_ACTIVITY_SQL} AND p.owner_id <> pm.user_id"
    return _LIST_FOR_USER_ACTIVITY_SQL


def _unread_sessions_sql(project_count: int) -> str:
    placeholders = ", ".join("?" for _ in range(project_count))
    return f"""
    SELECT
        cs.id AS session_id,
        cs.project_id,
        cs.seen_run_id,
        (
            SELECT ar.state || ':' || ar.run_id
            FROM agent_runs ar
            WHERE ar.session_id = cs.id
              AND ar.kind = 'query'
            ORDER BY ar.started_at DESC, ar.run_id DESC
            LIMIT 1
        ) AS latest_run
    FROM chat_sessions cs
    WHERE cs.user_id = ?
      AND cs.project_id IN ({placeholders})
      AND cs.is_active = 1
      AND cs.parent_session_id IS NULL
      AND cs.kind = 'chat'
      AND cs.id NOT LIKE 'web\\_sub\\_%' ESCAPE '\\'
      AND cs.id NOT LIKE 'web\\_review\\_%' ESCAPE '\\'
      AND cs.id NOT LIKE 'web\\_coord\\_%' ESCAPE '\\'
    """


def new_project_id() -> str:
    return f"proj_{uuid4().hex[:12]}"


def _slugify_base(value: str) -> str:
    text = value.strip().lower()
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "-", text).strip("-")
    return text[:40] if text else "project"


def _unique_slug(*, name: str, project_id: str, preferred: str | None = None) -> str:
    """内部占位 slug：带 project_id 后缀，避免全局唯一约束撞车。产品侧以 id 区分。"""
    base = _slugify_base(preferred or name)
    suffix = project_id.removeprefix("proj_")
    return f"{base}-{suffix}"


class ProjectRepository(BaseRepository[Project]):
    table = "projects"

    def __init__(self, db: DatabaseAdapter, *, users: UserRepository | None = None) -> None:
        super().__init__(db)
        self._users = users or UserRepository(db)

    @asynccontextmanager
    async def guard_project(
        self, project_id: str, *, for_update: bool = False
    ) -> AsyncIterator[Project | None]:
        """Pin an active project row inside a transaction (``None`` if missing/closing)."""
        async with self._db.transaction():
            yield await self._lock_active_project(project_id, for_update=for_update)

    @asynccontextmanager
    async def guard_join(self, project_id: str, user_id: str) -> AsyncIterator[Project | None]:
        """Pin account availability before locking an active project (matches auth lock order)."""
        async with self._users.guard_available(user_id):
            yield await self._lock_active_project(project_id)

    @asynccontextmanager
    async def guard_membership(
        self, project_id: str, user_id: str
    ) -> AsyncIterator[ProjectMember | None]:
        """Pin account availability, project state, and membership for a short DB write."""
        async with self._users.guard_available_user(user_id):
            lock = " FOR SHARE" if self._db.dialect().name == "postgres" else ""
            project = await self._db.fetch_one(
                "SELECT id, state FROM projects WHERE id = ?" + lock, {"id": project_id}
            )
            member = await self._db.fetch_one(
                "SELECT * FROM project_members WHERE project_id = ? AND user_id = ?" + lock,
                {"project": project_id, "user": user_id},
            )
            active = project is not None and (project.get("state") or "active") == "active"
            yield self._member_from_row(member) if active and member else None

    async def _lock_active_project(
        self, project_id: str, *, for_update: bool = False
    ) -> Project | None:
        """Read an active project row under a row lock (caller must hold a transaction)."""
        lock = (
            (" FOR NO KEY UPDATE" if for_update else " FOR SHARE")
            if self._db.dialect().name == "postgres"
            else ""
        )
        row = await self._db.fetch_one(
            "SELECT * FROM projects WHERE id = ?" + lock, {"id": project_id}
        )
        if row is None or (row.get("state") or "active") != "active":
            return None
        return self._row_to_entity(row)

    async def create_with_owner(
        self,
        *,
        name: str,
        owner_id: str,
        slug: str | None = None,
        settings: dict[str, Any] | None = None,
    ) -> Project:
        async with self._users.guard_available(owner_id):
            now = _now()
            project_id = new_project_id()
            project = Project(
                id=project_id,
                name=name.strip(),
                slug=_unique_slug(name=name, project_id=project_id, preferred=slug),
                owner_id=owner_id,
                settings=settings or {},
                created_at=now,
                updated_at=now,
            )
            await self.create(project)
            await self.add_member(project.id, owner_id, ProjectRole.OWNER, added_at=now)
            return project

    async def list_for_user_with_activity(
        self, user_id: str, *, scope: str = "all"
    ) -> list[UserProjectActivity]:
        """按当前用户的最近任务/会话进度倒序返回可访问项目。

        以 ``project_members`` 驱动并对每个项目走部分索引尾部 ``LIMIT 1`` 点查，
        严格按 ``user_id`` 隔离，其他成员的私人任务不影响当前用户排序。
        """
        sql = _list_for_user_activity_sql(scope)
        rows = await self._db.fetch_all(sql, {"user_id": user_id})
        entries = [self._activity_from_row(dict(row)) for row in rows]
        entries.sort(
            key=lambda item: (
                _utc_dt(item.last_activity_at),
                _utc_dt(item.project.created_at),
                item.project.id,
            ),
            reverse=True,
        )
        return entries

    async def list_for_user(self, user_id: str) -> list[Project]:
        return [item.project for item in await self.list_for_user_with_activity(user_id)]

    async def unread_session_summaries(
        self,
        user_id: str,
        project_ids: Collection[str],
        *,
        active_session_ids: Collection[str] = (),
    ) -> dict[str, ProjectUnreadSummary]:
        """统计当前页内各项目下本人的未读主会话数与提醒等级。

        以 ``chat_sessions.seen_run_id`` 对比各会话最新一轮主运行（``kind='query'``），
        仅对当前页有限项目查一次，严格按 ``user_id`` 隔离，不侵入任何写路径。
        """
        unique_ids = list(dict.fromkeys(pid for pid in project_ids if pid))
        if not unique_ids:
            return {}
        params: dict[str, Any] = {"user_id": user_id}
        for idx, pid in enumerate(unique_ids):
            params[f"pid_{idx}"] = pid
        rows = await self._db.fetch_all(_unread_sessions_sql(len(unique_ids)), params)
        active = set(active_session_ids)
        counts: dict[str, int] = {}
        has_bad: set[str] = set()
        for row in rows:
            session_id = str(row.get("session_id") or "")
            if not session_id or session_id in active:
                continue
            latest_raw = str(row.get("latest_run") or "")
            if ":" not in latest_raw:
                continue
            state, run_id = latest_raw.split(":", 1)
            if not run_id or state in {"accepted", "running"}:
                continue
            if str(row.get("seen_run_id") or "") == run_id:
                continue
            project_id = str(row.get("project_id") or "")
            if not project_id:
                continue
            counts[project_id] = counts.get(project_id, 0) + 1
            if state in _UNREAD_BAD_STATES:
                has_bad.add(project_id)
        return {
            pid: ProjectUnreadSummary(
                unread_session_count=count,
                unread_tone="bad" if pid in has_bad else "done",
            )
            for pid, count in counts.items()
        }

    async def list_memberships(self, user_id: str) -> list[tuple[Project, ProjectMember]]:
        """Active projects of this user with the user's own membership row."""
        rows = await self._db.fetch_all(
            """
            SELECT p.*, pm.role AS member_role, pm.added_at AS member_added_at
            FROM projects p
            JOIN project_members pm ON pm.project_id = p.id
            WHERE pm.user_id = ? AND COALESCE(p.state, 'active') = 'active'
            ORDER BY p.updated_at DESC
            """,
            {"user_id": user_id},
        )
        result: list[tuple[Project, ProjectMember]] = []
        for row in rows:
            data = dict(row)
            member = ProjectMember(
                project_id=data["id"],
                user_id=user_id,
                role=ProjectRole(data.pop("member_role")),
                added_at=_str_to_dt(data.pop("member_added_at")),
            )
            result.append((self._row_to_entity(data), member))
        return result

    async def add_member(
        self,
        project_id: str,
        user_id: str,
        role: ProjectRole | str,
        *,
        added_at: datetime | None = None,
    ) -> ProjectMember:
        """Add a member, or change the role of an existing one."""
        async with self.guard_join(project_id, user_id) as project:
            if project is None:
                raise ValueError(f"project is not active: {project_id}")
            await self._db.execute(
                """
                INSERT INTO project_members (project_id, user_id, role, added_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(project_id, user_id) DO UPDATE SET
                    role = excluded.role
                """,
                {
                    "project_id": project_id,
                    "user_id": user_id,
                    "role": ProjectRole(role).value,
                    "added_at": _dt_to_str(added_at or _now()),
                },
            )
            member = await self.get_member(project_id, user_id)
            if member is None:
                raise RuntimeError(f"project member not persisted: {project_id}/{user_id}")
            return member

    async def add_member_if_absent(
        self,
        project_id: str,
        user_id: str,
        role: ProjectRole | str,
        *,
        added_at: datetime | None = None,
    ) -> tuple[ProjectMember, bool]:
        """Insert a member only if not already present; never demotes an existing role."""
        async with self.guard_join(project_id, user_id) as project:
            if project is None:
                raise ValueError(f"project is not active: {project_id}")
            changed = await self._db.execute(
                """
                INSERT INTO project_members (project_id, user_id, role, added_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(project_id, user_id) DO NOTHING
                """,
                {
                    "project_id": project_id,
                    "user_id": user_id,
                    "role": ProjectRole(role).value,
                    "added_at": _dt_to_str(added_at or _now()),
                },
            )
            member = await self.get_member(project_id, user_id)
            if member is None:
                raise RuntimeError(f"project member not persisted: {project_id}/{user_id}")
            return member, int(changed or 0) == 1

    async def remove_member(self, project_id: str, user_id: str) -> None:
        await self._db.execute(
            "DELETE FROM project_members WHERE project_id = ? AND user_id = ?",
            {"project_id": project_id, "user_id": user_id},
        )

    async def remove_all_members(self, project_id: str) -> None:
        await self._db.execute(
            "DELETE FROM project_members WHERE project_id = ?",
            {"project_id": project_id},
        )

    async def get_member(self, project_id: str, user_id: str) -> ProjectMember | None:
        row = await self._db.fetch_one(
            """
            SELECT pm.*
            FROM project_members pm
            JOIN projects p ON p.id = pm.project_id
            WHERE pm.project_id = ? AND pm.user_id = ? AND COALESCE(p.state, 'active') = 'active'
            """,
            {"project_id": project_id, "user_id": user_id},
        )
        return self._member_from_row(row) if row else None

    async def get_members_for_user(
        self, project_ids: Sequence[str], user_id: str
    ) -> dict[str, ProjectMember]:
        unique_ids = [pid for pid in dict.fromkeys(project_ids) if pid]
        if not unique_ids:
            return {}
        result: dict[str, ProjectMember] = {}
        for start in range(0, len(unique_ids), 200):
            batch = unique_ids[start : start + 200]
            placeholders = ", ".join("?" for _ in batch)
            params: dict[str, object] = {"user_id": user_id}
            params.update({f"pid_{i}": pid for i, pid in enumerate(batch)})
            rows = await self._db.fetch_all(
                "SELECT * FROM project_members "
                f"WHERE user_id = ? AND project_id IN ({placeholders})",  # noqa: S608
                params,
            )
            for row in rows:
                member = self._member_from_row(row)
                result[member.project_id] = member
        return result

    def transaction(self) -> AbstractAsyncContextManager[None]:
        return self._db.transaction()

    async def set_state(self, project_id: str, state: ProjectState) -> None:
        await self._db.execute(
            "UPDATE projects SET state = ?, updated_at = ? WHERE id = ?",
            {"state": state.value, "updated_at": _dt_to_str(_now()), "id": project_id},
        )

    async def begin_closing(self, project_id: str) -> bool:
        """Atomically transition ``active -> closing``; returns False if already closing/gone."""
        changed = await self._db.execute(
            "UPDATE projects SET state = ?, updated_at = ? "
            "WHERE id = ? AND COALESCE(state, 'active') = 'active'",
            {
                "state": ProjectState.CLOSING.value,
                "updated_at": _dt_to_str(_now()),
                "id": project_id,
            },
        )
        return int(changed or 0) == 1

    async def transfer_ownership(self, project_id: str, from_user_id: str, to_user_id: str) -> None:
        """所有权转让：项目 owner_id 与两条成员角色同一事务切换。"""
        async with self._users.guard_available(to_user_id):
            changed = await self._db.execute(
                "UPDATE projects SET owner_id = ?, updated_at = ? "
                "WHERE id = ? AND owner_id = ? AND COALESCE(state, 'active') = 'active'",
                {
                    "owner_id": to_user_id,
                    "updated_at": _dt_to_str(_now()),
                    "id": project_id,
                    "from_user_id": from_user_id,
                },
            )
            if changed != 1:
                raise ValueError("project owner changed")
            promoted = await self._db.execute(
                "UPDATE project_members SET role = ? WHERE project_id = ? AND user_id = ?",
                {"role": ProjectRole.OWNER.value, "project_id": project_id, "user_id": to_user_id},
            )
            if int(promoted or 0) != 1:
                raise ValueError("target is not a project member")
            await self._db.execute(
                "UPDATE project_members SET role = ? WHERE project_id = ? AND user_id = ?",
                {
                    "role": ProjectRole.EDITOR.value,
                    "project_id": project_id,
                    "user_id": from_user_id,
                },
            )

    async def list_members(self, project_id: str) -> list[ProjectMember]:
        rows = await self._db.fetch_all(
            "SELECT * FROM project_members WHERE project_id = ? ORDER BY added_at",
            {"project_id": project_id},
        )
        return [self._member_from_row(row) for row in rows]

    async def list_members_for_projects(
        self, project_ids: Sequence[str]
    ) -> dict[str, list[ProjectMember]]:
        """Batch-load members for many projects in 1 query instead of N per-project queries."""
        unique_ids = [pid for pid in dict.fromkeys(project_ids) if pid]
        if not unique_ids:
            return {}
        grouped: dict[str, list[ProjectMember]] = {pid: [] for pid in unique_ids}
        chunk_size = 200
        for start in range(0, len(unique_ids), chunk_size):
            batch = unique_ids[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in batch)
            params = {f"pid_{i}": pid for i, pid in enumerate(batch)}
            rows = await self._db.fetch_all(
                f"SELECT * FROM project_members WHERE project_id IN ({placeholders}) "  # noqa: S608
                "ORDER BY added_at",
                params,
            )
            for row in rows:
                member = self._member_from_row(row)
                grouped.setdefault(member.project_id, []).append(member)
        return grouped

    async def update_settings(
        self,
        project_id: str,
        settings_patch: dict[str, Any],
    ) -> Project:
        project = await self.find_by_id(project_id)
        if project is None:
            raise ValueError(f"project not found: {project_id}")
        merged = {**project.settings, **settings_patch}
        return await self.update(
            project_id,
            settings=json.dumps(merged),
            updated_at=_dt_to_str(_now()),
        )

    async def update_project(
        self,
        project_id: str,
        *,
        name: str | None = None,
        settings_patch: dict[str, Any] | None = None,
    ) -> Project:
        """更新项目名称和/或 settings 字段。"""
        fields: dict[str, Any] = {"updated_at": _dt_to_str(_now())}
        if name is not None:
            fields["name"] = name.strip()
        if settings_patch:
            project = await self.find_by_id(project_id)
            if project is None:
                raise ValueError(f"project not found: {project_id}")
            merged = {**project.settings, **settings_patch}
            fields["settings"] = json.dumps(merged)
        return await self.update(project_id, **fields)

    def _entity_to_row(self, entity: Project) -> dict[str, Any]:
        return {
            "id": entity.id,
            "name": entity.name,
            "slug": entity.slug,
            "owner_id": entity.owner_id,
            "settings": json.dumps(entity.settings),
            "created_at": _dt_to_str(entity.created_at),
            "updated_at": _dt_to_str(entity.updated_at),
            "state": entity.state.value,
        }

    def _row_to_entity(self, row: dict[str, Any]) -> Project:
        return Project(
            id=row["id"],
            name=row["name"],
            slug=row["slug"],
            owner_id=row["owner_id"],
            settings=json.loads(row.get("settings") or "{}"),
            created_at=_str_to_dt(row["created_at"]),
            updated_at=_str_to_dt(row["updated_at"]),
            state=ProjectState(row.get("state") or ProjectState.ACTIVE.value),
        )

    def _activity_from_row(self, data: dict[str, Any]) -> UserProjectActivity:
        member_added_at = _opt_dt(data.pop("member_added_at", None))
        last_task_completed_at = _opt_dt(data.pop("last_task_completed_at", None))
        last_session_updated_at = _opt_dt(data.pop("last_session_updated_at", None))
        project = self._row_to_entity(data)
        candidates = [
            ts
            for ts in (
                project.updated_at,
                member_added_at,
                last_task_completed_at,
                last_session_updated_at,
            )
            if ts is not None
        ]
        return UserProjectActivity(
            project=project,
            last_activity_at=max(candidates, key=_utc_dt),
            last_task_completed_at=last_task_completed_at,
            last_session_updated_at=last_session_updated_at,
        )

    def _member_from_row(self, row: dict[str, Any]) -> ProjectMember:
        return ProjectMember(
            project_id=row["project_id"],
            user_id=row["user_id"],
            role=ProjectRole(row["role"]),
            added_at=_str_to_dt(row["added_at"]),
        )


def _opt_dt(value: Any) -> datetime | None:
    return _str_to_dt(str(value)) if value else None


class ProjectInviteRepository:
    """邀请设置（每项目一行）与加入申请（每项目每用户一行）。"""

    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    async def get_settings(self, project_id: str) -> ProjectInviteSettings | None:
        row = await self._db.fetch_one(
            "SELECT * FROM project_invite_settings WHERE project_id = ?",
            {"project_id": project_id},
        )
        if row is None:
            return None
        return ProjectInviteSettings(
            project_id=row["project_id"],
            join_mode=JoinMode(row["join_mode"]),
            link_secret=row["link_secret"],
            updated_at=_str_to_dt(row["updated_at"]),
        )

    async def ensure_settings(self, project_id: str, link_secret: str) -> ProjectInviteSettings:
        """Lazily create invite settings without overwriting an existing ``link_secret``."""
        await self._db.execute(
            """
            INSERT INTO project_invite_settings (project_id, join_mode, link_secret, updated_at)
            VALUES (?, 'direct', ?, ?)
            ON CONFLICT(project_id) DO NOTHING
            """,
            {
                "project_id": project_id,
                "link_secret": link_secret,
                "updated_at": _dt_to_str(_now()),
            },
        )
        settings = await self.get_settings(project_id)
        if settings is None:
            raise RuntimeError(f"invite settings not persisted: {project_id}")
        return settings

    async def update_join_mode(self, project_id: str, mode: JoinMode) -> None:
        await self._db.execute(
            "UPDATE project_invite_settings SET join_mode = ?, updated_at = ? WHERE project_id = ?",
            {"join_mode": mode.value, "updated_at": _dt_to_str(_now()), "project_id": project_id},
        )

    async def update_secret(self, project_id: str, link_secret: str) -> None:
        await self._db.execute(
            "UPDATE project_invite_settings SET link_secret = ?, updated_at = ? "
            "WHERE project_id = ?",
            {
                "link_secret": link_secret,
                "updated_at": _dt_to_str(_now()),
                "project_id": project_id,
            },
        )

    async def save_settings(self, settings: ProjectInviteSettings) -> None:
        await self._db.execute(
            """
            INSERT INTO project_invite_settings (project_id, join_mode, link_secret, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(project_id) DO UPDATE SET
                join_mode = excluded.join_mode,
                link_secret = excluded.link_secret,
                updated_at = excluded.updated_at
            """,
            {
                "project_id": settings.project_id,
                "join_mode": settings.join_mode.value,
                "link_secret": settings.link_secret,
                "updated_at": _dt_to_str(settings.updated_at),
            },
        )

    async def get_request(self, project_id: str, user_id: str) -> ProjectJoinRequest | None:
        row = await self._db.fetch_one(
            "SELECT * FROM project_join_requests WHERE project_id = ? AND user_id = ?",
            {"project_id": project_id, "user_id": user_id},
        )
        return _join_request(row) if row else None

    async def find_request(self, request_id: str) -> ProjectJoinRequest | None:
        row = await self._db.fetch_one(
            "SELECT * FROM project_join_requests WHERE id = ?", {"id": request_id}
        )
        return _join_request(row) if row else None

    async def find_requests(self, request_ids: set[str]) -> dict[str, ProjectJoinRequest]:
        ids = [rid for rid in dict.fromkeys(request_ids) if rid]
        if not ids:
            return {}
        ph = ", ".join("?" for _ in ids)
        rows = await self._db.fetch_all(
            f"SELECT * FROM project_join_requests WHERE id IN ({ph})",
            {f"id_{i}": rid for i, rid in enumerate(ids)},
        )
        return {str(row["id"]): _join_request(row) for row in rows}

    async def list_pending(self, project_id: str) -> list[ProjectJoinRequest]:
        rows = await self._db.fetch_all(
            "SELECT * FROM project_join_requests WHERE project_id = ? AND status = 'pending' "
            "ORDER BY created_at",
            {"project_id": project_id},
        )
        return [_join_request(row) for row in rows]

    async def submit_request(self, project_id: str, user_id: str) -> ProjectJoinRequest:
        """新建或把已处理过的申请重新置为待审批；已在待审批则不改 id 与提交时间。"""
        request, _ = await self.submit_request_checked(project_id, user_id)
        return request

    async def submit_request_checked(
        self, project_id: str, user_id: str
    ) -> tuple[ProjectJoinRequest, bool]:
        """同 ``submit_request``，并原子返回本次是否新建或从已处理状态重新打开。"""
        new_id = f"jreq_{uuid4().hex[:12]}"
        await self._db.execute(
            """
            INSERT INTO project_join_requests (id, project_id, user_id, status, created_at)
            VALUES (?, ?, ?, 'pending', ?)
            ON CONFLICT(project_id, user_id) DO UPDATE SET
                id = CASE WHEN project_join_requests.status = 'pending'
                    THEN project_join_requests.id ELSE excluded.id END,
                status = 'pending',
                created_at = CASE WHEN project_join_requests.status = 'pending'
                    THEN project_join_requests.created_at ELSE excluded.created_at END,
                decided_at = NULL,
                decided_by = NULL
            """,
            {
                "id": new_id,
                "project_id": project_id,
                "user_id": user_id,
                "created_at": _dt_to_str(_now()),
            },
        )
        request = await self.get_request(project_id, user_id)
        if request is None:
            raise RuntimeError(f"join request not persisted: {project_id}/{user_id}")
        return request, request.id == new_id

    async def decide(self, request_id: str, status: JoinRequestStatus, decided_by: str) -> bool:
        """仅待审批的申请可被处理；返回本次是否由调用方完成了处理。"""
        changed = await self._db.execute(
            "UPDATE project_join_requests SET status = ?, decided_at = ?, decided_by = ? "
            "WHERE id = ? AND status = 'pending'",
            {
                "status": status.value,
                "decided_at": _dt_to_str(_now()),
                "decided_by": decided_by,
                "id": request_id,
            },
        )
        return int(changed or 0) == 1


def _join_request(row: dict[str, Any]) -> ProjectJoinRequest:
    return ProjectJoinRequest(
        id=row["id"],
        project_id=row["project_id"],
        user_id=row["user_id"],
        status=JoinRequestStatus(row["status"]),
        created_at=_str_to_dt(row["created_at"]),
        decided_at=_opt_dt(row.get("decided_at")),
        decided_by=row.get("decided_by"),
    )


class SharedFileRepository(BaseRepository[SharedFile]):
    table = "project_shared_files"

    async def get(self, project_id: str, path: str) -> SharedFile | None:
        return await self.find_one(project_id=project_id, path=path)

    async def list_for_project(self, project_id: str) -> list[SharedFile]:
        rows = await self._db.fetch_all(
            "SELECT * FROM project_shared_files WHERE project_id = ? ORDER BY path",
            {"project_id": project_id},
        )
        return [self._row_to_entity(row) for row in rows]

    async def sum_owned_bytes(self, user_id: str) -> int:
        """该用户当前拥有的共享文件总字节，计入其存储配额。"""
        row = await self._db.fetch_one(
            "SELECT COALESCE(SUM(size_bytes), 0) AS total FROM project_shared_files "
            "WHERE owner_user_id = ?",
            {"owner_user_id": user_id},
        )
        return int(dict(row)["total"]) if row else 0

    async def create_if_absent(self, entry: SharedFile) -> bool:
        """Insert a shared file without aborting an outer Postgres transaction on conflict."""
        changed = await self._db.execute(
            """
            INSERT INTO project_shared_files (
                id, project_id, path, published_by_user_id, owner_user_id,
                version, sha256, size_bytes, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_id, path) DO NOTHING
            """,
            self._entity_to_row(entry),
        )
        return int(changed or 0) == 1

    async def bump_version(
        self,
        entry: SharedFile,
        *,
        sha256: str,
        size_bytes: int,
        at: datetime,
    ) -> bool:
        """乐观并发：仅当版本与所有者均未被抢先修改时写入；返回是否成功。"""
        result = await self._db.execute(
            """
            UPDATE project_shared_files
            SET version = version + 1, sha256 = ?, size_bytes = ?, updated_at = ?
            WHERE id = ? AND version = ? AND owner_user_id = ?
            """,
            {
                "sha256": sha256,
                "size_bytes": size_bytes,
                "updated_at": _dt_to_str(at),
                "id": entry.id,
                "version": entry.version,
                "owner_user_id": entry.owner_user_id,
            },
        )
        return int(result or 0) == 1

    async def transfer_owner(self, project_id: str, from_user_id: str, to_user_id: str) -> int:
        result = await self._db.execute(
            """
            UPDATE project_shared_files SET owner_user_id = ?
            WHERE project_id = ? AND owner_user_id = ?
            """,
            {"owner_user_id": to_user_id, "project_id": project_id, "from_user_id": from_user_id},
        )
        return int(result or 0)

    async def delete_version(
        self, entry_id: str, *, version: int, owner_user_id: str | None = None
    ) -> bool:
        """乐观并发删除：仅当版本（及非所有者场景下的归属）仍匹配时删除。"""
        if owner_user_id is None:
            changed = await self._db.execute(
                "DELETE FROM project_shared_files WHERE id = ? AND version = ?",
                {"id": entry_id, "version": version},
            )
        else:
            changed = await self._db.execute(
                "DELETE FROM project_shared_files "
                "WHERE id = ? AND version = ? AND owner_user_id = ?",
                {"id": entry_id, "version": version, "owner_user_id": owner_user_id},
            )
        return int(changed or 0) == 1

    async def delete_under(self, project_id: str, path: str) -> None:
        """删除 ``path`` 本身及其子路径的记录（目录删除时连带）。"""
        escaped = path.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        await self._db.execute(
            """
            DELETE FROM project_shared_files
            WHERE project_id = ? AND (path = ? OR path LIKE ? ESCAPE '\\')
            """,
            {"project_id": project_id, "path": path, "prefix": f"{escaped}/%"},
        )

    def _entity_to_row(self, entity: SharedFile) -> dict[str, Any]:
        return {
            "id": entity.id,
            "project_id": entity.project_id,
            "path": entity.path,
            "published_by_user_id": entity.published_by_user_id,
            "owner_user_id": entity.owner_user_id,
            "version": entity.version,
            "sha256": entity.sha256,
            "size_bytes": entity.size_bytes,
            "created_at": _dt_to_str(entity.created_at),
            "updated_at": _dt_to_str(entity.updated_at),
        }

    def _row_to_entity(self, row: dict[str, Any]) -> SharedFile:
        return SharedFile(
            id=row["id"],
            project_id=row["project_id"],
            path=row["path"],
            published_by_user_id=row["published_by_user_id"],
            owner_user_id=row["owner_user_id"],
            version=int(row.get("version") or 1),
            sha256=row["sha256"],
            size_bytes=int(row.get("size_bytes") or 0),
            created_at=_str_to_dt(row["created_at"]),
            updated_at=_str_to_dt(row["updated_at"]),
        )


class ProjectCleanupJobRepository(BaseRepository[ProjectCleanupJob]):
    """清理作业及其所需的跨表查询；删除动作全部幂等，可重复执行。"""

    table = "project_cleanup_jobs"

    async def list_unfinished(
        self, *, min_pending_age_seconds: int = 0, stale_running_seconds: int = 300
    ) -> list[ProjectCleanupJob]:
        now = _now()
        pending_cutoff = _dt_to_str(now - timedelta(seconds=max(0, min_pending_age_seconds)))
        running_cutoff = _dt_to_str(now - timedelta(seconds=max(1, stale_running_seconds)))
        rows = await self._db.fetch_all(
            "SELECT * FROM project_cleanup_jobs "
            "WHERE status = 'failed' "
            "OR (status = 'pending' AND updated_at <= ?) "
            "OR (status = 'running' AND updated_at <= ?) "
            "ORDER BY created_at",
            {"pending_cutoff": pending_cutoff, "running_cutoff": running_cutoff},
        )
        return [self._row_to_entity(row) for row in rows]

    async def claim(self, job_id: str, *, stale_running_seconds: int = 300) -> bool:
        """原子抢占清理作业，避免同步 run_job 与周期重试并发执行同一条作业。"""
        now = _now()
        cutoff = _dt_to_str(now - timedelta(seconds=max(1, stale_running_seconds)))
        changed = await self._db.execute(
            """
            UPDATE project_cleanup_jobs
            SET status = 'running', attempts = attempts + 1, updated_at = ?
            WHERE id = ? AND (
                status IN ('pending', 'failed')
                OR (status = 'running' AND updated_at <= ?)
            )
            """,
            {"updated_at": _dt_to_str(now), "id": job_id, "cutoff": cutoff},
        )
        return int(changed or 0) == 1

    async def list_for_project(self, project_id: str) -> list[ProjectCleanupJob]:
        rows = await self._db.fetch_all(
            "SELECT * FROM project_cleanup_jobs WHERE project_id = ? ORDER BY created_at",
            {"project_id": project_id},
        )
        return [self._row_to_entity(row) for row in rows]

    async def mark(self, job_id: str, *, status: str, error: str | None = None) -> None:
        await self._db.execute(
            """
            UPDATE project_cleanup_jobs
            SET status = ?, last_error = ?, updated_at = ?
            WHERE id = ?
            """,
            {
                "status": status,
                "last_error": error,
                "updated_at": _dt_to_str(_now()),
                "id": job_id,
            },
        )

    async def session_rows(self, project_id: str, user_id: str | None = None) -> list[dict]:
        """项目会话 ``(id, user_id)``；给定 ``user_id`` 时只取该成员的会话。"""
        sql = "SELECT id, user_id FROM chat_sessions WHERE project_id = ?"
        params: dict[str, Any] = {"project_id": project_id}
        if user_id is not None:
            sql += " AND user_id = ?"
            params["user_id"] = user_id
        return [dict(row) for row in await self._db.fetch_all(sql, params)]

    async def delete_member_tasks(self, project_id: str, user_id: str) -> None:
        await self._db.execute(
            "DELETE FROM project_tasks WHERE project_id = ? AND created_by = ?",
            {"project_id": project_id, "user_id": user_id},
        )

    async def delete_project_rows(self, project_id: str) -> None:
        """项目行及其从属记录（邀请、共享文件、任务靠外键级联；团队运行随会话删除）。"""
        async with self._db.transaction():
            await self._db.execute(
                "DELETE FROM project_members WHERE project_id = ?", {"project_id": project_id}
            )
            await self._db.execute("DELETE FROM projects WHERE id = ?", {"id": project_id})

    def _entity_to_row(self, entity: ProjectCleanupJob) -> dict[str, Any]:
        return {
            "id": entity.id,
            "project_id": entity.project_id,
            "kind": entity.kind,
            "user_id": entity.user_id,
            "payload": json.dumps(entity.payload),
            "status": entity.status,
            "attempts": entity.attempts,
            "last_error": entity.last_error,
            "created_at": _dt_to_str(entity.created_at),
            "updated_at": _dt_to_str(entity.updated_at),
        }

    def _row_to_entity(self, row: dict[str, Any]) -> ProjectCleanupJob:
        return ProjectCleanupJob(
            id=row["id"],
            project_id=row["project_id"],
            kind=row["kind"],
            user_id=row.get("user_id"),
            payload=json.loads(row.get("payload") or "{}"),
            status=row.get("status") or "pending",
            attempts=int(row.get("attempts") or 0),
            last_error=row.get("last_error"),
            created_at=_str_to_dt(row["created_at"]),
            updated_at=_str_to_dt(row["updated_at"]),
        )
