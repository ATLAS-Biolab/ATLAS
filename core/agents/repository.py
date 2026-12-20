"""Persistent AgentProfile repository (single source of truth in agent_configs)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from core.agents.models import (
    VALID_MEMORY_ACCESS,
    AgentLimits,
    AgentProfile,
    McpBindingSpec,
    PermissionRule,
    SkillBindingSpec,
    category_to_role_kind,
)
from core.storage.repository import BaseRepository


def _now() -> datetime:
    return datetime.now(UTC)


def _dt_to_str(value: datetime) -> str:
    return value.isoformat()


def _str_to_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value).replace(tzinfo=UTC) if value else None


def _opt_bool(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    return bool(int(value))


def _opt_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if default is None:
        if isinstance(raw, str):
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return None
        return raw
    if isinstance(raw, type(default)):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return default
        return parsed if isinstance(parsed, type(default)) else default
    return default


def _slugify(name: str, max_len: int = 40) -> str:
    """Lowercase, spaces→hyphens, strip non-alphanumeric, truncate."""
    slug = name.lower().strip()
    slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
    return slug[:max_len] if slug else "agent"


class AgentConfigRepository(BaseRepository[AgentProfile]):
    table = "agent_configs"
    # PK column is agent_id (not BaseRepository's default 'id').

    async def find_by_id(self, entity_id: str) -> AgentProfile | None:
        sql = f"SELECT * FROM {self.table} WHERE agent_id = ?"
        row = await self._db.fetch_one(sql, {"agent_id": entity_id})
        return self._row_to_entity(row) if row else None

    async def find_by_id_for_user(self, entity_id: str, user_id: str | None) -> AgentProfile | None:
        found = await self.find_by_id(entity_id)
        if found is None:
            return None
        if found.scope == "user" and (not user_id or found.created_by != user_id):
            return None
        return found

    async def update(self, entity_id: str, **fields: Any) -> AgentProfile:
        if not fields:
            existing = await self.find_by_id(entity_id)
            if existing is None:
                raise KeyError(entity_id)
            return existing
        if "skills" in fields and "skill_binding" not in fields:
            existing = await self.find_by_id(entity_id)
            if existing is not None:
                parsed_skills = [
                    str(i).strip() for i in _parse_json(fields["skills"], []) if str(i).strip()
                ]
                cur = existing.skill_binding
                new_mode = (
                    "catalog" if existing.is_main else ("explicit" if parsed_skills else "none")
                )
                fields["skill_binding"] = json.dumps(
                    SkillBindingSpec(
                        mode=new_mode,  # type: ignore[arg-type]
                        ids=tuple(parsed_skills),
                        preload=cur.preload if cur is not None else False,
                    ).to_dict(),
                    ensure_ascii=False,
                )
        fields["updated_at"] = _dt_to_str(_now())
        assignments = ", ".join(f"{key} = ?" for key in fields)
        params = dict(fields)
        params["agent_id"] = entity_id
        sql = f"UPDATE {self.table} SET {assignments} WHERE agent_id = ?"
        await self._db.execute(sql, params)
        updated = await self.find_by_id(entity_id)
        if updated is None:
            raise KeyError(entity_id)
        return updated

    async def delete(self, entity_id: str) -> None:
        sql = f"DELETE FROM {self.table} WHERE agent_id = ?"
        await self._db.execute(sql, {"agent_id": entity_id})

    async def list_visible(
        self, user_id: str, *, include_inactive: bool = False
    ) -> list[AgentProfile]:
        """PUBLIC profiles + profiles created by *user_id*."""
        active_clause = "" if include_inactive else "is_active = 1 AND "
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM {self.table}
            WHERE {active_clause}(
                  scope = 'public'
                  OR (scope = 'user' AND created_by = ?)
              )
            ORDER BY category, agent_id
            """,
            {"user_id": user_id},
        )
        return [self._row_to_entity(row) for row in rows]

    async def list_public(self) -> list[AgentProfile]:
        """All active PUBLIC profiles."""
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM {self.table}
            WHERE scope = 'public' AND is_active = 1
            ORDER BY category, agent_id
            """,
        )
        return [self._row_to_entity(row) for row in rows]

    async def list_all_public(self, *, include_inactive: bool = True) -> list[AgentProfile]:
        clause = "" if include_inactive else "AND is_active = 1"
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM {self.table}
            WHERE scope = 'public' {clause}
            ORDER BY category, agent_id
            """
        )
        return [self._row_to_entity(row) for row in rows]

    async def list_for_user(
        self, user_id: str, *, include_inactive: bool = False
    ) -> list[AgentProfile]:
        """Only profiles created by *user_id*."""
        active_clause = "" if include_inactive else "AND is_active = 1"
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM {self.table}
            WHERE scope = 'user' AND created_by = ? {active_clause}
            ORDER BY agent_id
            """,
            {"user_id": user_id},
        )
        return [self._row_to_entity(row) for row in rows]

    async def deactivate(self, agent_id: str, *, user_id: str) -> bool:
        """Soft-delete: set is_active=0 for owner's scope='user' profile."""
        affected = await self._db.execute(
            f"""
            UPDATE {self.table}
            SET is_active = 0, updated_at = ?
            WHERE agent_id = ? AND scope = 'user' AND created_by = ?
            """,
            {"updated_at": _dt_to_str(_now()), "agent_id": agent_id, "user_id": user_id},
        )
        return bool(affected)

    async def deactivate_any(self, agent_id: str) -> bool:
        """Admin soft-delete: deactivate any non-primary profile."""
        affected = await self._db.execute(
            f"""
            UPDATE {self.table}
            SET is_active = 0, updated_at = ?
            WHERE agent_id = ?
            """,
            {"updated_at": _dt_to_str(_now()), "agent_id": agent_id},
        )
        return bool(affected)

    def new_user_agent_id(self, user_id: str, name: str) -> str:
        from time import time

        timestamp = int(time() * 1000)
        return f"{user_id}_{_slugify(name)}_{timestamp}"

    def _entity_to_row(self, entity: AgentProfile) -> dict[str, Any]:
        now = _dt_to_str(entity.created_at or _now())
        skill_binding = entity.skill_binding or SkillBindingSpec()
        return {
            "agent_id": entity.agent_id,
            "name": entity.name,
            "instructions": entity.instructions,
            "description": entity.description,
            "tools": json.dumps(entity.tools, ensure_ascii=False),
            "skills": json.dumps(list(skill_binding.ids), ensure_ascii=False),
            # Legacy column retained for DB compat; always empty.
            "plugin_packages": "[]",
            "role": entity.role,
            "model": entity.model,
            "thinking_enabled": (
                None if entity.thinking_enabled is None else int(entity.thinking_enabled)
            ),
            "thinking_effort": entity.thinking_effort,
            "category": entity.category,
            "scope": entity.scope,
            "created_by": entity.created_by,
            "is_active": int(entity.is_active),
            "created_at": now,
            "updated_at": _dt_to_str(entity.updated_at or _now()),
            # Unified agent profile fields
            "role_kind": entity.role_kind or "specialist",
            "runtime_kind": entity.runtime_kind,
            "remote_config": json.dumps(entity.remote_config or {}, ensure_ascii=False),
            "approval_policy": entity.approval_policy,
            "memory_access": entity.memory_access,
            "skill_binding": json.dumps(skill_binding.to_dict(), ensure_ascii=False),
            "mcp_binding": json.dumps(entity.mcp_binding.to_dict(), ensure_ascii=False),
            "permission_rules": json.dumps(
                [rule.to_dict() for rule in entity.permission_rules], ensure_ascii=False
            ),
            "limits": json.dumps(entity.limits.to_dict(), ensure_ascii=False),
        }

    def _row_to_entity(self, row: dict[str, Any]) -> AgentProfile:
        tools = [str(i) for i in _parse_json(row.get("tools"), []) if str(i).strip()]
        legacy_skills = [str(i) for i in _parse_json(row.get("skills"), []) if str(i).strip()]
        category = str(row.get("category") or "worker")
        raw_role_kind = _opt_str(row.get("role_kind"))
        role_kind = category_to_role_kind(raw_role_kind or category)

        skill_raw = _parse_json(row.get("skill_binding"), None)
        if isinstance(skill_raw, dict):
            skill_binding = SkillBindingSpec.from_raw(skill_raw)
        elif role_kind == "primary":
            skill_binding = SkillBindingSpec(mode="catalog", ids=tuple(legacy_skills))
        elif legacy_skills:
            skill_binding = SkillBindingSpec(mode="explicit", ids=tuple(legacy_skills))
        else:
            skill_binding = SkillBindingSpec(mode="none", ids=())

        mcp_binding = McpBindingSpec.from_raw(_parse_json(row.get("mcp_binding"), {}))
        rules_raw = _parse_json(row.get("permission_rules"), [])
        rules = tuple(
            parsed for item in rules_raw if (parsed := PermissionRule.from_raw(item)) is not None
        )
        limits = AgentLimits.from_raw(_parse_json(row.get("limits"), {}))
        remote_config = _parse_json(row.get("remote_config"), {})

        runtime_kind = _opt_str(row.get("runtime_kind")) or "local"
        if runtime_kind not in {"local", "remote_a2a"}:
            runtime_kind = "local"
        approval_policy = _opt_str(row.get("approval_policy")) or "bubble"
        if approval_policy not in {"bubble", "auto_deny"}:
            approval_policy = "bubble"
        raw_mem_access = _opt_str(row.get("memory_access"))
        memory_access = raw_mem_access if raw_mem_access in VALID_MEMORY_ACCESS else None

        return AgentProfile(
            agent_id=row["agent_id"],
            name=row["name"],
            instructions=row["instructions"],
            description=str(row.get("description") or ""),
            tools=tools,
            skills=list(skill_binding.ids),
            role=row.get("role"),
            model=row.get("model"),
            thinking_enabled=_opt_bool(row.get("thinking_enabled")),
            thinking_effort=_opt_str(row.get("thinking_effort")),
            role_kind=role_kind,
            category=category,
            scope=row.get("scope") or "public",
            created_by=row.get("created_by"),
            is_active=bool(row.get("is_active", 1)),
            runtime_kind=runtime_kind,  # type: ignore[arg-type]
            remote_config=remote_config if isinstance(remote_config, dict) else {},
            approval_policy=approval_policy,  # type: ignore[arg-type]
            memory_access=memory_access,  # type: ignore[arg-type]
            skill_binding=skill_binding,
            mcp_binding=mcp_binding,
            permission_rules=rules,
            limits=limits,
            created_at=_str_to_dt(row.get("created_at")),
            updated_at=_str_to_dt(row.get("updated_at")),
        )
