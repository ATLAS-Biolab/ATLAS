"""User-published community skill catalog.

Community packs live under ``{skills_root}/community/<id>/`` and are listed via
``community_skills`` (copy counts / publisher / status / enabled_user_count).
Users may either directly enable a published community skill via
``user_skill_preferences`` (zero-copy subscription into Agent / ``skill_get`` / ``@``)
or Fork a copy into their personal skill space for customization.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from core.providers.storage import DatabaseAdapter
from core.skills.ids import is_valid_skill_id
from core.skills.install import SkillInstallError
from core.skills.loader import load_skill_file
from core.skills.models import SkillDocument
from core.skills.package_write import skill_write_lock
from core.skills.paths import (
    community_quarantine_root,
    community_skill_lock_key,
    community_skills_root,
    locate_community_skill_dir,
)
from core.skills.validator import has_errors, validate_skill_document
from core.skills.versioning import user_skill_dir, write_user_fork


class CommunitySkillError(ValueError):
    """Typed failure for community publish / fork / unpublish."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class CommunityListing:
    skill_id: str
    publisher_user_id: str
    publisher_username: str
    name: str
    description: str
    version: str
    copy_count: int
    star_count: int
    published_at: str
    updated_at: str
    status: str = "published"
    status_reason: str | None = None
    taken_down_by: str | None = None
    taken_down_at: str | None = None
    source_skill_id: str | None = None
    enabled_user_count: int = 0


def community_skill_root(storage_root: str) -> Path:
    root = community_skills_root(storage_root)
    root.mkdir(parents=True, exist_ok=True)
    return root


def community_skill_dir(storage_root: str, skill_id: str) -> Path:
    return community_skill_root(storage_root) / skill_id


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _require_skill_id(skill_id: str) -> str:
    value = (skill_id or "").strip()
    if not is_valid_skill_id(value):
        raise CommunitySkillError("invalid_skill_id", f"无效的技能 ID：{skill_id}")
    return value


def load_community_skill(
    storage_root: str,
    skill_id: str,
    *,
    include_quarantine: bool = False,
) -> SkillDocument:
    skill_id = _require_skill_id(skill_id)
    found = locate_community_skill_dir(
        storage_root,
        skill_id,
        include_quarantine=include_quarantine,
    )
    if found is None:
        raise CommunitySkillError("not_found", f"社区技能不存在：{skill_id}")
    return load_skill_file(found / "SKILL.md")


def load_valid_user_skill(storage_root: str, user_id: str, skill_id: str) -> SkillDocument:
    """Load a user-layer skill that passes install-time validation."""
    skill_id = _require_skill_id(skill_id)
    source_file = user_skill_dir(storage_root, user_id, skill_id) / "SKILL.md"
    if not source_file.is_file():
        raise CommunitySkillError("user_skill_not_found", f"个人技能不存在：{skill_id}")
    source = load_skill_file(source_file)
    if source.visibility != "public":
        raise CommunitySkillError(
            "invalid_skill",
            "只有 public 技能可以提交到社区",
        )
    issues = validate_skill_document(source, require_description=True)
    if has_errors(issues):
        detail = "；".join(issue.message for issue in issues if issue.level == "error")
        raise CommunitySkillError("invalid_skill", f"技能校验未通过：{detail}")
    return source


def unpublish_community_skill(storage_root: str, skill_id: str) -> None:
    """Remove the community package from disk (live + quarantine). Forks in user layers are kept."""
    skill_id = _require_skill_id(skill_id)
    with skill_write_lock(community_skill_lock_key(storage_root, skill_id)):
        for dest_dir in (
            community_skills_root(storage_root) / skill_id,
            community_quarantine_root(storage_root) / skill_id,
        ):
            if dest_dir.is_dir():
                shutil.rmtree(dest_dir)


def quarantine_community_skill(storage_root: str, skill_id: str) -> bool:
    """Atomically move a soft-taken-down community skill out of ``skills/community/``.

    Preserves the package under ``skills/community-quarantine/<id>`` for later
    admin restore while ensuring no sandbox container can mount or read it.
    """
    skill_id = _require_skill_id(skill_id)
    with skill_write_lock(community_skill_lock_key(storage_root, skill_id)):
        live_dir = community_skills_root(storage_root) / skill_id
        quarantine_dir = community_quarantine_root(storage_root) / skill_id
        if not live_dir.is_dir():
            return False
        quarantine_dir.parent.mkdir(parents=True, exist_ok=True)
        if quarantine_dir.exists():
            shutil.rmtree(quarantine_dir)
        os.replace(live_dir, quarantine_dir)
        return True


