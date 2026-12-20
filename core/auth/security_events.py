"""Minimal account audit: no credentials, request bodies or arbitrary profile values."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from core.providers.storage import DatabaseAdapter


class SecurityEvents:
    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    async def record(
        self,
        action: str,
        *,
        actor_id: str | None = None,
        target_id: str | None = None,
        outcome: str = "success",
        reason: str = "",
    ) -> None:
        await self._db.execute(
            (
                "INSERT INTO auth_security_events (id, actor_id, target_id, action, "
                "outcome, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
            ),
            {
                "id": uuid4().hex,
                "actor": actor_id,
                "target": target_id,
                "action": action,
                "outcome": outcome,
                "reason": reason[:500],
                "at": datetime.now(UTC).isoformat(),
            },
        )

    async def list_for_user(self, user_id: str, limit: int = 100) -> list[dict]:
        return await self._db.fetch_all(
            (
                "SELECT actor_id, target_id, action, outcome, reason, created_at FROM"
                " auth_security_events WHERE target_id = ? ORDER BY created_at DESC "
                "LIMIT ?"
            ),
            {"id": user_id, "limit": min(100, max(1, limit))},
        )

    async def page_for_user(
        self,
        user_id: str,
        *,
        page: int = 1,
        page_size: int = 20,
        action: str | None = None,
        outcome: str | None = None,
    ) -> dict:
        where, params = "e.target_id = ?", {"user": user_id}
        for field, value in (("action", action), ("outcome", outcome)):
            if value:
                where += f" AND e.{field} = ?"
                params[field] = value
        count = await self._db.fetch_one(
            f"SELECT COUNT(*) AS total FROM auth_security_events e WHERE {where}", params
        )
        rows = await self._db.fetch_all(
            "SELECT e.id, e.actor_id, e.target_id, e.action, e.outcome, e.reason, e.created_at, "
            "u.username AS actor_username, u.nickname AS actor_nickname "
            f"FROM auth_security_events e LEFT JOIN users u ON u.id = e.actor_id "
            f"WHERE {where} ORDER BY e.created_at DESC, e.id DESC "
            "LIMIT ? OFFSET ?",
            {**params, "limit": page_size, "offset": (page - 1) * page_size},
        )
        return {"items": rows, "total": int(count["total"]), "page": page, "page_size": page_size}
