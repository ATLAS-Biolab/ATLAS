"""Explicit, bounded deployment authority; restart never renews or resurrects a token."""

from __future__ import annotations

import hmac
import time

from core.auth.admission import token_digest
from core.auth.errors import AuthError
from core.auth.repository import UserRepository
from core.config.models import AuthConfig
from core.providers.storage import DatabaseAdapter


class OperatorAuthority:
    def __init__(self, db: DatabaseAdapter, users: UserRepository, config: AuthConfig) -> None:
        self.db, self.users, self.config = db, users, config

    def _configured(self, purpose: str) -> tuple[str, int]:
        if purpose == "bootstrap":
            return self.config.bootstrap_token, self.config.bootstrap_ttl_seconds
        raise AuthError("operator_unavailable")

    async def has_administrator(self) -> bool:
        return bool(
            await self.db.fetch_one(
                "SELECT id FROM users WHERE role = ? LIMIT 1", {"role": "admin"}
            )
        )

    async def initialize(self) -> None:
        async with self.users.guard_administration():
            if await self.has_administrator():
                await self.db.execute(
                    "UPDATE auth_instance_setup SET completed = 1, completed_at = ? WHERE "
                    "id = 1 AND completed = 0",
                    {"now": int(time.time())},
                )
            for purpose in ("bootstrap",):
                token, ttl = self._configured(purpose)
                if token:
                    await self.db.execute(
                        "INSERT INTO auth_operator_capabilities (id, purpose, expires_at) "
                        "VALUES (?, ?, ?) ON CONFLICT(id) DO NOTHING",
                        {
                            "id": token_digest(token),
                            "purpose": purpose,
                            "expiry": int(time.time()) + ttl,
                        },
                    )

    async def available(self, purpose: str) -> bool:
        token, _ = self._configured(purpose)
        if not token:
            return False
        try:
            await self.check(purpose, token)
            return True
        except AuthError:
            return False

    async def check(self, purpose: str, token: str) -> None:
        configured, _ = self._configured(purpose)
        if not configured or not hmac.compare_digest(token_digest(configured), token_digest(token)):
            raise AuthError("operator_unavailable")
        row = await self.db.fetch_one(
            "SELECT * FROM auth_operator_capabilities WHERE id = ? AND purpose = ?",
            {"id": token_digest(token), "purpose": purpose},
        )
        if not row or row["consumed"] or int(row["expires_at"]) <= int(time.time()):
            raise AuthError("operator_unavailable")
        if purpose == "bootstrap":
            state = await self.db.fetch_one(
                "SELECT completed FROM auth_instance_setup WHERE id = 1"
            )
            if not state or state["completed"] or await self.has_administrator():
                raise AuthError("bootstrap_closed")

    async def consume(self, purpose: str, token: str) -> None:
        await self.check(purpose, token)
        changed = await self.db.execute(
            "UPDATE auth_operator_capabilities SET consumed = 1 WHERE id = ? AND purpose = ? "
            "AND consumed = 0 AND expires_at > ?",
            {"id": token_digest(token), "purpose": purpose, "now": int(time.time())},
        )
        if changed != 1:
            raise AuthError("operator_unavailable")
