"""SQLite / PostgreSQL persistence for personal assistant Dream."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from core.dream.models import (
    DreamState,
    EvidenceLink,
    InsightCategory,
    InsightState,
    LoopKind,
    LoopStatus,
    OpenLoop,
    PendingInsight,
    SourceRef,
    new_insight_id,
    new_loop_id,
)
from core.providers.storage import DatabaseAdapter


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat()


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    dt = datetime.fromisoformat(str(value))
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _parse_json(raw: Any, fallback: Any) -> Any:
    if raw is None:
        return fallback
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return fallback
    return parsed if isinstance(parsed, type(fallback)) else fallback


class DreamRepository:
    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    async def get_state(self, user_id: str) -> DreamState:
        row = await self._db.fetch_one(
            "SELECT * FROM assistant_dream_state WHERE user_id = ?",
            {"user_id": user_id},
        )
        if row is None:
            return DreamState(user_id=user_id)
        raw_cursors = _parse_json(row.get("project_cursors"), {})
        cursors = {str(k): int(v) for k, v in raw_cursors.items() if isinstance(v, int)}
        return DreamState(
            user_id=str(row["user_id"]),
            last_dream_at=_parse_dt(row.get("last_dream_at")),
            last_activity_at=_parse_dt(row.get("last_activity_at")),
            assistant_cursor_index=int(row.get("assistant_cursor_index", -1)),
            project_cursors=cursors,
            last_insight_at=_parse_dt(row.get("last_insight_at")),
            consecutive_dismissals=int(row.get("consecutive_dismissals", 0)),
            consecutive_failures=int(row.get("consecutive_failures", 0)),
            updated_at=_parse_dt(row.get("updated_at")),
        )

    async def save_state(self, state: DreamState) -> None:
        now = _iso(state.updated_at or _now())
        params = {
            "user_id": state.user_id,
            "last_dream_at": _iso(state.last_dream_at),
            "last_activity_at": _iso(state.last_activity_at),
            "assistant_cursor_index": state.assistant_cursor_index,
            "project_cursors": json.dumps(state.project_cursors, ensure_ascii=False),
            "last_insight_at": _iso(state.last_insight_at),
            "consecutive_dismissals": state.consecutive_dismissals,
            "consecutive_failures": state.consecutive_failures,
            "updated_at": now,
        }
        existing = await self._db.fetch_one(
            "SELECT user_id FROM assistant_dream_state WHERE user_id = ?",
            {"user_id": state.user_id},
        )
        if existing is None:
            await self._db.execute(
                """
                INSERT INTO assistant_dream_state (
                    user_id, last_dream_at, last_activity_at, assistant_cursor_index,
                    project_cursors, last_insight_at, consecutive_dismissals,
                    consecutive_failures, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                params,
            )
            return
        await self._db.execute(
            """
            UPDATE assistant_dream_state
            SET last_dream_at = ?, last_activity_at = ?, assistant_cursor_index = ?,
                project_cursors = ?, last_insight_at = ?, consecutive_dismissals = ?,
                consecutive_failures = ?, updated_at = ?
            WHERE user_id = ?
            """,
            {
                "last_dream_at": params["last_dream_at"],
                "last_activity_at": params["last_activity_at"],
                "assistant_cursor_index": params["assistant_cursor_index"],
                "project_cursors": params["project_cursors"],
                "last_insight_at": params["last_insight_at"],
                "consecutive_dismissals": params["consecutive_dismissals"],
                "consecutive_failures": params["consecutive_failures"],
                "updated_at": params["updated_at"],
                "user_id": params["user_id"],
            },
        )

    async def record_activity(self, user_id: str, *, at: datetime | None = None) -> None:
        """Mark ``user_id`` as having fresh assistant or project activity."""
        stamp = at or _now()
        state = await self.get_state(user_id)
        updated = DreamState(
            user_id=state.user_id,
            last_dream_at=state.last_dream_at,
            last_activity_at=stamp,
            assistant_cursor_index=state.assistant_cursor_index,
            project_cursors=dict(state.project_cursors),
            last_insight_at=state.last_insight_at,
            consecutive_dismissals=state.consecutive_dismissals,
            consecutive_failures=state.consecutive_failures,
            updated_at=stamp,
        )
        await self.save_state(updated)

    async def list_due_user_ids(
        self, *, now: datetime | None = None, cooldown_hours: int = 24, limit: int = 50
    ) -> list[str]:
        """Active users with new activity since their last Dream and past cooldown."""
        ref = now or _now()
        cutoff = _iso(ref - timedelta(hours=max(0, cooldown_hours)))
        rows = await self._db.fetch_all(
            """
            SELECT user_id FROM assistant_dream_state
            WHERE last_activity_at IS NOT NULL
              AND (last_dream_at IS NULL OR last_activity_at > last_dream_at)
              AND (last_dream_at IS NULL OR last_dream_at <= ?)
            ORDER BY last_activity_at ASC
            LIMIT ?
            """,
            {"cutoff": cutoff, "limit": max(1, limit)},
        )
        return [str(row["user_id"]) for row in rows]

    # ------------------------------------------------------------- Open Loops

    async def list_open_loops(
        self,
        user_id: str,
        *,
        status: LoopStatus | None = "open",
        now: datetime | None = None,
    ) -> list[OpenLoop]:
        ref = _iso(now or _now())
        if status is not None:
            rows = await self._db.fetch_all(
                """
                SELECT * FROM assistant_open_loops
                WHERE user_id = ? AND status = ? AND expires_at > ?
                ORDER BY updated_at DESC
                """,
                {"user_id": user_id, "status": status, "now": ref},
            )
        else:
            rows = await self._db.fetch_all(
                """
                SELECT * FROM assistant_open_loops
                WHERE user_id = ? AND expires_at > ?
                ORDER BY updated_at DESC
                """,
                {"user_id": user_id, "now": ref},
            )
        return [self._loop_from_row(row) for row in rows]

    async def get_loop(self, user_id: str, loop_id: str) -> OpenLoop | None:
        row = await self._db.fetch_one(
            "SELECT * FROM assistant_open_loops WHERE id = ? AND user_id = ?",
            {"id": loop_id, "user_id": user_id},
        )
        return self._loop_from_row(row) if row is not None else None

    async def create_open_loop(
        self,
        *,
        user_id: str,
        kind: LoopKind,
        summary: str,
        watch_hint: str,
        source_refs: list[SourceRef],
        ttl_days: int = 14,
        max_open: int = 10,
        now: datetime | None = None,
    ) -> OpenLoop:
        stamp = now or _now()
        loop = OpenLoop(
            id=new_loop_id(),
            user_id=user_id,
            kind=kind,
            summary=summary.strip()[:200],
            watch_hint=watch_hint.strip()[:200],
            source_refs=list(source_refs),
            status="open",
            created_at=stamp,
            updated_at=stamp,
            expires_at=stamp + timedelta(days=max(1, ttl_days)),
        )
        await self._db.execute(
            """
            INSERT INTO assistant_open_loops (
                id, user_id, kind, summary, watch_hint, source_refs,
                status, created_at, updated_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            {
                "id": loop.id,
                "user_id": loop.user_id,
                "kind": loop.kind,
                "summary": loop.summary,
                "watch_hint": loop.watch_hint,
                "source_refs": json.dumps([ref.to_dict() for ref in loop.source_refs]),
                "status": loop.status,
                "created_at": _iso(loop.created_at),
                "updated_at": _iso(loop.updated_at),
                "expires_at": _iso(loop.expires_at),
            },
        )
        # Keep at most ``max_open`` active loops per user (drop oldest overflow).
        active = await self.list_open_loops(user_id, status="open", now=stamp)
        for overflow in active[max(1, max_open) :]:
            await self._db.execute(
                "DELETE FROM assistant_open_loops WHERE id = ? AND user_id = ?",
                {"id": overflow.id, "user_id": user_id},
            )
        return loop

    async def set_loop_status(
        self, user_id: str, loop_id: str, status: LoopStatus, *, now: datetime | None = None
    ) -> bool:
        updated = await self._db.execute(
            """
            UPDATE assistant_open_loops
            SET status = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            {
                "status": status,
                "updated_at": _iso(now or _now()),
                "id": loop_id,
                "user_id": user_id,
            },
        )
        return updated > 0

    # ------------------------------------------------------- Pending Insights

    async def save_insight(
        self,
        *,
        user_id: str,
        category: InsightCategory,
        title: str,
        body: str,
        evidence_links: list[EvidenceLink],
        loop_id: str | None = None,
        ttl_days: int = 7,
        now: datetime | None = None,
        insight_id: str | None = None,
    ) -> PendingInsight:
        stamp = now or _now()
        insight = PendingInsight(
            id=insight_id or new_insight_id(),
            user_id=user_id,
            loop_id=loop_id,
            category=category,
            title=title.strip()[:80],
            body=body.strip()[:1500],
            evidence_links=list(evidence_links),
            state="pending",
            created_at=stamp,
            expires_at=stamp + timedelta(days=max(1, ttl_days)),
            resolved_at=None,
        )
        await self._db.execute(
            """
            INSERT INTO assistant_pending_insights (
                id, user_id, loop_id, category, title, body, evidence_links,
                state, created_at, expires_at, resolved_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            {
                "id": insight.id,
                "user_id": insight.user_id,
                "loop_id": insight.loop_id,
                "category": insight.category,
                "title": insight.title,
                "body": insight.body,
                "evidence_links": json.dumps([item.to_dict() for item in insight.evidence_links]),
                "state": insight.state,
                "created_at": _iso(insight.created_at),
                "expires_at": _iso(insight.expires_at),
                "resolved_at": None,
            },
        )
        return insight

    async def get_latest_pending_insight(
        self, user_id: str, *, now: datetime | None = None
    ) -> PendingInsight | None:
        stamp = now or _now()
        await self.prune_expired(now=stamp, user_id=user_id)
        row = await self._db.fetch_one(
            """
            SELECT * FROM assistant_pending_insights
            WHERE user_id = ? AND state = 'pending' AND expires_at > ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            {"user_id": user_id, "now": _iso(stamp)},
        )
        return self._insight_from_row(row) if row is not None else None

    async def resolve_insight(
        self,
        user_id: str,
        insight_id: str,
        *,
        action: InsightState,
        now: datetime | None = None,
    ) -> PendingInsight | None:
        stamp = now or _now()
        row = await self._db.fetch_one(
            "SELECT * FROM assistant_pending_insights WHERE id = ? AND user_id = ?",
            {"id": insight_id, "user_id": user_id},
        )
        if row is None:
            return None
        current = self._insight_from_row(row)
        if current.state == "pending":
            await self._db.execute(
                """
                UPDATE assistant_pending_insights
                SET state = ?, resolved_at = ?
                WHERE id = ? AND user_id = ?
                """,
                {
                    "state": action,
                    "resolved_at": _iso(stamp),
                    "id": insight_id,
                    "user_id": user_id,
                },
            )
            state = await self.get_state(user_id)
            next_dismissals = state.consecutive_dismissals + 1 if action == "dismissed" else 0
            await self.save_state(
                DreamState(
                    user_id=state.user_id,
                    last_dream_at=state.last_dream_at,
                    last_activity_at=state.last_activity_at,
                    assistant_cursor_index=state.assistant_cursor_index,
                    project_cursors=dict(state.project_cursors),
                    last_insight_at=state.last_insight_at,
                    consecutive_dismissals=next_dismissals,
                    consecutive_failures=state.consecutive_failures,
                    updated_at=stamp,
                )
            )
            if current.loop_id:
                loop_status: LoopStatus = "dismissed" if action == "dismissed" else "resolved"
                await self.set_loop_status(user_id, current.loop_id, loop_status, now=stamp)
        refreshed = await self._db.fetch_one(
            "SELECT * FROM assistant_pending_insights WHERE id = ? AND user_id = ?",
            {"id": insight_id, "user_id": user_id},
        )
        return self._insight_from_row(refreshed) if refreshed is not None else None

    async def prune_expired(
        self, *, now: datetime | None = None, user_id: str | None = None
    ) -> tuple[int, int]:
        """Physically delete expired open loops and mark expired insights (DREAM-2)."""
        ref = _iso(now or _now())
        if user_id is not None:
            loops_deleted = await self._db.execute(
                "DELETE FROM assistant_open_loops WHERE user_id = ? AND expires_at <= ?",
                {"user_id": user_id, "now": ref},
            )
            insights_expired = await self._db.execute(
                """
                UPDATE assistant_pending_insights
                SET state = 'expired', resolved_at = ?
                WHERE user_id = ? AND state = 'pending' AND expires_at <= ?
                """,
                {"resolved_at": ref, "user_id": user_id, "now": ref},
            )
            return loops_deleted, insights_expired
        loops_deleted = await self._db.execute(
            "DELETE FROM assistant_open_loops WHERE expires_at <= ?",
            {"now": ref},
        )
        insights_expired = await self._db.execute(
            """
            UPDATE assistant_pending_insights
            SET state = 'expired', resolved_at = ?
            WHERE state = 'pending' AND expires_at <= ?
            """,
            {"resolved_at": ref, "now": ref},
        )
        return loops_deleted, insights_expired

    async def erase_user_data(self, user_id: str) -> None:
        await self._db.execute(
            "DELETE FROM assistant_pending_insights WHERE user_id = ?", {"user_id": user_id}
        )
        await self._db.execute(
            "DELETE FROM assistant_open_loops WHERE user_id = ?", {"user_id": user_id}
        )
        await self._db.execute(
            "DELETE FROM assistant_dream_state WHERE user_id = ?", {"user_id": user_id}
        )

    def _loop_from_row(self, row: dict[str, Any]) -> OpenLoop:
        refs = [SourceRef.from_dict(item) for item in _parse_json(row.get("source_refs"), [])]
        return OpenLoop(
            id=str(row["id"]),
            user_id=str(row["user_id"]),
            kind=row["kind"],  # type: ignore[arg-type]
            summary=str(row["summary"]),
            watch_hint=str(row["watch_hint"]),
            source_refs=refs,
            status=row["status"],  # type: ignore[arg-type]
            created_at=_parse_dt(row["created_at"]) or _now(),
            updated_at=_parse_dt(row["updated_at"]) or _now(),
            expires_at=_parse_dt(row["expires_at"]) or _now(),
        )

    def _insight_from_row(self, row: dict[str, Any]) -> PendingInsight:
        links = [
            EvidenceLink.from_dict(item) for item in _parse_json(row.get("evidence_links"), [])
        ]
        return PendingInsight(
            id=str(row["id"]),
            user_id=str(row["user_id"]),
            loop_id=str(row["loop_id"]) if row.get("loop_id") else None,
            category=row["category"],  # type: ignore[arg-type]
            title=str(row["title"]),
            body=str(row["body"]),
            evidence_links=links,
            state=row["state"],  # type: ignore[arg-type]
            created_at=_parse_dt(row["created_at"]) or _now(),
            expires_at=_parse_dt(row["expires_at"]) or _now(),
            resolved_at=_parse_dt(row.get("resolved_at")),
        )