def restore_quarantined_community_skill(storage_root: str, skill_id: str) -> bool:
    """Atomically restore a soft-taken-down community skill back into ``skills/community/``."""
    skill_id = _require_skill_id(skill_id)
    with skill_write_lock(community_skill_lock_key(storage_root, skill_id)):
        live_dir = community_skills_root(storage_root) / skill_id
        quarantine_dir = community_quarantine_root(storage_root) / skill_id
        if (live_dir / "SKILL.md").is_file():
            if quarantine_dir.exists():
                shutil.rmtree(quarantine_dir)
            return False
        if not quarantine_dir.is_dir():
            return False
        live_dir.parent.mkdir(parents=True, exist_ok=True)
        if live_dir.exists():
            shutil.rmtree(live_dir)
        os.replace(quarantine_dir, live_dir)
        return True


def fork_community_skill_to_user(storage_root: str, user_id: str, skill_id: str) -> SkillDocument:
    """Copy a community package into the user layer with ``community/`` provenance."""
    skill_id = _require_skill_id(skill_id)
    upstream = load_community_skill(storage_root, skill_id)
    try:
        return write_user_fork(
            storage_root,
            user_id,
            origin_layer="community",
            origin_id=skill_id,
            origin_name=upstream.name,
            origin_version=upstream.version,
            source_text=upstream.path.read_text(encoding="utf-8"),
            source_dir=upstream.path.parent,
        )
    except SkillInstallError as exc:
        raise CommunitySkillError("fork_failed", str(exc)) from exc


def promote_community_skill_to_platform(
    storage_root: str,
    community_skill_id: str,
    *,
    new_platform_skill_id: str | None = None,
    name_override: str | None = None,
) -> tuple[SkillDocument, str]:
    """Copy a published community skill package into platform storage under a fresh skill_id.

    Returns ``(installed_platform_skill, promoted_from)`` where ``promoted_from``
    is ``community:<community_skill_id>@<version>``.
    """
    from core.skills.ids import generate_skill_id
    from core.skills.install import (
        assert_package_size,
        install_platform_skill_package,
        normalize_companion_rel_path,
    )
    from core.skills.package_digest import iter_package_files
    from core.skills.versioning import set_frontmatter_fields

    source = load_community_skill(storage_root, community_skill_id)
    source_dir = source.path.parent
    raw_text = source.path.read_text(encoding="utf-8", errors="replace")
    target_id = new_platform_skill_id or generate_skill_id()
    updates: dict[str, object] = {
        "id": target_id,
        "name": (name_override or "").strip() or (source.name or source.skill_id),
        "forked_from": None,
        "visibility": "public",
    }
    normalized_text = set_frontmatter_fields(raw_text, updates)

    companions: list[tuple[str, bytes]] = []
    total_bytes = len(normalized_text.encode("utf-8"))
    assert_package_size(total_bytes)
    for rel, path in iter_package_files(source_dir):
        if rel == "SKILL.md":
            continue
        safe_rel = normalize_companion_rel_path(rel)
        data = path.read_bytes()
        total_bytes += len(data)
        assert_package_size(total_bytes)
        companions.append((safe_rel, data))

    try:
        installed = install_platform_skill_package(
            storage_root,
            normalized_text,
            companions=companions,
            overwrite=False,
            target_skill_id=target_id,
        )
    except SkillInstallError as exc:
        raise CommunitySkillError("promote_failed", str(exc)) from exc
    promoted_from = f"community:{community_skill_id}@{source.version}"
    return installed.skill, promoted_from


