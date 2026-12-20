"""Recent authentication and purpose-bound account verification receipts."""

from __future__ import annotations

import asyncio
import re
import secrets
import time
from typing import Literal

from core.auth.admission import token_digest
from core.auth.credentials import session_storage_key
from core.auth.enrollment import AccountEnrollment
from core.auth.errors import AuthError
from core.auth.models import User
from core.auth.password import PasswordHasher
from core.auth.repository import UserRepository
from core.auth.security_events import SecurityEvents
from core.auth.service import AuthService
from core.auth.validation import normalize_email
from core.config.models import AuthConfig
from core.providers.email import EmailProvider
from core.providers.email_template import build_verification_email
from core.providers.sms import VerificationCodeStore
from core.providers.storage import DatabaseAdapter
from core.session.ids import AuthSessionId

SecurityPurpose = Literal[
    "password_set",
    "email_change",
    "account_delete",
]
_PURPOSES = {
    "password_set",
    "email_change",
    "account_delete",
}
_CODE_INTROS = {
    "password_set": "您正在设置 ATLAS 账号密码，<br/>请使用以下验证码完成操作：",
    "email_change": "您正在更换 ATLAS 账号邮箱，<br/>请使用以下验证码完成验证：",
    "account_delete": "您正在注销 ATLAS 账号，<br/>请使用以下验证码确认操作：",
}


