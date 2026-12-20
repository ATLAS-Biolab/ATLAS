"""Auth repositories."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from core.auth.credentials import new_session_secret, password_reset_code_key, session_storage_key
from core.auth.errors import AuthError
from core.auth.models import AuthIdentity, AuthSession, Role, User
from core.storage.repository import BaseRepository


def _now() -> datetime:
    return datetime.now(UTC)


def _dt_to_str(value: datetime) -> str:
    return value.isoformat()


def _str_to_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


class UserRepository(BaseRepository[User]):
    table = "users"

    @asynccontextmanager
    async def guard_credentials(self, user_id: str) -> AsyncIterator[None]:
        async with self._db.transaction():
            if self._db.dialect().name in {"postgres", "mysql"}:
                await self._db.fetch_one(
                    "SELECT id FROM users WHERE id = ? FOR UPDATE", {"id": user_id}
                )
            yield

    @asynccontextmanager
    async def guard_available(self, user_id: str) -> AsyncIterator[None]:
        async with self.guard_administration():
            await self._require_available(user_id)
            yield

    @asynccontextmanager
    async def guard_available_user(self, user_id: str) -> AsyncIterator[None]:
        """Serialize with this account's revocation without taking the admin guard."""
        async with self._db.transaction():
            if self._db.dialect().name == "postgres":
                # Block revocation, while allowing foreign-key checks for unrelated writes.
                await self._db.fetch_one(
                    "SELECT id FROM users WHERE id = ? FOR NO KEY UPDATE", {"id": user_id}
                )
            elif self._db.dialect().name == "mysql":
                await self._db.fetch_one(
                    "SELECT id FROM users WHERE id = ? FOR UPDATE", {"id": user_id}
                )
            await self._require_available(user_id)
            yield

    async def _require_available(self, user_id: str) -> None:
        user = await self.find_by_id(user_id)
        if user is not None and (
            user.account_state != "active" or not user.is_active or user.is_banned
        ):
            raise AuthError(
                "account_retired" if user.account_state != "active" else "account_disabled"
            )

    async def rehash_if_current(self, user_id: str, old_hash: str, new_hash: str) -> bool:
        changed = await self._db.execute(
            "UPDATE users SET password_hash = ? WHERE id = ? AND password_hash = ? "
            "AND is_active = 1 AND is_banned = 0",
            {"new": new_hash, "id": user_id, "old": old_hash},
        )
        return changed == 1

    async def expire_auth_challenges(self, user_id: str, email: str | None) -> None:
        for table in (
            "auth_security_grants",
            "auth_security_challenges",
        ):
            await self._db.execute(
                f"UPDATE {table} SET expires_at = 0 WHERE user_id = ?", {"id": user_id}
            )
        await self._db.execute(
            "UPDATE auth_challenges SET expires_at = 0 WHERE user_id = ?", {"id": user_id}
        )
        await self._db.execute(
            "UPDATE auth_signup_grants SET expires_at = 0 WHERE user_id = ?", {"id": user_id}
        )
        if email:
            await self._db.execute(
                "DELETE FROM auth_verification_codes WHERE key = ?",
                {"key": password_reset_code_key(email)},
            )

    @asynccontextmanager
    async def guard_administration(self) -> AsyncIterator[None]:
        async with self._db.transaction():
            await self._db.execute(
                "UPDATE auth_operation_guard SET revision = revision + 1 WHERE id = 1"
            )
            yield

    async def count_other_admins(self, user_id: str) -> int:
        row = await self._db.fetch_one(
            "SELECT COUNT(*) AS total FROM users WHERE id != ? AND role = ? "
            "AND is_active = 1 AND is_banned = 0",
            {"id": user_id, "admin": Role.ADMIN.value},
        )
        return int(row["total"]) if row else 0

    async def mark_instance_initialized(self, admin_id: str) -> None:
        await self._db.execute(
            "UPDATE auth_instance_setup SET completed = 1, admin_id = COALESCE(admin_id, ?), "
            "completed_at = COALESCE(completed_at, ?) WHERE id = 1",
            {"admin": admin_id, "at": int(_now().timestamp())},
        )

    async def find_by_username(self, username: str) -> User | None:
        return await self.find_one(username=username)

    async def find_by_ids(self, user_ids: Iterable[str]) -> dict[str, User]:
        """批量按 user_id 查询完整 User 实体，避免列表页 N+1 查库。"""
        ids = [uid for uid in dict.fromkeys(user_ids) if uid]
        if not ids:
            return {}
        result: dict[str, User] = {}
        chunk_size = 200
        for start in range(0, len(ids), chunk_size):
            batch = ids[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in batch)
            params = {f"id_{i}": uid for i, uid in enumerate(batch)}
            rows = await self._db.fetch_all(
                f"SELECT * FROM {self.table} WHERE id IN ({placeholders})",  # noqa: S608
                params,
            )
            for row in rows:
                user = self._row_to_entity(row)
                result[user.id] = user
        return result

    async def find_names_by_ids(self, user_ids: Iterable[str]) -> dict[str, tuple[str, str]]:
        """批量按 user_id 查询 (username, nickname)，供后台列表与详情展示使用。"""
        ids = [uid for uid in dict.fromkeys(user_ids) if uid]
        if not ids:
            return {}
        result: dict[str, tuple[str, str]] = {}
        chunk_size = 200
        for start in range(0, len(ids), chunk_size):
            batch = ids[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in batch)
            params = {f"id_{i}": uid for i, uid in enumerate(batch)}
            rows = await self._db.fetch_all(
                f"SELECT id, username, nickname FROM {self.table} WHERE id IN ({placeholders})",
                params,
            )
            for row in rows:
                result[str(row["id"])] = (
                    str(row.get("username") or ""),
                    str(row.get("nickname") or ""),
                )
        return result

    async def find_by_email(self, email: str) -> User | None:
        # 大小写不敏感；与注册 normalize_email(lower) 对齐
        row = await self._db.fetch_one(
            f"SELECT * FROM {self.table} WHERE lower(email) = lower(?) LIMIT 1",
            {"email": email},
        )
        return self._row_to_entity(row) if row else None

    async def count_non_guest(self) -> int:
        """平台活跃且未封禁用户总数，用于公告已读率快照分母。"""
        row = await self._db.fetch_one(
            f"SELECT COUNT(*) AS total FROM {self.table} "
            "WHERE is_active = 1 AND is_banned = 0 AND account_state = 'active'"
        )
        return int(row["total"]) if row is not None else 0

    async def list_notifiable_users(self) -> list[tuple[str, str]]:
        """可接收邮件通知的用户 (user_id, email)：启用、未封禁、正常态且邮箱已验证。"""
        rows = await self._db.fetch_all(
            f"""
            SELECT id, email FROM {self.table}
            WHERE is_active = 1 AND is_banned = 0 AND account_state = 'active'
              AND email_verified = 1 AND email IS NOT NULL AND email != ''
            """
        )
        return [(str(row["id"]), str(row["email"])) for row in rows]

    def _entity_to_row(self, entity: User) -> dict[str, Any]:
        return {
            "id": entity.id,
            "username": entity.username,
            "nickname": entity.nickname,
            "email": entity.email,
            "avatar_url": entity.avatar_url,
            "password_hash": entity.password_hash,
            "role": entity.role.value,
            "is_active": int(entity.is_active),
            "is_banned": int(entity.is_banned),
            "organization": entity.organization,
            "phone": entity.phone,
            "team_id": entity.team_id,
            "group_id": entity.group_id,
            "email_verified": int(entity.email_verified),
            "auth_epoch": entity.auth_epoch,
            "account_state": entity.account_state,
            "preferences": json.dumps(entity.preferences),
            "settings": json.dumps(entity.settings),
            "created_at": _dt_to_str(entity.created_at),
            "updated_at": _dt_to_str(entity.updated_at),
        }

    def _row_to_entity(self, row: dict[str, Any]) -> User:
        return _user_from_row(row)


