"""Persistent per-session FIFO queue for user follow-up messages.

Distinct from :class:`core.runtime.inbox.RunInbox` (ephemeral, plain-text,
in-process control channel for running sub-agents): queued messages belong to
the session across turns, survive refresh and restart, support edit/delete, and
carry the full user-turn payload (attachments and ``composer_context``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from core.providers.storage import DatabaseAdapter
from core.resources.models import ComposerMention

MAX_QUEUED_MESSAGES_PER_SESSION = 3
_SLASH_NAME_RE = re.compile(r"^[a-z][a-z0-9._-]{0,63}$")


class QueueError(RuntimeError):
    """Domain error raised for invalid or rejected queue operations."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class QueuedMessage:
    """One persisted follow-up waiting to run as the next independent turn."""

    id: str
    session_id: str
    user_id: str
    seq: int
    content: str
    attachments: tuple[dict[str, Any], ...] = ()
    composer_context: dict[str, Any] | None = None
    language: str | None = None
    input_origin: str | None = None
    created_at: str = ""

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "content": self.content,
            "created_at": self.created_at,
        }
        if self.attachments:
            payload["attachments"] = [dict(item) for item in self.attachments]
        if self.composer_context is not None:
            payload["composer_context"] = dict(self.composer_context)
        return payload


def _new_item_id() -> str:
    return f"msg_{uuid4().hex[:12]}"


