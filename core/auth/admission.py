"""Registration invitations and shared admission policy; separate from project invites."""

from __future__ import annotations

import hashlib
import secrets
import time
from datetime import UTC, datetime
from uuid import uuid4

from core.auth.errors import AuthError
from core.auth.security_events import SecurityEvents
from core.auth.validation import normalize_email
from core.config.platform_config import PlatformConfigService
from core.providers.storage import DatabaseAdapter

_INVITE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
_INVITE_LENGTH = 8


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def canonical_invite_token(token: str) -> str:
    """8 位新码不区分大小写；更长的历史码保持原样。"""
    value = token.strip()
    if len(value) == _INVITE_LENGTH and value.isascii() and value.isalnum():
        return value.upper()
    return value


def new_invite_token() -> str:
    return "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(_INVITE_LENGTH))


class RegistrationAdmission:
    def __init__(
        self, db: DatabaseAdapter, config: PlatformConfigService, events: SecurityEvents
    ) -> None:
        self._db, self._config, self._events = db, config, events

    async def mode(self) -> str:
        mode = str(await self._config.get_current("auth.registration_mode", "open"))
        return mode if mode in {"open", "invite_only", "closed"} else "closed"

    async def check(self, token: str | None = None, *, email: str) -> str | None:
        mode = await self.mode()
        if mode == "closed":
            raise AuthError("registration_disabled")
        if mode != "invite_only" and not token:
            return None
        row = await self._db.fetch_one(
            "SELECT * FROM registration_invites WHERE token_digest = ?",
            {"digest": token_digest(canonical_invite_token(token or ""))},
        )
        self._validate(row, email)
        return str(row["id"])

    @staticmethod
    def _validate(row: dict | None, email: str) -> None:
        if (
            row is None
            or row["revoked"]
            or int(row["expires_at"]) <= int(time.time())
            or int(row["uses"]) >= int(row["max_uses"])
            or (row["email"] and row["email"] != email)
        ):
            raise AuthError("invalid_invitation")

    async def redeem(self, invite_id: str | None, *, email: str, user_id: str) -> None:
        mode = await self.mode()
        if mode == "closed":
            raise AuthError("registration_disabled")
        if invite_id is None:
            if mode == "invite_only":
                raise AuthError("invalid_invitation")
            return
        changed = await self._db.execute(
            (
                "UPDATE registration_invites SET uses = uses + 1 WHERE id = ? AND "
                "revoked = 0 AND expires_at > ? AND uses < max_uses AND (email IS "
                "NULL OR email = ?)"
            ),
            {"id": invite_id, "now": int(time.time()), "email": email},
        )
        if changed != 1:
            raise AuthError("invalid_invitation")
        await self._db.execute(
            (
                "INSERT INTO registration_redemptions (id, invite_id, user_id, "
                "created_at) VALUES (?, ?, ?, ?)"
            ),
            {
                "id": uuid4().hex,
                "invite": invite_id,
                "user": user_id,
                "at": datetime.now(UTC).isoformat(),
            },
        )
        await self._events.record("invitation.redeemed", actor_id=user_id, target_id=invite_id)

    async def create(
        self, *, actor_id: str, label: str, max_uses: int, ttl_days: int, email: str | None = None
    ) -> dict:
        token = await self._unused_invite_token()
        row = {
            "id": uuid4().hex,
            "token_digest": token_digest(token),
            "token": token,
            "label": label.strip()[:100],
            "email": normalize_email(email) if email else None,
            "max_uses": max_uses,
            "expires_at": int(time.time()) + ttl_days * 86400,
            "created_by": actor_id,
            "created_at": datetime.now(UTC).isoformat(),
        }
        await self._db.execute(
            (
                "INSERT INTO registration_invites (id, token_digest, token, label, "
                "email, max_uses, expires_at, created_by, created_at) VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?)"
            ),
            row,
        )
        await self._events.record("invitation.created", actor_id=actor_id, target_id=row["id"])
        return {"id": row["id"], "token": token, "expires_at": row["expires_at"]}

    async def _unused_invite_token(self) -> str:
        for _ in range(8):
            token = new_invite_token()
            existing = await self._db.fetch_one(
                "SELECT id FROM registration_invites WHERE token_digest = ?",
                {"digest": token_digest(token)},
            )
            if existing is None:
                return token
        raise AuthError("too_many_requests")

    async def list(self) -> list[dict]:
        return await self._db.fetch_all(
            "SELECT id, token, label, max_uses, uses, expires_at, revoked, "
            "created_at FROM registration_invites ORDER BY created_at DESC LIMIT 200"
        )

    async def revoke(self, invite_id: str, *, actor_id: str) -> None:
        await self._db.execute(
            "UPDATE registration_invites SET revoked = 1 WHERE id = ?", {"id": invite_id}
        )
        await self._events.record("invitation.revoked", actor_id=actor_id, target_id=invite_id)

    async def redemptions(self, invite_id: str) -> list[dict]:
        return await self._db.fetch_all(
            (
                "SELECT r.user_id, r.created_at, u.username, u.nickname "
                "FROM registration_redemptions r "
                "LEFT JOIN users u ON u.id = r.user_id WHERE r.invite_id = ? "
                "ORDER BY r.created_at DESC LIMIT 200"
            ),
            {"id": invite_id},
        )
