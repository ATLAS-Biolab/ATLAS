"""Password change / forgot-reset / public-config / avatar / notification-email API tests."""

from __future__ import annotations

import asyncio
import io
import re

from apps.web_api.app_factory import create_app
from core.auth.models import Role
from core.config.models import AtlasSettings, DatabaseConfig, StorageConfig
from fastapi.testclient import TestClient
from PIL import Image
from tests.conftest import csrf_headers, register_and_login, register_payload

ADMIN_NOTIFICATIONS_URL = "/api/auth/admin/notifications"


def _register_admin(client: TestClient, username: str) -> str:
    container = client.app.state.container

    async def setup() -> None:
        await container.auth.register(
            username=username,
            password="secret123",
            email=f"{username}@example.test",
            nickname=username,
            role=Role.ADMIN,
        )

    asyncio.run(setup())
    login = client.post("/api/auth/login", json={"username": username, "password": "secret123"})
    assert login.status_code == 200
    return login.json()["auth_session_id"]


def _png_bytes(size: tuple[int, int] = (100, 100)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def _extract_reset_code(container, email: str) -> str:
    """从 SMTP 未配置的 log 降级缓冲里取验证码（SmtpEmailProvider.sent）。"""
    mails = [m for m in container.email.sent if m.to == email]
    assert mails, f"no reset email recorded for {email}"
    match = re.search(r"\b(\d{6})\b", mails[-1].body)
    assert match is not None
    return match.group(1)


def test_legacy_change_password_route_removed(tmp_path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'change_pw.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        headers = register_and_login(client, "chg-user")
        removed = client.post(
            "/api/auth/change-password",
            headers=headers,
            json={
                "current_password": "secret123",
                "new_password": "newpass456",
                "password_confirm": "newpass456",
            },
        )
        assert removed.status_code == 404


def test_forgot_password_full_flow(tmp_path, monkeypatch) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'forgot_pw.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        headers = register_and_login(client, "rst-user")
        email = "rst_user@example.test"  # register_payload 默认邮箱（- 转 _）
        container = app.state.container

        async def prepare_email():
            await container.platform_config.set_many(
                {"email.smtp": "smtp.example.test", "email.from": "atlas@example.test"}
            )
            account = await container.users.find_by_email(email)
            await container.users.update(account.id, email_verified=1)

        client.portal.call(prepare_email)

        async def capture_mail(message):
            container.email.sent.append(message)

        monkeypatch.setattr(container.email, "send", capture_mail)

        requested = client.post("/api/auth/forgot-password", json={"email": email})
        assert requested.status_code == 200
        assert requested.json() == {"status": "ok"}

        # 未注册邮箱同样 200（防枚举），但不发邮件
        ghost = client.post("/api/auth/forgot-password", json={"email": "ghost@example.test"})
        assert ghost.status_code == 200
        container = app.state.container
        assert not [m for m in container.email.sent if m.to == "ghost@example.test"]

        code = _extract_reset_code(container, email)
        wrong_code = "000000" if code != "000000" else "000001"
        bad = client.post(
            "/api/auth/forgot-password/confirm",
            json={
                "email": email,
                "code": wrong_code,
                "new_password": "newpass789",
                "password_confirm": "newpass789",
            },
        )
        assert bad.status_code == 400
        assert bad.json()["detail"]["code"] == "invalid_or_expired_code"

        confirm = client.post(
            "/api/auth/forgot-password/confirm",
            json={
                "email": email,
                "code": code,
                "new_password": "newpass789",
                "password_confirm": "newpass789",
            },
        )
        assert confirm.status_code == 200
        assert confirm.json() == {"status": "ok"}

        # 重置踢掉全部会话；旧密码失效、新密码可登录
        assert client.get("/api/auth/me", headers=headers).status_code == 401
        relogin = client.post(
            "/api/auth/login", json={"username": "rst-user", "password": "newpass789"}
        )
        assert relogin.status_code == 200
        old = client.post("/api/auth/login", json={"username": "rst-user", "password": "secret123"})
        assert old.status_code == 401


def test_forgot_password_rate_limited_by_ip(tmp_path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'forgot_rl.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        limiter = client.app.state.container.password_reset_rate_limiter
        limiter._max_requests = 2  # noqa: SLF001
        limiter._window_seconds = 3600.0  # noqa: SLF001
        for _ in range(2):
            resp = client.post("/api/auth/forgot-password", json={"email": "rl@example.test"})
            assert resp.status_code == 200
        blocked = client.post("/api/auth/forgot-password", json={"email": "rl@example.test"})
        assert blocked.status_code == 429


def test_public_config_reflects_registration_and_email_setup(tmp_path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'public_cfg.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        initial = client.get("/api/auth/public-config")
        assert initial.status_code == 200
        assert initial.json() == {
            "email_configured": False,
            "registration_mode": "open",
            "login_methods": ["password"],
            "google_enabled": False,
            "bootstrap_available": False,
        }

        admin_headers = csrf_headers(_register_admin(client, "cfg_admin"))
        partial = client.patch(
            "/api/auth/admin/config/email.smtp",
            headers=admin_headers,
            json={"value": "smtp.example.test"},
        )
        assert partial.status_code == 400
        both = client.patch(
            "/api/auth/admin/config",
            headers=admin_headers,
            json={
                "values": {
                    "email.smtp": "smtp.example.test",
                    "email.from": "noreply@example.test",
                }
            },
        )
        assert both.status_code == 200

        after = client.get("/api/auth/public-config")
        assert after.status_code == 200
        assert after.json()["email_configured"] is True
        assert after.json()["registration_mode"] == "open"


def test_avatar_upload_serve_and_reject_invalid_image(tmp_path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'avatar.db'}"
    settings = AtlasSettings(
        database=DatabaseConfig(url=dsn),
        storage=StorageConfig(root=str(tmp_path / "storage")),
    )
    app = create_app(settings, dsn=dsn)
    with TestClient(app) as client:
        headers = register_and_login(client, "ava-user")

        uploaded = client.post(
            "/api/auth/avatar",
            headers=headers,
            files={"file": ("avatar.png", _png_bytes(), "image/png")},
        )
        assert uploaded.status_code == 200
        avatar_url = uploaded.json()["avatar_url"]
        assert avatar_url.startswith("/api/auth/avatars/")

        served = client.get(avatar_url)
        assert served.status_code == 200
        assert served.headers["content-type"].startswith("image/webp")
        assert "immutable" in served.headers["cache-control"]
        assert served.content[:4] == b"RIFF"  # WebP 容器头

        # 用户记录同步更新
        me = client.get("/api/auth/me", headers=headers)
        assert me.status_code == 200
        assert me.json()["user"]["avatar_url"] == avatar_url

        # 路径穿越 / 不存在的 key → 404
        assert client.get("/api/auth/avatars/%2E%2E/%2E%2E/atlas.db").status_code == 404
        assert client.get("/api/auth/avatars/avatars/nope/avatar.webp").status_code == 404

        bad = client.post(
            "/api/auth/avatar",
            headers=headers,
            files={"file": ("notes.txt", b"definitely not an image", "text/plain")},
        )
        assert bad.status_code == 400
        assert bad.json()["detail"]["code"] == "invalid_image"


def test_admin_app_config_masks_secret_values(tmp_path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'mask.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        admin_headers = csrf_headers(_register_admin(client, "mask_admin"))

        # 孤立写 email.password（无 smtp/from）返回 400
        assert (
            client.patch(
                "/api/auth/admin/config/email.password",
                headers=admin_headers,
                json={"value": "smtp-secret-123"},
            ).status_code
            == 400
        )

        patched = client.patch(
            "/api/auth/admin/config",
            headers=admin_headers,
            json={
                "values": {
                    "email.smtp": "smtp.example.test",
                    "email.from": "noreply@example.test",
                    "email.password": "smtp-secret-123",
                }
            },
        )
        assert patched.status_code == 200
        # PATCH 响应不回显明文
        assert patched.json()["effective"]["email.password"] == "********"
        assert "smtp-secret-123" not in patched.text

        # 已配置 smtp/from 后，单独更新 email.password 响应同样脱敏
        rotated = client.patch(
            "/api/auth/admin/config/email.password",
            headers=admin_headers,
            json={"value": "smtp-secret-456"},
        )
        assert rotated.status_code == 200
        assert rotated.json()["value"] == "********"

        cfg = client.get("/api/auth/admin/config", headers=admin_headers)
        assert cfg.status_code == 200
        assert cfg.json()["effective"]["email.password"] == "********"
        assert cfg.json()["overrides"]["email.password"] == "********"
        assert "smtp-secret-456" not in cfg.text
        assert client.get("/api/auth/admin/app-config", headers=admin_headers).status_code == 404

        # 非 secret 键行为不变：snapshot 与响应回显明文
        assert cfg.json()["effective"]["email.smtp"] == "smtp.example.test"


def test_admin_notification_send_email_delivers_via_log_fallback(tmp_path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'ntf_email.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        container = app.state.container
        client.post("/api/auth/register", json=register_payload("mail-user"))
        login = client.post(
            "/api/auth/login", json={"username": "mail-user", "password": "secret123"}
        )
        assert login.status_code == 200
        user_id = login.json()["user"]["id"]
        asyncio.run(
            container.auth.register(
                username="uv-user",
                password="secret123",
                email="uv@example.test",
                nickname="UV",
            )
        )
        uv_user = asyncio.run(container.users.find_by_username("uv-user"))
        assert uv_user is not None
        uv_user_id = uv_user.id
        asyncio.run(container.users.update(user_id, email_verified=1))
        admin_headers = csrf_headers(_register_admin(client, "ntf-admin"))

        created = client.post(
            ADMIN_NOTIFICATIONS_URL,
            json={"title": "系统维护", "content": "今晚升级", "send_email": True},
            headers=admin_headers,
        )
        assert created.status_code == 201
        notification_id = created.json()["id"]
        assert created.json()["send_email"] is True

        # 路由内是 fire-and-forget；显式收敛（SMTP 未配置时直接记 skipped，不再误标 sent）
        asyncio.run(container.notifications.send_email_deliveries(notification_id))

        async def _delivery(uid: str):
            return await container.notifications._repo.get_email_delivery(  # noqa: SLF001
                notification_id, uid
            )

        delivery = asyncio.run(_delivery(user_id))
        assert delivery is not None
        assert delivery.status == "skipped"
        assert delivery.error == "smtp_not_configured"
        # 未验证邮箱不生成邮件投递
        assert asyncio.run(_delivery(uv_user_id)) is None
