"""Purpose-bound sensitive account operations; transport-independent application service."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from core.auth.enrollment import AccountEnrollment
from core.auth.errors import AuthError
from core.auth.models import User
from core.auth.password import PasswordHasher
from core.auth.reauthentication import RecentAuthentication
from core.auth.repository import AuthSessionRepository, UserRepository
from core.auth.security_events import SecurityEvents
from core.auth.service import AuthService
from core.auth.validation import normalize_email, validate_password
from core.config.models import AuthConfig
from core.providers.email import EmailMessage, EmailProvider
from core.providers.email_template import load_brand_logo, render_notice_html
from core.providers.sms import VerificationCodeStore
from core.providers.storage import DatabaseAdapter


class AccountSecurity:
    def __init__(
        self,
        *,
        db: DatabaseAdapter,
        auth: AuthService,
        users: UserRepository,
        sessions: AuthSessionRepository,
        hasher: PasswordHasher,
        enrollment: AccountEnrollment,
        codes: VerificationCodeStore,
        email: EmailProvider,
        config: AuthConfig,
        events: SecurityEvents,
    ) -> None:
        self.db, self.auth, self.users, self.sessions = db, auth, users, sessions
        self.hasher, self.enrollment, self.codes = hasher, enrollment, codes
        self.email, self.config, self.events = email, config, events

        self.proofs = RecentAuthentication(
            db=db,
            auth=auth,
            users=users,
            hasher=hasher,
            enrollment=enrollment,
            codes=codes,
            email=email,
            config=config,
            events=events,
        )

    async def invalidate_credentials(
        self, user: User, action: str, *, actor_id: str | None = None, reason: str = ""
    ) -> list[str]:
        await self.users.update(
            user.id, auth_epoch=user.auth_epoch + 1, updated_at=datetime.now(UTC).isoformat()
        )
        await self.users.expire_auth_challenges(user.id, user.email)
        revoked = await self.sessions.deactivate_sessions_for_user(user.id)
        await self.events.record(
            action, actor_id=actor_id or user.id, target_id=user.id, reason=reason
        )
        return revoked

    async def notify(self, user: User, *, message: str, new_email: str | None = None) -> None:
        recipients = {user.email} if user.email and user.email_verified else set()
        if new_email:
            recipients.add(new_email)
        for address in recipients:
            try:
                if await self.enrollment.email_available():
                    text = message + "。非本人操作请及时联系实例管理员。"
                    logo = load_brand_logo()
                    await self.email.send(
                        EmailMessage(
                            to=address,
                            subject="ATLAS 账号安全通知",
                            body=text,
                            html=render_notice_html(text=text, has_logo=logo is not None),
                            inline_images=(logo,) if logo else (),
                        )
                    )
            except Exception:
                await self.events.record(
                    "security.notification_failed", target_id=user.id, outcome="failure"
                )

    async def set_password(
        self, user_id: str, session_id: str, *, token: str, new_password: str, ip: str
    ) -> list[str]:
        validate_password(new_password)
        await self.proofs.throttle(user_id, ip)
        async with self.users.guard_credentials(user_id):
            user = await self.proofs.current(user_id, session_id)
            await self.proofs.grant(user, session_id, token, "password_set")
            if user.password_hash and await asyncio.to_thread(
                self.hasher.verify, new_password, user.password_hash
            ):
                raise AuthError("password_unchanged")
            hashed = await asyncio.to_thread(self.hasher.hash, new_password)
            await self.users.update(user_id, password_hash=hashed)
            revoked = await self.invalidate_credentials(user, "password.changed")
        await self.notify(user, message="您的 ATLAS 账号密码已更新，所有旧登录已失效")
        return revoked

    async def request_email_change(
        self, user_id: str, session_id: str, *, token: str, email: str, ip: str
    ) -> dict:
        target = normalize_email(email)
        async with self.users.guard_credentials(user_id):
            user = await self.proofs.current(user_id, session_id)
            await self.proofs.grant(user, session_id, token, "email_change", target, consume=False)
            if target == user.email:
                raise AuthError("email_unchanged")
            if await self.users.find_by_email(target):
                raise AuthError("email_taken")
        return await self.proofs.send_code(
            user, session_id, "email_change", target, email=target, ip=ip, grant=token
        )

    async def change_email(
        self,
        user_id: str,
        session_id: str,
        *,
        token: str,
        email: str,
        challenge_id: str,
        code: str,
        ip: str,
    ) -> list[str]:
        target = normalize_email(email)
        await self.proofs.throttle(user_id, ip)
        revoked = []
        async with self.users.guard_credentials(user_id):
            user = await self.proofs.current(user_id, session_id)
            await self.proofs.grant(user, session_id, token, "email_change", target, consume=False)
            valid = await self.proofs.verify_code(
                user, session_id, challenge_id, code, "email_change", target, token
            )
            if valid:
                if await self.users.find_by_email(target):
                    raise AuthError("email_taken")
                await self.proofs.grant(user, session_id, token, "email_change", target)
                try:
                    await self.users.update(user_id, email=target, email_verified=1)
                except Exception as exc:
                    if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                        raise AuthError("email_taken") from exc
                    raise
                revoked = await self.invalidate_credentials(user, "email.changed")
        if not valid:
            raise AuthError("invalid_or_expired_code")
        await self.notify(
            user, message="您的 ATLAS 登录邮箱已变更，所有旧登录已失效", new_email=target
        )
        return revoked
