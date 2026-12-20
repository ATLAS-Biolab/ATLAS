"""Notifications v2 REST API — admin CRUD, image upload, email panel, and user HTTP pull."""

from __future__ import annotations

import asyncio
import io
from datetime import UTC, datetime, timedelta

import pytest
from apps.web_api.app_factory import create_app
from core.auth.models import Role
from core.config.models import AtlasSettings, AuthConfig, DatabaseConfig, StorageConfig
from core.providers.email_clients.log_email import LogEmailProvider
from fastapi.testclient import TestClient
from PIL import Image
from tests.conftest import csrf_headers, register_and_login

ADMIN_URL = "/api/auth/admin/notifications"
USER_URL = "/api/notifications"


@pytest.fixture
def notification_client(tmp_path):
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'notifications.db'}"
    settings = AtlasSettings(
        database=DatabaseConfig(url=dsn),
        auth=AuthConfig(),
        storage=StorageConfig(root=str(tmp_path / "storage")),
    )
    app = create_app(settings, dsn=dsn)
    with TestClient(app) as client:
        container = app.state.container
        user_headers = register_and_login(client, "ntf-user")

        async def _setup_admin() -> str:
            await container.auth.register(
                username="ntf-admin",
                password="secret123",
                email="ntf_admin@example.test",
                nickname="Admin Display",
                role=Role.ADMIN,
            )
            admin_user = await container.users.find_by_username("ntf-admin")
            assert admin_user is not None
            await container.users.update(admin_user.id, email_verified=1)
            return admin_user.id

        admin_id = asyncio.run(_setup_admin())
        admin_login = client.post(
            "/api/auth/login",
            json={"username": "ntf-admin", "password": "secret123"},
        )
        assert admin_login.status_code == 200
        admin_headers = csrf_headers(admin_login.json()["auth_session_id"])
        yield client, admin_headers, user_headers, admin_id


def _png_bytes(size: tuple[int, int] = (40, 20)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color=(20, 120, 220)).save(buf, format="PNG")
    return buf.getvalue()


