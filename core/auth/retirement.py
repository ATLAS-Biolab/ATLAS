"""Irreversible account retirement and durable private cleanup."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import UTC, datetime

from core.auth.account_cleanup import purge_private_records
from core.auth.account_security import AccountSecurity
from core.auth.errors import AuthError
from core.auth.models import User, is_admin_role
from core.config.models import AccountDataConfig
from core.providers.account_data import AccountDataPort

logger = logging.getLogger(__name__)


def _retirement_block(preview: dict) -> str | None:
    for condition, code in (
        (preview["last_admin"], "last_active_admin"),
        (preview["owned_projects"], "account_owns_projects"),
        (preview["active_work"], "account_work_active"),
    ):
        if condition:
            return code
    return None


class AccountRetirement:
    def __init__(self, security: AccountSecurity, data: AccountDataPort, config: AccountDataConfig):
        self.security, self.data, self.config = security, data, config
        self.db, self.users = security.db, security.users

    async def count(self, sql: str, user_id: str) -> int:
        row = await self.db.fetch_one(sql, {"user": user_id})
        return int(row["total"])

    async def preview(self, user_id: str) -> dict:
        user = await self.users.find_by_id(user_id)
        if user is None or user.account_state != "active":
            raise AuthError("account_retired")
        owned = await self.db.fetch_all(
            "SELECT id,name,state FROM projects WHERE owner_id = ? "
            "AND COALESCE(state, 'active') = 'active' ORDER BY id",
            {"user": user_id},
        )
        members = await self.db.fetch_all(
            "SELECT p.id,p.name,p.owner_id FROM projects p JOIN project_members "
            "m ON m.project_id = p.id WHERE m.user_id = ? "
            "AND COALESCE(p.state, 'active') = 'active' ORDER BY p.id",
            {"user": user_id},
        )
        snapshots = await self.db.fetch_all(
            "SELECT id,title FROM conversation_snapshots WHERE created_by = ? "
            "AND revoked_at IS NULL ORDER BY id",
            {"user": user_id},
        )
        last_admin = is_admin_role(user.role) and not await self.users.count_other_admins(user_id)
        work = await self.data.active_work(user_id) + await self.count(
            "SELECT COUNT(*) AS total FROM agent_runs WHERE user_id = ? "
            "AND state IN ('accepted', 'running')",
            user_id,
        )
        work += await self.count(
            "SELECT COUNT(*) AS total FROM community_publish_requests WHERE "
            "user_id = ? AND status = 'submitted'",
            user_id,
        )
        identity = {
            "epoch": user.auth_epoch,
            "projects": [p["id"] for p in owned],
            "members": [p["id"] for p in members],
            "snapshots": [s["id"] for s in snapshots],
        }
        fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        return {
            "fingerprint": fingerprint,
            "username": user.username,
            "owned_projects": owned,
            "memberships": members,
            "snapshots": snapshots,
            "last_admin": last_admin,
            "shared_files": await self.count(
                "SELECT COUNT(*) AS total FROM project_shared_files WHERE owner_user_id = ?",
                user_id,
            ),
            "published_contributions": await self.count(
                "SELECT COUNT(*) AS total FROM community_skills WHERE publisher_user_id = ?",
                user_id,
            ),
            "active_work": work,
            "waiting_seconds": 0,
            "can_delete": not (owned or last_admin or work),
            "retained": [
                "reserved_username_and_user_id",
                "minimal_audit_and_usage",
                "published_shared_and_public_copies",
                "existing_backups_until_retention_expiry",
            ],
        }

    async def begin(
        self,
        user_id: str,
        session_id: str,
        *,
        token: str,
        fingerprint: str,
        confirmation: str,
        acknowledge_irreversible: bool,
    ) -> list[str]:
        async with self.users.guard_credentials(user_id):
            user = await self.security.proofs.current(user_id, session_id)
            if confirmation != user.username or not acknowledge_irreversible:
                raise AuthError("deletion_confirmation_required")
            await self.security.proofs.grant(
                user, session_id, token, "account_delete", fingerprint, consume=False
            )
        await self.data.stop_user(user_id)
        async with self.users.guard_administration(), self.users.guard_credentials(user_id):
            user = await self.security.proofs.current(user_id, session_id)
            preview = await self.preview(user_id)
            blocked = _retirement_block(preview)
            if blocked:
                raise AuthError(blocked)
            if fingerprint != preview["fingerprint"]:
                raise AuthError("deletion_preview_changed")
            await self.security.proofs.grant(user, session_id, token, "account_delete", fingerprint)
            revoked = await self._commit(user, preview, actor_id=user.id)
        await self._notify_retired(user)
        return revoked

    async def retire_for_admin(
        self,
        actor_id: str,
        session_id: str,
        user_id: str,
        *,
        expected_updated_at: str,
        reason: str,
    ) -> list[str]:
        """管理员注销其他账号。不要求目标用户的近期验证，清理与自助注销相同。"""
        reason = reason.strip()
        if not 1 <= len(reason) <= 500:
            raise AuthError("admin_reason_required")
        await self._admin_target(actor_id, session_id, user_id, expected_updated_at)
        preview = await self.preview(user_id)
        blocked = _retirement_block(preview)
        if blocked:
            raise AuthError(blocked)
        await self.data.stop_user(user_id)
        async with (
            self.users.guard_administration(),
            self.users.guard_credentials(actor_id),
            self.users.guard_credentials(user_id),
        ):
            user = await self._admin_target(actor_id, session_id, user_id, expected_updated_at)
            preview = await self.preview(user_id)
            blocked = _retirement_block(preview)
            if blocked:
                raise AuthError(blocked)
            revoked = await self._commit(user, preview, actor_id=actor_id, reason=reason)
        await self._notify_retired(user)
        return revoked

    async def _admin_target(
        self, actor_id: str, session_id: str, user_id: str, expected_updated_at: str
    ) -> User:
        if actor_id == user_id:
            raise AuthError("self_admin_change")
        actor = await self.security.proofs.current(actor_id, session_id)
        if not is_admin_role(actor.role):
            raise AuthError("admin_required")
        user = await self.users.find_by_id(user_id)
        if user is None:
            raise AuthError("user_not_found")
        if user.account_state != "active":
            raise AuthError("account_retired")
        if user.updated_at.isoformat() != expected_updated_at:
            raise AuthError("user_changed")
        return user

    async def _commit(
        self, user: User, preview: dict, *, actor_id: str, reason: str = ""
    ) -> list[str]:
        now, iso = int(time.time()), datetime.now(UTC).isoformat()
        await self.users.update(user.id, account_state="deleting", is_active=0)
        revoked = await self.security.invalidate_credentials(
            user, "account.deletion_requested", actor_id=actor_id, reason=reason
        )
        await self.db.execute(
            "UPDATE registration_invites SET revoked = 1 WHERE created_by = ?",
            {"user": user.id},
        )
        if user.email:
            await self.db.execute(
                "UPDATE registration_invites SET email = NULL, revoked = 1 "
                "WHERE lower(email) = lower(?)",
                {"email": user.email},
            )
        for member in preview["memberships"]:
            await self.db.execute(
                "UPDATE project_shared_files SET owner_user_id = ? WHERE "
                "project_id = ? AND owner_user_id = ?",
                {"owner": member["owner_id"], "project": member["id"], "user": user.id},
            )
        await self.db.execute("DELETE FROM project_members WHERE user_id = ?", {"user": user.id})
        await self.db.execute(
            "UPDATE conversation_snapshots SET revoked_at = ?, token_hash = "
            "NULL, token_encrypted = NULL WHERE created_by = ?",
            {"at": iso, "user": user.id},
        )
        await self.db.execute(
            "UPDATE auth_data_exports SET state = ? WHERE user_id = ?",
            {"state": "revoked", "user": user.id},
        )
        await self.db.execute(
            "INSERT INTO auth_deletions (user_id,state,next_retry_at,created_"
            "at,updated_at) VALUES (?, ?, ?, ?, ?)",
            {"user": user.id, "state": "pending", "retry": now, "created": now, "updated": now},
        )
        return revoked

    async def _notify_retired(self, user: User) -> None:
        try:
            await self.security.notify(
                user, message="您的 ATLAS 账号已注销并停止访问，个人数据正在清理。"
            )
        except Exception:
            logger.warning("account.deletion_notification_failed user=%s", user.id)

    async def run_pending(self) -> None:
        now = int(time.time())
        # Completed tombstones are revisited to reap writes that finished after revocation.
        rows = await self.db.fetch_all(
            "SELECT user_id FROM auth_deletions WHERE next_retry_at <= ? AND "
            "lease_until <= ? ORDER BY next_retry_at LIMIT 20",
            {"now": now, "lease": now},
        )
        for row in rows:
            await self.run(row["user_id"])

    async def run(self, user_id: str) -> bool:
        now = int(time.time())
        claimed = await self.db.execute(
            "UPDATE auth_deletions SET lease_until = ?, attempts = attempts + 1 "
            "WHERE user_id = ? AND lease_until <= ?",
            {"lease": now + self.config.cleanup_lease_seconds, "user": user_id, "now": now},
        )
        if claimed != 1:
            return False
        phase = "private_files"
        try:
            user = await self.users.find_by_id(user_id)
            if user is None or user.account_state == "active":
                raise AuthError("account_retired")
            await self.data.stop_user(user_id)
            await self.data.erase_private(user_id, user.settings.get("avatar_object_key"))
            phase = "private_records"
            async with self.users.guard_credentials(user_id):
                await purge_private_records(self.db, user)
                previous = await self.db.fetch_one(
                    "SELECT completed_at FROM auth_deletions WHERE user_id = ?", {"user": user_id}
                )
                if not previous["completed_at"]:
                    await self.security.events.record(
                        "account.deletion_completed", target_id=user_id
                    )
                await self.db.execute(
                    "UPDATE auth_deletions SET state = 'done', lease_until = 0, "
                    "last_error = '', completed_at = COALESCE(completed_at, ?), "
                    "updated_at = ?, next_retry_at = ? WHERE user_id = ?",
                    {
                        "completed": now,
                        "updated": now,
                        "next": now + self.config.cleanup_interval_seconds,
                        "user": user_id,
                    },
                )
            return True
        except Exception as exc:
            logger.warning(
                "account.cleanup_failed user=%s phase=%s error=%s",
                user_id,
                phase,
                type(exc).__name__,
            )
            await self.db.execute(
                "UPDATE auth_deletions SET state = 'failed', lease_until = 0, "
                "last_error = 'cleanup_failed', updated_at = ?, next_retry_at = "
                "? WHERE user_id = ?",
                {
                    "updated": now,
                    "next": now + self.config.cleanup_interval_seconds,
                    "user": user_id,
                },
            )
            return False
