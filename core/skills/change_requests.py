"""Skill change requests — PR-style platform feedback.

用户把个人 fork 与平台版本的 diff + 理由 + 证据提交为变更请求；状态机
`draft → submitted → approved / rejected`，审核走 admin 路由
（`require_platform_admin`）。approve 后平台技能 bump **minor** 版本，
提交者 fork 可据 `fork_status` 提示 rebase。持久化经现有 storage Port。
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from core.providers.storage import DatabaseAdapter
from core.skills.loader import load_skill_file
from core.skills.versioning import (
    SkillVersionError,
    _platform_skill,
    set_frontmatter_fields,
    user_skill_dir,
)

if TYPE_CHECKING:
    from core.skills.install import PlatformSkillInstallResult

CHANGE_REQUEST_STATUSES = ("draft", "submitted", "approved", "rejected")

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"submitted"},
    "submitted": {"approved", "rejected"},
}


@dataclass(frozen=True)
class SkillChangeRequest:
    request_id: str
    skill_id: str
    user_id: str
    base_version: str
    proposed_content: str
    diff: str
    reason: str
    status: str
    review_comment: str | None
    applied_version: str | None
    created_at: str
    updated_at: str

    def to_public_dict(self, *, include_content: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "request_id": self.request_id,
            "skill_id": self.skill_id,
            "user_id": self.user_id,
            "base_version": self.base_version,
            "diff": self.diff,
            "reason": self.reason,
            "status": self.status,
            "review_comment": self.review_comment,
            "applied_version": self.applied_version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if include_content:
            payload["proposed_content"] = self.proposed_content
        return payload


class SkillChangeRequestRepository:
    def __init__(self, adapter: DatabaseAdapter) -> None:
        self._db = adapter

    async def create(
        self,
        *,
        skill_id: str,
        user_id: str,
        base_version: str,
        proposed_content: str,
        diff: str,
        reason: str,
        status: str = "submitted",
    ) -> SkillChangeRequest:
        if status not in ("draft", "submitted"):
            raise ValueError(f"invalid initial status: {status}")
        now = datetime.now(UTC).isoformat()
        request = SkillChangeRequest(
            request_id=uuid4().hex,
            skill_id=skill_id,
            user_id=user_id,
            base_version=base_version,
            proposed_content=proposed_content,
            diff=diff,
            reason=reason,
            status=status,
            review_comment=None,
            applied_version=None,
            created_at=now,
            updated_at=now,
        )
        await self._db.execute(
            """
            INSERT INTO skill_change_requests
                (request_id, skill_id, user_id, base_version, proposed_content,
                 diff, reason, status, review_comment, applied_version,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            {
                "request_id": request.request_id,
                "skill_id": request.skill_id,
                "user_id": request.user_id,
                "base_version": request.base_version,
                "proposed_content": request.proposed_content,
                "diff": request.diff,
                "reason": request.reason,
                "status": request.status,
                "review_comment": None,
                "applied_version": None,
                "created_at": now,
                "updated_at": now,
            },
        )
        return request

    async def find(self, request_id: str) -> SkillChangeRequest | None:
        row = await self._db.fetch_one(
            "SELECT * FROM skill_change_requests WHERE request_id = ?",
            {"request_id": request_id},
        )
        return _from_row(row) if row else None

    async def list(
        self,
        *,
        status: str | None = None,
        user_id: str | None = None,
        skill_id: str | None = None,
        include_content: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[SkillChangeRequest]:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if status:
            clauses.append("status = ?")
            params["status"] = status
        if user_id:
            clauses.append("user_id = ?")
            params["user_id"] = user_id
        if skill_id:
            clauses.append("skill_id = ?")
            params["skill_id"] = skill_id
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        if include_content:
            select_cols = "*"
        else:
            select_cols = (
                "request_id, skill_id, user_id, base_version, '' AS proposed_content, "
                "diff, reason, status, review_comment, applied_version, created_at, updated_at"
            )
        limit_clause = ""
        if limit is not None:
            limit_clause = " LIMIT ? OFFSET ?"
            params["limit"] = max(1, int(limit))
            params["offset"] = max(0, int(offset))
        rows = await self._db.fetch_all(
            f"""
            SELECT {select_cols} FROM skill_change_requests
            {where}
            ORDER BY created_at DESC
            {limit_clause}
            """,
            params or None,
        )
        return [_from_row(row) for row in rows]

    async def count(
        self,
        *,
        status: str | None = None,
        user_id: str | None = None,
        skill_id: str | None = None,
    ) -> int:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if status:
            clauses.append("status = ?")
            params["status"] = status
        if user_id:
            clauses.append("user_id = ?")
            params["user_id"] = user_id
        if skill_id:
            clauses.append("skill_id = ?")
            params["skill_id"] = skill_id
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        row = await self._db.fetch_one(
            f"SELECT COUNT(*) AS n FROM skill_change_requests{where}",
            params or None,
        )
        return int((row or {}).get("n") or 0)

    async def transition(
        self,
        request_id: str,
        to_status: str,
        *,
        review_comment: str | None = None,
        applied_version: str | None = None,
    ) -> SkillChangeRequest:
        request = await self.find(request_id)
        if request is None:
            raise SkillVersionError(f"change request not found: {request_id}")
        if to_status not in _ALLOWED_TRANSITIONS.get(request.status, set()):
            raise SkillVersionError(f"invalid transition: {request.status} -> {to_status}")
        now = datetime.now(UTC).isoformat()
        await self._db.execute(
            """
            UPDATE skill_change_requests
            SET status = ?, review_comment = ?, applied_version = ?, updated_at = ?
            WHERE request_id = ?
            """,
            {
                "status": to_status,
                "review_comment": review_comment,
                "applied_version": applied_version,
                "updated_at": now,
                "request_id": request_id,
            },
        )
        found = await self.find(request_id)
        assert found is not None
        return found


def _from_row(row: dict[str, Any]) -> SkillChangeRequest:
    return SkillChangeRequest(
        request_id=str(row["request_id"]),
        skill_id=str(row["skill_id"]),
        user_id=str(row["user_id"]),
        base_version=str(row["base_version"]),
        proposed_content=str(row["proposed_content"]),
        diff=str(row["diff"]),
        reason=str(row.get("reason") or ""),
        status=str(row["status"]),
        review_comment=row.get("review_comment"),
        applied_version=row.get("applied_version"),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


# -- 提交与合并的文件侧逻辑 ------------------------------------------------------------


def platform_id_for_user_fork(storage_root: str, user_id: str, skill_id: str) -> str:
    """Platform skill_id targeted by a user fork (copy id or origin id)."""
    from core.skills.versioning import parse_forked_from, resolve_user_skill_id

    fork_id = resolve_user_skill_id(storage_root, user_id, skill_id)
    if fork_id is None:
        raise SkillVersionError(f"user fork not found: {skill_id}")
    fork_file = user_skill_dir(storage_root, user_id, fork_id) / "SKILL.md"
    parsed = parse_forked_from(load_skill_file(fork_file).forked_from)
    if parsed is not None and parsed[0] == "public":
        return parsed[1]
    return skill_id


def build_change_request_payload(
    storage_root: str, user_id: str, skill_id: str
) -> tuple[str, str, str]:
    """从用户 fork 构造 (base_version, proposed_content, diff)。"""
    from core.skills.versioning import resolve_user_skill_id

    fork_id = resolve_user_skill_id(storage_root, user_id, skill_id)
    if fork_id is None:
        raise SkillVersionError(f"user fork not found: {skill_id}")
    fork_file = user_skill_dir(storage_root, user_id, fork_id) / "SKILL.md"
    platform_id = platform_id_for_user_fork(storage_root, user_id, fork_id)
    upstream = _platform_skill(storage_root, platform_id)
    if upstream is None:
        raise SkillVersionError(f"platform skill not found: {platform_id}")
    proposed = fork_file.read_text(encoding="utf-8")
    # fork 时 frontmatter 会被规范化（加 forked_from），只有正文变化才算有效修改。
    fork_doc = load_skill_file(fork_file)
    upstream_doc = load_skill_file(upstream.path)
    if fork_doc.body.strip() == upstream_doc.body.strip():
        return upstream.version, proposed, ""
    upstream_text = upstream.path.read_text(encoding="utf-8")
    diff = "".join(
        difflib.unified_diff(
            upstream_text.splitlines(keepends=True),
            proposed.splitlines(keepends=True),
            fromfile=f"public/{platform_id}@{upstream.version}",
            tofile=f"user/{fork_id}",
        )
    )
    return upstream.version, proposed, diff


def apply_approved_content_package(
    storage_root: str,
    skill_id: str,
    proposed_content: str,
    *,
    user_id: str | None = None,
) -> tuple[str, PlatformSkillInstallResult]:
    """Approve via an atomic full-package write and return version + write result.

    平台写回始终落在 storage ``{skills_root}/platform/``（运行时 SSOT）。

    如果传入 *user_id*，同步更新提交者 fork 的 ``forked_from`` 指向新版本，
    使其不再误报"落后 upstream"。
    """
    from core.skills.install import replace_platform_skill_content
    from core.skills.sync import (
        resolve_platform_publish_version,
        version_from_skill_text,
    )

    upstream = _platform_skill(storage_root, skill_id, include_disabled=True)
    if upstream is None:
        raise SkillVersionError(f"platform skill not found: {skill_id}")
    new_version = resolve_platform_publish_version(
        version_from_skill_text(proposed_content), upstream.version
    )
    # 平台文件不携带 fork 溯源。
    content = set_frontmatter_fields(
        proposed_content, {"version": new_version, "forked_from": None}
    )
    installed = replace_platform_skill_content(storage_root, skill_id, content)
    # 同步更新提交者 fork 的 forked_from，避免合并后仍误报落后
    if user_id:
        from core.skills.versioning import find_user_fork_id

        fork_id = find_user_fork_id(storage_root, user_id, "public", skill_id) or skill_id
        fork_file = user_skill_dir(storage_root, user_id, fork_id) / "SKILL.md"
        if fork_file.is_file():
            fork_text = fork_file.read_text(encoding="utf-8")
            updated_fork = set_frontmatter_fields(
                fork_text,
                {"forked_from": f"public/{skill_id}@{new_version}"},
            )
            fork_file.write_text(updated_fork, encoding="utf-8")
    return new_version, installed


__all__ = [
    "CHANGE_REQUEST_STATUSES",
    "SkillChangeRequest",
    "SkillChangeRequestRepository",
    "apply_approved_content_package",
    "build_change_request_payload",
    "platform_id_for_user_fork",
]
