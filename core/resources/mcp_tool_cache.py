"""Persistence for discovered MCP tool catalogs (table ``resource_mcp_tools``)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from core.providers.mcp import McpToolDescriptor
from core.providers.storage import DatabaseAdapter


@dataclass(frozen=True)
class McpToolCacheEntry:
    resource_id: str
    config_digest: str
    tools: tuple[McpToolDescriptor, ...]
    discovered_at: datetime
    server_name: str | None = None
    server_version: str | None = None
    protocol_version: str | None = None
    error: str | None = None

    def age_seconds(self, now: datetime | None = None) -> float:
        return ((now or datetime.now(UTC)) - self.discovered_at).total_seconds()


def descriptor_to_json(descriptor: McpToolDescriptor) -> dict[str, Any]:
    return {
        "remote_name": descriptor.remote_name,
        "title": descriptor.title,
        "description": descriptor.description,
        "input_schema": descriptor.input_schema,
        "read_only": descriptor.read_only,
        "destructive": descriptor.destructive,
    }


def descriptor_from_json(raw: dict[str, Any]) -> McpToolDescriptor:
    schema = raw.get("input_schema")
    return McpToolDescriptor(
        remote_name=str(raw.get("remote_name") or ""),
        description=str(raw.get("description") or ""),
        input_schema=dict(schema) if isinstance(schema, dict) else {"type": "object"},
        read_only=raw.get("read_only") if isinstance(raw.get("read_only"), bool) else None,
        destructive=raw.get("destructive") if isinstance(raw.get("destructive"), bool) else None,
        title=raw.get("title") or None,
    )


class McpToolCacheRepository:
    table = "resource_mcp_tools"

    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    async def get(self, resource_id: str) -> McpToolCacheEntry | None:
        row = await self._db.fetch_one(
            f"SELECT * FROM {self.table} WHERE resource_id = ? LIMIT 1",
            {"resource_id": resource_id},
        )
        return self._row_to_entry(row) if row else None

    async def put(self, entry: McpToolCacheEntry) -> None:
        params = {
            "resource_id": entry.resource_id,
            "config_digest": entry.config_digest,
            "server_name": entry.server_name,
            "server_version": entry.server_version,
            "protocol_version": entry.protocol_version,
            "tools": json.dumps([descriptor_to_json(t) for t in entry.tools]),
            "discovered_at": entry.discovered_at.isoformat(),
            "error": entry.error,
        }
        columns = ", ".join(params)
        placeholders = ", ".join("?" for _ in params)
        updates = ", ".join(f"{col} = excluded.{col}" for col in params if col != "resource_id")
        await self._db.execute(
            f"INSERT INTO {self.table} ({columns}) VALUES ({placeholders}) "
            f"ON CONFLICT(resource_id) DO UPDATE SET {updates}",
            params,
        )

    async def set_error(self, resource_id: str, error: str) -> None:
        await self._db.execute(
            f"UPDATE {self.table} SET error = ? WHERE resource_id = ?",
            {"error": error, "resource_id": resource_id},
        )

    async def delete(self, resource_id: str) -> None:
        await self._db.execute(
            f"DELETE FROM {self.table} WHERE resource_id = ?", {"resource_id": resource_id}
        )

    async def delete_with_prefix(self, resource_id: str) -> None:
        """Delete a resource's shared cache row and all per-credential buckets."""
        await self._db.execute(
            f"DELETE FROM {self.table} WHERE resource_id = ? OR resource_id LIKE ?",
            {"resource_id": resource_id, "prefix": f"{resource_id}@cred:%"},
        )

    @staticmethod
    def _row_to_entry(row: dict[str, Any]) -> McpToolCacheEntry:
        raw_tools = json.loads(row.get("tools") or "[]")
        tools = tuple(descriptor_from_json(item) for item in raw_tools if isinstance(item, dict))
        return McpToolCacheEntry(
            resource_id=row["resource_id"],
            config_digest=row.get("config_digest") or "",
            tools=tools,
            discovered_at=datetime.fromisoformat(row["discovered_at"]),
            server_name=row.get("server_name"),
            server_version=row.get("server_version"),
            protocol_version=row.get("protocol_version"),
            error=row.get("error"),
        )
