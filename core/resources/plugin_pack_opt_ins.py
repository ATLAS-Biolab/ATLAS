"""Per-user opt-in for official MCP skill packs.

Absence of a row means the pack is off for that user. Platform
``resource_bindings.enabled`` still gates whether a pack is *available*;
this store records that the user asked to use it and, for ``auth.scope=user``
packs, the personal ``credentials_ref``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from core.providers.storage import DatabaseAdapter

_TABLE = "user_plugin_pack_opt_ins"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _as_bool(raw: object) -> bool:
    return bool(raw) if isinstance(raw, bool) else bool(int(raw or 0))


@dataclass(frozen=True)
class PluginPackOptIn:
    user_id: str
    pack_id: str
    enabled: bool
    credentials_ref: str | None = None


class PluginPackOptInStore:
    """Persist ``(user_id, pack_id) → enabled + credentials_ref``."""

    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    async def enabled_pack_ids(self, user_id: str) -> set[str]:
        rows = await self._db.fetch_all(
            f"SELECT pack_id FROM {_TABLE} WHERE user_id = ? AND enabled = 1",
            {"user_id": user_id},
        )
        return {str(row["pack_id"]) for row in rows}

    async def list_for_user(self, user_id: str) -> list[PluginPackOptIn]:
        rows = await self._db.fetch_all(
            f"SELECT user_id, pack_id, enabled, credentials_ref FROM {_TABLE} WHERE user_id = ?",
            {"user_id": user_id},
        )
        return [_from_row(row) for row in rows]

    async def get(self, user_id: str, pack_id: str) -> PluginPackOptIn | None:
        row = await self._db.fetch_one(
            f"SELECT user_id, pack_id, enabled, credentials_ref FROM {_TABLE} "
            "WHERE user_id = ? AND pack_id = ?",
            {"user_id": user_id, "pack_id": pack_id},
        )
        return None if row is None else _from_row(row)

    async def is_enabled(self, user_id: str, pack_id: str) -> bool:
        record = await self.get(user_id, pack_id)
        return bool(record and record.enabled)

    async def set_enabled(self, user_id: str, pack_id: str, enabled: bool) -> None:
        now = _now()
        flag = 1 if enabled else 0
        await self._db.execute(
            f"INSERT INTO {_TABLE} (user_id, pack_id, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, pack_id) DO UPDATE SET "
            "enabled = excluded.enabled, updated_at = excluded.updated_at",
            {
                "user_id": user_id,
                "pack_id": pack_id,
                "enabled": flag,
                "created_at": now,
                "updated_at": now,
            },
        )

    async def set_credentials_ref(
        self, user_id: str, pack_id: str, credentials_ref: str | None
    ) -> None:
        now = _now()
        await self._db.execute(
            f"INSERT INTO {_TABLE} (user_id, pack_id, enabled, credentials_ref, "
            "created_at, updated_at) VALUES (?, ?, 0, ?, ?, ?) "
            "ON CONFLICT(user_id, pack_id) DO UPDATE SET "
            "credentials_ref = excluded.credentials_ref, updated_at = excluded.updated_at",
            {
                "user_id": user_id,
                "pack_id": pack_id,
                "credentials_ref": credentials_ref,
                "created_at": now,
                "updated_at": now,
            },
        )


def _from_row(row: dict[str, object]) -> PluginPackOptIn:
    ref = row.get("credentials_ref")
    return PluginPackOptIn(
        user_id=str(row["user_id"]),
        pack_id=str(row["pack_id"]),
        enabled=_as_bool(row["enabled"]),
        credentials_ref=str(ref) if ref else None,
    )
