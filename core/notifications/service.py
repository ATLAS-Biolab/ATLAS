"""Platform announcements, user inbox, and email delivery use cases."""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from core.auth.repository import UserRepository
from core.notifications.models import (
    EVENT_PROJECT_JOIN_REQUESTED,
    VALID_HISTORY_TABS,
    Announcement,
    AnnouncementStatus,
    Category,
    EmailDelivery,
    EmailDeliveryStatus,
    EmailStats,
    HistoryEntry,
    InboxItem,
    NotificationSummary,
    normalize_utc_iso,
    validate_image_url,
    validate_title,
)
from core.notifications.repository import (
    NotificationRepository,
    new_announcement_id,
    new_email_delivery_id,
    new_inbox_id,
)
from core.providers.email import EmailMessage, EmailProvider
from core.providers.email_template import (
    brand_header_html,
    load_brand_logo,
    render_brand_card,
)

logger = logging.getLogger(__name__)

_EMAIL_SEND_CONCURRENCY = 10
_EMAIL_MAX_RETRY = 3
_EMAIL_LOCK_TTL = timedelta(minutes=10)
_EMAIL_RETRY_BACKOFF = (timedelta(minutes=2), timedelta(minutes=10), timedelta(minutes=30))
_SEND_BATCH_LIMIT = 500
_POPUP_DEFAULT_WINDOW = timedelta(days=30)
_NON_NULLABLE_ANNOUNCEMENT_FIELDS = ("title", "content", "category")


def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _utc_now_iso(now: datetime | None = None) -> str:
    return _utc_now(now).isoformat(timespec="microseconds")


def _is_http_url(url: str | None) -> bool:
    return bool(url and url.startswith(("http://", "https://")))


def _is_fk_error(exc: Exception) -> bool:
    return str(getattr(exc, "sqlstate", "") or "") == "23503" or "foreign key" in str(exc).lower()


def _render_email_text(announcement: Announcement) -> str:
    return announcement.content


def _render_email_html(announcement: Announcement, *, has_logo: bool) -> str:
    title = html.escape(announcement.title)
    content = html.escape(announcement.content).replace("\n", "<br/>")
    image_row = ""
    if _is_http_url(announcement.cover_image_url) and announcement.cover_image_url is not None:
        src = html.escape(announcement.cover_image_url, quote=True)
        image_row = (
            '<tr><td style="padding:0 36px 28px 36px;">'
            f'<img src="{src}" alt="" style="display:block;max-width:100%;'
            'height:auto;border-radius:8px;border:1px solid #e5e7eb;" />'
            "</td></tr>"
        )
    body = (
        '<tr><td style="padding:28px 36px 0 36px;font-size:17px;font-weight:600;'
        f'line-height:1.6;color:#111827;">{title}</td></tr>'
        '<tr><td style="padding:16px 36px 24px 36px;font-size:14px;line-height:1.9;'
        f'color:#374151;">{content}</td></tr>'
        f"{image_row}"
    )
    return render_brand_card(
        header=brand_header_html(has_logo=has_logo),
        body=body,
        footer="本邮件由系统自动发送，请勿直接回复。",
    )


class NotificationService:
    """Platform announcements, per-user inbox items, and queued email delivery."""

    def __init__(
        self,
        repo: NotificationRepository,
        users: UserRepository,
        email_provider: EmailProvider | None = None,
    ) -> None:
        self._repo = repo
        self._users = users
        self._email_provider = email_provider

    async def _email_is_configured(self) -> bool:
        provider = self._email_provider
        return bool(provider is not None and await provider.is_configured())

    # ── admin announcements ───────────────────────────────────────────────

    async def publish_announcement(
        self,
        *,
        title: str,
        content: str,
        created_by: str,
        category: str = Category.ANNOUNCEMENT.value,
        cover_image_url: str | None = None,
        expire_at: datetime | str | None = None,
        send_email: bool = False,
        now: datetime | None = None,
    ) -> tuple[Announcement, EmailStats]:
        now_iso = _utc_now_iso(now)
        clean_title = validate_title(title)
        if not content.strip():
            raise ValueError("content required")
        clean_cover = validate_image_url(cover_image_url)
        clean_expire = normalize_utc_iso(expire_at)
        if clean_expire is not None and clean_expire <= now_iso:
            raise ValueError("expire_at must be in the future")
        snapshot_count = await self._users.count_non_guest()
        announcement = Announcement(
            id=new_announcement_id(),
            title=clean_title,
            content=content,
            cover_image_url=clean_cover,
            category=category,
            status=AnnouncementStatus.PUBLISHED.value,
            expire_at=clean_expire,
            audience_snapshot_count=snapshot_count,
            created_by=created_by,
            created_at=now_iso,
            updated_at=now_iso,
        )
        deliveries: list[EmailDelivery] = []
        email_stats = EmailStats()
        if send_email and self._email_provider is not None:
            deliveries, email_stats = await self._build_email_deliveries(announcement.id, now_iso)
        await self._repo.create_announcement_with_emails(announcement, deliveries)
        return announcement, email_stats

    async def _build_email_deliveries(
        self, announcement_id: str, now_iso: str
    ) -> tuple[list[EmailDelivery], EmailStats]:
        configured = await self._email_is_configured()
        status = (
            EmailDeliveryStatus.PENDING.value if configured else EmailDeliveryStatus.SKIPPED.value
        )
        error = None if configured else "smtp_not_configured"
        recipients = await self._users.list_notifiable_users()
        deliveries = [
            EmailDelivery(
                id=new_email_delivery_id(),
                announcement_id=announcement_id,
                user_id=uid,
                address=address,
                status=status,
                error=error,
                next_retry_at=now_iso if configured else None,
                created_at=now_iso,
            )
            for uid, address in recipients
            if address
        ]
        count = len(deliveries)
        stats = EmailStats(
            total=count,
            pending=count if configured else 0,
            skipped=0 if configured else count,
        )
        return deliveries, stats

    async def get_announcement(self, announcement_id: str) -> Announcement | None:
        return await self._repo.get_announcement(announcement_id)

    async def update_announcement(
        self, announcement_id: str, fields: dict[str, Any], *, now: datetime | None = None
    ) -> Announcement | None:
        existing = await self._repo.get_announcement(announcement_id)
        if existing is None:
            return None
        if existing.status == AnnouncementStatus.ARCHIVED.value:
            raise PermissionError("archived announcement cannot be edited")
        now_iso = _utc_now_iso(now)
        cleaned: dict[str, Any] = dict(fields)
        for required in _NON_NULLABLE_ANNOUNCEMENT_FIELDS:
            if required in cleaned and cleaned[required] is None:
                raise ValueError(f"{required} cannot be null")
        if "title" in cleaned:
            cleaned["title"] = validate_title(str(cleaned["title"]))
        if "content" in cleaned and not str(cleaned["content"]).strip():
            raise ValueError("content required")
        if "cover_image_url" in cleaned:
            cleaned["cover_image_url"] = validate_image_url(cleaned["cover_image_url"])
        if "expire_at" in cleaned:
            cleaned["expire_at"] = normalize_utc_iso(cleaned["expire_at"])
            if cleaned["expire_at"] is not None and cleaned["expire_at"] <= now_iso:
                raise ValueError("expire_at must be in the future")
        cleaned["updated_at"] = now_iso
        await self._repo.update_announcement(announcement_id, cleaned)
        return await self._repo.get_announcement(announcement_id)

    async def archive_announcement(self, announcement_id: str) -> Announcement | None:
        existing = await self._repo.get_announcement(announcement_id)
        if existing is None:
            return None
        await self._repo.archive_many_announcements([announcement_id], _utc_now_iso())
        return await self._repo.get_announcement(announcement_id)

    async def archive_many(self, announcement_ids: list[str]) -> int:
        archived = await self._repo.archive_many_announcements(announcement_ids, _utc_now_iso())
        return len(archived)

    async def delete_announcement(self, announcement_id: str) -> bool:
        return await self._repo.delete_announcement(announcement_id)

    async def delete_many(self, announcement_ids: list[str]) -> int:
        return await self._repo.delete_many_announcements(announcement_ids)

    async def list_admin(
        self, *, status: str | None = None, page: int = 1, page_size: int = 20
    ) -> tuple[list[tuple[Announcement, int, EmailStats]], int]:
        items, total = await self._repo.list_admin_announcements(
            status=status, limit=page_size, offset=(page - 1) * page_size
        )
        if not items:
            return [], total
        ids = [item.id for item in items]
        read_counts = await self._repo.read_counts_for_announcements(ids)
        email_stats = await self._repo.email_stats_for_announcements(ids)
        return [
            (item, read_counts.get(item.id, 0), email_stats.get(item.id, EmailStats()))
            for item in items
        ], total

    async def announcement_stats(self, announcement_id: str) -> tuple[int, EmailStats]:
        reads = await self._repo.read_counts_for_announcements([announcement_id])
        emails = await self._repo.email_stats_for_announcements([announcement_id])
        return reads.get(announcement_id, 0), emails.get(announcement_id, EmailStats())

    async def list_email_deliveries(
        self,
        announcement_id: str,
        *,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[EmailDelivery], int, EmailStats]:
        stats = (await self._repo.email_stats_for_announcements([announcement_id])).get(
            announcement_id, EmailStats()
        )
        total = stats.total if status is None else int(getattr(stats, status, 0))
        if total == 0:
            return [], 0, stats
        rows = await self._repo.list_email_deliveries(
            announcement_id, status=status, limit=page_size, offset=(page - 1) * page_size
        )
        return rows, total, stats

    async def retry_failed_for_announcement(
        self, announcement_id: str, *, now: datetime | None = None
    ) -> int | None:
        ann = await self._repo.get_announcement(announcement_id)
        if ann is None:
            return None
        if ann.status == AnnouncementStatus.ARCHIVED.value:
            raise PermissionError("archived announcement cannot retry emails")
        return await self._repo.reset_failed_email_deliveries(announcement_id, _utc_now_iso(now))

    # ── user inbox ────────────────────────────────────────────────────────

    async def notify_users(
        self,
        *,
        user_ids: list[str],
        event_type: str,
        data: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> list[InboxItem]:
        ids = list(dict.fromkeys(str(uid) for uid in user_ids if uid))
        if not ids:
            return []
        now_iso = _utc_now_iso(now)
        payload = dict(data or {})
        items = [
            InboxItem(
                id=new_inbox_id(),
                user_id=uid,
                event_type=event_type,
                data=payload,
                created_at=now_iso,
            )
            for uid in ids
        ]
        await self._repo.create_inbox_items(items)
        return items

    async def summary_for_user(
        self,
        user_id: str,
        *,
        user_created_at: str | None = None,
        now: datetime | None = None,
    ) -> NotificationSummary:
        now_dt = _utc_now(now)
        now_iso = now_dt.isoformat(timespec="microseconds")
        default_since_iso = (now_dt - _POPUP_DEFAULT_WINDOW).isoformat(timespec="microseconds")
        since = normalize_utc_iso(user_created_at)
        unread_ann = await self._repo.count_announcements(
            user_id=user_id, user_created_at=since, unread_only=True
        )
        unread_inb = await self._repo.count_inbox(user_id, unread_only=True)
        pending_modal: Announcement | None = None
        if unread_ann > 0:
            latest = await self._repo.get_latest_published_announcement(
                user_id, user_created_at=since
            )
            if latest is not None:
                ann, is_read = latest
                in_window = (
                    ann.expire_at > now_iso
                    if ann.expire_at is not None
                    else ann.created_at >= default_since_iso
                )
                if not is_read and in_window:
                    pending_modal = ann
        latest_inbox = await self._repo.get_latest_unread_inbox(user_id) if unread_inb > 0 else None
        return NotificationSummary(
            unread_count=unread_ann + unread_inb,
            pending_modal=pending_modal,
            latest_inbox=latest_inbox,
        )

    async def list_history_for_user(
        self,
        user_id: str,
        *,
        user_created_at: str | None = None,
        tab: str = "all",
        page: int = 1,
        page_size: int = 10,
    ) -> tuple[list[HistoryEntry], int]:
        if tab not in VALID_HISTORY_TABS:
            raise ValueError(f"invalid history tab: {tab}")
        since = normalize_utc_iso(user_created_at)
        rows, total = await self._repo.list_history_page(
            user_id,
            user_created_at=since,
            tab=tab,
            limit=page_size,
            offset=(page - 1) * page_size,
        )
        if not rows:
            return [], total
        ann_ids = [str(r["id"]) for r in rows if r["kind"] == "announcement"]
        inb_ids = [str(r["id"]) for r in rows if r["kind"] == "inbox"]
        announcements = await self._repo.get_announcements_by_ids(ann_ids) if ann_ids else {}
        inbox_items = await self._repo.get_inbox_items_by_ids(inb_ids, user_id) if inb_ids else {}
        entries: list[HistoryEntry] = []
        for row in rows:
            rid = str(row["id"])
            read_at = row.get("read_at")
            if row["kind"] == "announcement":
                ann = announcements.get(rid)
                if ann is None:
                    continue
                entries.append(
                    HistoryEntry(
                        kind="announcement",
                        id=rid,
                        created_at=ann.created_at,
                        read=read_at is not None,
                        read_at=read_at,
                        announcement=ann,
                    )
                )
            else:
                item = inbox_items.get(rid)
                if item is None:
                    continue
                entries.append(
                    HistoryEntry(
                        kind="inbox",
                        id=rid,
                        created_at=item.created_at,
                        read=item.read_at is not None,
                        read_at=item.read_at,
                        inbox=item,
                    )
                )
        return entries, total

    async def get_inbox_item_for_user(self, user_id: str, item_id: str) -> InboxItem | None:
        return await self._repo.get_inbox_item(item_id, user_id)

    async def _is_visible_announcement(
        self, announcement_id: str, *, user_created_at: str | None = None
    ) -> bool:
        ann = await self._repo.get_announcement(announcement_id)
        if ann is None or ann.status != AnnouncementStatus.PUBLISHED.value:
            return False
        return user_created_at is None or ann.created_at >= user_created_at

    async def _mark_announcement_read(
        self, user_id: str, announcement_id: str, *, now_iso: str, user_created_at: str | None
    ) -> bool:
        if not await self._is_visible_announcement(
            announcement_id, user_created_at=user_created_at
        ):
            return False
        try:
            await self._repo.mark_announcement_read(announcement_id, user_id, now_iso)
        except Exception as exc:
            if _is_fk_error(exc):
                return False
            raise
        return True

    async def mark_read(
        self, user_id: str, item_id: str, *, user_created_at: str | None = None
    ) -> bool:
        now_iso = _utc_now_iso()
        since = normalize_utc_iso(user_created_at)
        if item_id.startswith("inb_"):
            return await self._repo.mark_inbox_read(item_id, user_id, now_iso)
        if item_id.startswith("ann_"):
            return await self._mark_announcement_read(
                user_id, item_id, now_iso=now_iso, user_created_at=since
            )
        if await self._repo.mark_inbox_read(item_id, user_id, now_iso):
            return True
        return await self._mark_announcement_read(
            user_id, item_id, now_iso=now_iso, user_created_at=since
        )

    async def mark_all_read(self, user_id: str, *, user_created_at: str | None = None) -> None:
        now_iso = _utc_now_iso()
        since = normalize_utc_iso(user_created_at)
        await self._repo.mark_all_inbox_read(user_id, now_iso)
        await self._repo.mark_all_announcements_read(
            user_id, user_created_at=since, now_iso=now_iso
        )

    async def mark_join_request_read(self, request_id: str, *, user_id: str | None = None) -> int:
        return await self._repo.mark_unread_inbox_matching(
            event_type=EVENT_PROJECT_JOIN_REQUESTED,
            match_key="request_id",
            match_value=request_id,
            now_iso=_utc_now_iso(),
            user_id=user_id,
        )

    async def forward_project_join_requests(
        self,
        project_id: str,
        *,
        old_owner_id: str,
        new_owner_id: str,
        payloads: list[dict[str, Any]],
        now: datetime | None = None,
    ) -> int:
        """批量转交项目待审批通知：1 批置旧所有者已读 + 1 次去重查询 + 1 批写入新所有者。"""
        now_iso = _utc_now_iso(now)
        await self._repo.mark_unread_inbox_matching(
            event_type=EVENT_PROJECT_JOIN_REQUESTED,
            match_key="project_id",
            match_value=project_id,
            now_iso=now_iso,
            user_id=old_owner_id,
        )
        if not payloads:
            return 0
        existing = await self._repo.list_unread_inbox_matching(
            event_type=EVENT_PROJECT_JOIN_REQUESTED,
            match_key="project_id",
            match_value=project_id,
            user_id=new_owner_id,
        )
        existing_req_ids = {str(data.get("request_id") or "") for _, data in existing}
        items = [
            InboxItem(
                id=new_inbox_id(),
                user_id=new_owner_id,
                event_type=EVENT_PROJECT_JOIN_REQUESTED,
                data=dict(payload),
                created_at=now_iso,
            )
            for payload in payloads
            if str(payload.get("request_id") or "") not in existing_req_ids
        ]
        if items:
            await self._repo.create_inbox_items(items)
        return len(items)

    # ── email dispatch ────────────────────────────────────────────────────

    async def send_email_deliveries(self, announcement_id: str) -> dict[str, int]:
        if self._email_provider is None:
            return {"sent": 0, "failed": 0, "skipped": 0}
        totals = {"sent": 0, "failed": 0, "skipped": 0}
        while True:
            now_dt = _utc_now()
            claimed = await self._repo.claim_email_deliveries(
                now_iso=now_dt.isoformat(timespec="microseconds"),
                stale_before_iso=(now_dt - _EMAIL_LOCK_TTL).isoformat(timespec="microseconds"),
                max_retry=_EMAIL_MAX_RETRY,
                limit=_SEND_BATCH_LIMIT,
                announcement_id=announcement_id,
            )
            if not claimed:
                break
            batch = await self._dispatch_claimed(claimed)
            for key in totals:
                totals[key] += batch[key]
        return totals

    async def retry_failed_email_deliveries(self, *, limit: int = 50) -> dict[str, int]:
        if self._email_provider is None:
            return {"sent": 0, "failed": 0, "skipped": 0}
        now_dt = _utc_now()
        claimed = await self._repo.claim_email_deliveries(
            now_iso=now_dt.isoformat(timespec="microseconds"),
            stale_before_iso=(now_dt - _EMAIL_LOCK_TTL).isoformat(timespec="microseconds"),
            max_retry=_EMAIL_MAX_RETRY,
            limit=limit,
        )
        if not claimed:
            return {"sent": 0, "failed": 0, "skipped": 0}
        return await self._dispatch_claimed(claimed)

    async def _finish_delivery(
        self,
        delivery: EmailDelivery,
        *,
        status: str,
        error: str | None,
        retry_count: int,
        next_retry_at: str | None,
        sent_at: str | None,
    ) -> bool:
        try:
            return await self._repo.complete_email_delivery(
                delivery.id,
                expected_locked_at=delivery.locked_at or "",
                status=status,
                error=error,
                retry_count=retry_count,
                next_retry_at=next_retry_at,
                sent_at=sent_at,
            )
        except Exception:  # noqa: BLE001 — 单条写库失败不中断同批其余邮件
            logger.warning("failed to complete email delivery id=%s", delivery.id, exc_info=True)
            return False

    async def _dispatch_claimed(self, claimed: list[EmailDelivery]) -> dict[str, int]:
        provider = self._email_provider
        stats = {"sent": 0, "failed": 0, "skipped": 0}
        if provider is None or not claimed:
            return stats
        if not await self._email_is_configured():
            stats["skipped"] = await self._repo.skip_claimed_email_deliveries(
                claimed, reason="smtp_not_configured"
            )
            return stats

        announcements = await self._repo.get_announcements_by_ids(
            [d.announcement_id for d in claimed]
        )
        semaphore = asyncio.Semaphore(_EMAIL_SEND_CONCURRENCY)
        logo = load_brand_logo()
        inline_images = (logo,) if logo else ()

        async def _send_one(delivery: EmailDelivery) -> None:
            announcement = announcements.get(delivery.announcement_id)
            if announcement is None or announcement.status != AnnouncementStatus.PUBLISHED.value:
                if await self._finish_delivery(
                    delivery,
                    status=EmailDeliveryStatus.SKIPPED.value,
                    error="announcement_inactive",
                    retry_count=delivery.retry_count,
                    next_retry_at=None,
                    sent_at=None,
                ):
                    stats["skipped"] += 1
                return
            message = EmailMessage(
                to=delivery.address,
                subject=announcement.title,
                body=_render_email_text(announcement),
                html=_render_email_html(announcement, has_logo=logo is not None),
                inline_images=inline_images,
            )
            send_exc: Exception | None = None
            async with semaphore:
                try:
                    await provider.send(message)
                except Exception as exc:  # noqa: BLE001
                    send_exc = exc
            if send_exc is not None:
                next_retry_count = delivery.retry_count + 1
                next_retry_at: str | None = None
                if next_retry_count < _EMAIL_MAX_RETRY:
                    idx = min(next_retry_count - 1, len(_EMAIL_RETRY_BACKOFF) - 1)
                    next_retry_at = _utc_now_iso(_utc_now() + _EMAIL_RETRY_BACKOFF[idx])
                if await self._finish_delivery(
                    delivery,
                    status=EmailDeliveryStatus.FAILED.value,
                    error=str(send_exc)[:500],
                    retry_count=next_retry_count,
                    next_retry_at=next_retry_at,
                    sent_at=None,
                ):
                    stats["failed"] += 1
            elif await self._finish_delivery(
                delivery,
                status=EmailDeliveryStatus.SENT.value,
                error=None,
                retry_count=delivery.retry_count,
                next_retry_at=None,
                sent_at=_utc_now_iso(),
            ):
                stats["sent"] += 1

        await asyncio.gather(*(_send_one(d) for d in claimed))
        return stats
