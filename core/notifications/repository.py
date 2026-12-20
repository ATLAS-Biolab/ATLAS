"""Notifications v2 — DB persistence for announcements, reads, inbox, and email queue."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

from core.notifications.models import (
    ACTIONABLE_EVENT_TYPES,
    Announcement,
    AnnouncementStatus,
    EmailDelivery,
    EmailDeliveryStatus,
    EmailStats,
    InboxItem,
)
from core.providers.storage import DatabaseAdapter

_UPDATABLE_ANNOUNCEMENT_COLUMNS = frozenset(
    {
        "title",
        "content",
        "cover_image_url",
        "category",
        "expire_at",
    }
)
_BATCH_CHUNK = 200
_IN_CHUNK = 500


def new_announcement_id() -> str:
    return f"ann_{uuid4().hex[:12]}"


def new_inbox_id() -> str:
    return f"inb_{uuid4().hex[:12]}"


def new_email_delivery_id() -> str:
    return f"eml_{uuid4().hex[:12]}"


def _chunks(items: Sequence[Any], size: int) -> list[Sequence[Any]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


class NotificationRepository:
    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    # ── announcements ─────────────────────────────────────────────────────

    async def create_announcement(self, announcement: Announcement) -> None:
        await self._db.execute(
            """
            INSERT INTO announcements (
                id, title, content, cover_image_url, category,
                status, expire_at, audience_snapshot_count,
                created_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            {
                "id": announcement.id,
                "title": announcement.title,
                "content": announcement.content,
                "cover_image_url": announcement.cover_image_url,
                "category": announcement.category,
                "status": announcement.status,
                "expire_at": announcement.expire_at,
                "snapshot": announcement.audience_snapshot_count,
                "created_by": announcement.created_by,
                "created_at": announcement.created_at,
                "updated_at": announcement.updated_at,
            },
        )

    async def create_announcement_with_emails(
        self, announcement: Announcement, deliveries: Sequence[EmailDelivery] = ()
    ) -> None:
        async with self._db.transaction():
            await self.create_announcement(announcement)
            if deliveries:
                await self.create_email_deliveries(deliveries)

    async def get_announcement(self, announcement_id: str) -> Announcement | None:
        row = await self._db.fetch_one(
            "SELECT * FROM announcements WHERE id = ?", {"id": announcement_id}
        )
        return _to_announcement(row) if row is not None else None

    async def get_announcements_by_ids(self, ids: Sequence[str]) -> dict[str, Announcement]:
        unique = list(dict.fromkeys(ids))
        result: dict[str, Announcement] = {}
        for chunk in _chunks(unique, _IN_CHUNK):
            placeholders = ", ".join("?" for _ in chunk)
            params = {f"id_{i}": val for i, val in enumerate(chunk)}
            rows = await self._db.fetch_all(
                f"SELECT * FROM announcements WHERE id IN ({placeholders})", params
            )
            for row in rows:
                ann = _to_announcement(row)
                result[ann.id] = ann
        return result

    async def update_announcement(self, announcement_id: str, fields: dict[str, Any]) -> None:
        columns = [name for name in fields if name in _UPDATABLE_ANNOUNCEMENT_COLUMNS]
        if not columns:
            return
        assignments = ", ".join(f"{name} = ?" for name in columns)
        params = {name: fields[name] for name in columns}
        params["updated_at"] = fields["updated_at"]
        params["id"] = announcement_id
        await self._db.execute(
            f"UPDATE announcements SET {assignments}, updated_at = ? WHERE id = ?",
            params,
        )

    async def archive_many_announcements(
        self, announcement_ids: Sequence[str], now_iso: str
    ) -> list[str]:
        unique = list(dict.fromkeys(announcement_ids))
        archived: list[str] = []
        async with self._db.transaction():
            for chunk in _chunks(unique, _IN_CHUNK):
                placeholders = ", ".join("?" for _ in chunk)
                params: dict[str, Any] = {
                    "archived": AnnouncementStatus.ARCHIVED.value,
                    "updated_at": now_iso,
                    "published": AnnouncementStatus.PUBLISHED.value,
                }
                params.update({f"id_{i}": nid for i, nid in enumerate(chunk)})
                rows = await self._db.fetch_all(
                    f"UPDATE announcements SET status = ?, updated_at = ? "
                    f"WHERE status = ? AND id IN ({placeholders}) RETURNING id",
                    params,
                )
                target_ids = [str(r["id"]) for r in rows]
                if not target_ids:
                    continue
                await self._skip_unsent_emails(target_ids, reason="announcement_archived")
                archived.extend(target_ids)
        return archived

    async def delete_announcement(self, announcement_id: str) -> bool:
        return (await self.delete_many_announcements([announcement_id])) > 0

    async def delete_many_announcements(self, announcement_ids: Sequence[str]) -> int:
        unique = list(dict.fromkeys(announcement_ids))
        if not unique:
            return 0
        deleted = 0
        async with self._db.transaction():
            for chunk in _chunks(unique, _IN_CHUNK):
                ph = ", ".join("?" for _ in chunk)
                params = {f"id_{i}": nid for i, nid in enumerate(chunk)}
                # announcement_reads / email_deliveries 已声明 ON DELETE CASCADE
                count = await self._db.execute(
                    f"DELETE FROM announcements WHERE id IN ({ph})", params
                )
                deleted += int(count or 0)
        return deleted

    async def list_admin_announcements(
        self, *, status: str | None, limit: int, offset: int
    ) -> tuple[list[Announcement], int]:
        where = "WHERE status = ?" if status else ""
        params: dict[str, Any] = {"status": status} if status else {}
        total_row = await self._db.fetch_one(
            f"SELECT COUNT(*) AS total FROM announcements {where}", params
        )
        total = int(total_row["total"]) if total_row is not None else 0
        if total == 0:
            return [], 0
        rows = await self._db.fetch_all(
            f"SELECT * FROM announcements {where} "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            {**params, "limit": limit, "offset": offset},
        )
        return [_to_announcement(row) for row in rows], total

    async def read_counts_for_announcements(self, ids: Sequence[str]) -> dict[str, int]:
        unique = list(dict.fromkeys(ids))
        counts: dict[str, int] = {}
        for chunk in _chunks(unique, _IN_CHUNK):
            ph = ", ".join("?" for _ in chunk)
            params = {f"id_{i}": nid for i, nid in enumerate(chunk)}
            rows = await self._db.fetch_all(
                "SELECT announcement_id, COUNT(*) AS cnt FROM announcement_reads "
                f"WHERE announcement_id IN ({ph}) AND read_at IS NOT NULL "
                "GROUP BY announcement_id",
                params,
            )
            for row in rows:
                counts[str(row["announcement_id"])] = int(row["cnt"] or 0)
        return counts

    # ── announcement reads ────────────────────────────────────────────────

    async def mark_announcement_read(
        self, announcement_id: str, user_id: str, now_iso: str
    ) -> None:
        await self._db.execute(
            """
            INSERT INTO announcement_reads (announcement_id, user_id, read_at)
            VALUES (?, ?, ?)
            ON CONFLICT(announcement_id, user_id) DO UPDATE SET
                read_at = COALESCE(announcement_reads.read_at, excluded.read_at)
            """,
            {"aid": announcement_id, "uid": user_id, "read_at": now_iso},
        )

    async def get_latest_published_announcement(
        self,
        user_id: str,
        *,
        user_created_at: str | None,
    ) -> tuple[Announcement, bool] | None:
        """取最新 1 条已发布公告及其对当前用户的已读状态（用于单条自动弹窗判定）。"""
        clauses = ["a.status = ?"]
        params: dict[str, Any] = {
            "uid": user_id,
            "status": AnnouncementStatus.PUBLISHED.value,
        }
        if user_created_at is not None:
            clauses.append("a.created_at >= ?")
            params["since"] = user_created_at
        row = await self._db.fetch_one(
            f"""
            SELECT a.*, r.read_at AS _user_read_at
            FROM announcements a
            LEFT JOIN announcement_reads r
              ON r.announcement_id = a.id AND r.user_id = ?
            WHERE {" AND ".join(clauses)}
            ORDER BY a.created_at DESC, a.id DESC
            LIMIT 1
            """,
            params,
        )
        if row is None:
            return None
        return _to_announcement(row), row.get("_user_read_at") is not None

    async def count_announcements(
        self, *, user_id: str, user_created_at: str | None, unread_only: bool
    ) -> int:
        if unread_only:
            clauses = ["a.status = ?", "r.read_at IS NULL"]
            params: dict[str, Any] = {
                "uid": user_id,
                "status": AnnouncementStatus.PUBLISHED.value,
            }
            if user_created_at is not None:
                clauses.append("a.created_at >= ?")
                params["since"] = user_created_at
            sql = (
                "SELECT COUNT(*) AS total FROM announcements a "
                "LEFT JOIN announcement_reads r "
                "  ON r.announcement_id = a.id AND r.user_id = ? "
                f"WHERE {' AND '.join(clauses)}"
            )
        else:
            clauses = ["status = ?"]
            params = {"status": AnnouncementStatus.PUBLISHED.value}
            if user_created_at is not None:
                clauses.append("created_at >= ?")
                params["since"] = user_created_at
            sql = f"SELECT COUNT(*) AS total FROM announcements WHERE {' AND '.join(clauses)}"
        row = await self._db.fetch_one(sql, params)
        return int(row["total"]) if row is not None else 0

    async def mark_all_announcements_read(
        self, user_id: str, *, user_created_at: str | None, now_iso: str
    ) -> None:
        clauses = ["a.status = ?", "r.read_at IS NULL"]
        params: dict[str, Any] = {
            "sel_uid": user_id,
            "read_at": now_iso,
            "join_uid": user_id,
            "status": AnnouncementStatus.PUBLISHED.value,
        }
        if user_created_at is not None:
            clauses.append("a.created_at >= ?")
            params["since"] = user_created_at
        await self._db.execute(
            f"""
            INSERT INTO announcement_reads (announcement_id, user_id, read_at)
            SELECT a.id, ?, ?
            FROM announcements a
            LEFT JOIN announcement_reads r
              ON r.announcement_id = a.id AND r.user_id = ?
            WHERE {" AND ".join(clauses)}
            ON CONFLICT(announcement_id, user_id) DO UPDATE SET
                read_at = COALESCE(announcement_reads.read_at, excluded.read_at)
            """,
            params,
        )

    # ── inbox items ───────────────────────────────────────────────────────

    async def create_inbox_items(self, items: Sequence[InboxItem]) -> None:
        if not items:
            return
        async with self._db.transaction():
            for chunk in _chunks(items, _BATCH_CHUNK):
                tuples_sql = ", ".join("(?, ?, ?, ?, ?, ?)" for _ in chunk)
                params: dict[str, Any] = {}
                for i, item in enumerate(chunk):
                    params[f"id_{i}"] = item.id
                    params[f"uid_{i}"] = item.user_id
                    params[f"evt_{i}"] = item.event_type
                    params[f"data_{i}"] = json.dumps(item.data, ensure_ascii=False)
                    params[f"read_{i}"] = item.read_at
                    params[f"at_{i}"] = item.created_at
                await self._db.execute(
                    f"INSERT INTO inbox_items "
                    f"(id, user_id, event_type, data, read_at, created_at) "
                    f"VALUES {tuples_sql}",
                    params,
                )

    async def get_inbox_item(self, item_id: str, user_id: str) -> InboxItem | None:
        row = await self._db.fetch_one(
            "SELECT * FROM inbox_items WHERE id = ? AND user_id = ?",
            {"id": item_id, "uid": user_id},
        )
        return _to_inbox_item(row) if row is not None else None

    async def get_inbox_items_by_ids(
        self, ids: Sequence[str], user_id: str
    ) -> dict[str, InboxItem]:
        unique = list(dict.fromkeys(ids))
        result: dict[str, InboxItem] = {}
        for chunk in _chunks(unique, _IN_CHUNK):
            ph = ", ".join("?" for _ in chunk)
            params: dict[str, Any] = {"uid": user_id}
            params.update({f"id_{i}": val for i, val in enumerate(chunk)})
            rows = await self._db.fetch_all(
                f"SELECT * FROM inbox_items WHERE user_id = ? AND id IN ({ph})", params
            )
            for row in rows:
                item = _to_inbox_item(row)
                result[item.id] = item
        return result

    async def mark_inbox_read(self, item_id: str, user_id: str, now_iso: str) -> bool:
        count = await self._db.execute(
            "UPDATE inbox_items SET read_at = COALESCE(read_at, ?) WHERE id = ? AND user_id = ?",
            {"read_at": now_iso, "id": item_id, "uid": user_id},
        )
        return int(count or 0) > 0

    async def mark_all_inbox_read(self, user_id: str, now_iso: str) -> int:
        count = await self._db.execute(
            "UPDATE inbox_items SET read_at = ? WHERE user_id = ? AND read_at IS NULL",
            {"read_at": now_iso, "uid": user_id},
        )
        return int(count or 0)

    async def count_inbox(self, user_id: str, *, unread_only: bool) -> int:
        extra = " AND read_at IS NULL" if unread_only else ""
        row = await self._db.fetch_one(
            f"SELECT COUNT(*) AS total FROM inbox_items WHERE user_id = ?{extra}",
            {"uid": user_id},
        )
        return int(row["total"]) if row is not None else 0

    async def get_latest_unread_inbox(self, user_id: str) -> InboxItem | None:
        row = await self._db.fetch_one(
            "SELECT * FROM inbox_items WHERE user_id = ? AND read_at IS NULL "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            {"uid": user_id},
        )
        return _to_inbox_item(row) if row is not None else None

    async def list_unread_inbox_matching(
        self,
        *,
        event_type: str,
        match_key: str,
        match_value: str,
        user_id: str | None = None,
    ) -> list[tuple[str, dict[str, Any]]]:
        if not match_value:
            return []
        encoded = json.dumps(match_value, ensure_ascii=False)[1:-1]
        escaped = encoded.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        clauses = ["event_type = ?"]
        params: dict[str, Any] = {"evt": event_type}
        if user_id is not None:
            clauses.append("user_id = ?")
            params["uid"] = user_id
        clauses.extend(["read_at IS NULL", "data LIKE ? ESCAPE '!'"])
        params["like"] = f"%{escaped}%"
        rows = await self._db.fetch_all(
            f"SELECT id, data FROM inbox_items WHERE {' AND '.join(clauses)}", params
        )
        matched: list[tuple[str, dict[str, Any]]] = []
        for row in rows:
            try:
                parsed = json.loads(row.get("data") or "{}")
            except (TypeError, ValueError):
                continue
            if isinstance(parsed, dict) and str(parsed.get(match_key) or "") == match_value:
                matched.append((str(row["id"]), parsed))
        return matched

    async def mark_unread_inbox_matching(
        self,
        *,
        event_type: str,
        match_key: str,
        match_value: str,
        now_iso: str,
        user_id: str | None = None,
    ) -> int:
        ids = [
            row_id
            for row_id, _ in await self.list_unread_inbox_matching(
                event_type=event_type,
                match_key=match_key,
                match_value=match_value,
                user_id=user_id,
            )
        ]
        if not ids:
            return 0
        updated = 0
        for chunk in _chunks(ids, _IN_CHUNK):
            ph = ", ".join("?" for _ in chunk)
            u_params: dict[str, Any] = {"read_at": now_iso}
            u_params.update({f"id_{i}": val for i, val in enumerate(chunk)})
            count = await self._db.execute(
                f"UPDATE inbox_items SET read_at = ? WHERE id IN ({ph}) AND read_at IS NULL",
                u_params,
            )
            updated += int(count or 0)
        return updated

    # ── unified history ───────────────────────────────────────────────────

    async def list_history_page(
        self,
        user_id: str,
        *,
        user_created_at: str | None,
        tab: str,
        limit: int,
        offset: int,
    ) -> tuple[list[dict[str, Any]], int]:
        if tab == "actionable":
            types = sorted(ACTIONABLE_EVENT_TYPES)
            ph = ", ".join("?" for _ in types)
            params: dict[str, Any] = {"uid": user_id}
            params.update({f"t_{i}": val for i, val in enumerate(types)})
            total_row = await self._db.fetch_one(
                f"SELECT COUNT(*) AS total FROM inbox_items "
                f"WHERE user_id = ? AND read_at IS NULL AND event_type IN ({ph})",
                params,
            )
            total = int(total_row["total"]) if total_row is not None else 0
            if total == 0:
                return [], 0
            rows = await self._db.fetch_all(
                f"SELECT id, 'inbox' AS kind, created_at, read_at FROM inbox_items "
                f"WHERE user_id = ? AND read_at IS NULL AND event_type IN ({ph}) "
                "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                {**params, "limit": limit, "offset": offset},
            )
            return list(rows), total

        unread_only = tab == "unread"
        total = await self.count_announcements(
            user_id=user_id, user_created_at=user_created_at, unread_only=unread_only
        ) + await self.count_inbox(user_id, unread_only=unread_only)
        if total == 0:
            return [], 0

        ann_clauses = ["a.status = ?"]
        params = {"ann_uid": user_id, "status": AnnouncementStatus.PUBLISHED.value}
        if user_created_at is not None:
            ann_clauses.append("a.created_at >= ?")
            params["since"] = user_created_at
        if unread_only:
            ann_clauses.append("r.read_at IS NULL")

        inb_clauses = ["i.user_id = ?"]
        params["inb_uid"] = user_id
        if unread_only:
            inb_clauses.append("i.read_at IS NULL")

        params["limit"] = limit
        params["offset"] = offset
        rows = await self._db.fetch_all(
            f"""
            SELECT a.id AS id, 'announcement' AS kind,
                   a.created_at AS created_at, r.read_at AS read_at
            FROM announcements a
            LEFT JOIN announcement_reads r
              ON r.announcement_id = a.id AND r.user_id = ?
            WHERE {" AND ".join(ann_clauses)}
            UNION ALL
            SELECT i.id AS id, 'inbox' AS kind,
                   i.created_at AS created_at, i.read_at AS read_at
            FROM inbox_items i
            WHERE {" AND ".join(inb_clauses)}
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            params,
        )
        return list(rows), total

    # ── email deliveries ──────────────────────────────────────────────────

    async def create_email_deliveries(self, deliveries: Sequence[EmailDelivery]) -> None:
        if not deliveries:
            return
        async with self._db.transaction():
            for chunk in _chunks(deliveries, _BATCH_CHUNK):
                tuples_sql = ", ".join("(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)" for _ in chunk)
                params: dict[str, Any] = {}
                for i, d in enumerate(chunk):
                    params[f"id_{i}"] = d.id
                    params[f"aid_{i}"] = d.announcement_id
                    params[f"uid_{i}"] = d.user_id
                    params[f"addr_{i}"] = d.address
                    params[f"st_{i}"] = d.status
                    params[f"err_{i}"] = d.error
                    params[f"rc_{i}"] = d.retry_count
                    params[f"lk_{i}"] = d.locked_at
                    params[f"nr_{i}"] = d.next_retry_at
                    params[f"sa_{i}"] = d.sent_at
                    params[f"ca_{i}"] = d.created_at
                await self._db.execute(
                    f"""
                    INSERT INTO email_deliveries (
                        id, announcement_id, user_id, address, status, error,
                        retry_count, locked_at, next_retry_at, sent_at, created_at
                    ) VALUES {tuples_sql}
                    ON CONFLICT(announcement_id, user_id) DO NOTHING
                    """,
                    params,
                )

    async def get_email_delivery(self, announcement_id: str, user_id: str) -> EmailDelivery | None:
        row = await self._db.fetch_one(
            "SELECT * FROM email_deliveries WHERE announcement_id = ? AND user_id = ?",
            {"aid": announcement_id, "uid": user_id},
        )
        return _to_email_delivery(row) if row is not None else None

    async def email_stats_for_announcements(self, ids: Sequence[str]) -> dict[str, EmailStats]:
        unique = list(dict.fromkeys(ids))
        result: dict[str, EmailStats] = {nid: EmailStats() for nid in unique}
        for chunk in _chunks(unique, _IN_CHUNK):
            ph = ", ".join("?" for _ in chunk)
            params = {f"id_{i}": nid for i, nid in enumerate(chunk)}
            rows = await self._db.fetch_all(
                "SELECT announcement_id, status, COUNT(*) AS cnt FROM email_deliveries "
                f"WHERE announcement_id IN ({ph}) GROUP BY announcement_id, status",
                params,
            )
            for row in rows:
                stats = result[str(row["announcement_id"])]
                cnt = int(row["cnt"] or 0)
                st = str(row["status"])
                stats.total += cnt
                if hasattr(stats, st):
                    setattr(stats, st, getattr(stats, st) + cnt)
        return result

    async def list_email_deliveries(
        self,
        announcement_id: str,
        *,
        status: str | None,
        limit: int,
        offset: int,
    ) -> list[EmailDelivery]:
        clauses = ["announcement_id = ?"]
        params: dict[str, Any] = {"aid": announcement_id}
        if status:
            clauses.append("status = ?")
            params["status"] = status
        where = " AND ".join(clauses)
        rows = await self._db.fetch_all(
            f"SELECT * FROM email_deliveries WHERE {where} "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            {**params, "limit": limit, "offset": offset},
        )
        return [_to_email_delivery(row) for row in rows]

    async def reset_failed_email_deliveries(self, announcement_id: str, now_iso: str) -> int:
        count = await self._db.execute(
            """
            UPDATE email_deliveries
            SET status = ?, error = NULL, retry_count = 0, locked_at = NULL, next_retry_at = ?
            WHERE announcement_id = ? AND status = ?
            """,
            {
                "pending": EmailDeliveryStatus.PENDING.value,
                "next_retry": now_iso,
                "aid": announcement_id,
                "failed": EmailDeliveryStatus.FAILED.value,
            },
        )
        return int(count or 0)

    async def _skip_unsent_emails(self, announcement_ids: Sequence[str], *, reason: str) -> None:
        for chunk in _chunks(announcement_ids, _IN_CHUNK):
            ph = ", ".join("?" for _ in chunk)
            params: dict[str, Any] = {
                "skipped": EmailDeliveryStatus.SKIPPED.value,
                "error": reason,
            }
            params.update({f"id_{i}": nid for i, nid in enumerate(chunk)})
            params["pending"] = EmailDeliveryStatus.PENDING.value
            params["failed"] = EmailDeliveryStatus.FAILED.value
            await self._db.execute(
                f"UPDATE email_deliveries SET status = ?, error = ?, locked_at = NULL "
                f"WHERE announcement_id IN ({ph}) AND status IN (?, ?)",
                params,
            )

    async def release_stale_email_locks(
        self, stale_before_iso: str, now_iso: str, *, max_retry: int
    ) -> int:
        count = await self._db.execute(
            """
            UPDATE email_deliveries
            SET status = ?,
                error = COALESCE(error, 'lock_expired'),
                retry_count = retry_count + 1,
                locked_at = NULL,
                next_retry_at = CASE WHEN retry_count + 1 < ? THEN ? ELSE NULL END
            WHERE status = ? AND (locked_at IS NULL OR locked_at <= ?)
            """,
            {
                "failed": EmailDeliveryStatus.FAILED.value,
                "max_retry": max_retry,
                "next_retry": now_iso,
                "sending": EmailDeliveryStatus.SENDING.value,
                "stale": stale_before_iso,
            },
        )
        return int(count or 0)

    async def claim_email_deliveries(
        self,
        *,
        now_iso: str,
        stale_before_iso: str,
        max_retry: int,
        limit: int,
        announcement_id: str | None = None,
    ) -> list[EmailDelivery]:
        clauses = [
            "d.status IN (?, ?)",
            "d.retry_count < ?",
            "d.locked_at IS NULL",
            "(d.next_retry_at IS NULL OR d.next_retry_at <= ?)",
            "a.status = ?",
        ]
        params: dict[str, Any] = {
            "pending": EmailDeliveryStatus.PENDING.value,
            "failed": EmailDeliveryStatus.FAILED.value,
            "max_retry": max_retry,
            "now1": now_iso,
            "published": AnnouncementStatus.PUBLISHED.value,
        }
        if announcement_id is not None:
            clauses.append("d.announcement_id = ?")
            params["aid"] = announcement_id
        params["limit"] = limit
        claimed: list[EmailDelivery] = []
        async with self._db.transaction():
            await self.release_stale_email_locks(stale_before_iso, now_iso, max_retry=max_retry)
            rows = await self._db.fetch_all(
                f"""
                SELECT d.id FROM email_deliveries d
                JOIN announcements a ON a.id = d.announcement_id
                WHERE {" AND ".join(clauses)}
                ORDER BY d.created_at ASC, d.id ASC
                LIMIT ?
                """,
                params,
            )
            candidate_ids = [str(row["id"]) for row in rows]
            for chunk in _chunks(candidate_ids, _IN_CHUNK):
                ph = ", ".join("?" for _ in chunk)
                u_params: dict[str, Any] = {
                    "sending": EmailDeliveryStatus.SENDING.value,
                    "locked_at": now_iso,
                }
                u_params.update({f"id_{i}": did for i, did in enumerate(chunk)})
                u_params["pending"] = EmailDeliveryStatus.PENDING.value
                u_params["failed"] = EmailDeliveryStatus.FAILED.value
                u_params["max_retry"] = max_retry
                u_params["now"] = now_iso
                updated_rows = await self._db.fetch_all(
                    f"""
                    UPDATE email_deliveries
                    SET status = ?, locked_at = ?
                    WHERE id IN ({ph})
                      AND status IN (?, ?)
                      AND locked_at IS NULL
                      AND retry_count < ?
                      AND (next_retry_at IS NULL OR next_retry_at <= ?)
                    RETURNING *
                    """,
                    u_params,
                )
                by_id = {str(r["id"]): _to_email_delivery(r) for r in updated_rows}
                claimed.extend(by_id[did] for did in chunk if did in by_id)
        return claimed

    async def skip_claimed_email_deliveries(
        self, deliveries: Sequence[EmailDelivery], *, reason: str
    ) -> int:
        if not deliveries:
            return 0
        by_lock: dict[str, list[str]] = {}
        for item in deliveries:
            by_lock.setdefault(item.locked_at or "", []).append(item.id)
        skipped = 0
        for locked_at, ids in by_lock.items():
            for chunk in _chunks(ids, _IN_CHUNK):
                ph = ", ".join("?" for _ in chunk)
                params: dict[str, Any] = {
                    "skipped": EmailDeliveryStatus.SKIPPED.value,
                    "error": reason,
                    "sending": EmailDeliveryStatus.SENDING.value,
                    "locked_at": locked_at,
                }
                params.update({f"id_{i}": did for i, did in enumerate(chunk)})
                count = await self._db.execute(
                    "UPDATE email_deliveries "
                    "SET status = ?, error = ?, locked_at = NULL, "
                    "next_retry_at = NULL, sent_at = NULL "
                    f"WHERE status = ? AND locked_at = ? AND id IN ({ph})",
                    params,
                )
                skipped += int(count or 0)
        return skipped

    async def complete_email_delivery(
        self,
        delivery_id: str,
        *,
        expected_locked_at: str,
        status: str,
        error: str | None,
        retry_count: int,
        next_retry_at: str | None,
        sent_at: str | None,
    ) -> bool:
        count = await self._db.execute(
            """
            UPDATE email_deliveries
            SET status = ?, error = ?, retry_count = ?, locked_at = NULL,
                next_retry_at = ?, sent_at = ?
            WHERE id = ? AND status = ? AND locked_at = ?
            """,
            {
                "status": status,
                "error": error,
                "retry_count": retry_count,
                "next_retry_at": next_retry_at,
                "sent_at": sent_at,
                "id": delivery_id,
                "sending": EmailDeliveryStatus.SENDING.value,
                "expected_locked_at": expected_locked_at,
            },
        )
        return int(count or 0) == 1


def _to_announcement(row: dict[str, Any]) -> Announcement:
    return Announcement(
        id=str(row["id"]),
        title=str(row["title"]),
        content=str(row["content"]),
        cover_image_url=row.get("cover_image_url"),
        category=str(row["category"]),
        status=str(row["status"]),
        expire_at=row.get("expire_at"),
        audience_snapshot_count=int(row.get("audience_snapshot_count") or 0),
        created_by=str(row["created_by"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _to_inbox_item(row: dict[str, Any]) -> InboxItem:
    try:
        parsed = json.loads(row.get("data") or "{}")
    except (TypeError, ValueError):
        parsed = {}
    return InboxItem(
        id=str(row["id"]),
        user_id=str(row["user_id"]),
        event_type=str(row["event_type"]),
        data=parsed if isinstance(parsed, dict) else {},
        read_at=row.get("read_at"),
        created_at=str(row["created_at"]),
    )


def _to_email_delivery(row: dict[str, Any]) -> EmailDelivery:
    return EmailDelivery(
        id=str(row["id"]),
        announcement_id=str(row["announcement_id"]),
        user_id=str(row["user_id"]),
        address=str(row["address"]),
        status=str(row["status"]),
        error=row.get("error"),
        retry_count=int(row.get("retry_count") or 0),
        locked_at=row.get("locked_at"),
        next_retry_at=row.get("next_retry_at"),
        sent_at=row.get("sent_at"),
        created_at=str(row["created_at"]),
    )