class RecentAuthentication:
    def __init__(
        self,
        *,
        db: DatabaseAdapter,
        auth: AuthService,
        users: UserRepository,
        hasher: PasswordHasher,
        enrollment: AccountEnrollment,
        codes: VerificationCodeStore,
        email: EmailProvider,
        config: AuthConfig,
        events: SecurityEvents,
    ) -> None:
        self.db, self.auth, self.users = db, auth, users
        self.hasher, self.enrollment, self.codes = hasher, enrollment, codes
        self.email, self.config, self.events = email, config, events

    async def current(self, user_id: str, session_id: str) -> User:
        user = await self.auth.resolve_user(AuthSessionId(session_id))
        if user is None or user.id != user_id:
            raise AuthError("invalid_session")
        return user

    def target(self, purpose: str, target: str) -> str:
        if purpose not in _PURPOSES:
            raise AuthError("reauth_required")
        if purpose == "account_delete":
            if not re.fullmatch(r"[0-9a-f]{64}", target):
                raise AuthError("reauth_required")
            return target
        if purpose == "email_change":
            return normalize_email(target)
        if target:
            raise AuthError("reauth_required")
        return ""

    async def throttle(self, user_id: str, ip: str) -> None:
        limit = self.config.password_attempts_per_hour
        await self.enrollment.throttle(f"security:{user_id}", limit=limit, window=3600)
        await self.enrollment.throttle(f"security-ip:{ip}", limit=limit * 10, window=3600)

    async def request_reauth_code(
        self, user_id: str, session_id: str, *, purpose: str, target: str, ip: str
    ) -> dict:
        target = self.target(purpose, target)
        user = await self.current(user_id, session_id)
        if not user.email_verified or not user.email:
            raise AuthError("verification_required")
        return await self.send_code(
            user, session_id, "reauth:" + purpose, target, email=user.email, ip=ip
        )

    async def send_code(
        self,
        user: User,
        session_id: str,
        purpose: str,
        target: str,
        *,
        email: str,
        ip: str,
        grant: str | None = None,
    ) -> dict:
        if not await self.enrollment.email_available():
            raise AuthError("email_unavailable")
        limit = self.config.email_requests_per_hour
        interval = self.enrollment.notifications_config.min_send_interval_seconds
        await self.enrollment.throttle(f"email:{email}", limit=limit, window=3600)
        await self.enrollment.throttle(f"email-send-ip:{ip}", limit=limit * 5, window=3600)
        await self.enrollment.claim_send(f"security:{user.id}:{purpose}:{email}", interval)
        token, code = secrets.token_urlsafe(32), f"{secrets.randbelow(1_000_000):06d}"
        ttl = self.enrollment.notifications_config.verification_ttl_seconds
        minutes = max(1, ttl // 60)
        try:
            await self.email.send(
                build_verification_email(
                    to=email,
                    subject="ATLAS 账号安全验证码",
                    intro=_CODE_INTROS.get(
                        purpose,
                        "您正在进行 ATLAS 账号安全操作，<br/>请使用以下验证码完成验证：",
                    ),
                    code=code,
                    ttl_seconds=ttl,
                    plain=(
                        "您正在进行 ATLAS 账号安全操作。\n\n"
                        f"验证码：{code}\n"
                        f"有效期：{minutes} 分钟。\n\n"
                        "若非本人操作请忽略本邮件。"
                    ),
                )
            )
        except Exception as exc:
            await self.events.record(
                "security.email_delivery_failed", target_id=user.id, outcome="failure"
            )
            raise AuthError("email_send_failed") from exc
        async with self.users.guard_credentials(user.id):
            current = await self.current(user.id, session_id)
            if current.auth_epoch != user.auth_epoch or current.email != user.email:
                raise AuthError("reauth_required")
            if grant:
                await self.grant(current, session_id, grant, "email_change", target, consume=False)
            await self.db.execute(
                "INSERT INTO auth_security_challenges "
                "(id, user_id, session_key, purpose, target, epoch, expires_at, grant_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                {
                    "id": token_digest(token),
                    "user": user.id,
                    "session": session_storage_key(session_id),
                    "purpose": purpose,
                    "target": target,
                    "epoch": current.auth_epoch,
                    "expiry": int(time.time()) + ttl,
                    "grant": token_digest(grant) if grant else None,
                },
            )
            await self.codes.put(key="security:" + token_digest(token), code=code, ttl_seconds=ttl)
        return {"challenge_id": token, "expires_in": ttl, "retry_after": interval}

    async def verify_code(
        self,
        user: User,
        session_id: str,
        token: str,
        code: str,
        purpose: str,
        target: str,
        grant: str | None = None,
    ) -> bool:
        row = await self.db.fetch_one(
            "SELECT * FROM auth_security_challenges WHERE id = ?", {"id": token_digest(token)}
        )
        if (
            not row
            or row["user_id"] != user.id
            or row["epoch"] != user.auth_epoch
            or row["session_key"] != session_storage_key(session_id)
            or row["purpose"] != purpose
            or row["target"] != target
            or int(row["expires_at"]) <= int(time.time())
            or row["grant_id"] != (token_digest(grant) if grant else None)
        ):
            return False
        return await self.codes.verify(key="security:" + token_digest(token), code=code)

    async def reauthenticate(
        self,
        user_id: str,
        session_id: str,
        *,
        purpose: str,
        target: str,
        password: str | None = None,
        challenge_id: str | None = None,
        code: str | None = None,
        ip: str,
    ) -> dict:
        target = self.target(purpose, target)
        await self.throttle(user_id, ip)
        if (password is not None) == (challenge_id is not None):
            raise AuthError("reauth_required")
        token = secrets.token_urlsafe(32)
        async with self.users.guard_credentials(user_id):
            user = await self.current(user_id, session_id)
            valid = (
                (
                    bool(user.password_hash)
                    and await asyncio.to_thread(
                        self.hasher.verify, password or "", user.password_hash
                    )
                )
                if password is not None
                else await self.verify_code(
                    user, session_id, challenge_id or "", code or "", "reauth:" + purpose, target
                )
            )
            if valid:
                await self.db.execute(
                    "INSERT INTO auth_security_grants "
                    "(id, user_id, session_key, purpose, target, epoch, expires_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    {
                        "id": token_digest(token),
                        "user": user_id,
                        "session": session_storage_key(session_id),
                        "purpose": purpose,
                        "target": target,
                        "epoch": user.auth_epoch,
                        "expiry": int(time.time()) + self.config.reauth_ttl_seconds,
                    },
                )
        if not valid:
            await self.events.record("reauth.failed", target_id=user_id, outcome="failure")
            raise AuthError("reauth_required")
        return {"reauth_token": token, "expires_in": self.config.reauth_ttl_seconds}

    async def grant(
        self,
        user: User,
        session_id: str,
        token: str,
        purpose: str,
        target: str = "",
        *,
        consume: bool = True,
    ) -> None:
        row = await self.db.fetch_one(
            "SELECT * FROM auth_security_grants WHERE id = ?", {"id": token_digest(token)}
        )
        if (
            not row
            or row["user_id"] != user.id
            or row["session_key"] != session_storage_key(session_id)
            or row["purpose"] != purpose
            or row["target"] != target
            or row["epoch"] != user.auth_epoch
            or row["consumed"]
            or int(row["expires_at"]) <= int(time.time())
        ):
            raise AuthError("reauth_required")
        if consume:
            await self.db.execute(
                "UPDATE auth_security_grants SET consumed = 1 WHERE id = ?",
                {"id": token_digest(token)},
            )
