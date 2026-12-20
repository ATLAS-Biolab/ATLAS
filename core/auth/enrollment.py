"""Email account enrollment; code purposes, verified grants and invitation redemption."""

from __future__ import annotations

import secrets
import time
from typing import Literal

from core.auth.admission import RegistrationAdmission, token_digest
from core.auth.credentials import session_storage_key
from core.auth.errors import AuthError
from core.auth.models import User
from core.auth.repository import UserRepository
from core.auth.security_events import SecurityEvents
from core.auth.service import AuthService
from core.auth.validation import normalize_email
from core.config.models import AuthConfig, NotificationsConfig
from core.config.platform_config import PlatformConfigService
from core.providers.email import EmailMessage, EmailProvider
from core.providers.email_template import build_verification_email
from core.providers.sms import VerificationCodeStore
from core.providers.storage import DatabaseAdapter
from core.session.ids import AuthSessionId

EmailPurpose = Literal["signup", "login", "verify_email"]
_PURPOSE_LABELS = {"signup": "注册", "login": "登录", "verify_email": "邮箱验证"}
_PURPOSE_SUBJECTS = {
    "signup": "ATLAS 注册验证码",
    "login": "ATLAS 登录验证码",
    "verify_email": "ATLAS 邮箱验证码",
}
_PURPOSE_INTROS = {
    "signup": "您正在注册 ATLAS 账号，<br/>请使用以下验证码完成注册：",
    "login": "您正在登录 ATLAS 账号，<br/>请使用以下验证码完成登录：",
    "verify_email": "您正在验证 ATLAS 账号邮箱，<br/>请使用以下验证码完成验证：",
}


