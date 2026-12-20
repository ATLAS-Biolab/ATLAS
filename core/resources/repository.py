"""Resource binding persistence."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from core.resources.models import (
    ResourceBinding,
    ResourceHealthStatus,
    ResourceKind,
    ResourceScope,
    ResourceScopeType,
)
from core.storage.repository import BaseRepository


class DuplicateResourceSlugError(ValueError):
    def __init__(self, scope_key: str, slug: str) -> None:
        super().__init__(f"resource slug already exists in scope: {scope_key}/{slug}")
        self.scope_key = scope_key
        self.slug = slug


def new_resource_id() -> str:
    return f"res_{uuid4().hex[:12]}"


def scope_key(scope: ResourceScope) -> str:
    if scope.type == ResourceScopeType.USER:
        return f"user:{scope.user_id}"
    return "public"


def _now() -> datetime:
    return datetime.now(UTC)


class ResourceRepository(BaseRepository[ResourceBinding]):
    table = "resource_bindings"

    async def create_binding(
        self,
        *,
        kind: ResourceKind,
        name: str,
        slug: str,
        scope: ResourceScope,
        config: dict[str, Any] | None = None,
        credentials_ref: str | None = None,
        enabled: bool = True,
        origin: str = "local",
        source_ref: str | None = None,
        pack_ref: str | None = None,
        version: str | None = None,
        latest_version: str | None = None,
        update_status: str = "unknown",
        capabilities: list[str] | None = None,
        tags: list[str] | None = None,
        license: dict[str, Any] | None = None,
    ) -> ResourceBinding:
        if await self.find_by_slug(scope, slug, kind=kind) is not None:
            raise DuplicateResourceSlugError(scope_key(scope), slug)
        now = _now()
        binding = ResourceBinding(
            id=new_resource_id(),
            kind=kind,
            name=name,
            slug=slug,
            scope=scope,
            enabled=enabled,
            config=config or {},
            credentials_ref=credentials_ref,
            origin=origin,  # type: ignore[arg-type]
            source_ref=source_ref,
            pack_ref=pack_ref,
            version=version,
            latest_version=latest_version,
            update_status=update_status,  # type: ignore[arg-type]
            capabilities=capabilities or [],
            tags=tags or [],
            license=license,
            created_at=now,
            updated_at=now,
        )
        await self.create(binding)
        return binding

    async def list_for_scope(
        self,
        scope: ResourceScope,
        *,
        enabled_only: bool = False,
    ) -> list[ResourceBinding]:
        clauses = ["scope_key = ?"]
        params: dict[str, Any] = {"scope_key": scope_key(scope)}
        if enabled_only:
            clauses.append("enabled = 1")
        sql = f"SELECT * FROM {self.table} WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC"
        rows = await self._db.fetch_all(sql, params)
        return [self._row_to_entity(row) for row in rows]

    async def find_by_slug(
        self,
        scope: ResourceScope,
        slug: str,
        *,
        kind: ResourceKind | None = None,
    ) -> ResourceBinding | None:
        clauses = ["scope_key = ?", "slug = ?"]
        params: dict[str, Any] = {"scope_key": scope_key(scope), "slug": slug}
        if kind is not None:
            clauses.append("kind = ?")
            params["kind"] = kind
        sql = f"SELECT * FROM {self.table} WHERE {' AND '.join(clauses)} LIMIT 1"
        row = await self._db.fetch_one(sql, params)
        return self._row_to_entity(row) if row else None

    async def find_by_pack_ref(
        self,
        pack_ref: str,
        *,
        kind: ResourceKind,
        scope: ResourceScope | None = None,
    ) -> ResourceBinding | None:
        clauses = ["pack_ref = ?", "kind = ?"]
        params: dict[str, Any] = {"pack_ref": pack_ref, "kind": kind}
        if scope is not None:
            clauses.append("scope_key = ?")
            params["scope_key"] = scope_key(scope)
        sql = f"SELECT * FROM {self.table} WHERE {' AND '.join(clauses)} LIMIT 1"
        row = await self._db.fetch_one(sql, params)
        return self._row_to_entity(row) if row else None

    async def list_pack_bindings(
        self,
        *,
        scope: ResourceScope | None = None,
        kind: ResourceKind = "plugin",
    ) -> list[ResourceBinding]:
        """Batch-load all plugin pack bindings in a single SQL query."""
        clauses = ["pack_ref IS NOT NULL", "kind = ?"]
        params: dict[str, Any] = {"kind": kind}
        if scope is not None:
            clauses.append("scope_key = ?")
            params["scope_key"] = scope_key(scope)
        sql = f"SELECT * FROM {self.table} WHERE {' AND '.join(clauses)}"
        rows = await self._db.fetch_all(sql, params)
        return [self._row_to_entity(row) for row in rows]

    async def set_health(
        self,
        resource_id: str,
        *,
        status: ResourceHealthStatus,
        message: str | None,
    ) -> ResourceBinding:
        return await self.update(
            resource_id,
            health_status=status.value,
            health_message=message,
            updated_at=_now().isoformat(),
        )

    def _entity_to_row(self, entity: ResourceBinding) -> dict[str, Any]:
        return {
            "id": entity.id,
            "kind": entity.kind,
            "name": entity.name,
            "slug": entity.slug,
            "scope_key": scope_key(entity.scope),
            "scope_type": entity.scope.type.value,
            "scope_user_id": entity.scope.user_id,
            "enabled": int(entity.enabled),
            "config": json.dumps(entity.config),
            "credentials_ref": entity.credentials_ref,
            "health_status": entity.health_status.value,
            "health_message": entity.health_message,
            "origin": entity.origin,
            "source_ref": entity.source_ref,
            "pack_ref": entity.pack_ref,
            "version": entity.version,
            "latest_version": entity.latest_version,
            "update_status": entity.update_status,
            "capabilities": json.dumps(entity.capabilities),
            "tags": json.dumps(entity.tags),
            "license": json.dumps(entity.license) if entity.license is not None else None,
            "created_at": entity.created_at.isoformat(),
            "updated_at": entity.updated_at.isoformat(),
        }

    def _row_to_entity(self, row: dict[str, Any]) -> ResourceBinding:
        return ResourceBinding(
            id=row["id"],
            kind=row["kind"],
            name=row["name"],
            slug=row["slug"],
            scope=ResourceScope(
                type=ResourceScopeType(row["scope_type"]),
                user_id=row.get("scope_user_id"),
            ),
            enabled=bool(row.get("enabled", 1)),
            config=json.loads(row.get("config") or "{}"),
            credentials_ref=row.get("credentials_ref"),
            health_status=ResourceHealthStatus(row.get("health_status") or "unknown"),
            health_message=row.get("health_message"),
            origin=row.get("origin") or "local",
            source_ref=row.get("source_ref"),
            pack_ref=row.get("pack_ref"),
            version=row.get("version"),
            latest_version=row.get("latest_version"),
            update_status=row.get("update_status") or "unknown",
            capabilities=json.loads(row.get("capabilities") or "[]"),
            tags=json.loads(row.get("tags") or "[]"),
            license=json.loads(row["license"]) if row.get("license") else None,
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
