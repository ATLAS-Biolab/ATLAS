"""Password reset via email verification code."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from datetime import UTC, datetime

from core.auth.credentials import password_reset_code_key
from core.auth.errors import AuthError
from core.auth.password import PasswordHasher
from core.auth.repository import AuthSessionRepository, UserRepository
from core.auth.validation import normalize_email, validate_password
from core.config.models import NotificationsConfig
from core.providers.email import EmailProvider
from core.providers.email_template import build_verification_email
from core.providers.sms import VerificationCodeStore

logger = logging.getLogger(__name__)


def _code_key(email: str) -> str:
    return password_reset_code_key(email)


class PasswordResetService:
    """忘记密码（邮箱验证码）两段式流程。

    request_reset 对外零信号：邮箱未注册或处于重发间隔内都静默返回，
    响应不携带任何可区分账号存在性的信息，防邮箱枚举。
    """

    def __init__(
        self,
        *,
        users: UserRepository,
        sessions: AuthSessionRepository,
        hasher: PasswordHasher,
        email: EmailProvider,
        codes: VerificationCodeStore,
        notifications_config: NotificationsConfig | None = None,
    ) -> None:
        self._users = users
        self._sessions = sessions
        self._hasher = hasher
        self._email = email
        self._codes = codes
        self._notifications = notifications_config or NotificationsConfig()
        self._last_sent_at: dict[str, float] = {}

    async def request_reset(self, email: str) -> None:
        normalized = normalize_email(email)
        user = await self._users.find_by_email(normalized)
        if user is None or not user.email_verified or not user.is_active or user.is_banned:
            return
        key = _code_key(normalized)
        min_interval = self._notifications.min_send_interval_seconds
        now = time.monotonic()
        last = self._last_sent_at.get(key)
        if last is not None and now - last < min_interval:
            # 间隔内静默丢弃：不报错、不重发，避免泄露频率限制状态
            return
        ttl_seconds = self._notifications.verification_ttl_seconds
        code = f"{secrets.randbelow(1_000_000):06d}"
        minutes = max(1, ttl_seconds // 60)
        message = build_verification_email(
            to=normalized,
            subject="ATLAS 密码重置验证码",
            intro="您正在重置 ATLAS 账号密码，<br/>请使用以下验证码完成操作：",
            code=code,
            ttl_seconds=ttl_seconds,
            plain=(
                "您正在重置 ATLAS 账号密码。\n\n"
                f"验证码：{code}\n"
                f"有效期：{minutes} 分钟。\n\n"
                "若非本人操作请忽略本邮件。"
            ),
            footer=(
                "若非本人操作，请忽略本邮件；您的密码不会因此改变。<br/>"
                "本邮件由系统自动发送，请勿直接回复。"
            ),
        )
        try:
            await self._email.send(message)
        except Exception as exc:
            # 真实 SMTP 故障属运维事件，非枚举信号，须显式暴露
            logger.exception("password reset email send failed")
            raise AuthError("email_send_failed") from exc
        async with self._users.guard_credentials(user.id):
            current = await self._users.find_by_id(user.id)
            if (
                current is None
                or current.password_hash != user.password_hash
                or current.updated_at != user.updated_at
                or not current.is_active
                or current.is_banned
                or current.email != normalized
            ):
                return
            await self._codes.put(key=key, code=code, ttl_seconds=ttl_seconds)
        self._last_sent_at[key] = now

    async def confirm_reset(self, email: str, code: str, new_password: str) -> list[str]:
        """核销验证码并重置密码；返回被踢下线的 session id 列表。"""
        normalized = normalize_email(email)
        validate_password(new_password)
        user = await self._users.find_by_email(normalized)
        if user is None or not user.email_verified or not user.is_active or user.is_banned:
            raise AuthError("invalid_or_expired_code")
        async with self._users.guard_credentials(user.id):
            current = await self._users.find_by_id(user.id)
            if (
                current is None
                or current.email != normalized
                or not current.email_verified
                or not current.is_active
                or current.is_banned
            ):
                raise AuthError("invalid_or_expired_code")
            verified = await self._codes.verify(key=_code_key(normalized), code=code)
            revoked: list[str] = []
            if verified:
                now = datetime.now(UTC)
                await self._users.update(
                    user.id,
                    password_hash=await asyncio.to_thread(self._hasher.hash, new_password),
                    auth_epoch=current.auth_epoch + 1,
                    updated_at=now.isoformat(),
                )
                revoked = await self._sessions.deactivate_sessions_for_user(user.id)
                await self._users.expire_auth_challenges(user.id, current.email)
        if not verified:
            raise AuthError("invalid_or_expired_code")
        return revoked
