"""M3 auth tests — AUTH-1/2."""

from __future__ import annotations

import pytest
from core.auth.credentials import session_storage_key
from core.auth.models import PermissionValue, Role
from core.auth.password import Pbkdf2PasswordHasher
from core.auth.permissions import PermissionManager
from core.auth.repository import AuthSessionRepository, UserRepository
from core.auth.service import AuthService
from core.storage.adapters.sqlite import SqliteAdapter
from core.storage.migration import MigrationManager


@pytest.fixture
async def auth_env():
    db = SqliteAdapter(":memory:")
    await db.connect()
    await MigrationManager(db).upgrade()
    hasher = Pbkdf2PasswordHasher(iterations=100_000)
    users = UserRepository(db)
    sessions = AuthSessionRepository(db)
    service = AuthService(users=users, sessions=sessions, hasher=hasher, session_ttl_hours=1)
    yield db, service, hasher
    await db.disconnect()


def test_auth1_password_roundtrip() -> None:
    hasher = Pbkdf2PasswordHasher(iterations=100_000)
    stored = hasher.hash("secret-password")
    assert hasher.verify("secret-password", stored)
    assert not hasher.verify("wrong-password", stored)


def test_auth2_needs_rehash_on_upgrade() -> None:
    old = Pbkdf2PasswordHasher(iterations=50_000)
    new = Pbkdf2PasswordHasher(iterations=100_000)
    stored = old.hash("secret-password")
    assert new.needs_rehash(stored)
    assert not old.needs_rehash(stored)


@pytest.mark.asyncio
async def test_register_and_login(auth_env) -> None:
    _, service, _ = auth_env
    user = await service.register(
        username="alice",
        password="pw123456",
        email="alice@example.test",
        nickname="Alice",
    )
    session_id, logged_in, revoked = await service.login(username="alice", password="pw123456")
    assert str(session_id).startswith("session_")
    assert logged_in.id == user.id
    assert logged_in.nickname == "Alice"
    assert revoked == []


@pytest.mark.asyncio
async def test_permission_manager_role_defaults() -> None:
    # 默认 auto：沙箱内与外部工具均自动放行
    manager = PermissionManager()
    assert manager.decide(role=Role.USER, tool_name="file_read") == PermissionValue.AUTO_APPROVE
    assert manager.decide(role=Role.USER, tool_name="bash") == PermissionValue.AUTO_APPROVE
    assert manager.decide(role=Role.ADMIN, tool_name="hpc_submit") == PermissionValue.AUTO_APPROVE
    # confirm 模式：沙箱内工具仍自动放行，仅外部高风险工具询问
    confirm = PermissionManager(level="confirm")
    assert confirm.decide(role=Role.USER, tool_name="bash") == PermissionValue.AUTO_APPROVE
    assert confirm.decide(role=Role.USER, tool_name="hpc_submit") == PermissionValue.ASK


@pytest.mark.asyncio
async def test_single_session_deactivates_old_session(auth_env) -> None:
    _, service, _ = auth_env
    await service.register(
        username="bob",
        password="pw123456",
        email="bob@example.test",
        nickname="Bob",
    )
    first_id, _, revoked0 = await service.login(username="bob", password="pw123456")
    assert revoked0 == []
    second_id, _, revoked1 = await service.login(username="bob", password="pw123456")
    assert first_id != second_id
    assert revoked1 == [session_storage_key(str(first_id))]
    assert await service.resolve_user(first_id) is None
    assert await service.resolve_user(second_id) is not None


@pytest.mark.asyncio
async def test_single_session_is_always_enforced(auth_env) -> None:
    db, _, hasher = auth_env
    from core.auth.repository import AuthSessionRepository, UserRepository

    users = UserRepository(db)
    sessions = AuthSessionRepository(db)
    with pytest.raises(TypeError):
        AuthService(
            users=users,
            sessions=sessions,
            hasher=hasher,
            session_ttl_hours=1,
            single_session=False,  # type: ignore[call-arg]
        )
    service = AuthService(users=users, sessions=sessions, hasher=hasher, session_ttl_hours=1)
    await service.register(
        username="carol",
        password="pw123456",
        email="carol@example.test",
        nickname="Carol",
    )
    first_id, _, revoked0 = await service.login(username="carol", password="pw123456")
    second_id, _, revoked1 = await service.login(username="carol", password="pw123456")
    assert revoked0 == []
    assert revoked1 == [session_storage_key(str(first_id))]
    assert first_id != second_id
    assert await service.resolve_user(first_id) is None
    assert await service.resolve_user(second_id) is not None


@pytest.mark.asyncio
async def test_set_tool_permission_level_persists_preference(auth_env) -> None:
    _, service, _ = auth_env
    user = await service.register(
        username="perm",
        password="pw123456",
        email="perm@example.test",
        nickname="Perm",
    )
    updated, normalized = await service.set_tool_permission_level(user.id, "confirm")
    assert normalized == "confirm"
    assert updated.preferences.get("tool_permission_level") == "confirm"
    # 非法值归一为默认 auto
    _, fallback = await service.set_tool_permission_level(user.id, "garbage")
    assert fallback == "auto"


@pytest.mark.asyncio
async def test_resolve_user_expires_and_deactivates(auth_env) -> None:
    _, service, _ = auth_env
    await service.register(
        username="expuser",
        password="pw123456",
        email="exp@example.test",
        nickname="Exp",
    )
    session_id, _, _ = await service.login(username="expuser", password="pw123456")
    session = await service._sessions.find_by_id(str(session_id))  # noqa: SLF001
    assert session is not None
    await service._sessions.update(session.id, expires_at="2000-01-01T00:00:00+00:00")  # noqa: SLF001
    user, reason = await service.resolve_user_with_reason(session_id)
    assert user is None
    assert reason == "session_expired"
    stored = await service._sessions.find_by_id(str(session_id))  # noqa: SLF001
    assert stored is not None
    assert stored.is_active is False
    user2, reason2 = await service.resolve_user_with_reason(session_id)
    assert user2 is None
    assert reason2 == "session_expired"


@pytest.mark.asyncio
async def test_resolve_user_slides_expiry_when_remaining_drops(auth_env) -> None:
    from datetime import UTC, datetime, timedelta

    _, service, _ = auth_env
    await service.register(
        username="slideuser",
        password="pw123456",
        email="slide@example.test",
        nickname="Slide",
    )
    session_id, _, _ = await service.login(username="slideuser", password="pw123456")
    near = datetime.now(UTC) + timedelta(minutes=30)
    await service._sessions.update(str(session_id), expires_at=near.isoformat())  # noqa: SLF001
    user, reason = await service.resolve_user_with_reason(session_id)
    assert user is not None
    assert reason is None
    stored = await service._sessions.find_by_id(str(session_id))  # noqa: SLF001
    assert stored is not None
    assert stored.expires_at > datetime.now(UTC) + timedelta(minutes=50)


@pytest.mark.asyncio
async def test_ban_revokes_sessions(auth_env) -> None:
    _, service, _ = auth_env
    registered = await service.register(
        username="banuser",
        password="pw123456",
        email="ban@example.test",
        nickname="Ban",
    )
    session_id, _, _ = await service.login(username="banuser", password="pw123456")
    _user, revoked = await service.update_user_admin_fields(registered.id, is_banned=True)
    assert session_storage_key(str(session_id)) in revoked
    user, reason = await service.resolve_user_with_reason(session_id)
    assert user is None
    assert reason == "account_disabled"