def validate_queued_composer_context(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Validate and normalize ``composer_context`` against the stream schema contract."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise QueueError("composer_context must be an object", code="invalid_request")
    unknown = set(raw) - {"mentions", "slash_command"}
    if unknown:
        raise QueueError(
            f"unexpected composer_context fields: {', '.join(sorted(unknown))}",
            code="invalid_request",
        )
    raw_mentions = raw.get("mentions", [])
    if not isinstance(raw_mentions, list):
        raise QueueError("composer_context.mentions must be a list", code="invalid_request")
    normalized_mentions: list[dict[str, Any]] = []
    for entry in raw_mentions:
        try:
            mention = ComposerMention.model_validate(entry)
        except ValidationError as exc:
            raise QueueError(f"invalid composer mention: {exc}", code="invalid_request") from exc
        normalized_mentions.append(mention.model_dump(mode="json", exclude_none=True))
    result: dict[str, Any] = {"mentions": normalized_mentions}
    raw_slash = raw.get("slash_command")
    if raw_slash is not None:
        if not isinstance(raw_slash, dict) or set(raw_slash) != {"name", "args", "raw"}:
            raise QueueError("invalid composer_context.slash_command", code="invalid_request")
        name = raw_slash["name"]
        args = raw_slash["args"]
        raw_text = raw_slash["raw"]
        if (
            not isinstance(name, str)
            or not _SLASH_NAME_RE.fullmatch(name)
            or not isinstance(args, list)
            or not all(isinstance(arg, str) for arg in args)
            or not isinstance(raw_text, str)
            or len(raw_text) < 2
            or not raw_text.startswith("/")
        ):
            raise QueueError("invalid composer_context.slash_command", code="invalid_request")
        result["slash_command"] = {"name": name, "args": list(args), "raw": raw_text}
    elif "slash_command" in raw:
        result["slash_command"] = None
    return result


def _strip_stale_composer_context_on_edit(
    composer_context: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Drop stale slash invocation and mention character ranges when queued text changes."""
    if composer_context is None:
        return None
    mentions: list[dict[str, Any]] = []
    for entry in composer_context.get("mentions") or ():
        if isinstance(entry, dict):
            cleaned = {k: v for k, v in entry.items() if k != "range"}
            mentions.append(cleaned)
    return {"mentions": mentions}


def _classify_write_error(exc: Exception) -> QueueError | None:
    sqlstate = str(getattr(exc, "sqlstate", "") or "")
    msg = str(exc).lower()
    if sqlstate == "23503" or "foreign key" in msg:
        return QueueError("session not found", code="session_not_found")
    if sqlstate == "23505" or "unique constraint" in msg or "duplicate key" in msg:
        return QueueError("queued message conflict", code="duplicate_message_id")
    return None


def _encode_payload(
    *,
    content: str,
    attachments: Sequence[dict[str, Any]],
    composer_context: dict[str, Any] | None,
    language: str | None,
    input_origin: str | None,
) -> str:
    body: dict[str, Any] = {"content": content}
    if attachments:
        body["attachments"] = [dict(item) for item in attachments]
    if composer_context is not None:
        body["composer_context"] = dict(composer_context)
    if language:
        body["language"] = language
    if input_origin:
        body["input_origin"] = input_origin
    return json.dumps(body, ensure_ascii=False)


def _row_to_item(row: dict[str, Any]) -> QueuedMessage:
    raw = row.get("payload_json")
    data = json.loads(raw) if isinstance(raw, str) and raw else {}
    if not isinstance(data, dict):
        data = {}
    raw_attachments = data.get("attachments")
    attachments = (
        tuple(dict(item) for item in raw_attachments if isinstance(item, dict))
        if isinstance(raw_attachments, list)
        else ()
    )
    raw_ctx = data.get("composer_context")
    composer_context = dict(raw_ctx) if isinstance(raw_ctx, dict) else None
    raw_lang = data.get("language")
    raw_origin = data.get("input_origin")
    return QueuedMessage(
        id=str(row["id"]),
        session_id=str(row["session_id"]),
        user_id=str(row["user_id"]),
        seq=int(row["seq"]),
        content=str(data.get("content") or ""),
        attachments=attachments,
        composer_context=composer_context,
        language=str(raw_lang) if isinstance(raw_lang, str) and raw_lang else None,
        input_origin=str(raw_origin) if isinstance(raw_origin, str) and raw_origin else None,
        created_at=str(row["created_at"]),
    )


class SessionQueueRepository:
    """SQLite/PostgreSQL persistence for ``session_queued_messages``."""

    table = "session_queued_messages"

    def __init__(self, db: DatabaseAdapter, *, guard_session: Any | None = None) -> None:
        self._db = db
        self._guard_session = guard_session

    @asynccontextmanager
    async def _lock(self, session_id: str):
        if callable(self._guard_session):
            async with self._guard_session(session_id):
                yield
        else:
            async with self._db.transaction():
                if self._db.dialect().name == "postgres":
                    await self._db.fetch_one(
                        "SELECT id FROM chat_sessions WHERE id = ? FOR NO KEY UPDATE",
                        {"id": session_id},
                    )
                yield

    async def get(self, session_id: str, item_id: str) -> QueuedMessage | None:
        row = await self._db.fetch_one(
            f"SELECT * FROM {self.table} WHERE id = ? AND session_id = ?",
            {"id": item_id, "session_id": session_id},
        )
        return _row_to_item(row) if row is not None else None

    async def list_for_session(self, session_id: str) -> list[QueuedMessage]:
        rows = await self._db.fetch_all(
            f"SELECT * FROM {self.table} WHERE session_id = ? ORDER BY seq ASC",
            {"session_id": session_id},
        )
        return [_row_to_item(row) for row in rows]

    async def count_for_session(self, session_id: str) -> int:
        row = await self._db.fetch_one(
            f"SELECT COUNT(*) AS cnt FROM {self.table} WHERE session_id = ?",
            {"session_id": session_id},
        )
        return int(row["cnt"]) if row is not None else 0

    async def peek_head(self, session_id: str) -> QueuedMessage | None:
        row = await self._db.fetch_one(
            f"SELECT * FROM {self.table} WHERE session_id = ? ORDER BY seq ASC LIMIT 1",
            {"session_id": session_id},
        )
        return _row_to_item(row) if row is not None else None

    async def enqueue(
        self,
        *,
        session_id: str,
        user_id: str,
        content: str,
        attachments: Sequence[dict[str, Any]] = (),
        composer_context: dict[str, Any] | None = None,
        language: str | None = None,
        input_origin: str | None = None,
        item_id: str | None = None,
        max_items: int = MAX_QUEUED_MESSAGES_PER_SESSION,
    ) -> QueuedMessage:
        effective_id = item_id or _new_item_id()
        now_iso = datetime.now(UTC).isoformat()
        payload_json = _encode_payload(
            content=content,
            attachments=attachments,
            composer_context=composer_context,
            language=language,
            input_origin=input_origin,
        )
        async with self._lock(session_id):
            owner_row = await self._db.fetch_one(
                "SELECT user_id FROM chat_sessions WHERE id = ?",
                {"id": session_id},
            )
            if owner_row is None or str(owner_row["user_id"]) != user_id:
                raise QueueError("session not found", code="session_not_found")
            if item_id is not None:
                existing = await self._db.fetch_one(
                    f"SELECT session_id FROM {self.table} WHERE id = ?",
                    {"id": effective_id},
                )
                if existing is not None:
                    if str(existing["session_id"]) == session_id:
                        raise QueueError(
                            "queued message id already exists",
                            code="duplicate_message_id",
                        )
                    # Avoid leaking cross-session queued message IDs via 409/500 collisions.
                    effective_id = _new_item_id()
                else:
                    sent = await self._db.fetch_one(
                        "SELECT session_id FROM messages WHERE id = ?",
                        {"id": effective_id},
                    )
                    if sent is not None:
                        if str(sent["session_id"]) == session_id:
                            raise QueueError(
                                "message id was already sent",
                                code="duplicate_message_id",
                            )
                        effective_id = _new_item_id()
            stats = await self._db.fetch_one(
                f"SELECT COUNT(*) AS cnt, COALESCE(MAX(seq), 0) AS max_seq "
                f"FROM {self.table} WHERE session_id = ?",
                {"session_id": session_id},
            )
            count = int(stats["cnt"]) if stats is not None else 0
            if count >= max_items:
                raise QueueError(
                    f"at most {max_items} queued messages are allowed per session",
                    code="queue_full",
                )
            next_seq = (int(stats["max_seq"]) if stats is not None else 0) + 1
            try:
                await self._db.execute(
                    f"INSERT INTO {self.table} "
                    f"(id, session_id, user_id, seq, payload_json, created_at) "
                    f"VALUES (?, ?, ?, ?, ?, ?)",
                    {
                        "id": effective_id,
                        "session_id": session_id,
                        "user_id": user_id,
                        "seq": next_seq,
                        "payload_json": payload_json,
                        "created_at": now_iso,
                    },
                )
            except Exception as exc:
                mapped = _classify_write_error(exc)
                if mapped is not None:
                    raise mapped from exc
                raise
        return QueuedMessage(
            id=effective_id,
            session_id=session_id,
            user_id=user_id,
            seq=next_seq,
            content=content,
            attachments=tuple(dict(item) for item in attachments),
            composer_context=dict(composer_context) if composer_context is not None else None,
            language=language,
            input_origin=input_origin,
            created_at=now_iso,
        )

    async def update_content(
        self, session_id: str, item_id: str, *, content: str
    ) -> QueuedMessage | None:
        async with self._lock(session_id):
            row = await self._db.fetch_one(
                f"SELECT * FROM {self.table} WHERE id = ? AND session_id = ?",
                {"id": item_id, "session_id": session_id},
            )
            if row is None:
                return None
            existing = _row_to_item(row)
            if existing.content == content:
                return existing
            next_ctx = _strip_stale_composer_context_on_edit(existing.composer_context)
            payload_json = _encode_payload(
                content=content,
                attachments=existing.attachments,
                composer_context=next_ctx,
                language=existing.language,
                input_origin=existing.input_origin,
            )
            updated = await self._db.fetch_one(
                f"UPDATE {self.table} SET payload_json = ? "
                f"WHERE id = ? AND session_id = ? RETURNING *",
                {"payload_json": payload_json, "id": item_id, "session_id": session_id},
            )
            return _row_to_item(updated) if updated is not None else None

    async def delete(self, session_id: str, item_id: str) -> bool:
        async with self._lock(session_id):
            row = await self._db.fetch_one(
                f"DELETE FROM {self.table} WHERE id = ? AND session_id = ? RETURNING id",
                {"id": item_id, "session_id": session_id},
            )
            return row is not None

    async def pop(self, session_id: str, item_id: str) -> QueuedMessage | None:
        async with self._lock(session_id):
            row = await self._db.fetch_one(
                f"DELETE FROM {self.table} WHERE id = ? AND session_id = ? RETURNING *",
                {"id": item_id, "session_id": session_id},
            )
            return _row_to_item(row) if row is not None else None

    async def requeue_front(self, item: QueuedMessage, *, preserve_seq: bool = False) -> None:
        """Restore a popped item after a failed launch (optionally keeping its original seq)."""
        payload_json = _encode_payload(
            content=item.content,
            attachments=item.attachments,
            composer_context=item.composer_context,
            language=item.language,
            input_origin=item.input_origin,
        )
        async with self._lock(item.session_id):
            seq: int | None = None
            if preserve_seq:
                taken = await self._db.fetch_one(
                    f"SELECT 1 AS hit FROM {self.table} WHERE session_id = ? AND seq = ?",
                    {"session_id": item.session_id, "seq": item.seq},
                )
                if taken is None:
                    seq = item.seq
            if seq is None:
                row = await self._db.fetch_one(
                    f"SELECT MIN(seq) AS min_seq FROM {self.table} WHERE session_id = ?",
                    {"session_id": item.session_id},
                )
                min_seq = row["min_seq"] if row is not None else None
                seq = (int(min_seq) - 1) if min_seq is not None else item.seq
            await self._db.execute(
                f"INSERT INTO {self.table} "
                f"(id, session_id, user_id, seq, payload_json, created_at) "
                f"VALUES (?, ?, ?, ?, ?, ?)",
                {
                    "id": item.id,
                    "session_id": item.session_id,
                    "user_id": item.user_id,
                    "seq": seq,
                    "payload_json": payload_json,
                    "created_at": item.created_at or datetime.now(UTC).isoformat(),
                },
            )
