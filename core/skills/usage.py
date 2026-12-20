"""Skill usage statistics repository.

Tracks per-user runtime metrics for skills: use_count, success_count,
last_used_at, keyed by ``(user_id, skill_id)``. The skill content remains in
SKILL.md files (single source of truth).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from core.providers.storage import DatabaseAdapter


@dataclass(frozen=True)
class SkillUsage:
    """Runtime usage statistics for a skill, scoped to a single user."""

    skill_id: str
    user_id: str
    use_count: int
    success_count: int
    last_used_at: str | None
    created_at: str
    updated_at: str

    @property
    def success_rate(self) -> float:
        """Success rate as a fraction (0.0-1.0)."""
        if self.use_count == 0:
            return 0.0
        return self.success_count / self.use_count


class SkillUsageRepository:
    """Repository for per-user skill usage statistics."""

    def __init__(self, adapter: DatabaseAdapter) -> None:
        self._db = adapter

    async def get(self, skill_id: str, user_id: str) -> SkillUsage | None:
        """Get usage statistics for a skill for a specific user."""
        row = await self._db.fetch_one(
            "SELECT * FROM skill_usage WHERE skill_id = ? AND user_id = ?",
            {"skill_id": skill_id, "user_id": user_id},
        )
        return self._row_to_usage(row) if row else None

    async def record_use(self, skill_id: str, user_id: str, *, success: bool = True) -> SkillUsage:
        """Record a skill usage event atomically.

        Uses an UPSERT so concurrent recordings never lose increments (the prior
        read-then-write path dropped counts under concurrency).
        """
        now = datetime.now(UTC).isoformat()
        await self._db.execute(
            """
            INSERT INTO skill_usage
                (skill_id, user_id, use_count, success_count,
                 last_used_at, created_at, updated_at)
            VALUES (?, ?, 1, ?, ?, ?, ?)
            ON CONFLICT(user_id, skill_id) DO UPDATE SET
                use_count = skill_usage.use_count + 1,
                success_count = skill_usage.success_count + excluded.success_count,
                last_used_at = excluded.last_used_at,
                updated_at = excluded.updated_at
            """,
            {
                "skill_id": skill_id,
                "user_id": user_id,
                "success_count": 1 if success else 0,
                "last_used_at": now,
                "created_at": now,
                "updated_at": now,
            },
        )
        return await self.get(skill_id, user_id) or SkillUsage(  # pragma: no cover
            skill_id=skill_id,
            user_id=user_id,
            use_count=1,
            success_count=1 if success else 0,
            last_used_at=now,
            created_at=now,
            updated_at=now,
        )

    async def list_for_user(self, user_id: str) -> list[SkillUsage]:
        """All usage rows for a user (used to annotate their skill catalog)."""
        rows = await self._db.fetch_all(
            "SELECT * FROM skill_usage WHERE user_id = ? ORDER BY use_count DESC",
            {"user_id": user_id},
        )
        return [usage for row in rows if (usage := self._row_to_usage(row)) is not None]

    async def list_top(self, user_id: str, *, limit: int = 10) -> list[SkillUsage]:
        """List a user's skills by usage count (descending)."""
        rows = await self._db.fetch_all(
            "SELECT * FROM skill_usage WHERE user_id = ? ORDER BY use_count DESC LIMIT ?",
            {"user_id": user_id, "limit": limit},
        )
        return [usage for row in rows if (usage := self._row_to_usage(row)) is not None]

    async def delete(self, skill_id: str, user_id: str) -> None:
        """Delete usage statistics for a skill for a specific user."""
        await self._db.execute(
            "DELETE FROM skill_usage WHERE skill_id = ? AND user_id = ?",
            {"skill_id": skill_id, "user_id": user_id},
        )

    def _row_to_usage(self, row: dict) -> SkillUsage | None:
        """Convert a database row to SkillUsage."""
        if not row:
            return None
        return SkillUsage(
            skill_id=str(row["skill_id"]),
            user_id=str(row["user_id"]),
            use_count=int(row["use_count"]),
            success_count=int(row["success_count"]),
            last_used_at=row.get("last_used_at"),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )
