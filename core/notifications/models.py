"""Platform announcements and user inbox domain models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from urllib.parse import urlsplit


class Category(StrEnum):
    MAINTENANCE = "maintenance"
    FEATURE_UPDATE = "feature_update"
    BUGFIX = "bugfix"
    INCIDENT = "incident"
    ANNOUNCEMENT = "announcement"


class AnnouncementStatus(StrEnum):
    PUBLISHED = "published"
    ARCHIVED = "archived"


class EmailDeliveryStatus(StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"


EVENT_PROJECT_JOIN_REQUESTED = "project.join_requested"
EVENT_PROJECT_MEMBER_JOINED = "project.member_joined"
EVENT_PROJECT_JOIN_DECIDED = "project.join_decided"
EVENT_PROJECT_OWNER_TRANSFERRED = "project.owner_transferred"
EVENT_PROJECT_MEMBER_REMOVED = "project.member_removed"
EVENT_PROJECT_DELETED = "project.deleted"

ACTIONABLE_EVENT_TYPES = frozenset({EVENT_PROJECT_JOIN_REQUESTED})
VALID_HISTORY_TABS = frozenset({"all", "unread", "actionable"})


def normalize_utc_iso(value: datetime | str | None) -> str | None:
    """规范化时间为定宽 6 位微秒的 UTC ISO-8601 字符串，保证跨库字典序比较一致。"""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        normalized = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
        dt = datetime.fromisoformat(normalized)
    else:
        dt = value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="microseconds")


def validate_title(raw: str) -> str:
    """校验公告标题：禁止控制字符（含换行/回车，防邮件头注入）且不可为空白。"""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise ValueError("title must not contain control characters")
    value = raw.strip()
    if not value:
        raise ValueError("title required")
    return value


def validate_image_url(raw: str | None) -> str | None:
    """校验公告配图地址：仅允许 http(s) 或单斜杠站内路径。"""
    if raw is None:
        return None
    value = raw.strip()
    if not value:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value) or "\\" in value:
        raise ValueError("invalid cover_image_url")
    if value.startswith("/"):
        if value.startswith("//"):
            raise ValueError("invalid cover_image_url")
        return value
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
    except ValueError:
        raise ValueError("invalid cover_image_url") from None
    scheme = parsed.scheme.lower()
    if scheme in {"http", "https"} and hostname:
        return f"{scheme}{value[len(scheme) :]}"
    raise ValueError("invalid cover_image_url")


@dataclass
class Announcement:
    id: str
    title: str
    content: str
    created_by: str
    created_at: str
    updated_at: str
    cover_image_url: str | None = None
    category: str = Category.ANNOUNCEMENT.value
    status: str = AnnouncementStatus.PUBLISHED.value
    expire_at: str | None = None
    audience_snapshot_count: int = 0


@dataclass
class InboxItem:
    id: str
    user_id: str
    event_type: str
    created_at: str
    data: dict[str, Any] = field(default_factory=dict)
    read_at: str | None = None


@dataclass
class EmailDelivery:
    id: str
    announcement_id: str
    user_id: str
    address: str
    created_at: str
    status: str = EmailDeliveryStatus.PENDING.value
    error: str | None = None
    retry_count: int = 0
    locked_at: str | None = None
    next_retry_at: str | None = None
    sent_at: str | None = None


@dataclass
class EmailStats:
    total: int = 0
    pending: int = 0
    sending: int = 0
    sent: int = 0
    failed: int = 0
    skipped: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "total": self.total,
            "pending": self.pending,
            "sending": self.sending,
            "sent": self.sent,
            "failed": self.failed,
            "skipped": self.skipped,
        }


@dataclass
class HistoryEntry:
    kind: Literal["announcement", "inbox"]
    id: str
    created_at: str
    read: bool
    read_at: str | None
    announcement: Announcement | None = None
    inbox: InboxItem | None = None


@dataclass(frozen=True)
class NotificationSummary:
    unread_count: int
    pending_modal: Announcement | None
    latest_inbox: InboxItem | None