class AuthIdentityRepository(BaseRepository[AuthIdentity]):
    table = "auth_identities"

    async def find_by_provider_subject(self, provider: str, subject: str) -> AuthIdentity | None:
        return await self.find_one(provider=provider, subject=subject)

    async def list_for_user(self, user_id: str) -> list[AuthIdentity]:
        return await self.find_all(user_id=user_id)

    def _entity_to_row(self, entity: AuthIdentity) -> dict[str, Any]:
        return {
            "id": entity.id,
            "user_id": entity.user_id,
            "provider": entity.provider,
            "subject": entity.subject,
            "profile": json.dumps(entity.profile),
            "created_at": _dt_to_str(entity.created_at),
            "updated_at": _dt_to_str(entity.updated_at),
        }

    def _row_to_entity(self, row: dict[str, Any]) -> AuthIdentity:
        return AuthIdentity(
            id=row["id"],
            user_id=row["user_id"],
            provider=row["provider"],
            subject=row["subject"],
            profile=json.loads(row.get("profile") or "{}"),
            created_at=_str_to_dt(row["created_at"]),
            updated_at=_str_to_dt(row["updated_at"]),
        )


class AuthSessionRepository(BaseRepository[AuthSession]):
    table = "auth_sessions"

    async def find_by_id(self, entity_id: str) -> AuthSession | None:
        session = await super().find_by_id(session_storage_key(entity_id))
        if session is not None:
            session.id = entity_id
        return session

    async def find_session_with_user(
        self, entity_id: str
    ) -> tuple[AuthSession, User | None] | None:
        """Fetch the auth session and joined user in 1 SQL round-trip."""
        row = await self._db.fetch_one(
            """
            SELECT
                s.id AS __s_id,
                s.user_id AS __s_user_id,
                s.expires_at AS __s_expires_at,
                s.created_at AS __s_created_at,
                s.is_active AS __s_is_active,
                u.*
            FROM auth_sessions s
            LEFT JOIN users u ON u.id = s.user_id
            WHERE s.id = ?
            """,
            {"id": session_storage_key(entity_id)},
        )
        if row is None:
            return None
        session = AuthSession(
            id=entity_id,
            user_id=row["__s_user_id"],
            expires_at=_str_to_dt(row["__s_expires_at"]),
            created_at=_str_to_dt(row["__s_created_at"]),
            is_active=bool(row["__s_is_active"]),
        )
        user = _user_from_row(row) if row.get("id") is not None else None
        return session, user

    async def update(self, entity_id: str, **fields: Any) -> AuthSession:
        return await super().update(session_storage_key(entity_id), **fields)

    async def list_active_sessions(self, user_id: str) -> list[AuthSession]:
        """Active rows for ``user_id`` ordered oldest-first for FIFO cap eviction."""
        rows = await self._db.fetch_all(
            "SELECT * FROM auth_sessions WHERE user_id = ? AND is_active = 1 "
            "ORDER BY created_at ASC, id ASC",
            {"user_id": user_id},
        )
        return [self._row_to_entity(row) for row in rows]

    async def deactivate_session_ids(self, storage_keys: list[str]) -> list[str]:
        """Deactivate specific active session storage keys; return revoked keys."""
        unique = list(dict.fromkeys(session_storage_key(key) for key in storage_keys if key))
        if not unique:
            return []
        placeholders = ", ".join("?" for _ in unique)
        params = {f"id_{i}": key for i, key in enumerate(unique)}
        await self._db.execute(
            "UPDATE auth_sessions SET is_active = 0 "  # noqa: S608
            f"WHERE is_active = 1 AND id IN ({placeholders})",
            params,
        )
        return unique

    async def deactivate_other_sessions(self, user_id: str, keep_id: str) -> list[str]:
        """Deactivate other active sessions; return their ids for revoke notify."""
        rows = await self._db.fetch_all(
            "SELECT id FROM auth_sessions WHERE user_id = ? AND id != ? AND is_active = 1",
            {"user_id": user_id, "id": session_storage_key(keep_id)},
        )
        revoked = [str(row["id"]) for row in rows]
        if not revoked:
            return []
        await self._db.execute(
            "UPDATE auth_sessions SET is_active = 0 WHERE user_id = ? AND id != ?",
            {"user_id": user_id, "id": session_storage_key(keep_id)},
        )
        return revoked

    async def deactivate_sessions_for_user(self, user_id: str) -> list[str]:
        """Deactivate every active session for the user; return ids for revoke notify."""
        return await self.deactivate_all_sessions(user_id)

    async def deactivate_all_sessions(self, user_id: str) -> list[str]:
        """Deactivate every active session of the user; return their ids."""
        rows = await self._db.fetch_all(
            "SELECT id FROM auth_sessions WHERE user_id = ? AND is_active = 1",
            {"user_id": user_id},
        )
        revoked = [str(row["id"]) for row in rows]
        if not revoked:
            return []
        await self._db.execute(
            "UPDATE auth_sessions SET is_active = 0 WHERE user_id = ? AND is_active = 1",
            {"user_id": user_id},
        )
        return revoked

    def _entity_to_row(self, entity: AuthSession) -> dict[str, Any]:
        return {
            "id": session_storage_key(entity.id),
            "user_id": entity.user_id,
            "expires_at": _dt_to_str(entity.expires_at),
            "created_at": _dt_to_str(entity.created_at),
            "is_active": int(entity.is_active),
        }

    def _row_to_entity(self, row: dict[str, Any]) -> AuthSession:
        return AuthSession(
            id=row["id"],
            user_id=row["user_id"],
            expires_at=_str_to_dt(row["expires_at"]),
            created_at=_str_to_dt(row["created_at"]),
            is_active=bool(row["is_active"]),
        )


def _user_from_row(row: dict[str, Any]) -> User:
    return User(
        id=row["id"],
        username=row["username"],
        nickname=str(row.get("nickname") or row["username"] or ""),
        email=row.get("email"),
        avatar_url=row.get("avatar_url"),
        password_hash=row["password_hash"] or "",
        role=Role(row["role"]),
        is_active=bool(row["is_active"]),
        is_banned=bool(row["is_banned"]),
        organization=row.get("organization"),
        phone=row.get("phone"),
        team_id=row.get("team_id"),
        group_id=row.get("group_id"),
        email_verified=bool(row.get("email_verified", 0)),
        auth_epoch=int(row.get("auth_epoch", 0)),
        account_state=str(row.get("account_state", "active")),
        preferences=json.loads(row.get("preferences") or "{}"),
        settings=json.loads(row.get("settings") or "{}"),
        created_at=_str_to_dt(row["created_at"]),
        updated_at=_str_to_dt(row["updated_at"]),
    )


def new_user_id() -> str:
    return f"user_{uuid4().hex}"


def new_auth_session_id() -> str:
    return new_session_secret()


def new_auth_identity_id() -> str:
    return f"ident_{uuid4().hex[:12]}"
