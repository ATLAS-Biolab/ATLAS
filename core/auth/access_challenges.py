"""Mail proofs for first administrator setup, using the existing verification Port."""

from __future__ import annotations

import secrets
import time

from core.auth.admission import token_digest
from core.auth.enrollment import AccountEnrollment
from core.auth.errors import AuthError
from core.providers.email_template import build_verification_email


class AccessChallenges:
    def __init__(self, enrollment: AccountEnrollment) -> None:
        self.enrollment = enrollment
        self.db, self.codes = enrollment.db, enrollment.codes

    async def send(self, *, purpose: str, binding: str, email: str, epoch: int, ip: str) -> dict:
        e = self.enrollment
        if not await e.email_available():
            raise AuthError("email_unavailable")
        limit = e.auth_config.email_requests_per_hour
        interval = e.notifications_config.min_send_interval_seconds
        await e.throttle(f"email:{email}", limit=limit, window=3600)
        await e.throttle(f"email-send-ip:{ip}", limit=limit * 5, window=3600)
        await e.claim_send(f"access:{purpose}:{email}", interval)
        token, code = secrets.token_urlsafe(32), f"{secrets.randbelow(1_000_000):06d}"
        ttl = e.notifications_config.verification_ttl_seconds
        try:
            minutes = max(1, ttl // 60)
            await e.email.send(
                build_verification_email(
                    to=email,
                    subject="ATLAS 管理员初始化验证码",
                    intro="您正在进行 ATLAS 管理员初始化，<br/>请使用以下验证码完成验证：",
                    code=code,
                    ttl_seconds=ttl,
                    plain=(
                        "您正在进行 ATLAS 管理员初始化。\n\n"
                        f"验证码：{code}\n"
                        f"有效期：{minutes} 分钟。\n\n"
                        "若非本人操作请忽略本邮件。"
                    ),
                )
            )
        except Exception as exc:
            await e.events.record("access.email_delivery_failed", outcome="failure")
            raise AuthError("email_send_failed") from exc
        async with self.db.transaction():
            await self.db.execute(
                "INSERT INTO auth_access_challenges (id, purpose, binding, email, "
                "epoch, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                {
                    "id": token_digest(token),
                    "purpose": purpose,
                    "binding": binding,
                    "email": email,
                    "epoch": epoch,
                    "expiry": int(time.time()) + ttl,
                },
            )
            await self.codes.put(key="access:" + token_digest(token), code=code, ttl_seconds=ttl)
        return {"challenge_id": token, "expires_in": ttl, "retry_after": interval}

    async def verify(
        self, *, token: str, code: str, purpose: str, binding: str, email: str, epoch: int
    ) -> bool:
        row = await self.db.fetch_one(
            "SELECT * FROM auth_access_challenges WHERE id = ?", {"id": token_digest(token)}
        )
        if (
            not row
            or row["purpose"] != purpose
            or row["binding"] != binding
            or row["email"] != email
            or int(row["epoch"]) != epoch
            or int(row["expires_at"]) <= int(time.time())
        ):
            return False
        return await self.codes.verify(key="access:" + token_digest(token), code=code)