def _verification_message(
    purpose: EmailPurpose, email: str, code: str, ttl_seconds: int
) -> EmailMessage:
    minutes = max(1, ttl_seconds // 60)
    return build_verification_email(
        to=email,
        subject=_PURPOSE_SUBJECTS[purpose],
        intro=_PURPOSE_INTROS[purpose],
        code=code,
        ttl_seconds=ttl_seconds,
        plain=(
            f"您正在进行 ATLAS {_PURPOSE_LABELS[purpose]}。\n\n"
            f"验证码：{code}\n"
            f"有效期：{minutes} 分钟。\n\n"
            "若非本人操作请忽略本邮件。"
        ),
    )


class AccountEnrollment:
    def __init__(
        self,
        *,
        db: DatabaseAdapter,
        auth: AuthService,
        users: UserRepository,
        codes: VerificationCodeStore,
        email: EmailProvider,
        config: PlatformConfigService,
        admission: RegistrationAdmission,
        events: SecurityEvents,
        auth_config: AuthConfig | None = None,
        notifications_config: NotificationsConfig | None = None,
    ) -> None:
        self.db, self.auth, self.users, self.codes = db, auth, users, codes
        self.email, self.config, self.admission, self.events = email, config, admission, events
        self.auth_config = auth_config or AuthConfig()
        self.notifications_config = notifications_config or NotificationsConfig()

    async def email_available(self) -> bool:
        cfg = await self.config.get_group_current(("email.smtp", "email.from"))
        return bool(str(cfg.get("email.smtp") or "").strip()) and bool(
            str(cfg.get("email.from") or "").strip()
        )

    async def throttle(self, key: str, *, limit: int, window: int) -> None:
        now = int(time.time())
        bucket = token_digest(f"{key}:{now // window}")
        await self.db.execute(
            (
                "INSERT INTO auth_rate_limits (key, hits, expires_at) VALUES (?, 1, "
                "?) ON CONFLICT(key) DO UPDATE SET hits = auth_rate_limits.hits + 1"
            ),
            {"key": bucket, "expiry": now + window},
        )
        row = await self.db.fetch_one(
            "SELECT hits FROM auth_rate_limits WHERE key = ?", {"key": bucket}
        )
        if row and int(row["hits"]) > limit:
            raise AuthError("too_many_requests")

    async def request_code(
        self,
        *,
        email: str,
        purpose: EmailPurpose,
        ip: str,
        invite_code: str | None = None,
        user: User | None = None,
        session_id: str | None = None,
    ) -> dict:
        normalized = normalize_email(email)
        if not await self.email_available():
            raise AuthError("email_unavailable")
        invite_id = None
        if purpose == "signup":
            invite_id = await self.admission.check(invite_code, email=normalized)
        if purpose == "verify_email" and (user is None or user.email != normalized):
            raise AuthError("invalid_credentials")
        limit = self.auth_config.email_requests_per_hour
        interval = self.notifications_config.min_send_interval_seconds
        await self.throttle(f"email-send-ip:{ip}", limit=limit * 5, window=3600)
        existing = await self.users.find_by_email(normalized)
        # 注册先拒绝已占用邮箱：不发信、不占该邮箱的发码额度、不落挑战。
        # 登录仍返回同形 challenge 且不发信，避免用发码结果枚举账号。
        if purpose == "signup" and existing is not None:
            raise AuthError("email_taken")
        await self.throttle(f"email:{normalized}", limit=limit, window=3600)
        if interval:
            await self.claim_send(f"{normalized}:{purpose}", interval)
        challenge_id = secrets.token_urlsafe(32)
        ttl = self.notifications_config.verification_ttl_seconds
        # Historical unverified addresses cannot claim an existing account via OTP.
        send = purpose != "login" or bool(
            existing and existing.email_verified and existing.is_active and not existing.is_banned
        )
        code = f"{secrets.randbelow(1_000_000):06d}"
        await self.db.execute(
            (
                "INSERT INTO auth_challenges (id, purpose, email, user_id, "
                "session_key, invite_id, expires_at, epoch) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            {
                "id": challenge_id,
                "purpose": purpose,
                "email": normalized,
                "user": existing.id if existing else None,
                "session": session_storage_key(session_id) if session_id else None,
                "invite": invite_id,
                "expiry": int(time.time()) + ttl,
                "epoch": existing.auth_epoch if existing else 0,
            },
        )
        if send:
            # Store only after real delivery succeeds; failure leaves no usable code.
            try:
                await self.email.send(_verification_message(purpose, normalized, code, ttl))
            except Exception as exc:
                await self.events.record("email.delivery_failed", outcome="failure")
                if purpose == "login":
                    return {
                        "challenge_id": challenge_id,
                        "expires_in": ttl,
                        "retry_after": interval,
                    }
                raise AuthError("email_send_failed") from exc
            await self.codes.put(key=f"{purpose}:{challenge_id}", code=code, ttl_seconds=ttl)
        return {"challenge_id": challenge_id, "expires_in": ttl, "retry_after": interval}

    async def claim_send(self, key: str, interval: int) -> None:
        now = int(time.time())
        changed = await self.db.execute(
            "INSERT INTO auth_rate_limits (key, hits, expires_at) VALUES (?, 1, ?) "
            "ON CONFLICT(key) DO UPDATE SET expires_at = excluded.expires_at "
            "WHERE auth_rate_limits.expires_at <= ?",
            {"key": token_digest(f"send:{key}"), "expiry": now + interval, "now": now},
        )
        if changed != 1:
            raise AuthError("too_many_requests")

    async def verify_code(
        self,
        challenge_id: str,
        code: str,
        *,
        ip: str,
        user: User | None = None,
        session_id: str | None = None,
    ) -> tuple[str, User | str]:
        limit = self.auth_config.email_requests_per_hour
        await self.throttle(f"email-verify-ip:{ip}", limit=limit * 10, window=3600)
        row = await self.db.fetch_one(
            "SELECT * FROM auth_challenges WHERE id = ?", {"id": challenge_id}
        )
        if row is None or int(row["expires_at"]) <= int(time.time()):
            raise AuthError("invalid_or_expired_code")
        purpose = str(row["purpose"])
        if purpose == "verify_email" and (
            user is None
            or user.id != row["user_id"]
            or user.email != row["email"]
            or session_storage_key(session_id or "") != row["session_key"]
        ):
            raise AuthError("invalid_or_expired_code")
        ticket = secrets.token_urlsafe(32)
        verified = False
        account = None
        async with self.users.guard_credentials(str(row["user_id"] or "anonymous-challenge")):
            if (
                purpose == "verify_email"
                and await self.auth.resolve_user(AuthSessionId(session_id or "")) is None
            ):
                raise AuthError("invalid_or_expired_code")
            row = await self.db.fetch_one(
                "SELECT * FROM auth_challenges WHERE id = ?", {"id": challenge_id}
            )
            if row is None or int(row["expires_at"]) <= int(time.time()):
                raise AuthError("invalid_or_expired_code")
            if purpose != "signup":
                account = await self.users.find_by_id(str(row["user_id"]))
                if (
                    account is None
                    or account.email != row["email"]
                    or account.auth_epoch != int(row["epoch"])
                    or not account.is_active
                    or account.is_banned
                    or (purpose == "login" and not account.email_verified)
                ):
                    raise AuthError("invalid_or_expired_code")
            verified = await self.codes.verify(key=f"{purpose}:{challenge_id}", code=code)
            if verified and purpose == "signup":
                ttl = self.auth_config.signup_ticket_ttl_seconds
                await self.db.execute(
                    "INSERT INTO auth_signup_grants (id, email, invite_id, expires_at) "
                    "VALUES (?, ?, ?, ?)",
                    {
                        "id": token_digest(ticket),
                        "email": row["email"],
                        "invite": row["invite_id"],
                        "expiry": int(time.time()) + ttl,
                    },
                )
            if verified and purpose == "verify_email":
                account = await self.users.update(account.id, email_verified=1)
                await self.events.record(
                    "email.verified", actor_id=account.id, target_id=account.id
                )
        if not verified:
            raise AuthError("invalid_or_expired_code")
        return purpose, ticket if purpose == "signup" else account

    async def register(
        self,
        *,
        signup_ticket: str | None,
        nickname: str | None,
        organization: str | None,
        password: str = "",
        username: str | None = None,
        email: str | None = None,
        invite_code: str | None = None,
    ) -> User:
        if signup_ticket:
            return await self._register_verified(signup_ticket, nickname, organization, password)
        if await self.email_available():
            raise AuthError("verification_required")
        if not username or not email:
            raise AuthError("verification_required")
        normalized = normalize_email(email)
        async with self.db.transaction():
            await self._lock_admission()
            invite_id = await self.admission.check(invite_code, email=normalized)
            account = await self.auth.register(
                username=username,
                password=password,
                email=normalized,
                nickname=nickname or "",
                organization=organization,
            )
            await self.admission.redeem(invite_id, email=normalized, user_id=account.id)
            await self.events.record(
                "account.registered", actor_id=account.id, target_id=account.id
            )
            return account

    async def _register_verified(
        self, ticket: str, nickname: str | None, organization: str | None, password: str
    ) -> User:
        async with self.db.transaction():
            await self._lock_admission()
            grant = await self.db.fetch_one(
                "SELECT * FROM auth_signup_grants WHERE id = ?", {"id": token_digest(ticket)}
            )
            if grant is None or int(grant["expires_at"]) <= int(time.time()):
                raise AuthError("invalid_signup_ticket")
            if grant["user_id"]:
                # Signup tickets are strictly single-use: replaying a consumed ticket must
                # never mint a fresh session without re-verifying credentials.
                raise AuthError("invalid_signup_ticket")
            if await self.admission.mode() == "closed":
                raise AuthError("registration_disabled")
            account = await self.auth.register(
                username="u" + secrets.token_hex(5),
                password=password,
                email=str(grant["email"]),
                nickname=nickname or "",
                organization=organization,
                email_verified=True,
            )
            await self.admission.redeem(
                grant["invite_id"], email=account.email or "", user_id=account.id
            )
            await self.db.execute(
                "UPDATE auth_signup_grants SET user_id = ? WHERE id = ?",
                {"user": account.id, "id": token_digest(ticket)},
            )
            await self.events.record(
                "account.registered", actor_id=account.id, target_id=account.id
            )
            await self.events.record("email.verified", actor_id=account.id, target_id=account.id)
            return account

    async def _lock_admission(self) -> None:
        await self.db.execute(
            "UPDATE auth_operation_guard SET revision = revision + 1 WHERE id = 1"
        )
