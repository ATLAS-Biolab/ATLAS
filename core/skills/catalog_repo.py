"""DB-backed skill metadata catalog and per-user skill preference repositories.

Provides zero-disk-scan hot-path reads for L1 Catalog, REST skill listings,
Composer ``@`` mentions, and per-user enable/disable across platform, personal,
and community layers.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.paths import project_root
from core.providers.storage import DatabaseAdapter
from core.skills.install import SkillNameConflictError
from core.skills.models import (
    DEFAULT_SKILL_VERSION,
    DEFAULT_SKILL_VISIBILITY,
    SkillRequirement,
    SkillSummary,
)
from core.skills.paths import (
    community_quarantine_root,
    community_skills_root,
    platform_disabled_skills_root,
    platform_skills_root,
)
from core.skills.versioning import user_skill_dir
from core.tools.paths import shared_root

VALID_CATALOG_LAYERS = frozenset({"platform", "community", "user", "project"})
VALID_PREF_LAYERS = frozenset({"platform", "user", "community"})
VALID_CATALOG_STATUSES = frozenset(
    {"active", "disabled", "deleted", "published", "unpublished", "taken_down"}
)


def _is_unique_name_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return (
        "uq_skill_catalog_" in msg
        or ("unique" in msg and "skill_catalog" in msg)
        or type(exc).__name__ in {"UniqueViolationError", "UniqueViolation"}
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def catalog_entry_key(
    layer: str,
    skill_id: str,
    *,
    owner_user_id: str | None = None,
    project_id: str | None = None,
) -> str:
    """Deterministic primary key for a ``skill_catalog`` row."""
    if layer == "platform":
        return f"platform:{skill_id}"
    if layer == "community":
        return f"community:{skill_id}"
    if layer == "user":
        if not owner_user_id:
            raise ValueError("owner_user_id is required for user-layer catalog entries")
        return f"user:{owner_user_id}:{skill_id}"
    if layer == "project":
        if not project_id:
            raise ValueError("project_id is required for project-layer catalog entries")
        return f"project:{project_id}:{skill_id}"
    raise ValueError(f"unsupported skill catalog layer: {layer}")


@dataclass(frozen=True)
class SkillCatalogRecord:
    entry_key: str
    skill_id: str
    layer: str
    owner_user_id: str | None
    project_id: str | None
    name: str
    description: str
    tags: tuple[str, ...] = ()
    triggers: tuple[str, ...] = ()
    requires: tuple[SkillRequirement, ...] = ()
    version: str = DEFAULT_SKILL_VERSION
    priority: int = 0
    visibility: str = DEFAULT_SKILL_VISIBILITY
    status: str = "active"
    status_reason: str | None = None
    is_system_template: bool = False
    source_skill_id: str | None = None
    forked_from: str | None = None
    promoted_from: str | None = None
    package_digest: str = ""
    has_companions: bool = False
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class UserSkillPreference:
    user_id: str
    layer: str
    skill_id: str
    enabled: bool
    updated_at: str


def _serialize_requires(requires: tuple[SkillRequirement, ...] | list[SkillRequirement]) -> str:
    payload = [
        {
            "kind": req.kind,
            "slug": req.slug,
            "optional": bool(req.optional),
            "reason": req.reason,
        }
        for req in requires
    ]
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _parse_json_str_list(raw: object) -> tuple[str, ...]:
    try:
        parsed = json.loads(str(raw or "[]"))
    except (TypeError, json.JSONDecodeError):
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(str(item).strip() for item in parsed if str(item).strip())


def _parse_requires_json(raw: object) -> tuple[SkillRequirement, ...]:
    try:
        parsed = json.loads(str(raw or "[]"))
    except (TypeError, json.JSONDecodeError):
        return ()
    if not isinstance(parsed, list):
        return ()
    out: list[SkillRequirement] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip()
        slug = str(item.get("slug") or "").strip()
        if not kind or not slug:
            continue
        out.append(
            SkillRequirement(
                kind=kind,
                slug=slug,
                optional=bool(item.get("optional", False)),
                reason=str(item.get("reason") or ""),
            )
        )
    return tuple(out)


def _opt_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if text else None


def _row_to_record(row: dict[str, Any]) -> SkillCatalogRecord:
    return SkillCatalogRecord(
        entry_key=str(row["entry_key"]),
        skill_id=str(row["skill_id"]),
        layer=str(row["layer"]),
        owner_user_id=_opt_str(row.get("owner_user_id")),
        project_id=_opt_str(row.get("project_id")),
        name=str(row.get("name") or row["skill_id"]),
        description=str(row.get("description") or ""),
        tags=_parse_json_str_list(row.get("tags_json")),
        triggers=_parse_json_str_list(row.get("triggers_json")),
        requires=_parse_requires_json(row.get("requires_json")),
        version=str(row.get("version") or DEFAULT_SKILL_VERSION),
        priority=int(row.get("priority") or 0),
        visibility=str(row.get("visibility") or DEFAULT_SKILL_VISIBILITY),
        status=str(row.get("status") or "active"),
        status_reason=_opt_str(row.get("status_reason")),
        is_system_template=bool(row.get("is_system_template", 0)),
        source_skill_id=_opt_str(row.get("source_skill_id")),
        forked_from=_opt_str(row.get("forked_from")),
        promoted_from=_opt_str(row.get("promoted_from")),
        package_digest=str(row.get("package_digest") or ""),
        has_companions=bool(row.get("has_companions", 0)),
        created_at=str(row.get("created_at") or ""),
        updated_at=str(row.get("updated_at") or ""),
    )


def catalog_record_skill_path(record: SkillCatalogRecord, storage_root: str) -> Path:
    """Compute the canonical on-disk ``SKILL.md`` path for a DB catalog entry (no disk IO)."""
    if record.layer == "platform":
        if record.status == "disabled":
            return platform_disabled_skills_root(storage_root) / record.skill_id / "SKILL.md"
        return platform_skills_root(storage_root) / record.skill_id / "SKILL.md"
    if record.layer == "community":
        if record.status == "taken_down":
            return community_quarantine_root(storage_root) / record.skill_id / "SKILL.md"
        return community_skills_root(storage_root) / record.skill_id / "SKILL.md"
    if record.layer == "user":
        return (
            user_skill_dir(storage_root, record.owner_user_id or "", record.skill_id) / "SKILL.md"
        )
    if record.layer == "project":
        return (
            shared_root(storage_root, record.project_id or "")
            / "skills"
            / record.skill_id
            / "SKILL.md"
        )
    return project_root() / "public" / "skills" / record.skill_id / "SKILL.md"


def record_to_skill_summary(
    record: SkillCatalogRecord,
    storage_root: str,
    *,
    author: str = "",
) -> SkillSummary:
    """Project a DB ``SkillCatalogRecord`` into a ``SkillSummary`` with zero disk IO."""
    return SkillSummary(
        skill_id=record.skill_id,
        name=record.name,
        description=record.description,
        path=catalog_record_skill_path(record, storage_root),
        tags=list(record.tags),
        version=record.version,
        visibility=record.visibility,
        forked_from=record.forked_from,
        priority=record.priority,
        triggers=list(record.triggers),
        requires=list(record.requires),
        layer=record.layer,
        author=author,
    )


class SkillCatalogRepository:
    """Persistence for unified ``skill_catalog`` metadata rows."""

    def __init__(self, adapter: DatabaseAdapter) -> None:
        self._db = adapter

    async def count(self) -> int:
        row = await self._db.fetch_one("SELECT COUNT(*) AS n FROM skill_catalog")
        return int((row or {}).get("n") or 0)

    async def count_indexed(self) -> int:
        """Count catalog entries backed by an indexed on-disk package (excludes migration stubs)."""
        row = await self._db.fetch_one(
            "SELECT COUNT(*) AS n FROM skill_catalog WHERE package_digest != ''"
        )
        return int((row or {}).get("n") or 0)

    async def get(self, entry_key: str) -> SkillCatalogRecord | None:
        row = await self._db.fetch_one(
            "SELECT * FROM skill_catalog WHERE entry_key = ?",
            {"entry_key": entry_key},
        )
        return _row_to_record(row) if row else None

    async def find_by_skill_id(
        self,
        skill_id: str,
        *,
        layer: str | None = None,
        owner_user_id: str | None = None,
        project_id: str | None = None,
        include_deleted: bool = False,
    ) -> list[SkillCatalogRecord]:
        clauses = ["skill_id = ?"]
        params: dict[str, Any] = {"skill_id": skill_id}
        if layer is not None:
            clauses.append("layer = ?")
            params["layer"] = layer
        if owner_user_id is not None:
            clauses.append("owner_user_id = ?")
            params["owner_user_id"] = owner_user_id
        if project_id is not None:
            clauses.append("project_id = ?")
            params["project_id"] = project_id
        if not include_deleted:
            clauses.append("status != 'deleted'")
        where = " AND ".join(clauses)
        rows = await self._db.fetch_all(
            f"SELECT * FROM skill_catalog WHERE {where} ORDER BY layer, entry_key",
            params,
        )
        return [_row_to_record(row) for row in rows]

    async def find_by_name(
        self,
        name: str,
        *,
        layer: str,
        owner_user_id: str | None = None,
        exclude_skill_id: str | None = None,
    ) -> SkillCatalogRecord | None:
        """Case-insensitive active name lookup for platform / per-user uniqueness checks."""
        needle = str(name or "").strip().lower()
        if not needle:
            return None
        clauses = ["layer = ?", "LOWER(name) = ?", "status != 'deleted'"]
        params: dict[str, Any] = {"layer": layer, "name": needle}
        if layer == "user":
            clauses.append("owner_user_id = ?")
            params["owner_user_id"] = owner_user_id or ""
        if exclude_skill_id:
            clauses.append("skill_id != ?")
            params["exclude_skill_id"] = exclude_skill_id
        where = " AND ".join(clauses)
        row = await self._db.fetch_one(
            f"SELECT * FROM skill_catalog WHERE {where} LIMIT 1",
            params,
        )
        return _row_to_record(row) if row else None

    async def list_by_layer(
        self,
        layer: str,
        *,
        owner_user_id: str | None = None,
        project_id: str | None = None,
        include_deleted: bool = False,
    ) -> list[SkillCatalogRecord]:
        clauses = ["layer = ?", "visibility = 'public'"]
        params: dict[str, Any] = {"layer": layer}
        if owner_user_id is not None:
            clauses.append("owner_user_id = ?")
            params["owner_user_id"] = owner_user_id
        if project_id is not None:
            clauses.append("project_id = ?")
            params["project_id"] = project_id
        if not include_deleted:
            clauses.append("status != 'deleted'")
        where = " AND ".join(clauses)
        rows = await self._db.fetch_all(
            f"SELECT * FROM skill_catalog WHERE {where} ORDER BY priority DESC, skill_id ASC",
            params,
        )
        return [_row_to_record(row) for row in rows]

    async def list_by_ids(
        self,
        layer: str,
        skill_ids: Sequence[str],
        *,
        include_deleted: bool = False,
    ) -> dict[str, SkillCatalogRecord]:
        ids = [sid for sid in dict.fromkeys(skill_ids) if sid]
        if not ids:
            return {}
        placeholders = ", ".join("?" for _ in ids)
        params: dict[str, Any] = {"layer": layer}
        for idx, sid in enumerate(ids):
            params[f"id_{idx}"] = sid
        deleted_clause = "" if include_deleted else "AND status != 'deleted'"
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM skill_catalog
            WHERE layer = ? AND skill_id IN ({placeholders}) {deleted_clause}
            """,
            params,
        )
        return {str(row["skill_id"]): _row_to_record(row) for row in rows}

    async def list_all(self, *, include_deleted: bool = True) -> list[SkillCatalogRecord]:
        where = "" if include_deleted else "WHERE status != 'deleted'"
        rows = await self._db.fetch_all(f"SELECT * FROM skill_catalog {where} ORDER BY entry_key")
        return [_row_to_record(row) for row in rows]

    async def upsert(self, record: SkillCatalogRecord) -> SkillCatalogRecord:
        if record.layer not in VALID_CATALOG_LAYERS:
            raise ValueError(f"invalid catalog layer: {record.layer}")
        if record.status not in VALID_CATALOG_STATUSES:
            raise ValueError(f"invalid catalog status: {record.status}")
        now = _now()
        created_at = record.created_at or now
        updated_at = record.updated_at or now
        clean_name = str(record.name or "").strip() or record.skill_id
        try:
            await self._db.execute(
                """
                INSERT INTO skill_catalog (
                    entry_key, skill_id, layer, owner_user_id, project_id,
                    name, description, tags_json, triggers_json, requires_json,
                    version, priority, visibility, status, status_reason,
                    is_system_template, source_skill_id, forked_from, promoted_from,
                    package_digest, has_companions, created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?
                )
                ON CONFLICT(entry_key) DO UPDATE SET
                    skill_id = excluded.skill_id,
                    layer = excluded.layer,
                    owner_user_id = excluded.owner_user_id,
                    project_id = excluded.project_id,
                    name = excluded.name,
                    description = excluded.description,
                    tags_json = excluded.tags_json,
                    triggers_json = excluded.triggers_json,
                    requires_json = excluded.requires_json,
                    version = excluded.version,
                    priority = excluded.priority,
                    visibility = excluded.visibility,
                    status = excluded.status,
                    status_reason = excluded.status_reason,
                    is_system_template = excluded.is_system_template,
                    source_skill_id = COALESCE(
                        excluded.source_skill_id, skill_catalog.source_skill_id
                    ),
                    forked_from = excluded.forked_from,
                    promoted_from = COALESCE(
                        excluded.promoted_from, skill_catalog.promoted_from
                    ),
                    package_digest = excluded.package_digest,
                    has_companions = excluded.has_companions,
                    updated_at = excluded.updated_at
                """,
                {
                    "entry_key": record.entry_key,
                    "skill_id": record.skill_id,
                    "layer": record.layer,
                    "owner_user_id": record.owner_user_id,
                    "project_id": record.project_id,
                    "name": clean_name,
                    "description": record.description,
                    "tags_json": json.dumps(list(record.tags), ensure_ascii=False),
                    "triggers_json": json.dumps(list(record.triggers), ensure_ascii=False),
                    "requires_json": _serialize_requires(record.requires),
                    "version": record.version,
                    "priority": int(record.priority),
                    "visibility": record.visibility,
                    "status": record.status,
                    "status_reason": record.status_reason,
                    "is_system_template": 1 if record.is_system_template else 0,
                    "source_skill_id": record.source_skill_id,
                    "forked_from": record.forked_from,
                    "promoted_from": record.promoted_from,
                    "package_digest": record.package_digest,
                    "has_companions": 1 if record.has_companions else 0,
                    "created_at": created_at,
                    "updated_at": updated_at,
                },
            )
        except Exception as exc:
            if _is_unique_name_error(exc):
                scope_label = "平台技能库" if record.layer == "platform" else "个人技能库"
                raise SkillNameConflictError(
                    f"{scope_label}已存在同名技能「{clean_name}」，请修改名称"
                ) from exc
            raise
        found = await self.get(record.entry_key)
        assert found is not None
        return found

    async def set_status(
        self,
        entry_key: str,
        status: str,
        *,
        status_reason: str | None = None,
    ) -> SkillCatalogRecord | None:
        if status not in VALID_CATALOG_STATUSES:
            raise ValueError(f"invalid catalog status: {status}")
        now = _now()
        await self._db.execute(
            """
            UPDATE skill_catalog
            SET status = ?, status_reason = ?, updated_at = ?
            WHERE entry_key = ?
            """,
            {
                "status": status,
                "status_reason": status_reason,
                "updated_at": now,
                "entry_key": entry_key,
            },
        )
        return await self.get(entry_key)

    async def delete(self, entry_key: str) -> None:
        await self._db.execute(
            "DELETE FROM skill_catalog WHERE entry_key = ?",
            {"entry_key": entry_key},
        )


