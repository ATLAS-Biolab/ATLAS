"""NotificationService v2 invariants (real SQLite + schema migrations)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from core.auth.account_cleanup import purge_private_records
from core.auth.models import Role, User
from core.auth.repository import UserRepository, new_user_id
from core.notifications import (
    EVENT_PROJECT_JOIN_REQUESTED,
    EVENT_PROJECT_MEMBER_JOINED,
    AnnouncementStatus,
    NotificationRepository,
    NotificationService,
    validate_image_url,
)
from core.providers.email_clients.log_email import LogEmailProvider
from core.storage import SqliteAdapter
from core.storage.migration import MigrationManager


@pytest.fixture
async def db() -> SqliteAdapter:
    adapter = SqliteAdapter(":memory:")
    await adapter.connect()
    await MigrationManager(adapter).upgrade()
    yield adapter
    await adapter.disconnect()


@pytest.fixture
def service(db: SqliteAdapter) -> NotificationService:
    return NotificationService(NotificationRepository(db), UserRepository(db), LogEmailProvider())


def _future(hours: int = 1) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()


def _past(hours: int = 1) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


async def _add_user(
    users: UserRepository,
    name: str,
    *,
    email: str | None = None,
    verified: bool = True,
    active: bool = True,
    banned: bool = False,
    account_state: str = "active",
    created_at: datetime | None = None,
) -> User:
    now = created_at or datetime.now(UTC)
    user = User(
        id=new_user_id(),
        username=name,
        nickname=name,
        email=email,
        email_verified=verified,
        role=Role.USER,
        is_active=active,
        is_banned=banned,
        account_state=account_state,
        created_at=now,
        updated_at=now,
    )
    await users.create(user)
    return user


@pytest.mark.parametrize(
    "valid,expected",
    [
        (None, None),
        ("", None),
        ("  /projects  ", "/projects"),
        ("https://example.com/blog?a=1", "https://example.com/blog?a=1"),
        ("http://localhost:8080/doc", "http://localhost:8080/doc"),
        ("HTTP://example.com/up", "http://example.com/up"),
    ],
)
def test_validate_image_url_accepts_safe(valid: str | None, expected: str | None) -> None:
    assert validate_image_url(valid) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "javascript:alert(1)",
        "data:text/html,<script>",
        "//evil.com/phish",
        "\\evil\\path",
        "ftp://example.com/file",
        "https://example.com/\nheader",
        "https://:80",
        "https://user@",
        "http://[::1/",
    ],
)
def test_validate_image_url_rejects_unsafe(bad: str) -> None:
    with pytest.raises(ValueError, match="cover_image_url"):
        validate_image_url(bad)


async def test_publish_validation_and_snapshot_count(
    db: SqliteAdapter, service: NotificationService
) -> None:
    users = UserRepository(db)
    await _add_user(users, "ok1", email="ok1@x.test")
    await _add_user(users, "ok2", email="ok2@x.test", verified=False)
    await _add_user(users, "banned", email="b@x.test", banned=True)
    await _add_user(users, "inactive", email="i@x.test", active=False)
    await _add_user(users, "retired", email="r@x.test", account_state="deleted")

    with pytest.raises(ValueError, match="title"):
        await service.publish_announcement(title="Line1\nBcc: x", content="c", created_by="admin")
    with pytest.raises(ValueError, match="content"):
        await service.publish_announcement(title="ok", content="   ", created_by="admin")
    with pytest.raises(ValueError, match="expire_at"):
        await service.publish_announcement(
            title="old", content="c", created_by="admin", expire_at=_past()
        )
    with pytest.raises(ValueError, match="cover_image_url"):
        await service.publish_announcement(
            title="bad", content="c", created_by="admin", cover_image_url="https://:80"
        )

    ann, _ = await service.publish_announcement(
        title="Release 1.2",
        content="Body with [release notes](https://example.com/release)",
        created_by="adm_1",
        cover_image_url="/api/notifications/images/notifications/abc.webp",
        expire_at=_future(2),
    )
    assert ann.id.startswith("ann_")
    assert ann.audience_snapshot_count == 2
    # 新用户注册后不改变旧公告的分母快照
    await _add_user(users, "later", email="later@x.test")
    rows, _ = await service.list_admin()
    assert rows[0][0].audience_snapshot_count == 2


async def test_dual_channel_isolation_read_never_resurrects(
    db: SqliteAdapter, service: NotificationService
) -> None:
    users = UserRepository(db)
    user = await _add_user(users, "alice", email="alice@x.test", verified=True)
    ann, pub_stats = await service.publish_announcement(
        title="Dual", content="Body", created_by="adm", send_email=True
    )
    assert pub_stats.pending == 1 and pub_stats.total == 1
    await service.send_email_deliveries(ann.id)
    assert await service.mark_read(user.id, ann.id) is True

    # 邮件记录为 sent，但站内已读绝对不会被覆盖复活
    summary = await service.summary_for_user(user.id)
    assert summary.unread_count == 0
    assert summary.pending_modal is None
    assert summary.latest_inbox is None
    read_count, email_stats = await service.announcement_stats(ann.id)
    assert read_count == 1
    assert email_stats.sent == 1
    assert email_stats.total == 1


async def test_summary_orders_newest_first_and_excludes_inbox_from_modals(
    service: NotificationService,
) -> None:
    t0 = datetime.now(UTC)
    await service.notify_users(
        user_ids=["u1"],
        event_type=EVENT_PROJECT_MEMBER_JOINED,
        data={"project_id": "p1", "project_name": "Alpha", "actor_name": "Bob"},
        now=t0 + timedelta(seconds=10),
    )
    older, _ = await service.publish_announcement(
        title="Older", content="c", created_by="adm", now=t0
    )
    newer, _ = await service.publish_announcement(
        title="Newer",
        content="c",
        created_by="adm",
        now=t0 + timedelta(seconds=1),
    )
    summary = await service.summary_for_user(
        "u1", user_created_at=_past(1), now=t0 + timedelta(seconds=20)
    )
    # 1 inbox + 2 announcements；弹窗仅返回最新 1 条公告，不返回多条也不被项目通知阻塞
    assert summary.unread_count == 3
    assert summary.pending_modal is not None and summary.pending_modal.id == newer.id
    assert summary.latest_inbox is not None
    assert summary.latest_inbox.event_type == EVENT_PROJECT_MEMBER_JOINED

    # 读完最新公告后，更早的未读公告不再自动弹窗，但仍计入未读总数
    assert await service.mark_read("u1", newer.id) is True
    after_read = await service.summary_for_user(
        "u1", user_created_at=_past(1), now=t0 + timedelta(seconds=25)
    )
    assert after_read.unread_count == 2
    assert after_read.pending_modal is None

    # 新注册用户看不到注册前的历史公告
    summary_new = await service.summary_for_user(
        "new_u", user_created_at=(t0 + timedelta(minutes=1)).isoformat()
    )
    assert summary_new.unread_count == 0
    assert summary_new.pending_modal is None


async def test_latest_only_popup_window_and_mark_all_read(
    service: NotificationService,
) -> None:
    now = datetime.now(UTC)
    # 超过 30 天且未设 expire_at 的旧公告不自动弹窗，但仍计入未读历史
    old_unbounded, _ = await service.publish_announcement(
        title="Old", content="C", created_by="adm", now=now - timedelta(days=31)
    )
    s_old = await service.summary_for_user("u1", now=now)
    assert s_old.unread_count == 1
    assert s_old.pending_modal is None

    # 超过 30 天但显式设置了未来 expire_at 的最新公告仍可弹窗
    old_pinned, _ = await service.publish_announcement(
        title="Pinned",
        content="C",
        created_by="adm",
        expire_at=now + timedelta(days=2),
        now=now - timedelta(days=30, hours=23),
    )
    s_pinned = await service.summary_for_user("u1", now=now)
    assert s_pinned.pending_modal is not None and s_pinned.pending_modal.id == old_pinned.id

    # 最新公告已过停止弹窗时间时，不再回退弹出更早的未读公告
    exp_latest, _ = await service.publish_announcement(
        title="ExpiredLatest",
        content="C",
        created_by="adm",
        expire_at=now - timedelta(minutes=1),
        now=now - timedelta(hours=1),
    )
    s_exp = await service.summary_for_user("u1", now=now)
    assert s_exp.unread_count == 3
    assert s_exp.pending_modal is None

    # 发布更新的公告后仅弹这一条；读完它之后再发布更新的才会再弹
    latest, _ = await service.publish_announcement(
        title="Latest", content="C", created_by="adm", now=now - timedelta(minutes=1)
    )
    s_latest = await service.summary_for_user("u1", now=now)
    assert s_latest.pending_modal is not None and s_latest.pending_modal.id == latest.id
    await service.mark_read("u1", latest.id)
    assert (await service.summary_for_user("u1", now=now)).pending_modal is None

    # 未读旧公告仍可通过历史列表访问；一键全部已读后全部清零
    hist, hist_total = await service.list_history_for_user("u1", tab="unread")
    assert hist_total == 3
    assert {e.id for e in hist} == {old_unbounded.id, old_pinned.id, exp_latest.id}

    await service.mark_all_read("u1")
    cleared = await service.summary_for_user("u1", now=now)
    assert cleared.unread_count == 0
    assert cleared.pending_modal is None


async def test_history_keeps_expired_and_filters_tabs(
    service: NotificationService,
) -> None:
    t0 = datetime.now(UTC) - timedelta(hours=2)
    exp, _ = await service.publish_announcement(
        title="Expired",
        content="c",
        created_by="adm",
        expire_at=(t0 + timedelta(minutes=30)).isoformat(),
        now=t0,
    )
    act = await service.notify_users(
        user_ids=["u1"],
        event_type=EVENT_PROJECT_JOIN_REQUESTED,
        data={"project_id": "p1", "request_id": "r1", "actor_name": "Bob"},
    )
    info = await service.notify_users(
        user_ids=["u1"],
        event_type=EVENT_PROJECT_MEMBER_JOINED,
        data={"project_id": "p1", "actor_name": "Bob"},
    )
    # 不影响其他用户
    await service.notify_users(
        user_ids=["u2"], event_type=EVENT_PROJECT_MEMBER_JOINED, data={"project_id": "p1"}
    )
    await service.mark_read("u1", info[0].id)

    all_items, all_total = await service.list_history_for_user("u1", tab="all")
    assert all_total == 3
    by_id = {e.id: e for e in all_items}
    assert exp.id in by_id
    assert by_id[info[0].id].read is True

    unread_items, unread_total = await service.list_history_for_user("u1", tab="unread")
    assert unread_total == 2
    assert {e.id for e in unread_items} == {exp.id, act[0].id}

    act_items, act_total = await service.list_history_for_user("u1", tab="actionable")
    assert act_total == 1
    assert act_items[0].id == act[0].id

    # 跨用户隔离：u2 不能操作 u1 的 inbox；非法 tab 报错
    assert await service.mark_read("u2", act[0].id) is False
    with pytest.raises(ValueError, match="tab"):
        await service.list_history_for_user("u1", tab="bogus")


async def test_archived_announcement_cannot_be_edited_and_delete_is_atomic(
    service: NotificationService,
) -> None:
    ann, _ = await service.publish_announcement(title="A", content="B", created_by="adm")
    for field in ("title", "content", "category"):
        with pytest.raises(ValueError, match="cannot be null"):
            await service.update_announcement(ann.id, {field: None})
    with pytest.raises(ValueError, match="content"):
        await service.update_announcement(ann.id, {"content": "  \n "})
    with pytest.raises(ValueError, match="title"):
        await service.update_announcement(ann.id, {"title": "a\nb"})
    archived = await service.archive_announcement(ann.id)
    assert archived is not None and archived.status == AnnouncementStatus.ARCHIVED.value
    with pytest.raises(PermissionError):
        await service.update_announcement(ann.id, {"title": "New"})

    # 归档后批量归档返回 0，不再重复翻转
    assert await service.archive_many([ann.id]) == 0
    # 管理员列表不惰性修改已过期公告的状态
    t0 = datetime.now(UTC) - timedelta(hours=2)
    exp, _ = await service.publish_announcement(
        title="Exp",
        content="c",
        created_by="adm",
        expire_at=(t0 + timedelta(minutes=10)).isoformat(),
        now=t0,
    )
    rows, _ = await service.list_admin(status="published")
    assert any(r[0].id == exp.id and r[0].status == "published" for r in rows)
    assert await service.delete_announcement(exp.id) is True
    assert await service.delete_announcement(exp.id) is False


async def test_account_cleanup_purges_private_notification_records_only(
    db: SqliteAdapter, service: NotificationService
) -> None:
    users = UserRepository(db)
    u1 = await _add_user(users, "cleanup_u1", email="u1@x.test")
    u2 = await _add_user(users, "cleanup_u2", email="u2@x.test")

    ann, _ = await service.publish_announcement(
        title="Global notice",
        content="Body",
        created_by="adm",
        send_email=True,
    )
    await service.mark_read(u1.id, ann.id)
    await service.notify_users(
        user_ids=[u1.id, u2.id],
        event_type=EVENT_PROJECT_MEMBER_JOINED,
        data={"project_id": "p1", "project_name": "Alpha", "actor_name": "Bob"},
    )

    await purge_private_records(db, u1)
    assert (
        await db.fetch_one("SELECT id FROM announcements WHERE id = ?", {"id": ann.id}) is not None
    )
    reads = await db.fetch_all("SELECT user_id FROM announcement_reads")
    assert all(r["user_id"] != u1.id for r in reads)
    emails = await db.fetch_all("SELECT user_id FROM email_deliveries")
    assert all(r["user_id"] != u1.id for r in emails)
    remaining_inbox = await db.fetch_all("SELECT user_id FROM inbox_items")
    assert [r["user_id"] for r in remaining_inbox] == [u2.id]
