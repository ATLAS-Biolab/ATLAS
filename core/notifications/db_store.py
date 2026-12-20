"""Database-backed VerificationCodeStore: shared, purpose-keyed, one-time and bounded."""

from __future__ import annotations

import hashlib
import hmac
import time

from core.providers.storage import DatabaseAdapter


class DatabaseVerificationCodeStore:
    def __init__(self, db: DatabaseAdapter, *, secret: str, max_failures: int = 5) -> None:
        self._db = db
        self._secret = secret.encode()
        self._max_failures = max_failures

    def _digest(self, key: str, code: str) -> str:
        return hmac.new(self._secret, f"{key}:{code}".encode(), hashlib.sha256).hexdigest()

    async def put(self, *, key: str, code: str, ttl_seconds: int) -> None:
        await self._db.execute(
            (
                "INSERT INTO auth_verification_codes (key, digest, expires_at, "
                "failures, consumed) VALUES (?, ?, ?, 0, 0) ON CONFLICT(key) DO "
                "UPDATE SET digest = excluded.digest, expires_at = "
                "excluded.expires_at, failures = 0, consumed = 0"
            ),
            {
                "key": key,
                "digest": self._digest(key, code),
                "expiry": int(time.time()) + ttl_seconds,
            },
        )

    async def verify(self, *, key: str, code: str) -> bool:
        digest = self._digest(key, code)
        now = int(time.time())
        changed = await self._db.execute(
            (
                "UPDATE auth_verification_codes SET consumed = 1 WHERE key = ? AND "
                "digest = ? AND expires_at > ? AND failures < ? AND consumed = 0"
            ),
            {"key": key, "digest": digest, "now": now, "limit": self._max_failures},
        )
        if changed == 1:
            return True
        await self._db.execute(
            (
                "UPDATE auth_verification_codes SET failures = failures + 1 WHERE key"
                " = ? AND digest != ? AND expires_at > ? AND consumed = 0 AND "
                "failures < ?"
            ),
            {"key": key, "digest": digest, "now": now, "limit": self._max_failures},
        )
        return False
