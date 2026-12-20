"""Transactional stars for community Skill listings."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from core.providers.storage import DatabaseAdapter


class CommunityEngagementError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now(UTC).isoformat()


class CommunityEngagementRepository:
    """Unique Star rows and listing counters share one DB transaction."""

    def __init__(self, adapter: DatabaseAdapter) -> None:
        self._db = adapter

    async def has_star(self, skill_id: str, user_id: str) -> bool:
        row = await self._db.fetch_one(
            """
            SELECT 1 AS ok FROM community_skill_stars
            WHERE skill_id = ? AND user_id = ?
            """,
            {"skill_id": skill_id, "user_id": user_id},
        )
        return row is not None

    async def list_starred_ids(self, user_id: str, skill_ids: Sequence[str]) -> set[str]:
        ids = [sid for sid in dict.fromkeys(skill_ids) if sid]
        if not ids:
            return set()
        placeholders = ", ".join("?" for _ in ids)
        params: dict[str, object] = {"user_id": user_id}
        for idx, sid in enumerate(ids):
            params[f"id_{idx}"] = sid
        rows = await self._db.fetch_all(
            f"""
            SELECT skill_id FROM community_skill_stars
            WHERE user_id = ? AND skill_id IN ({placeholders})
            """,
            params,
        )
        return {str(row["skill_id"]) for row in rows}

    async def put_star(self, skill_id: str, user_id: str) -> tuple[bool, int]:
        now = _now()
        dialect = self._db.dialect().name
        insert = (
            """
            INSERT IGNORE INTO community_skill_stars (skill_id, user_id, created_at)
            VALUES (?, ?, ?)
            """
            if dialect == "mysql"
            else """
            INSERT INTO community_skill_stars (skill_id, user_id, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(skill_id, user_id) DO NOTHING
            """
        )
        async with self._db.transaction():
            listing = await self._db.fetch_one(
                """
                SELECT publisher_user_id, star_count
                FROM community_skills
                WHERE skill_id = ? AND COALESCE(status, 'published') = 'published'
                """,
                {"skill_id": skill_id},
            )
            if listing is None:
                raise CommunityEngagementError("not_found", "社区技能不存在")
            if str(listing["publisher_user_id"]) == user_id:
                raise CommunityEngagementError("cannot_star_own", "不能收藏自己发布的社区技能")
            inserted = await self._db.execute(
                insert,
                {"skill_id": skill_id, "user_id": user_id, "created_at": now},
            )
            if int(inserted or 0) == 1:
                changed = await self._db.execute(
                    """
                    UPDATE community_skills
                    SET star_count = star_count + 1
                    WHERE skill_id = ? AND COALESCE(status, 'published') = 'published'
                    """,
                    {"skill_id": skill_id},
                )
                if int(changed or 0) != 1:
                    await self._db.execute(
                        """
                        DELETE FROM community_skill_stars
                        WHERE skill_id = ? AND user_id = ?
                        """,
                        {"skill_id": skill_id, "user_id": user_id},
                    )
                    raise CommunityEngagementError("not_found", "社区技能不存在")
            current = await self._db.fetch_one(
                "SELECT star_count FROM community_skills WHERE skill_id = ?",
                {"skill_id": skill_id},
            )
        return True, int((current or {}).get("star_count") or 0)

    async def delete_star(self, skill_id: str, user_id: str) -> tuple[bool, int]:
        async with self._db.transaction():
            listing = await self._db.fetch_one(
                """
                SELECT star_count FROM community_skills
                WHERE skill_id = ? AND COALESCE(status, 'published') = 'published'
                """,
                {"skill_id": skill_id},
            )
            if listing is None:
                raise CommunityEngagementError("not_found", "社区技能不存在")
            deleted = await self._db.execute(
                """
                DELETE FROM community_skill_stars
                WHERE skill_id = ? AND user_id = ?
                """,
                {"skill_id": skill_id, "user_id": user_id},
            )
            if int(deleted or 0) == 1:
                await self._db.execute(
                    """
                    UPDATE community_skills
                    SET star_count = CASE
                        WHEN star_count > 0 THEN star_count - 1 ELSE 0 END
                    WHERE skill_id = ?
                    """,
                    {"skill_id": skill_id},
                )
            current = await self._db.fetch_one(
                "SELECT star_count FROM community_skills WHERE skill_id = ?",
                {"skill_id": skill_id},
            )
        return False, int((current or {}).get("star_count") or 0)
