"""Account directory and audited, recently authenticated administrator actions."""

from __future__ import annotations

from datetime import datetime

from core.auth.account_security import AccountSecurity
from core.auth.errors import AuthError
from core.auth.models import Role, User, is_admin_role


def managed_user(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "nickname": user.nickname,
        "email": user.email,
        "email_verified": user.email_verified,
        "organization": user.organization,
        "avatar_url": user.avatar_url,
        "role": user.role.value,
        "is_active": user.is_active,
        "account_state": user.account_state,
        "is_banned": user.is_banned,
        "has_password": bool(user.password_hash),
        "created_at": user.created_at.isoformat(),
        "updated_at": user.updated_at.isoformat(),
    }


class UserAdministration:
    def __init__(self, security: AccountSecurity) -> None:
        self.security = security
        self.db, self.users = security.db, security.users

    async def directory(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        q: str = "",
        role: str | None = None,
        status: str | None = None,
        email_verified: bool | None = None,
    ) -> dict:
        conditions, params = ["1 = 1"], {}
        if q.strip():
            term = q.strip().lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
            conditions.append(
                "("
                + " OR ".join(
                    f"lower({field}) LIKE ? ESCAPE '!'"
                    for field in ("username", "nickname", "email", "organization")
                )
                + ")"
            )
            params.update({f"q{i}": f"%{term}%" for i in range(4)})
        if role:
            conditions.append("role = ?")
            params["role"] = role
        status_sql = {
            "normal": "is_active = 1 AND is_banned = 0",
            "disabled": "is_active = 0 AND is_banned = 0 AND account_state = 'active'",
            "retired": "account_state <> 'active'",
            "banned": "is_banned = 1",
        }
        if status:
            conditions.append(status_sql[status])
        for field, value in (("email_verified", email_verified),):
            if value is not None:
                conditions.append(f"{field} = ?")
                params[field] = int(value)
        where = " AND ".join(conditions)
        count = await self.db.fetch_one(
            f"SELECT COUNT(*) AS total FROM users WHERE {where}", params
        )
        rows = await self.db.fetch_all(
            "SELECT id, username, nickname, email, email_verified, organi"
            "zation, avatar_url, "
            "role, is_active, is_banned, account_state, created_at, updated_at, "
            "CASE WHEN password_hash IS NULL OR password_hash = '' THEN 0 ELSE 1 END "
            f"AS has_password FROM users WHERE {where} "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            {**params, "limit": page_size, "offset": (page - 1) * page_size},
        )
        for row in rows:
            for key in ("is_active", "is_banned", "email_verified", "has_password"):
                row[key] = bool(row[key])
            for key in ("created_at", "updated_at"):
                row[key] = datetime.fromisoformat(row[key]).isoformat()
        return {"items": rows, "total": int(count["total"]), "page": page, "page_size": page_size}

    async def detail(self, user_id: str) -> dict:
        user = await self.users.find_by_id(user_id)
        if user is None:
            raise AuthError("user_not_found")
        event = await self.db.fetch_one(
            "SELECT created_at, reason FROM auth_security_events WHERE target_id = ? "
            "AND action = 'login.succeeded' AND outcome = 'success' "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            {"id": user_id},
        )
        last_login = None
        if event:
            last_login = {"created_at": event["created_at"]}
        deletion = await self.db.fetch_one(
            "SELECT state,attempts,last_error,updated_at FROM auth_deletions WHERE user_id = ?",
            {"user": user_id},
        )
        return {"user": managed_user(user), "last_login": last_login, "deletion": deletion}

    async def update(
        self,
        actor_id: str,
        session_id: str,
        user_id: str,
        *,
        changes: dict,
        expected_updated_at: str,
        reason: str,
    ) -> tuple[User, list[str]]:
        reason = reason.strip()
        if not 1 <= len(reason) <= 500:
            raise AuthError("admin_reason_required")
        changes = {key: value for key, value in changes.items() if value is not None}
        if not changes or set(changes) - {"role", "is_active", "is_banned"}:
            raise AuthError("admin_change_invalid")
        if "role" in changes and changes["role"] not in {"user", "admin"}:
            raise AuthError("role_not_assignable")
        if any(type(value) is not bool for key, value in changes.items() if key != "role"):
            raise AuthError("admin_change_invalid")
        async with (
            self.users.guard_administration(),
            self.users.guard_credentials(actor_id),
            self.users.guard_credentials(user_id),
        ):
            actor = await self.security.proofs.current(actor_id, session_id)
            if not is_admin_role(actor.role):
                raise AuthError("admin_required")
            user = await self.users.find_by_id(user_id)
            if user is None:
                raise AuthError("user_not_found")
            if user.updated_at.isoformat() != expected_updated_at:
                raise AuthError("user_changed")
            if actor_id == user_id and (
                changes.get("role") == "user"
                or changes.get("is_active") is False
                or changes.get("is_banned") is True
            ):
                raise AuthError("self_admin_change")
            if all(getattr(user, key) == value for key, value in changes.items()):
                raise AuthError("admin_change_invalid")
            updated, revoked = await self.security.auth.update_user_admin_fields(
                user_id,
                **{**changes, **({"role": Role(changes["role"])} if "role" in changes else {})},
            )
            for field, value in changes.items():
                before = getattr(user, field)
                if before == value:
                    continue
                action = {
                    "role": f"account.role_changed.{user.role.value}_to_{value}",
                    "is_active": "account.enabled" if value else "account.disabled",
                    "is_banned": "account.banned" if value else "account.unbanned",
                }[field]
                await self.security.events.record(
                    action, actor_id=actor_id, target_id=user_id, reason=reason
                )
            return updated, revoked
