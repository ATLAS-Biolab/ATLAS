"""Authentication service."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from core.auth.errors import AuthError
from core.auth.models import AuthSession, Role, User
from core.auth.password import PasswordHasher
from core.auth.repository import (
    AuthSessionRepository,
    UserRepository,
    new_auth_session_id,
    new_user_id,
)
from core.auth.validation import (
    normalize_email,
    normalize_nickname,
    normalize_organization,
    normalize_username,
    validate_password,
)
from core.session.ids import AuthSessionId

__all__ = ["AuthError", "AuthService", "SessionFailReason"]

SessionFailReason = Literal[
    "invalid_session",
    "session_expired",
    "session_revoked",
    "account_disabled",
]

_TOUCH_MIN = timedelta(seconds=60)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _deep_merge_settings(base: dict, patch: dict) -> dict:
    result = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge_settings(result[key], value)
        else:
            result[key] = value
    return result


class AuthService:
    def __init__(
        self,
        *,
        users: UserRepository,
        sessions: AuthSessionRepository,
        hasher: PasswordHasher,
        session_ttl_hours: int = 168,
        absolute_session_ttl_hours: int = 720,
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._hasher = hasher
        self._session_ttl = timedelta(hours=session_ttl_hours)
        self._absolute_ttl = timedelta(hours=absolute_session_ttl_hours)

    async def register(
        self,
        *,
        username: str,
        password: str,
        email: str,
        nickname: str,
        role: Role = Role.USER,
        avatar_url: str | None = None,
        organization: str | None = None,
        email_verified: bool = False,
    ) -> User:
        username = normalize_username(username)
        nickname = normalize_nickname(nickname)
        email = normalize_email(email)
        if password or not email_verified:
            validate_password(password)
        existing = await self._users.find_by_username(username)
        if existing is not None:
            raise AuthError("username_taken")
        existing_email = await self._users.find_by_email(email)
        if existing_email is not None:
            raise AuthError("email_taken")
        now = datetime.now(UTC)
        user = User(
            id=new_user_id(),
            username=username,
            nickname=nickname,
            email=email,
            avatar_url=avatar_url,
            organization=normalize_organization(organization),
            password_hash=(await asyncio.to_thread(self._hasher.hash, password))
            if password
            else "",
            email_verified=email_verified,
            role=role,
            created_at=now,
            updated_at=now,
        )
        try:
            if role == Role.ADMIN:
                async with self._users.guard_administration():
                    created = await self._users.create(user)
                    await self._users.mark_instance_initialized(created.id)
                    return created
            return await self._users.create(user)
        except Exception as exc:
            # 并发注册时可能越过前置查询，靠唯一索引兜底
            msg = str(exc).lower()
            if "unique" in msg or "duplicate" in msg:
                if "email" in msg:
                    raise AuthError("email_taken") from exc
                if "username" in msg:
                    raise AuthError("username_taken") from exc
                raise AuthError("username_or_email_taken") from exc
            raise

    async def login(self, *, username: str, password: str) -> tuple[AuthSessionId, User, list[str]]:
        """Return (new_session_id, user, revoked_auth_session_ids)."""
        return await self.issue_session(
            await self.authenticate_password(username=username, password=password)
        )

    async def authenticate_password(self, *, username: str, password: str) -> User:
        identifier = username.strip()
        user = (
            await self._users.find_by_email(identifier)
            if "@" in identifier
            else await self._users.find_by_username(identifier)
        )
        if user is None or not user.is_active or user.is_banned or user.account_state != "active":
            raise AuthError("invalid_credentials")
        # OAuth-only 账号无本地密码，禁止走密码登录
        if not user.password_hash:
            raise AuthError("invalid_credentials")
        if not await asyncio.to_thread(self._hasher.verify, password, user.password_hash):
            raise AuthError("invalid_credentials")
        if self._hasher.needs_rehash(user.password_hash):
            upgraded = await asyncio.to_thread(self._hasher.hash, password)
            if not await self._users.rehash_if_current(user.id, user.password_hash, upgraded):
                raise AuthError("invalid_credentials")
            user = user.model_copy(update={"password_hash": upgraded})
        return user

    async def issue_session(self, user: User) -> tuple[AuthSessionId, User, list[str]]:
        async with self._users.guard_credentials(user.id):
            current = await self._users.find_by_id(user.id)
            if (
                current is None
                or current.password_hash != user.password_hash
                or current.email != user.email
                or current.auth_epoch != user.auth_epoch
            ):
                raise AuthError("invalid_credentials")
            user = current
            if not user.is_active or user.is_banned or user.account_state != "active":
                raise AuthError("invalid_credentials")
            now = datetime.now(UTC)
            session = AuthSession(
                id=new_auth_session_id(),
                user_id=user.id,
                expires_at=now + self._session_ttl,
                created_at=now,
            )
            await self._sessions.create(session)
            # 固定单端登录：新登录始终吊销同账号其余会话，保留 revoked 通知列表。
            revoked = await self._sessions.deactivate_other_sessions(user.id, session.id)
            return AuthSessionId(session.id), user, revoked

    async def _prune_expired_active(self, user_id: str, now: datetime) -> list[AuthSession]:
        """Deactivate expired rows still marked active; return live rows oldest-first."""
        active = await self._sessions.list_active_sessions(user_id)
        live: list[AuthSession] = []
        expired: list[str] = []
        for item in active:
            if _utc(item.expires_at) < now or _utc(item.created_at) + self._absolute_ttl < now:
                expired.append(item.id)
            else:
                live.append(item)
        if expired:
            await self._sessions.deactivate_session_ids(expired)
        return live

    async def count_active_sessions(self, user_id: str) -> int:
        return len(await self._prune_expired_active(user_id, datetime.now(UTC)))

    async def logout_other_sessions(
        self, user_id: str, keep_session_id: AuthSessionId
    ) -> list[str]:
        """Sign out every other device for this user while keeping ``keep_session_id``."""
        await self._prune_expired_active(user_id, datetime.now(UTC))
        return await self._sessions.deactivate_other_sessions(user_id, str(keep_session_id))

    async def logout_all_sessions(self, user_id: str) -> list[str]:
        """Sign out every device for this user (including the caller's current session)."""
        await self._prune_expired_active(user_id, datetime.now(UTC))
        return await self._sessions.deactivate_all_sessions(user_id)

    async def logout(self, auth_session_id: AuthSessionId) -> None:
        session = await self._sessions.find_by_id(str(auth_session_id))
        if session is None:
            return
        await self._sessions.update(session.id, is_active=0)

    async def deactivate_sessions_for_user(self, user_id: str) -> list[str]:
        return await self._sessions.deactivate_sessions_for_user(user_id)

    async def resolve_user(self, auth_session_id: AuthSessionId) -> User | None:
        user, _reason = await self.resolve_user_with_reason(auth_session_id)
        return user

    async def resolve_user_with_reason(
        self, auth_session_id: AuthSessionId
    ) -> tuple[User | None, SessionFailReason | None]:
        if not str(auth_session_id).startswith("session_"):
            return None, "invalid_session"
        if hasattr(self._sessions, "find_session_with_user"):
            found = await self._sessions.find_session_with_user(str(auth_session_id))
            if found is None:
                return None, "invalid_session"
            session, user = found
            return await self._resolve_session(session, preloaded_user=user, user_loaded=True)
        session = await self._sessions.find_by_id(str(auth_session_id))
        return await self._resolve_session(session)

    async def resolve_session_reference(self, storage_key: str) -> User | None:
        """Resolve trusted server/scoped-token references, never a public login credential."""
        if not storage_key.startswith("auth_"):
            return None
        if hasattr(self._sessions, "find_session_with_user"):
            found = await self._sessions.find_session_with_user(storage_key)
            if found is None:
                return None
            session, user = found
            resolved, _reason = await self._resolve_session(
                session, preloaded_user=user, user_loaded=True, touch=False
            )
            return resolved
        session = await self._sessions.find_by_id(storage_key)
        user, _reason = await self._resolve_session(session, touch=False)
        return user

    async def _resolve_session(
        self,
        session: AuthSession | None,
        *,
        preloaded_user: User | None = None,
        user_loaded: bool = False,
        touch: bool = True,
    ) -> tuple[User | None, SessionFailReason | None]:
        if session is None:
            return None, "invalid_session"
        user = preloaded_user if user_loaded else await self._users.find_by_id(session.user_id)
        if user is None:
            return None, "invalid_session"
        if not user.is_active or user.is_banned or user.account_state != "active":
            if session.is_active:
                await self._sessions.deactivate_sessions_for_user(user.id)
            return None, "account_disabled"
        now = datetime.now(UTC)
        if _utc(session.expires_at) < now or _utc(session.created_at) + self._absolute_ttl < now:
            if session.is_active:
                await self._sessions.update(session.id, is_active=0)
            return None, "session_expired"
        if not session.is_active:
            return None, "session_revoked"
        if touch:
            await self._touch_session(session, now)
        return user, None

    async def _touch_session(self, session: AuthSession, now: datetime) -> None:
        """Idle sliding expiry: persist at most once per minute of activity."""
        new_exp = now + self._session_ttl
        if new_exp - _utc(session.expires_at) < _TOUCH_MIN:
            return
        await self._sessions.update(session.id, expires_at=new_exp.isoformat())

    async def get_user(self, user_id: str) -> User | None:
        return await self._users.find_by_id(user_id)

    async def find_user_by_email(self, email: str) -> User | None:
        return await self._users.find_by_email(normalize_email(email))

    async def change_password(
        self,
        user_id: str,
        *,
        current_password: str,
        new_password: str,
        keep_session_id: str | None,
    ) -> list[str]:
        """登录态改密；返回全部被撤销的旧登录（含当前）。"""
        async with self._users.guard_credentials(user_id):
            user = await self._users.find_by_id(user_id)
            if user is None:
                raise AuthError("user_not_found")
            # OAuth-only 账号无本地密码，须先走重置流程设置
            if not user.password_hash:
                raise AuthError("password_not_set")
            if not await asyncio.to_thread(
                self._hasher.verify, current_password, user.password_hash
            ):
                raise AuthError("invalid_current_password")
            if await asyncio.to_thread(self._hasher.verify, new_password, user.password_hash):
                raise AuthError("password_unchanged")
            validate_password(new_password)
            now = datetime.now(UTC)
            await self._users.update(
                user_id,
                password_hash=await asyncio.to_thread(self._hasher.hash, new_password),
                auth_epoch=user.auth_epoch + 1,
                updated_at=now.isoformat(),
            )
            if keep_session_id is not None:
                await self._users.expire_auth_challenges(user_id, user.email)
                return await self._sessions.deactivate_other_sessions(user_id, keep_session_id)
            await self._users.expire_auth_challenges(user_id, user.email)
            return await self._sessions.deactivate_sessions_for_user(user_id)

    async def merge_user_settings(self, user_id: str, patch: dict) -> User:
        user = await self._users.find_by_id(user_id)
        if user is None:
            raise AuthError("user_not_found")
        merged = _deep_merge_settings(user.settings, patch)
        now = datetime.now(UTC)
        return await self._users.update(
            user_id,
            settings=json.dumps(merged),
            updated_at=now.isoformat(),
        )

    async def replace_user_settings_section(
        self, user_id: str, section: str, value: dict[str, Any]
    ) -> User:
        """Atomically replace one top-level section of ``user.settings``.

        Unlike ``merge_user_settings`` (which deep-merges nested dicts and
        cannot remove pruned keys), this replaces ``settings[section]`` as a
        whole while leaving unrelated top-level sections intact.
        """
        user = await self._users.find_by_id(user_id)
        if user is None:
            raise AuthError("user_not_found")
        updated_settings = dict(user.settings)
        updated_settings[section] = dict(value)
        now = datetime.now(UTC)
        return await self._users.update(
            user_id,
            settings=json.dumps(updated_settings),
            updated_at=now.isoformat(),
        )

    async def merge_user_preferences(self, user_id: str, patch: dict) -> User:
        user = await self._users.find_by_id(user_id)
        if user is None:
            raise AuthError("user_not_found")
        merged = _deep_merge_settings(user.preferences, patch)
        now = datetime.now(UTC)
        return await self._users.update(
            user_id,
            preferences=json.dumps(merged),
            updated_at=now.isoformat(),
        )

    async def set_tool_permission_level(self, user_id: str, level: str) -> tuple[User, str]:
        from core.auth.permissions import normalize_level

        normalized = normalize_level(level)
        user = await self.merge_user_preferences(user_id, {"tool_permission_level": normalized})
        return user, normalized

    async def get_auto_approved_tools(self, user_id: str) -> list[str]:
        user = await self._users.find_by_id(user_id)
        if user is None:
            return []
        raw = user.preferences.get("auto_approved_tools")
        if not isinstance(raw, list):
            return []
        return [str(name) for name in raw if isinstance(name, str)]

    async def set_auto_approved_tools(self, user_id: str, tools: list[str]) -> User:
        unique = sorted(set(tools))
        return await self.merge_user_preferences(user_id, {"auto_approved_tools": unique})

    async def list_users(self) -> list[User]:
        return await self._users.find_all()

    async def update_profile(self, user_id: str, patch: dict[str, Any]) -> User:
        fields: dict[str, Any] = {"updated_at": datetime.now(UTC).isoformat()}
        if "nickname" in patch:
            fields["nickname"] = normalize_nickname(patch["nickname"])
        if "organization" in patch:
            fields["organization"] = normalize_organization(patch["organization"])
        return await self._users.update(user_id, **fields)

    async def update_user_admin_fields(
        self,
        user_id: str,
        *,
        role: Role | None = None,
        is_active: bool | None = None,
        is_banned: bool | None = None,
    ) -> tuple[User, list[str]]:
        if role is not None and role not in {Role.USER, Role.ADMIN}:
            raise AuthError("role_not_assignable")
        async with (
            self._users.guard_administration(),
            self._users.guard_credentials(user_id),
        ):
            user = await self._users.find_by_id(user_id)
            if user is None:
                raise AuthError("user_not_found")
            if user.account_state != "active":
                raise AuthError("account_retired")
            invalidates_admin = (
                user.role == Role.ADMIN
                and user.is_active
                and not user.is_banned
                and (
                    is_active is False
                    or is_banned is True
                    or (role is not None and role != Role.ADMIN)
                )
            )
            if invalidates_admin and not await self._users.count_other_admins(user_id):
                raise AuthError("last_active_admin")
            patch: dict[str, Any] = {"updated_at": datetime.now(UTC).isoformat()}
            if role is not None:
                patch["role"] = role.value
            if is_active is not None:
                patch["is_active"] = int(bool(is_active))
            if is_banned is not None:
                patch["is_banned"] = int(bool(is_banned))
            updated = await self._users.update(user_id, **patch)
            if updated.role == Role.ADMIN:
                await self._users.mark_instance_initialized(updated.id)
            revoked: list[str] = []
            if is_banned is True or is_active is False or (role is not None and role != user.role):
                updated = await self._users.update(user_id, auth_epoch=user.auth_epoch + 1)
                await self._users.expire_auth_challenges(user_id, user.email)
                revoked = await self._sessions.deactivate_sessions_for_user(user_id)
            return updated, revoked
