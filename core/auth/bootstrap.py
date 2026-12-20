"""One-time first administrator creation, independent of public registration."""

from __future__ import annotations

import time

from core.auth.access_challenges import AccessChallenges
from core.auth.admission import token_digest
from core.auth.errors import AuthError
from core.auth.models import Role
from core.auth.operator_authority import OperatorAuthority
from core.auth.service import AuthService
from core.auth.validation import (
    normalize_email,
    normalize_nickname,
    normalize_username,
    validate_password,
)


class AdministratorBootstrap:
    def __init__(
        self, authority: OperatorAuthority, challenges: AccessChallenges, auth: AuthService
    ) -> None:
        self.authority, self.challenges, self.auth = authority, challenges, auth

    async def request_code(self, token: str, email: str, *, ip: str) -> dict:
        await self.authority.check("bootstrap", token)
        return await self.challenges.send(
            purpose="bootstrap",
            binding=token_digest(token),
            email=normalize_email(email),
            epoch=0,
            ip=ip,
        )

    async def complete(
        self,
        *,
        operator_token: str,
        username: str,
        email: str,
        password: str,
        nickname: str,
        challenge_id: str = "",
        code: str = "",
    ) -> None:
        email, username = normalize_email(email), normalize_username(username)
        nickname = normalize_nickname(nickname or username)
        validate_password(password)
        authority, valid = self.authority, True
        async with authority.users.guard_administration():
            await authority.check("bootstrap", operator_token)
            mail = await self.challenges.enrollment.email_available()
            if mail:
                valid = await self.challenges.verify(
                    token=challenge_id,
                    code=code,
                    purpose="bootstrap",
                    binding=token_digest(operator_token),
                    email=email,
                    epoch=0,
                )
            if valid:
                user = await self.auth.register(
                    username=username,
                    email=email,
                    password=password,
                    nickname=nickname,
                    role=Role.ADMIN,
                    email_verified=mail,
                )
                # Consume before marking setup complete; both remain inside the same transaction.
                await authority.db.execute(
                    "UPDATE auth_operator_capabilities SET consumed = 1 WHERE id = ?",
                    {"id": token_digest(operator_token)},
                )
                await authority.db.execute(
                    "UPDATE auth_instance_setup SET completed = 1, admin_id = ?, "
                    "completed_at = ? WHERE id = 1",
                    {"admin": user.id, "now": int(time.time())},
                )
                await self.challenges.enrollment.events.record(
                    "administrator.bootstrapped",
                    actor_id=user.id,
                    target_id=user.id,
                    reason="deployment_authority",
                )
        if not valid:
            raise AuthError("invalid_or_expired_code")