class CommunitySkillsRepository:
    """Listing + unique-fork copy counts. Pack files stay on disk."""

    def __init__(self, adapter: DatabaseAdapter) -> None:
        self._db = adapter

    def _row_to_listing(self, row: dict[str, object]) -> CommunityListing:
        return CommunityListing(
            skill_id=str(row["skill_id"]),
            publisher_user_id=str(row["publisher_user_id"]),
            publisher_username=str(row["publisher_username"]),
            name=str(row.get("name") or row["skill_id"]),
            description=str(row.get("description") or ""),
            version=str(row.get("version") or ""),
            copy_count=int(row.get("copy_count") or 0),
            star_count=int(row.get("star_count") or 0),
            published_at=str(row["published_at"]),
            updated_at=str(row["updated_at"]),
            status=str(row.get("status") or "published"),
            status_reason=(str(row["status_reason"]) if row.get("status_reason") else None),
            taken_down_by=(str(row["taken_down_by"]) if row.get("taken_down_by") else None),
            taken_down_at=(str(row["taken_down_at"]) if row.get("taken_down_at") else None),
            source_skill_id=(str(row["source_skill_id"]) if row.get("source_skill_id") else None),
            enabled_user_count=int(row.get("enabled_user_count") or 0),
        )

    async def get(
        self, skill_id: str, *, include_all_statuses: bool = False
    ) -> CommunityListing | None:
        if include_all_statuses:
            row = await self._db.fetch_one(
                "SELECT * FROM community_skills WHERE skill_id = ?",
                {"skill_id": skill_id},
            )
        else:
            row = await self._db.fetch_one(
                """
                SELECT * FROM community_skills
                WHERE skill_id = ? AND COALESCE(status, 'published') = 'published'
                """,
                {"skill_id": skill_id},
            )
        return self._row_to_listing(row) if row else None

    async def find_by_source(
        self,
        publisher_user_id: str,
        source_skill_id: str,
        *,
        include_all_statuses: bool = True,
    ) -> CommunityListing | None:
        """Find a publisher's existing community skill linked to a personal ``source_skill_id``."""
        status_clause = (
            "" if include_all_statuses else "AND COALESCE(status, 'published') = 'published'"
        )
        row = await self._db.fetch_one(
            f"""
            SELECT * FROM community_skills
            WHERE publisher_user_id = ?
              AND (source_skill_id = ? OR skill_id = ?)
              {status_clause}
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            {
                "publisher_user_id": publisher_user_id,
                "source_skill_id": source_skill_id,
                "skill_id": source_skill_id,
            },
        )
        return self._row_to_listing(row) if row else None

    async def list_all(self, *, include_all_statuses: bool = False) -> list[CommunityListing]:
        where = "" if include_all_statuses else "WHERE COALESCE(status, 'published') = 'published'"
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM community_skills
            {where}
            ORDER BY copy_count DESC, updated_at DESC, skill_id ASC
            """
        )
        return [self._row_to_listing(row) for row in rows]

    async def list_by_ids(
        self,
        skill_ids: Collection[str],
        *,
        include_all_statuses: bool = False,
    ) -> dict[str, CommunityListing]:
        unique = list(dict.fromkeys(str(sid).strip() for sid in skill_ids if str(sid).strip()))
        if not unique:
            return {}
        placeholders = ", ".join("?" for _ in unique)
        params: dict[str, object] = {f"sid_{i}": sid for i, sid in enumerate(unique)}
        status_clause = (
            "" if include_all_statuses else " AND COALESCE(status, 'published') = 'published'"
        )
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM community_skills
            WHERE skill_id IN ({placeholders}){status_clause}
            """,
            params,
        )
        return {str(row["skill_id"]): self._row_to_listing(row) for row in rows}

    async def list_page(
        self,
        *,
        q: str = "",
        sort: str = "copy_count",
        limit: int = 20,
        offset: int = 0,
        status: str | None = "published",
    ) -> tuple[list[CommunityListing], int]:
        order_column = {
            "copy_count": "copy_count",
            "star_count": "star_count",
            "updated_at": "updated_at",
            "enabled_user_count": "enabled_user_count",
        }.get(sort)
        if order_column is None:
            raise ValueError(f"unsupported community sort: {sort}")
        needle = q.strip().lower()
        params: dict[str, object] = {}
        clauses: list[str] = []
        if status:
            clauses.append("COALESCE(status, 'published') = ?")
            params["status"] = status
        if needle:
            pattern = f"%{needle}%"
            clauses.append(
                "(LOWER(skill_id) LIKE ? OR LOWER(name) LIKE ? "
                "OR LOWER(description) LIKE ? OR LOWER(publisher_username) LIKE ?)"
            )
            params.update(
                {
                    "q_skill": pattern,
                    "q_name": pattern,
                    "q_description": pattern,
                    "q_publisher": pattern,
                }
            )
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        count_row = await self._db.fetch_one(
            f"SELECT COUNT(*) AS n FROM community_skills {where}",
            params or None,
        )
        page_params = {
            **params,
            "limit": max(1, min(int(limit), 100)),
            "offset": max(0, int(offset)),
        }
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM community_skills
            {where}
            ORDER BY {order_column} DESC, updated_at DESC, skill_id ASC
            LIMIT ? OFFSET ?
            """,
            page_params,
        )
        return (
            [self._row_to_listing(row) for row in rows],
            int((count_row or {}).get("n") or 0),
        )

    async def count_forks(self, skill_id: str) -> int:
        row = await self._db.fetch_one(
            "SELECT COUNT(*) AS n FROM community_skill_forks WHERE skill_id = ?",
            {"skill_id": skill_id},
        )
        if row is None:
            return 0
        return int(row.get("n") or 0)

    async def has_fork(self, skill_id: str, user_id: str) -> bool:
        row = await self._db.fetch_one(
            """
            SELECT 1 AS ok FROM community_skill_forks
            WHERE skill_id = ? AND user_id = ?
            """,
            {"skill_id": skill_id, "user_id": user_id},
        )
        return row is not None

    async def list_forked_ids(self, user_id: str, skill_ids: Sequence[str]) -> set[str]:
        ids = [sid for sid in dict.fromkeys(skill_ids) if sid]
        if not ids:
            return set()
        placeholders = ", ".join("?" for _ in ids)
        params: dict[str, object] = {"user_id": user_id}
        for idx, sid in enumerate(ids):
            params[f"id_{idx}"] = sid
        rows = await self._db.fetch_all(
            f"""
            SELECT skill_id FROM community_skill_forks
            WHERE user_id = ? AND skill_id IN ({placeholders})
            """,
            params,
        )
        return {str(row["skill_id"]) for row in rows}

    async def upsert_listing(
        self,
        *,
        skill_id: str,
        publisher_user_id: str,
        publisher_username: str,
        name: str,
        description: str,
        version: str,
        source_skill_id: str | None = None,
    ) -> CommunityListing:
        existing = await self.get(skill_id, include_all_statuses=True)
        now = _now()
        if existing is None:
            copy_count = await self.count_forks(skill_id)
            await self._db.execute(
                """
                INSERT INTO community_skills (
                    skill_id, publisher_user_id, publisher_username,
                    name, description, version, copy_count, star_count, comment_count,
                    status, source_skill_id, enabled_user_count,
                    published_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'published', ?, 0, ?, ?)
                """,
                {
                    "skill_id": skill_id,
                    "publisher_user_id": publisher_user_id,
                    "publisher_username": publisher_username,
                    "name": name,
                    "description": description,
                    "version": version,
                    "copy_count": copy_count,
                    "star_count": 0,
                    "comment_count": 0,
                    "source_skill_id": source_skill_id,
                    "published_at": now,
                    "updated_at": now,
                },
            )
        else:
            await self._db.execute(
                """
                UPDATE community_skills SET
                    publisher_username = ?,
                    name = ?,
                    description = ?,
                    version = ?,
                    status = 'published',
                    status_reason = NULL,
                    taken_down_by = NULL,
                    taken_down_at = NULL,
                    source_skill_id = COALESCE(?, source_skill_id),
                    updated_at = ?
                WHERE skill_id = ?
                """,
                {
                    "publisher_username": publisher_username,
                    "name": name,
                    "description": description,
                    "version": version,
                    "source_skill_id": source_skill_id,
                    "updated_at": now,
                    "skill_id": skill_id,
                },
            )
        found = await self.get(skill_id, include_all_statuses=True)
        assert found is not None
        return found

    async def set_status(
        self,
        skill_id: str,
        status: str,
        *,
        reason: str | None = None,
        actor_user_id: str | None = None,
    ) -> CommunityListing | None:
        if status not in {"published", "unpublished", "taken_down"}:
            raise ValueError(f"invalid community status: {status}")
        now = _now()
        taken_down_by = actor_user_id if status == "taken_down" else None
        taken_down_at = now if status == "taken_down" else None
        await self._db.execute(
            """
            UPDATE community_skills
            SET status = ?, status_reason = ?, taken_down_by = ?, taken_down_at = ?, updated_at = ?
            WHERE skill_id = ?
            """,
            {
                "status": status,
                "status_reason": reason,
                "taken_down_by": taken_down_by,
                "taken_down_at": taken_down_at,
                "updated_at": now,
                "skill_id": skill_id,
            },
        )
        return await self.get(skill_id, include_all_statuses=True)

    async def set_enabled_user_count(self, skill_id: str, count: int) -> None:
        await self._db.execute(
            """
            UPDATE community_skills
            SET enabled_user_count = ?
            WHERE skill_id = ?
            """,
            {"count": max(0, int(count)), "skill_id": skill_id},
        )

    async def delete_listing(self, skill_id: str) -> None:
        async with self._db.transaction():
            for table in ("community_skill_stars", "community_skill_forks"):
                await self._db.execute(
                    f"DELETE FROM {table} WHERE skill_id = ?",
                    {"skill_id": skill_id},
                )
            await self._db.execute(
                "DELETE FROM community_skills WHERE skill_id = ?",
                {"skill_id": skill_id},
            )

    async def record_fork(self, skill_id: str, user_id: str) -> bool:
        """Insert a unique fork; bump copy_count on first copy. Returns True if new."""
        now = _now()
        dialect = self._db.dialect().name
        insert = (
            """
            INSERT IGNORE INTO community_skill_forks (skill_id, user_id, created_at)
            VALUES (?, ?, ?)
            """
            if dialect == "mysql"
            else """
            INSERT INTO community_skill_forks (skill_id, user_id, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(skill_id, user_id) DO NOTHING
            """
        )
        async with self._db.transaction():
            inserted = await self._db.execute(
                insert,
                {"skill_id": skill_id, "user_id": user_id, "created_at": now},
            )
            if int(inserted or 0) != 1:
                return False
            await self._db.execute(
                """
                UPDATE community_skills
                SET copy_count = copy_count + 1, updated_at = ?
                WHERE skill_id = ?
                """,
                {"updated_at": now, "skill_id": skill_id},
            )
        return True
