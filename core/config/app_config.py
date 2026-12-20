"""Platform app_config persistence."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from core.providers.storage import DatabaseAdapter

logger = logging.getLogger(__name__)

MISSING: Any = object()
CORRUPT: Any = object()


def _decode_row(key: str, raw: Any) -> Any:
    """Decode one ``value_json`` cell without leaking raw content or crashing callers."""
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        logger.warning("corrupt JSON in app_config for key %s", key)
        return CORRUPT
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        logger.warning("corrupt JSON in app_config for key %s", key)
        return CORRUPT


class AppConfigRepository:
    table = "app_config"

    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        async with self._db.transaction():
            yield

    async def get_entry(self, key: str) -> tuple[bool, Any]:
        """Return ``(exists, value)`` keeping explicit ``null`` distinct from absent or corrupt."""
        row = await self._db.fetch_one(
            f"SELECT value_json FROM {self.table} WHERE key = ?",
            {"key": key},
        )
        if row is None:
            return False, None
        return True, _decode_row(key, row.get("value_json"))

    async def get(self, key: str) -> Any | None:
        exists, value = await self.get_entry(key)
        if not exists or value is CORRUPT:
            return None
        return value

    async def get_entries(self, keys: Collection[str]) -> dict[str, Any]:
        """Fetch multiple keys in one query so grouped reads observe one consistent snapshot."""
        unique = list(dict.fromkeys(str(key) for key in keys if key))
        if not unique:
            return {}
        placeholders = ", ".join("?" for _ in unique)
        params = {f"k_{i}": key for i, key in enumerate(unique)}
        rows = await self._db.fetch_all(
            f"SELECT key, value_json FROM {self.table} WHERE key IN ({placeholders})",  # noqa: S608
            params,
        )
        return {
            str(row["key"]): _decode_row(str(row["key"]), row.get("value_json")) for row in rows
        }

    async def list_entries(self) -> dict[str, Any]:
        """Return all rows keyed by name; malformed JSON values map to ``CORRUPT``."""
        rows = await self._db.fetch_all(
            f"SELECT key, value_json FROM {self.table} ORDER BY key ASC"
        )
        return {
            str(row["key"]): _decode_row(str(row["key"]), row.get("value_json")) for row in rows
        }

    async def list_all(self) -> dict[str, Any]:
        entries = await self.list_entries()
        return {key: value for key, value in entries.items() if value is not CORRUPT}

    async def upsert(self, key: str, value: Any) -> None:
        await self._upsert_one(key, value, datetime.now(UTC).isoformat())

    async def delete(self, key: str) -> None:
        await self._db.execute(
            f"DELETE FROM {self.table} WHERE key = ?",
            {"key": key},
        )

    async def apply_changes(
        self,
        *,
        upserts: Mapping[str, Any] = (),  # type: ignore[assignment]
        deletes: Sequence[str] = (),
    ) -> None:
        """Atomically persist upserts and deletes in a single DB transaction."""
        upsert_items = list(dict(upserts).items()) if upserts else []
        delete_keys = list(deletes)
        if not upsert_items and not delete_keys:
            return
        now = datetime.now(UTC).isoformat()
        async with self._db.transaction():
            for key in delete_keys:
                await self._db.execute(
                    f"DELETE FROM {self.table} WHERE key = ?",
                    {"key": key},
                )
            for key, value in upsert_items:
                await self._upsert_one(key, value, now)

    async def _upsert_one(self, key: str, value: Any, now: str) -> None:
        payload = json.dumps(value)
        await self._db.execute(
            f"""
            INSERT INTO {self.table} (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            {"key": key, "value_json": payload, "updated_at": now},
        )