class UserSkillPreferenceRepository:
    """Persistence for ``user_skill_preferences`` keyed by ``(user_id, layer, skill_id)``."""

    def __init__(self, adapter: DatabaseAdapter) -> None:
        self._db = adapter

    @staticmethod
    def _validate_layer(layer: str) -> str:
        if layer not in VALID_PREF_LAYERS:
            raise ValueError(f"invalid preference layer: {layer}")
        return layer

    async def get(
        self,
        user_id: str,
        skill_id: str,
        *,
        layer: str,
    ) -> UserSkillPreference | None:
        self._validate_layer(layer)
        row = await self._db.fetch_one(
            """
            SELECT * FROM user_skill_preferences
            WHERE user_id = ? AND layer = ? AND skill_id = ?
            """,
            {"user_id": user_id, "layer": layer, "skill_id": skill_id},
        )
        if row is None:
            return None
        return UserSkillPreference(
            user_id=str(row["user_id"]),
            layer=str(row["layer"]),
            skill_id=str(row["skill_id"]),
            enabled=bool(row.get("enabled", 0)),
            updated_at=str(row["updated_at"]),
        )

    async def list_for_user(self, user_id: str, *, layer: str) -> dict[str, bool]:
        self._validate_layer(layer)
        rows = await self._db.fetch_all(
            """
            SELECT skill_id, enabled FROM user_skill_preferences
            WHERE user_id = ? AND layer = ?
            """,
            {"user_id": user_id, "layer": layer},
        )
        return {str(row["skill_id"]): bool(row.get("enabled", 0)) for row in rows}

    async def list_all_for_user(self, user_id: str) -> dict[tuple[str, str], bool]:
        rows = await self._db.fetch_all(
            """
            SELECT layer, skill_id, enabled FROM user_skill_preferences
            WHERE user_id = ?
            """,
            {"user_id": user_id},
        )
        return {
            (str(row["layer"]), str(row["skill_id"])): bool(row.get("enabled", 0)) for row in rows
        }

    async def set_enabled(
        self,
        user_id: str,
        skill_id: str,
        *,
        layer: str,
        enabled: bool,
    ) -> UserSkillPreference:
        self._validate_layer(layer)
        now = _now()
        await self._db.execute(
            """
            INSERT INTO user_skill_preferences (user_id, layer, skill_id, enabled, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, layer, skill_id) DO UPDATE SET
                enabled = excluded.enabled,
                updated_at = excluded.updated_at
            """,
            {
                "user_id": user_id,
                "layer": layer,
                "skill_id": skill_id,
                "enabled": 1 if enabled else 0,
                "updated_at": now,
            },
        )
        found = await self.get(user_id, skill_id, layer=layer)
        assert found is not None
        return found

    async def delete(self, user_id: str, skill_id: str, *, layer: str) -> None:
        self._validate_layer(layer)
        await self._db.execute(
            """
            DELETE FROM user_skill_preferences
            WHERE user_id = ? AND layer = ? AND skill_id = ?
            """,
            {"user_id": user_id, "layer": layer, "skill_id": skill_id},
        )

    async def count_enabled_users(self, skill_id: str, *, layer: str = "community") -> int:
        self._validate_layer(layer)
        row = await self._db.fetch_one(
            """
            SELECT COUNT(*) AS n FROM user_skill_preferences
            WHERE layer = ? AND skill_id = ? AND enabled = 1
            """,
            {"layer": layer, "skill_id": skill_id},
        )
        return int((row or {}).get("n") or 0)
