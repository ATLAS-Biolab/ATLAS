"""Stars and unique copy rows for public platform Skills."""

from __future__ import annotations

import asyncio
import weakref
from datetime import UTC, datetime

from core.providers.storage import DatabaseAdapter
from core.skills.versioning import iter_platform_forks


class PlatformEngagementError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now(UTC).isoformat()


class PlatformEngagementRepository:
    """Unique Star / fork rows; counts are aggregated, not denormalized."""

    def __init__(self, adapter: DatabaseAdapter) -> None:
        self._db = adapter
        self._forks_synced = False
        self._forks_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )

    def _upsert_sql(self, table: str) -> str:
        dialect = self._db.dialect().name
        if dialect == "mysql":
            return f"""
            INSERT IGNORE INTO {table} (skill_id, user_id, created_at)
            VALUES (?, ?, ?)
            """
        return f"""
        INSERT INTO {table} (skill_id, user_id, created_at)
        VALUES (?, ?, ?)
        ON CONFLICT(skill_id, user_id) DO NOTHING
        """

    async def has_star(self, skill_id: str, user_id: str) -> bool:
        row = await self._db.fetch_one(
            """
            SELECT 1 AS ok FROM platform_skill_stars
            WHERE skill_id = ? AND user_id = ?
            """,
            {"skill_id": skill_id, "user_id": user_id},
        )
        return row is not None

    async def starred_ids(self, user_id: str) -> set[str]:
        rows = await self._db.fetch_all(
            "SELECT skill_id FROM platform_skill_stars WHERE user_id = ?",
            {"user_id": user_id},
        )
        return {str(row["skill_id"]) for row in rows}

    async def list_star_counts(self) -> dict[str, int]:
        rows = await self._db.fetch_all(
            """
            SELECT skill_id, COUNT(*) AS n
            FROM platform_skill_stars
            GROUP BY skill_id
            """
        )
        return {str(row["skill_id"]): int(row.get("n") or 0) for row in rows}

    async def star_count(self, skill_id: str) -> int:
        row = await self._db.fetch_one(
            "SELECT COUNT(*) AS n FROM platform_skill_stars WHERE skill_id = ?",
            {"skill_id": skill_id},
        )
        return int((row or {}).get("n") or 0)

    async def put_star(self, skill_id: str, user_id: str) -> tuple[bool, int]:
        async with self._db.transaction():
            await self._db.execute(
                self._upsert_sql("platform_skill_stars"),
                {"skill_id": skill_id, "user_id": user_id, "created_at": _now()},
            )
            count = await self.star_count(skill_id)
        return True, count

    async def delete_star(self, skill_id: str, user_id: str) -> tuple[bool, int]:
        async with self._db.transaction():
            await self._db.execute(
                """
                DELETE FROM platform_skill_stars
                WHERE skill_id = ? AND user_id = ?
                """,
                {"skill_id": skill_id, "user_id": user_id},
            )
            count = await self.star_count(skill_id)
        return False, count

    async def list_copy_counts(self) -> dict[str, int]:
        rows = await self._db.fetch_all(
            """
            SELECT skill_id, COUNT(*) AS n
            FROM platform_skill_forks
            GROUP BY skill_id
            """
        )
        return {str(row["skill_id"]): int(row.get("n") or 0) for row in rows}

    async def copy_count(self, skill_id: str) -> int:
        row = await self._db.fetch_one(
            "SELECT COUNT(*) AS n FROM platform_skill_forks WHERE skill_id = ?",
            {"skill_id": skill_id},
        )
        return int((row or {}).get("n") or 0)

    async def record_fork(self, skill_id: str, user_id: str) -> bool:
        inserted = await self._db.execute(
            self._upsert_sql("platform_skill_forks"),
            {"skill_id": skill_id, "user_id": user_id, "created_at": _now()},
        )
        return int(inserted or 0) == 1

    async def import_forks(self, pairs: list[tuple[str, str]]) -> None:
        if not pairs:
            return
        sql = self._upsert_sql("platform_skill_forks")
        now = _now()
        async with self._db.transaction():
            for skill_id, user_id in pairs:
                await self._db.execute(
                    sql,
                    {"skill_id": skill_id, "user_id": user_id, "created_at": now},
                )

    async def ensure_forks_synced(self, storage_root: str) -> None:
        if self._forks_synced:
            return
        loop = asyncio.get_running_loop()
        lock = self._forks_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._forks_locks[loop] = lock
        async with lock:
            if self._forks_synced:
                return
            forks = await asyncio.to_thread(iter_platform_forks, storage_root)
            await self.import_forks(forks)
            self._forks_synced = True