def _create(client: TestClient, headers: dict, **overrides) -> dict:
    payload = {"title": "系统维护", "content": "今晚 24:00 停机维护", **overrides}
    resp = client.post(ADMIN_URL, json=payload, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_admin_create_stores_user_id_and_never_broadcasts_sse(notification_client) -> None:
    client, admin_headers, _, admin_id = notification_client
    container = client.app.state.container
    called = False

    async def _boom(_envelope):
        nonlocal called
        called = True
        raise AssertionError("notifications must not broadcast over SSE")

    container.fanout.broadcast = _boom
    created = _create(client, admin_headers, content="详情见 [博客](https://example.com/blog)")
    assert called is False
    assert created["id"].startswith("ann_")
    assert created["created_by"] == admin_id
    assert created["created_by_name"] == "Admin Display"
    assert "link_url" not in created and "link_label" not in created
    assert "level" not in created and "expired" not in created
    assert created["audience_snapshot_count"] == 2
    assert created["read_count"] == 0
    assert created["email_stats"]["total"] == 0


def test_admin_validation_and_archived_edit_blocked(notification_client) -> None:
    client, admin_headers, _, _ = notification_client
    bad_cover = client.post(
        ADMIN_URL,
        json={"title": "t", "content": "c", "cover_image_url": "javascript:alert(1)"},
        headers=admin_headers,
    )
    assert bad_cover.status_code == 400
    past_exp = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    bad_exp = client.post(
        ADMIN_URL,
        json={"title": "t", "content": "c", "expire_at": past_exp},
        headers=admin_headers,
    )
    assert bad_exp.status_code == 400

    for extra in (
        {"publish_at": past_exp},
        {"status": "draft"},
        {"audience": {"type": "all"}},
        {"link_url": "https://example.com"},
        {"link_label": "查看"},
        {"level": "info"},
    ):
        rejected = client.post(
            ADMIN_URL, json={"title": "t", "content": "c", **extra}, headers=admin_headers
        )
        assert rejected.status_code == 422

    assert (
        client.post(
            ADMIN_URL, json={"title": "bad\ntitle", "content": "c"}, headers=admin_headers
        ).status_code
        == 400
    )
    assert (
        client.post(
            ADMIN_URL, json={"title": "ok", "content": "   "}, headers=admin_headers
        ).status_code
        == 400
    )

    ann = _create(client, admin_headers)
    for field in ("title", "content", "category"):
        assert (
            client.patch(
                f"{ADMIN_URL}/{ann['id']}", json={field: None}, headers=admin_headers
            ).status_code
            == 400
        )
    assert (
        client.patch(
            f"{ADMIN_URL}/{ann['id']}", json={"content": "  "}, headers=admin_headers
        ).status_code
        == 400
    )
    assert client.post(f"{ADMIN_URL}/{ann['id']}/archive", headers=admin_headers).status_code == 200
    patch = client.patch(
        f"{ADMIN_URL}/{ann['id']}", json={"title": "edited"}, headers=admin_headers
    )
    assert patch.status_code == 409


def test_admin_image_upload_and_serving(notification_client) -> None:
    client, admin_headers, user_headers, _ = notification_client
    # 非管理员拒绝
    forbidden = client.post(
        f"{ADMIN_URL}/images",
        files={"file": ("a.png", _png_bytes(), "image/png")},
        headers=user_headers,
    )
    assert forbidden.status_code == 403

    uploaded = client.post(
        f"{ADMIN_URL}/images",
        files={"file": ("a.png", _png_bytes((2000, 1000)), "image/png")},
        headers=admin_headers,
    )
    assert uploaded.status_code == 201, uploaded.text
    url = uploaded.json()["image_url"]
    assert url.startswith("/api/notifications/images/notifications/")
    served = client.get(url)
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/webp"
    assert "immutable" in served.headers["cache-control"]

    # 损坏图片返回纯字符串 detail
    bad_img = client.post(
        f"{ADMIN_URL}/images",
        files={"file": ("bad.png", b"not-an-image", "image/png")},
        headers=admin_headers,
    )
    assert bad_img.status_code == 400
    assert isinstance(bad_img.json()["detail"], str)

    # 越界路径拒绝
    assert client.get(f"{USER_URL}/images/avatars/evil.webp").status_code == 404


def test_user_summary_history_read_and_read_all(notification_client) -> None:
    client, admin_headers, user_headers, _ = notification_client
    created = [_create(client, admin_headers, title=f"公告 {i}") for i in range(5)]

    summary = client.get(f"{USER_URL}/summary", headers=user_headers).json()
    assert summary["unread_count"] == 5
    # 仅返回最新 1 条公告，绝不返回多条
    assert summary["pending_modal"]["id"] == created[4]["id"]
    assert "pending_modals" not in summary and "has_more_modals" not in summary
    assert summary["latest_inbox"] is None
    assert "level" not in summary["pending_modal"]
    assert "expired" not in summary["pending_modal"]

    # dismiss-modals 接口已移除
    assert client.post(f"{USER_URL}/dismiss-modals", headers=user_headers).status_code == 404

    # 读完最新 1 条后，其余 4 条更早未读公告不再自动弹窗，但仍计入未读总数
    assert (
        client.post(f"{USER_URL}/{created[4]['id']}/read", headers=user_headers).status_code == 200
    )
    assert (
        client.delete(f"{USER_URL}/{created[4]['id']}/read", headers=user_headers).status_code
        == 405
    )
    s2 = client.get(f"{USER_URL}/summary", headers=user_headers).json()
    assert s2["unread_count"] == 4
    assert s2["pending_modal"] is None

    # 发布更新的公告后仅弹出最新这条
    a_new = _create(client, admin_headers, title="新公告", category="incident")
    s3 = client.get(f"{USER_URL}/summary", headers=user_headers).json()
    assert s3["unread_count"] == 5
    assert s3["pending_modal"]["id"] == a_new["id"]

    # 一键全部已读
    assert client.post(f"{USER_URL}/read-all", headers=user_headers).status_code == 200
    s4 = client.get(f"{USER_URL}/summary", headers=user_headers).json()
    assert s4["unread_count"] == 0
    assert s4["pending_modal"] is None
    assert client.get(f"{USER_URL}/history?tab=unread", headers=user_headers).json()["total"] == 0
    hist = client.get(f"{USER_URL}/history?tab=all", headers=user_headers).json()
    assert hist["total"] == 6
    assert all("level" not in item and "expired" not in item for item in hist["items"])


def test_admin_emails_list_retry_and_audit(notification_client) -> None:
    client, admin_headers, _, admin_id = notification_client
    container = client.app.state.container

    class _FailOnce:
        def __init__(self) -> None:
            self.fail = True

        async def is_configured(self) -> bool:
            return True

        async def send(self, message) -> None:
            if self.fail:
                raise RuntimeError("boom")

    flaky = _FailOnce()
    container.notifications._email_provider = flaky  # noqa: SLF001

    ann = _create(client, admin_headers, title="Mail", send_email=True)
    asyncio.run(container.notifications.send_email_deliveries(ann["id"]))

    emails = client.get(f"{ADMIN_URL}/{ann['id']}/emails?status=failed", headers=admin_headers)
    assert emails.status_code == 200
    assert emails.json()["stats"]["failed"] == 1
    assert emails.json()["total"] == 1

    container.notifications._email_provider = LogEmailProvider()  # noqa: SLF001
    retry = client.post(f"{ADMIN_URL}/{ann['id']}/emails/retry", headers=admin_headers)
    assert retry.status_code == 200
    assert retry.json()["retried"] == 1
    asyncio.run(container.notifications.send_email_deliveries(ann["id"]))

    after = client.get(f"{ADMIN_URL}/{ann['id']}/emails", headers=admin_headers).json()
    assert after["stats"]["sent"] == 1

    # 超过停止弹窗时间仍属 published，允许重发；已下线公告禁止重发
    past_iso = (datetime.now(UTC) - timedelta(minutes=1)).isoformat(timespec="microseconds")
    asyncio.run(
        container.db.execute(
            "UPDATE announcements SET expire_at = ? WHERE id = ?",
            {"exp": past_iso, "id": ann["id"]},
        )
    )
    past_popup_retry = client.post(f"{ADMIN_URL}/{ann['id']}/emails/retry", headers=admin_headers)
    assert past_popup_retry.status_code == 200

    assert client.post(f"{ADMIN_URL}/{ann['id']}/archive", headers=admin_headers).status_code == 200
    archived_retry = client.post(f"{ADMIN_URL}/{ann['id']}/emails/retry", headers=admin_headers)
    assert archived_retry.status_code == 409

    # 批量下线 / 删除并记录 ids 审计
    b1 = _create(client, admin_headers, title="B1")
    b2 = _create(client, admin_headers, title="B2")
    arch = client.post(
        f"{ADMIN_URL}/batch",
        json={"action": "archive", "ids": [b1["id"], b2["id"]]},
        headers=admin_headers,
    )
    assert arch.status_code == 200 and arch.json()["affected"] == 2
    dele = client.post(
        f"{ADMIN_URL}/batch",
        json={"action": "delete", "ids": [b1["id"], b2["id"]]},
        headers=admin_headers,
    )
    assert dele.status_code == 200 and dele.json()["affected"] == 2

    # 审计事件落库
    audit = asyncio.run(
        container.db.fetch_all(
            "SELECT action, reason FROM auth_security_events WHERE actor_id = ? AND action LIKE 'notification.%'",
            {"aid": admin_id},
        )
    )
    actions = {r["action"] for r in audit}
    assert {
        "notification.created",
        "notification.emails_retried",
        "notification.batch_archived",
        "notification.batch_deleted",
    }.issubset(actions)
    batch_reasons = [r["reason"] for r in audit if r["action"] == "notification.batch_deleted"]
    assert any(b1["id"] in reason and b2["id"] in reason for reason in batch_reasons)


def test_project_transfer_forwards_pending_join_requests(notification_client) -> None:
    client, _, owner, _ = notification_client
    new_owner = register_and_login(client, "new-own")
    applicant = register_and_login(client, "applicant")
    new_owner_id = client.get("/api/auth/me", headers=new_owner).json()["user"]["id"]

    pid = client.post("/api/projects", headers=owner, json={"name": "Bio"}).json()["project"]["id"]
    token = client.post(f"/api/projects/{pid}/invites", headers=owner).json()["token"]
    client.post(f"/api/project-invites/{token}/accept", headers=new_owner)
    client.put(
        f"/api/projects/{pid}/invite-settings", headers=owner, json={"join_mode": "approval"}
    )
    client.post(f"/api/project-invites/{token}/accept", headers=applicant)

    # 移交前新所有者没有审批通知
    assert client.get(f"{USER_URL}/history?tab=actionable", headers=new_owner).json()["total"] == 0
    tr = client.post(f"/api/projects/{pid}/transfer", json={"user_id": new_owner_id}, headers=owner)
    assert tr.status_code == 200, tr.text

    # 移交后旧所有者的待审批项自动标已读，新所有者收到且可直接同意
    assert client.get(f"{USER_URL}/history?tab=actionable", headers=owner).json()["total"] == 0
    act = client.get(f"{USER_URL}/history?tab=actionable", headers=new_owner).json()["items"]
    assert len(act) == 1
    assert [a["id"] for a in act[0]["actions"]] == ["approve", "reject"]
    ok = client.post(f"{USER_URL}/{act[0]['id']}/actions/approve", headers=new_owner)
    assert ok.status_code == 200
