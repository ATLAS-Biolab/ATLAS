"""NotificationService v2 email delivery queue invariants."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from core.auth.models import Role, User
from core.auth.repository import UserRepository, new_user_id
from core.notifications import NotificationRepository, NotificationService
from core.providers.email import EmailMessage
from core.providers.email_clients.log_email import LogEmailProvider
from core.providers.email_clients.smtp import SmtpEmailProvider
from core.storage import SqliteAdapter
from core.storage.migration import MigrationManager


@pytest.fixture
async def db() -> SqliteAdapter:
    adapter = SqliteAdapter(":memory:")
    await adapter.connect()
    await MigrationManager(adapter).upgrade()
    yield adapter
    await adapter.disconnect()


async def _add_user(
    users: UserRepository,
    name: str,
    email: str | None,
    *,
    verified: bool = True,
    banned: bool = False,
    active: bool = True,
) -> User:
    now = datetime.now(UTC)
    user = User(
        id=new_user_id(),
        username=name,
        nickname=name,
        email=email,
        email_verified=verified,
        is_banned=banned,
        is_active=active,
        role=Role.USER,
        created_at=now,
        updated_at=now,
    )
    await users.create(user)
    return user


async def test_email_only_targets_verified_active_unbanned_and_renders_link(
    db: SqliteAdapter,
) -> None:
    users = UserRepository(db)
    ok = await _add_user(users, "ok", "ok@x.test")
    await _add_user(users, "unverified", "uv@x.test", verified=False)
    await _add_user(users, "banned", "ban@x.test", banned=True)
    await _add_user(users, "inactive", "off@x.test", active=False)
    await _add_user(users, "no_mail", None)

    provider = LogEmailProvider()
    repo = NotificationRepository(db)
    service = NotificationService(repo, users, email_provider=provider)

    ann, _ = await service.publish_announcement(
        title="Release <1>",
        content="Line 1\nLine 2",
        created_by="adm",
        cover_image_url="https://cdn.example.com/banner.webp",
        send_email=True,
    )
    result = await service.send_email_deliveries(ann.id)
    assert result == {"sent": 1, "failed": 0, "skipped": 0}
    (msg,) = provider.sent
    assert msg.to == ok.email
    assert msg.body == "Line 1\nLine 2"
    assert msg.html is not None
    assert "Release &lt;1&gt;" in msg.html
    assert "https://cdn.example.com/banner.webp" in msg.html

    # 相对路径配图不会渲染到邮件正文（邮件客户端无法解析相对地址）
    provider.sent.clear()
    rel, _ = await service.publish_announcement(
        title="Internal",
        content="Body",
        created_by="adm",
        cover_image_url="/api/notifications/images/notifications/x.webp",
        send_email=True,
    )
    await service.send_email_deliveries(rel.id)
    assert "notifications/x.webp" not in (provider.sent[0].html or "")


async def test_concurrent_send_and_retry_never_duplicate(db: SqliteAdapter) -> None:
    users = UserRepository(db)
    for i in range(8):
        await _add_user(users, f"u{i}", f"u{i}@x.test")

    class _SlowProvider:
        def __init__(self) -> None:
            self.sent: list[str] = []

        async def is_configured(self) -> bool:
            return True

        async def send(self, message: EmailMessage) -> None:
            await asyncio.sleep(0.02)
            self.sent.append(message.to)

    provider = _SlowProvider()
    service = NotificationService(NotificationRepository(db), users, email_provider=provider)
    ann, _ = await service.publish_announcement(
        title="Concurrent", content="Body", created_by="adm", send_email=True
    )
    await asyncio.gather(
        service.send_email_deliveries(ann.id),
        service.retry_failed_email_deliveries(limit=50),
        service.send_email_deliveries(ann.id),
    )
    assert len(provider.sent) == 8
    assert len(set(provider.sent)) == 8


async def test_email_backoff_stale_lock_and_manual_retry(db: SqliteAdapter) -> None:
    users = UserRepository(db)
    u = await _add_user(users, "bob", "bob@x.test")

    class _FlakyProvider:
        def __init__(self) -> None:
            self.fail = True
            self.sent: list[str] = []

        async def is_configured(self) -> bool:
            return True

        async def send(self, message: EmailMessage) -> None:
            if self.fail:
                raise RuntimeError("smtp boom")
            self.sent.append(message.to)

    provider = _FlakyProvider()
    repo = NotificationRepository(db)
    service = NotificationService(repo, users, email_provider=provider)
    ann, _ = await service.publish_announcement(
        title="Flaky", content="Body", created_by="adm", send_email=True
    )
    first = await service.send_email_deliveries(ann.id)
    assert first == {"sent": 0, "failed": 1, "skipped": 0}
    dlv = await repo.get_email_delivery(ann.id, u.id)
    assert dlv is not None and dlv.retry_count == 1 and dlv.next_retry_at is not None

    # 退避期内不会立刻重试
    again = await service.retry_failed_email_deliveries()
    assert again == {"sent": 0, "failed": 0, "skipped": 0}

    # 手动重置失败项后立刻可发
    provider.fail = False
    reset = await service.retry_failed_for_announcement(ann.id)
    assert reset == 1
    sent = await service.send_email_deliveries(ann.id)
    assert sent == {"sent": 1, "failed": 0, "skipped": 0}
    assert provider.sent == ["bob@x.test"]

    # 超期 sending 锁会被回收并递增 retry_count；到达上限后停止重试
    stale_at = (datetime.now(UTC) - timedelta(minutes=20)).isoformat(timespec="microseconds")
    await db.execute(
        "UPDATE email_deliveries SET status = 'sending', locked_at = ?, retry_count = 0 WHERE id = ?",
        {"lk": stale_at, "id": dlv.id},
    )
    recovered = await service.retry_failed_email_deliveries()
    assert recovered["sent"] == 1
    after_recover = await repo.get_email_delivery(ann.id, u.id)
    assert after_recover is not None and after_recover.retry_count == 1

    # 过期 locked_at 的旧 worker 回写不得覆盖已成功的 sent 状态
    overwritten = await repo.complete_email_delivery(
        dlv.id,
        expected_locked_at=stale_at,
        status="failed",
        error="late failure",
        retry_count=2,
        next_retry_at=None,
        sent_at=None,
    )
    assert overwritten is False
    still_sent = await repo.get_email_delivery(ann.id, u.id)
    assert still_sent is not None and still_sent.status == "sent"

    # retry_count 已达上限 - 1 时释放锁应标记终态 failed（next_retry_at=NULL）不再抢占
    await db.execute(
        "UPDATE email_deliveries SET status = 'sending', locked_at = NULL, retry_count = 2, error = NULL WHERE id = ?",
        {"id": dlv.id},
    )
    exhausted = await service.retry_failed_email_deliveries()
    assert exhausted == {"sent": 0, "failed": 0, "skipped": 0}
    dead = await repo.get_email_delivery(ann.id, u.id)
    assert (
        dead is not None
        and dead.status == "failed"
        and dead.retry_count == 3
        and dead.next_retry_at is None
        and dead.error == "lock_expired"
    )


async def test_archive_skips_unsent_emails(db: SqliteAdapter) -> None:
    users = UserRepository(db)
    u = await _add_user(users, "carol", "carol@x.test")
    repo = NotificationRepository(db)
    service = NotificationService(repo, users, email_provider=LogEmailProvider())
    ann, _ = await service.publish_announcement(
        title="Cancel me", content="Body", created_by="adm", send_email=True
    )
    await service.archive_announcement(ann.id)
    dlv = await repo.get_email_delivery(ann.id, u.id)
    assert dlv is not None and dlv.status == "skipped" and dlv.error == "announcement_archived"


async def test_unconfigured_smtp_marks_skipped_and_caps_buffer(db: SqliteAdapter) -> None:
    class _EmptyConfig:
        async def get_group_current(self, keys: Any) -> dict[str, Any]:
            return {k: None for k in keys}

    provider = SmtpEmailProvider(_EmptyConfig())  # type: ignore[arg-type]
    users = UserRepository(db)
    u = await _add_user(users, "dave", "dave@x.test")
    repo = NotificationRepository(db)
    service = NotificationService(repo, users, email_provider=provider)
    ann, _ = await service.publish_announcement(
        title="No SMTP", content="Body", created_by="adm", send_email=True
    )
    dlv = await repo.get_email_delivery(ann.id, u.id)
    assert dlv is not None and dlv.status == "skipped"
    assert await service.send_email_deliveries(ann.id) == {"sent": 0, "failed": 0, "skipped": 0}
    assert provider.sent == []

    # 缓冲上限 200，防止内存泄漏
    for i in range(250):
        await provider.send(EmailMessage(to=f"x{i}@x.test", subject="s", body="b"))
    assert len(provider.sent) == 200


async def test_batch_skip_when_smtp_disabled_mid_dispatch(db: SqliteAdapter) -> None:
    class _ToggleProvider:
        def __init__(self) -> None:
            self.configured = True

        async def is_configured(self) -> bool:
            return self.configured

        async def send(self, message: EmailMessage) -> None:
            raise AssertionError(f"should not send: {message.to}")

    provider = _ToggleProvider()
    users = UserRepository(db)
    created = [await _add_user(users, f"s{i}", f"s{i}@x.test") for i in range(5)]
    repo = NotificationRepository(db)
    service = NotificationService(repo, users, email_provider=provider)
    ann, _ = await service.publish_announcement(
        title="Batch skip", content="Body", created_by="adm", send_email=True
    )
    provider.configured = False
    result = await service.send_email_deliveries(ann.id)
    assert result == {"sent": 0, "failed": 0, "skipped": 5}
    for u in created:
        dlv = await repo.get_email_delivery(ann.id, u.id)
        assert dlv is not None and dlv.status == "skipped" and dlv.locked_at is None
