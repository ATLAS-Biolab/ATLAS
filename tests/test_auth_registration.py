"""Registration validation + profile fields."""

from __future__ import annotations

import pytest
from apps.web_api.app_factory import create_app
from core.auth.errors import AuthError
from core.auth.password import Pbkdf2PasswordHasher
from core.auth.repository import AuthIdentityRepository, AuthSessionRepository, UserRepository
from core.auth.service import AuthService
from core.auth.validation import (
    normalize_email,
    normalize_nickname,
    normalize_username,
    validate_password,
)
from core.storage.adapters.sqlite import SqliteAdapter
from core.storage.migration import MigrationManager
from fastapi.testclient import TestClient
from tests.conftest import register_payload


def test_username_rules() -> None:
    assert normalize_username("Alice_1") == "Alice_1"
    assert normalize_username("abcdefghijk") == "abcdefghijk"  # 11
    with pytest.raises(AuthError):
        normalize_username("1bad")
    with pytest.raises(AuthError):
        normalize_username("ab")
    with pytest.raises(AuthError):
        normalize_username("abcdefghijkl")  # 12


def test_password_rules() -> None:
    validate_password("secret123")
    with pytest.raises(AuthError) as short:
        validate_password("short1")
    assert short.value.code == "password_too_short"
    assert short.value.params == {"min": 8}
    with pytest.raises(AuthError) as weak:
        validate_password("longpassword")
    assert weak.value.code == "password_needs_letter_and_digit"


def test_email_and_nickname_rules() -> None:
    assert normalize_email("  Foo@Example.COM ") == "foo@example.com"
    assert normalize_nickname("  小明 ") == "小明"
    with pytest.raises(AuthError):
        normalize_email("not-an-email")
    with pytest.raises(AuthError):
        normalize_nickname("   ")


@pytest.mark.asyncio
async def test_register_requires_unique_email_and_stores_profile() -> None:
    db = SqliteAdapter(":memory:")
    await db.connect()
    await MigrationManager(db).upgrade()
    service = AuthService(
        users=UserRepository(db),
        sessions=AuthSessionRepository(db),
        hasher=Pbkdf2PasswordHasher(iterations=100_000),
    )
    user = await service.register(
        username="alice",
        password="secret123",
        email="alice@example.test",
        nickname="爱丽丝",
    )
    assert user.nickname == "爱丽丝"
    assert user.email == "alice@example.test"
    assert user.avatar_url is None
    assert user.password_hash.startswith("pbkdf2_sha256$")

    with pytest.raises(AuthError) as dup_email:
        await service.register(
            username="alice2",
            password="secret123",
            email="alice@example.test",
            nickname="Other",
        )
    assert dup_email.value.code == "email_taken"
    identities = AuthIdentityRepository(db)
    assert await identities.list_for_user(user.id) == []
    await db.disconnect()


def test_register_api_accepts_profile_fields(tmp_path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'reg.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        resp = client.post(
            "/api/auth/register",
            json=register_payload("newuser", nickname="新用户", email="new@example.test"),
        )
        assert resp.status_code == 200
        body = resp.json()["user"]
        assert body["nickname"] == "新用户"
        assert body["email"] == "new@example.test"
        assert body.get("avatar_url") is None
        assert "password_hash" not in body

        login = client.post(
            "/api/auth/login",
            json={"username": "newuser", "password": "secret123"},
        )
        assert login.status_code == 200
        assert "password_hash" not in login.json()["user"]


def test_register_rejects_password_mismatch(tmp_path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'reg_mismatch.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        resp = client.post(
            "/api/auth/register",
            json=register_payload("mismatch", password_confirm="secret999"),
        )
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "password_confirm_mismatch"


def test_register_api_rejects_duplicate_email(tmp_path) -> None:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'reg_email.db'}"
    app = create_app(dsn=dsn)
    with TestClient(app) as client:
        first = client.post(
            "/api/auth/register",
            json=register_payload("userone", email="same@example.test"),
        )
        assert first.status_code == 200
        dup = client.post(
            "/api/auth/register",
            json=register_payload("usertwo", email="Same@Example.test"),
        )
        assert dup.status_code == 400
        assert dup.json()["detail"]["code"] == "email_taken"
