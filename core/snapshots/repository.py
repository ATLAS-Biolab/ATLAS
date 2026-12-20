"""Persistence for conversation snapshots."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from core.auth.repository import UserRepository
from core.snapshots.models import (
    ConversationSnapshot,
    SnapshotAudience,
    SnapshotResource,
    SnapshotResourceKind,
)
from core.storage.repository import BaseRepository


def _opt_dt(value: Any) -> datetime | None:
    return datetime.fromisoformat(str(value)) if value else None


class SnapshotRepository(BaseRepository[ConversationSnapshot]):
    table = "conversation_snapshots"

    def guard_creator(self, user_id: str):
        return UserRepository(self._db).guard_available_user(user_id)

    async def find_by_token_hash(self, token_hash: str) -> ConversationSnapshot | None:
        return await self.find_one(token_hash=token_hash)

    async def list_by_creator(self, user_id: str) -> list[ConversationSnapshot]:
        rows = await self._db.fetch_all(
            "SELECT * FROM conversation_snapshots WHERE created_by = ? ORDER BY created_at DESC",
            {"created_by": user_id},
        )
        return [self._row_to_entity(row) for row in rows]

    async def list_shared_with(self, user_id: str) -> list[ConversationSnapshot]:
        rows = await self._db.fetch_all(
            """
            SELECT s.* FROM conversation_snapshots s
            JOIN conversation_snapshot_viewers v ON v.snapshot_id = s.id
            WHERE v.user_id = ? AND s.revoked_at IS NULL
            ORDER BY s.created_at DESC
            """,
            {"user_id": user_id},
        )
        return [self._row_to_entity(row) for row in rows]

    async def add_viewers(self, snapshot_id: str, user_ids: Iterable[str]) -> None:
        for user_id in user_ids:
            await self._db.execute(
                "INSERT INTO conversation_snapshot_viewers (snapshot_id, user_id) VALUES (?, ?) "
                "ON CONFLICT (snapshot_id, user_id) DO NOTHING",
                {"snapshot_id": snapshot_id, "user_id": user_id},
            )

    async def viewers(self, snapshot_id: str) -> list[str]:
        rows = await self._db.fetch_all(
            "SELECT user_id FROM conversation_snapshot_viewers WHERE snapshot_id = ? "
            "ORDER BY user_id",
            {"snapshot_id": snapshot_id},
        )
        return [str(row["user_id"]) for row in rows]

    async def is_viewer(self, snapshot_id: str, user_id: str) -> bool:
        row = await self._db.fetch_one(
            "SELECT 1 AS hit FROM conversation_snapshot_viewers "
            "WHERE snapshot_id = ? AND user_id = ?",
            {"snapshot_id": snapshot_id, "user_id": user_id},
        )
        return row is not None

    async def revoke(self, snapshot_id: str, at: datetime) -> bool:
        changed = await self._db.execute(
            "UPDATE conversation_snapshots SET revoked_at = ?, token_encrypted = NULL "
            "WHERE id = ? AND revoked_at IS NULL",
            {"revoked_at": at.isoformat(), "id": snapshot_id},
        )
        return bool(changed)

    def _entity_to_row(self, entity: ConversationSnapshot) -> dict[str, Any]:
        return {
            "id": entity.id,
            "created_by": entity.created_by,
            "source_session_id": entity.source_session_id,
            "source_project_id": entity.source_project_id,
            "title": entity.title,
            "audience": entity.audience.value,
            "token_hash": entity.token_hash,
            "token_encrypted": entity.token_encrypted,
            "message_count": entity.message_count,
            "created_at": entity.created_at.isoformat(),
            "revoked_at": entity.revoked_at.isoformat() if entity.revoked_at else None,
        }

    def _row_to_entity(self, row: dict[str, Any]) -> ConversationSnapshot:
        return ConversationSnapshot(
            id=row["id"],
            created_by=row["created_by"],
            source_session_id=row["source_session_id"],
            source_project_id=row.get("source_project_id"),
            title=str(row.get("title") or ""),
            audience=SnapshotAudience(row["audience"]),
            token_hash=row.get("token_hash"),
            token_encrypted=row.get("token_encrypted"),
            message_count=int(row.get("message_count") or 0),
            created_at=datetime.fromisoformat(str(row["created_at"])),
            revoked_at=_opt_dt(row.get("revoked_at")),
        )


class SnapshotResourceRepository(BaseRepository[SnapshotResource]):
    table = "conversation_snapshot_resources"

    async def list_for_snapshot(self, snapshot_id: str) -> list[SnapshotResource]:
        rows = await self._db.fetch_all(
            "SELECT * FROM conversation_snapshot_resources WHERE snapshot_id = ? "
            "ORDER BY kind, name",
            {"snapshot_id": snapshot_id},
        )
        return [self._row_to_entity(row) for row in rows]

    async def get(self, snapshot_id: str, resource_id: str) -> SnapshotResource | None:
        return await self.find_one(snapshot_id=snapshot_id, id=resource_id)

    async def sum_bytes_for_user(self, user_id: str) -> int:
        """该用户所有未撤销快照的资源总字节，计入其存储配额。"""
        row = await self._db.fetch_one(
            """
            SELECT COALESCE(SUM(r.size_bytes), 0) AS total
            FROM conversation_snapshot_resources r
            JOIN conversation_snapshots s ON s.id = r.snapshot_id
            WHERE s.created_by = ? AND s.revoked_at IS NULL
            """,
            {"created_by": user_id},
        )
        return int(dict(row)["total"]) if row else 0

    def _entity_to_row(self, entity: SnapshotResource) -> dict[str, Any]:
        return {
            "id": entity.id,
            "snapshot_id": entity.snapshot_id,
            "kind": entity.kind.value,
            "name": entity.name,
            "mime_type": entity.mime_type,
            "size_bytes": entity.size_bytes,
            "sha256": entity.sha256,
        }

    def _row_to_entity(self, row: dict[str, Any]) -> SnapshotResource:
        return SnapshotResource(
            id=row["id"],
            snapshot_id=row["snapshot_id"],
            kind=SnapshotResourceKind(row["kind"]),
            name=row["name"],
            mime_type=row["mime_type"],
            size_bytes=int(row.get("size_bytes") or 0),
            sha256=row["sha256"],
        )
