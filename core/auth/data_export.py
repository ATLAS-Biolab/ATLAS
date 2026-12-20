"""Purpose-bound private account exports, built and streamed through injected ports."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from uuid import uuid4

from core.auth.account_security import AccountSecurity
from core.auth.errors import AuthError
from core.auth.models import User
from core.config.models import AccountDataConfig
from core.messages.models import MessageType, is_user_visible, to_history_display
from core.providers.account_data import AccountDataPort, ExportEntry, ExportScope
from core.providers.memory import MemoryPort
from core.session.ids import ChatSessionId, is_user_facing_chat_session_id
from core.session.repository import SessionRepository


def json_entry(name: str, value: object) -> ExportEntry:
    return ExportEntry(name, json.dumps(value, ensure_ascii=False, indent=2).encode())


def export_summary(row: dict) -> dict:
    return {key: row[key] for key in ("id", "state", "expires_at", "size_bytes", "file_count")}


class AccountExports:
    def __init__(
        self,
        security: AccountSecurity,
        data: AccountDataPort,
        config: AccountDataConfig,
        sessions: SessionRepository,
        memory: MemoryPort | None,
    ) -> None:
        self.security, self.data, self.config = security, data, config
        self.db, self.users = security.db, security.users
        self.sessions, self.memory = sessions, memory

    async def project_ids(self, user_id: str) -> tuple[str, ...]:
        rows = await self.db.fetch_all(
            "SELECT pm.project_id FROM project_members pm JOIN projects p"
            " ON p.id = pm.project_id "
            "WHERE pm.user_id = ? AND p.state = 'active' ORDER BY pm.project_id",
            {"user": user_id},
        )
        return tuple(row["project_id"] for row in rows)

    async def list(self, user_id: str) -> dict:
        rows = await self.db.fetch_all(
            "SELECT id, state, expires_at, size_bytes, file_count FROM auth_data_exports "
            "WHERE user_id = ? AND expires_at > ? ORDER BY created_at DES"
            "C, id DESC LIMIT 100",
            {"user": user_id, "now": int(time.time())},
        )
        return {"items": rows}

    async def create(self, user_id: str, session_id: str) -> dict:
        identifier, now = "export_" + uuid4().hex, int(time.time())
        async with self.users.guard_credentials(user_id):
            user = await self.security.proofs.current(user_id, session_id)
            pending = await self.db.fetch_one(
                "SELECT COUNT(*) AS total FROM auth_data_exports WHERE user_i"
                "d = ? AND expires_at > ?",
                {"user": user_id, "now": now},
            )
            if pending["total"] >= 3:
                raise AuthError("too_many_requests")
            projects = await self.project_ids(user_id)
            snapshots = await self.db.fetch_all(
                "SELECT id FROM conversation_snapshots WHERE created_by = ? A"
                "ND revoked_at IS NULL ORDER BY id",
                {"user": user_id},
            )
            scope = ExportScope(user_id, projects, tuple(row["id"] for row in snapshots))
            await self.db.execute(
                "INSERT INTO auth_data_exports (id,user_id,epoch,state,projec"
                "t_ids,expires_at,created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                {
                    "id": identifier,
                    "user": user_id,
                    "epoch": user.auth_epoch,
                    "state": "building",
                    "projects": json.dumps(projects),
                    "expires": now + self.config.export_ttl_seconds,
                    "created": now,
                },
            )
        try:
            async with asyncio.timeout(self.config.export_timeout_seconds):
                info = await self.data.build_archive(identifier, scope, self.entries(user, scope))
            async with self.users.guard_credentials(user_id):
                current = await self.security.proofs.current(user_id, session_id)
                if (
                    current.auth_epoch != user.auth_epoch
                    or await self.project_ids(user_id) != projects
                ):
                    raise AuthError("export_unavailable")
                await self.db.execute(
                    "UPDATE auth_data_exports SET state = 'ready', size_bytes = ?"
                    ", file_count = ? WHERE id = ?",
                    {"bytes": info["size_bytes"], "count": info["file_count"], "id": identifier},
                )
                await self.security.events.record(
                    "account.export_created", actor_id=user_id, target_id=user_id
                )
        except BaseException as exc:
            await self.data.remove_archive(identifier, user_id)
            await self.db.execute("DELETE FROM auth_data_exports WHERE id = ?", {"id": identifier})
            if isinstance(exc, TimeoutError):
                raise AuthError("export_limit_exceeded") from exc
            if isinstance(exc, Exception) and not isinstance(exc, AuthError):
                raise AuthError("export_unavailable") from exc
            raise
        row = await self.db.fetch_one(
            "SELECT * FROM auth_data_exports WHERE id = ?", {"id": identifier}
        )
        return export_summary(row)

    async def accessible(self, user_id: str, session_id: str, identifier: str) -> dict:
        user = await self.security.proofs.current(user_id, session_id)
        row = await self.db.fetch_one(
            "SELECT * FROM auth_data_exports WHERE id = ? AND user_id = ?",
            {"id": identifier, "user": user_id},
        )
        if (
            not row
            or row["state"] != "ready"
            or row["epoch"] != user.auth_epoch
            or row["expires_at"] <= int(time.time())
            or not set(json.loads(row["project_ids"])).issubset(await self.project_ids(user_id))
        ):
            raise AuthError("export_unavailable")
        return row

    async def authorize_download(self, user_id: str, session_id: str, identifier: str) -> None:
        async with self.users.guard_credentials(user_id):
            await self.accessible(user_id, session_id, identifier)
            await self.security.events.record(
                "account.export_downloaded", actor_id=user_id, target_id=user_id
            )

    async def stream(self, user_id: str, session_id: str, identifier: str) -> AsyncIterator[bytes]:
        async for chunk in self.data.stream_archive(identifier, user_id):
            await self.accessible(user_id, session_id, identifier)
            yield chunk

    async def remove(self, user_id: str, identifier: str) -> None:
        row = await self.db.fetch_one(
            "SELECT id FROM auth_data_exports WHERE id = ? AND user_id = ?",
            {"id": identifier, "user": user_id},
        )
        if not row:
            raise AuthError("export_unavailable")
        await self.data.remove_archive(identifier, user_id)
        await self.db.execute(
            "DELETE FROM auth_data_exports WHERE id = ? AND user_id = ?",
            {"id": identifier, "user": user_id},
        )

    async def rows(self, sql: str, params: dict) -> AsyncIterator[dict]:
        offset = 0
        while True:
            rows = await self.db.fetch_all(
                sql + " LIMIT ? OFFSET ?", {**params, "limit": 50, "offset": offset}
            )
            if not rows:
                return
            for row in rows:
                yield row
            offset += len(rows)

    async def purge_expired(self) -> None:
        now = int(time.time())
        rows = await self.db.fetch_all(
            "SELECT id,user_id FROM auth_data_exports WHERE expires_at <= ? OR "
            "(state = 'building' AND created_at < ?) LIMIT 100",
            {"now": now, "stale": now - self.config.export_timeout_seconds - 60},
        )
        for row in rows:
            await self.data.remove_archive(row["id"], row["user_id"])
            await self.db.execute("DELETE FROM auth_data_exports WHERE id = ?", {"id": row["id"]})

    async def entries(self, user: User, scope: ExportScope) -> AsyncIterator[ExportEntry]:
        yield json_entry(
            "profile.json",
            {
                "id": user.id,
                "username": user.username,
                "nickname": user.nickname,
                "email": user.email,
                "organization": user.organization,
                "email_verified": user.email_verified,
                "created_at": user.created_at.isoformat(),
                "preferences": {
                    k: v
                    for k, v in user.preferences.items()
                    if k in {"locale", "timezone", "tool_permission_level", "dream_enabled"}
                },
            },
        )
        if self.memory:
            document = await self.memory.read(user.id)
            yield ExportEntry("personal-memory.md", document.text.encode())
        async for session in self.rows(
            "SELECT id, title, project_id, created_at FROM chat_sessions "
            "WHERE user_id = ? ORDER BY id",
            {"user": user.id},
        ):
            if session["project_id"] and session["project_id"] not in scope.project_ids:
                continue
            sid = session["id"]
            if not is_user_facing_chat_session_id(sid):
                continue
            yield json_entry(f"conversations/{sid}/session.json", session)
            after = None
            page = 0
            while True:
                messages = await self.sessions.get_owned_message_page(
                    ChatSessionId(sid), user.id, after=after
                )
                if not messages:
                    break
                visible = []
                for message in messages:
                    if not is_user_visible(message) or message.message_type in {
                        MessageType.SYSTEM,
                        MessageType.COMPACTION_SUMMARY,
                    }:
                        continue
                    display = to_history_display(message)
                    text = (
                        display.display_content
                        if message.message_type
                        in {MessageType.USER_INPUT, MessageType.ASSISTANT_RESPONSE}
                        else (message.tool_name or "tool")
                    )
                    visible.append(
                        {
                            "id": display.id,
                            "type": display.message_type.value,
                            "text": text,
                            "created_at": display.created_at,
                            "attachments": display.data.get("attachments", []),
                        }
                    )
                yield json_entry(f"conversations/{sid}/messages-{page}.json", visible)
                after = (messages[-1].message_index, messages[-1].id)
                page += 1
        sources = (
            (
                "resources",
                "SELECT id,kind,name,slug,enabled FROM resource_bindings WHER"
                "E scope_user_id = ? ORDER BY id",
            ),
            (
                "agents",
                "SELECT agent_id,name,instructions,description FROM agent_con"
                "figs WHERE scope = 'user' AND created_by = ? ORDER BY agent_"
                "id",
            ),
        )
        for folder, sql in sources:
            index = 0
            async for row in self.rows(sql, {"user": user.id}):
                yield json_entry(f"{folder}/{index}.json", row)
                index += 1
