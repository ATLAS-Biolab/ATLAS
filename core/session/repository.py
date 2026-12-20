"""Chat session and message persistence."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from core.messages.active_history import active_load_start
from core.messages.history import (
    HISTORY_PAGE_SIZE,
    MAX_LATEST_TURN_ALIGN_ROWS,
    TURN_ALIGN_PAD,
    HistoryPage,
)
from core.messages.models import (
    BACKGROUND_TOOL_NAMES,
    DELEGATION_TOOLS,
    PERSONAL_MEMORY_META,
    MessageType,
    UnifiedMessage,
    is_model_only_metadata,
    is_superseded,
    is_user_visible,
    preserves_empty_display,
    turn_generation,
)
from core.messages.ownership import ExecutionOwnership, ExecutionOwnershipLostError
from core.messages.parts import dump_content_parts, parse_content_parts
from core.messages.sanitize import strip_null_bytes
from core.messages.store import HistoryRevisionConflictError
from core.providers.dialect import SqlDialect
from core.session.ids import (
    ChatSessionId,
    as_chat_session_id,
    is_review_session_id,
    is_user_facing_chat_session_id,
)
from core.session.models import ChatSession
from core.storage.repository import BaseRepository


def filter_preference_seed_patch(
    current: Mapping[str, Any],
    patch: Mapping[str, Any],
    seed_keys: frozenset[str],
) -> dict[str, Any]:
    """Drop *seed_keys* already present in *current* (keeping model + thinking atomic)."""
    if not seed_keys:
        return dict(patch)
    model_pinned = bool(current.get("model_override"))
    out: dict[str, Any] = {}
    for key, value in patch.items():
        if key in seed_keys and (
            current.get(key) not in (None, "")
            or (key == "thinking_payload" and "model_override" in seed_keys and model_pinned)
        ):
            continue
        out[key] = value
    return out


def _now() -> datetime:
    return datetime.now(UTC)


def _dt_to_str(value: datetime) -> str:
    return value.isoformat()


def _str_to_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def new_chat_session_id() -> ChatSessionId:
    return ChatSessionId(f"web_{uuid4().hex[:12]}")


def prepare_message_rows(
    session_id: ChatSessionId, messages: Sequence[UnifiedMessage]
) -> list[dict[str, Any]]:
    """Sanitize and serialize canonical messages before opening a write transaction."""
    rows = []
    for message in messages:
        tool_calls = strip_null_bytes(message.tool_calls)
        rows.append(
            {
                "id": message.id,
                "session_id": str(session_id),
                "message_type": message.message_type.value,
                "content": strip_null_bytes(message.content),
                "display_content": strip_null_bytes(message.display_content),
                "tool_name": message.tool_name,
                "tool_params": strip_null_bytes(message.tool_params),
                "tool_result": strip_null_bytes(message.tool_result),
                "tool_call_id": message.tool_call_id,
                "tool_calls": json.dumps(tool_calls) if tool_calls else None,
                "display_style": message.display_style,
                "is_error": int(message.is_error),
                "llm_mode": message.llm_mode,
                "original_role": message.original_role,
                "metadata": json.dumps(strip_null_bytes(message.metadata)),
                "message_index": message.message_index,
                "llm_call_seq": message.llm_call_seq,
                "created_at": _dt_to_str(message.created_at),
                "content_parts": strip_null_bytes(dump_content_parts(message.content_parts)),
            }
        )
    return rows


class SessionRepository(BaseRepository[ChatSession]):
    table = "chat_sessions"

    async def list_sessions(
        self,
        user_id: str,
        project_id: str | None = None,
        *,
        filter_by_project: bool = False,
    ) -> list[ChatSession]:
        if filter_by_project:
            if project_id is None:
                rows = await self._db.fetch_all(
                    """
                    SELECT * FROM chat_sessions
                    WHERE is_active = 1
                      AND kind = 'chat'
                      AND user_id = ?
                      AND project_id IS NULL
                    ORDER BY updated_at DESC
                    """,
                    {"owner_user_id": user_id},
                )
                return self._user_facing(rows)
            # 项目会话默认私人：只列本人创建的，且本人仍是成员。
            rows = await self._db.fetch_all(
                """
                SELECT * FROM chat_sessions
                WHERE is_active = 1
                  AND project_id = ?
                  AND user_id = ?
                  AND EXISTS (
                    SELECT 1
                    FROM project_members pm
                    WHERE pm.project_id = chat_sessions.project_id
                      AND pm.user_id = chat_sessions.user_id
                  )
                ORDER BY updated_at DESC
                """,
                {"project_id": project_id, "owner_user_id": user_id},
            )
            return self._user_facing(rows)
        rows = await self._db.fetch_all(
            """
            SELECT * FROM chat_sessions
            WHERE is_active = 1
              AND kind = 'chat'
              AND user_id = ?
              AND (
                project_id IS NULL
                OR EXISTS (
                  SELECT 1
                  FROM project_members pm
                  WHERE pm.project_id = chat_sessions.project_id
                    AND pm.user_id = chat_sessions.user_id
                )
              )
            ORDER BY updated_at DESC
            """,
            {"owner_user_id": user_id},
        )
        return self._user_facing(rows)

    async def list_sessions_in_project(self, project_id: str) -> list[ChatSession]:
        rows = await self._db.fetch_all(
            """
            SELECT * FROM chat_sessions
            WHERE is_active = 1 AND project_id = ?
            ORDER BY updated_at DESC
            """,
            {"project_id": project_id},
        )
        return self._user_facing(rows)

    def _user_facing_sql(self) -> str:
        """Exact SQL equivalent of ``is_user_facing_chat_session_id`` (``^web_[0-9a-f]{12}$``)."""
        if self._db.dialect().name == "postgres":
            return "id ~ '^web_[0-9a-f]{12}$'"
        if self._db.dialect().name == "mysql":
            return "id REGEXP '^web_[0-9a-f]{12}$'"
        return (
            "id GLOB "
            "'web_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]"
            "[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'"
        )

    def _list_sessions_where(
        self,
        user_id: str,
        *,
        project_id: str | None = None,
        filter_by_project: bool = False,
        query: str = "",
    ) -> tuple[str, dict[str, Any]]:
        conds = ["is_active = 1", self._user_facing_sql()]
        params: dict[str, Any] = {}
        if filter_by_project:
            if project_id is None:
                conds.extend(["kind = 'chat'", "user_id = ?", "project_id IS NULL"])
                params["owner_user_id"] = user_id
            else:
                # 项目会话默认私人：只列本人创建的，且本人仍是成员。
                conds.extend(
                    [
                        "project_id = ?",
                        "user_id = ?",
                        "EXISTS ("
                        "SELECT 1 FROM project_members pm "
                        "WHERE pm.project_id = chat_sessions.project_id "
                        "AND pm.user_id = chat_sessions.user_id"
                        ")",
                    ]
                )
                params["project_id"] = project_id
                params["owner_user_id"] = user_id
        else:
            conds.extend(
                [
                    "kind = 'chat'",
                    "user_id = ?",
                    "(project_id IS NULL OR EXISTS ("
                    "SELECT 1 FROM project_members pm "
                    "WHERE pm.project_id = chat_sessions.project_id "
                    "AND pm.user_id = chat_sessions.user_id"
                    "))",
                ]
            )
            params["owner_user_id"] = user_id
        needle = query.strip().lower()
        if needle:
            escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            conds.append(
                "(LOWER(COALESCE(title, '')) LIKE ? ESCAPE '\\' OR LOWER(id) LIKE ? ESCAPE '\\')"
            )
            params["q_title"] = pattern
            params["q_id"] = pattern
        return " AND ".join(conds), params

    async def list_sessions_page(
        self,
        user_id: str,
        *,
        project_id: str | None = None,
        filter_by_project: bool = False,
        query: str = "",
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[ChatSession], int]:
        """Paginated user-facing session picker with SQL search + LIMIT/OFFSET pushdown."""
        where, params = self._list_sessions_where(
            user_id,
            project_id=project_id,
            filter_by_project=filter_by_project,
            query=query,
        )
        page_limit = max(1, int(limit))
        page_offset = max(0, int(offset))
        count_row = await self._db.fetch_one(
            f"SELECT COUNT(*) AS cnt FROM chat_sessions WHERE {where}",  # noqa: S608
            dict(params),
        )
        total = int(count_row["cnt"]) if count_row else 0
        if total == 0 or page_offset >= total:
            return [], total
        page_params = {**params, "limit": page_limit, "offset": page_offset}
        rows = await self._db.fetch_all(
            f"SELECT * FROM chat_sessions WHERE {where} "  # noqa: S608
            "ORDER BY updated_at DESC LIMIT ? OFFSET ?",
            page_params,
        )
        return self._user_facing(rows), total

    async def get_recent_messages_for_sessions(
        self,
        session_ids: Sequence[str],
        *,
        limit: int = 40,
        for_display: bool = True,
    ) -> dict[str, list[UnifiedMessage]]:
        """Fetch the latest ``limit`` rows for many sessions in one indexed Top-N query.

        Avoids N+1 pool starvation on ``GET /api/sessions`` while strictly scanning
        at most ``limit`` index entries per session via ``idx_messages_session``.
        """
        unique_ids = list(dict.fromkeys(str(sid) for sid in session_ids if sid))
        if not unique_ids:
            return {}
        per_limit = max(1, int(limit))
        select = self._messages_select(for_display=for_display)
        dialect_name = self._db.dialect().name
        grouped: dict[str, list[UnifiedMessage]] = {sid: [] for sid in unique_ids}

        # Keep compound query size bounded well below SQLite's compound-select limit.
        chunk_size = 50
        for start in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[start : start + chunk_size]
            if dialect_name == "postgres":
                values_sql = ", ".join("(?::text)" for _ in chunk)
                params: dict[str, Any] = {f"sid_{i}": sid for i, sid in enumerate(chunk)}
                params["per_limit"] = per_limit
                sql = (
                    "SELECT m.* "
                    f"FROM (VALUES {values_sql}) AS s(sid) "  # noqa: S608
                    f"CROSS JOIN LATERAL ({select} "
                    "WHERE session_id = s.sid ORDER BY message_index DESC LIMIT ?) m"
                )
            else:
                branches: list[str] = []
                params = {}
                for i, sid in enumerate(chunk):
                    branches.append(
                        f"SELECT * FROM ({select} "  # noqa: S608
                        "WHERE session_id = ? ORDER BY message_index DESC LIMIT ?)"
                    )
                    params[f"sid_{i}"] = sid
                    params[f"lim_{i}"] = per_limit
                sql = " UNION ALL ".join(branches)
            rows = await self._db.fetch_all(sql, params)
            for row in rows:
                msg = self._message_from_row(row, slim_metadata=for_display)
                bucket = grouped.get(str(msg.session_id))
                if bucket is not None:
                    bucket.append(msg)

        for bucket in grouped.values():
            bucket.sort(key=lambda item: item.message_index)
        return grouped

    async def get_recent_activity_rows_for_sessions(
        self,
        session_ids: Sequence[str],
        *,
        limit: int = 40,
    ) -> dict[str, list[tuple[str, str | dict[str, Any] | None]]]:
        """Minimal newest-first ``(message_type, metadata)`` tails for ``/api/sessions`` badges.

        Fetches only the 4 lightweight columns needed by ``pending_interactive_kind_from_rows``
        in a single indexed Top-N batch query without JSON rewriting or Pydantic validation.
        """
        unique_ids = list(dict.fromkeys(str(sid) for sid in session_ids if sid))
        if not unique_ids:
            return {}
        per_limit = max(1, int(limit))
        dialect = self._db.dialect()
        dialect_name = dialect.name
        grouped: dict[str, list[tuple[int, str, str | dict[str, Any] | None]]] = {
            sid: [] for sid in unique_ids
        }
        # Skip toasted metadata blobs (reasoning_content / data.details / data.tool_params)
        # for rows that cannot affect pending_interactive_kind_from_rows.
        slim_meta = _slim_metadata_sql(dialect)
        meta_expr = (
            "CASE WHEN message_type = 'user_input' "
            "OR COALESCE(metadata, '') LIKE '%\"ui\"%' "
            "OR COALESCE(metadata, '') LIKE '%\"fork_source_message_id\"%' "
            f"THEN {slim_meta} ELSE NULL END AS metadata"
        )
        cols = f"SELECT session_id, message_type, {meta_expr}, message_index FROM messages"
        chunk_size = 50
        for start in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[start : start + chunk_size]
            if dialect_name == "postgres":
                values_sql = ", ".join("(?::text)" for _ in chunk)
                params: dict[str, Any] = {f"sid_{i}": sid for i, sid in enumerate(chunk)}
                params["per_limit"] = per_limit
                sql = (
                    "SELECT m.session_id, m.message_type, m.metadata, m.message_index "
                    f"FROM (VALUES {values_sql}) AS s(sid) "  # noqa: S608
                    f"CROSS JOIN LATERAL ({cols} "
                    "WHERE session_id = s.sid ORDER BY message_index DESC LIMIT ?) m"
                )
            else:
                branches: list[str] = []
                params = {}
                for i, sid in enumerate(chunk):
                    branches.append(
                        f"SELECT * FROM ({cols} "  # noqa: S608
                        "WHERE session_id = ? ORDER BY message_index DESC LIMIT ?)"
                    )
                    params[f"sid_{i}"] = sid
                    params[f"lim_{i}"] = per_limit
                sql = " UNION ALL ".join(branches)
            rows = await self._db.fetch_all(sql, params)
            for row in rows:
                bucket = grouped.get(str(row["session_id"]))
                if bucket is not None:
                    bucket.append(
                        (int(row["message_index"]), str(row["message_type"]), row.get("metadata"))
                    )
        out: dict[str, list[tuple[str, str | dict[str, Any] | None]]] = {}
        for sid, items in grouped.items():
            items.sort(key=lambda item: item[0], reverse=True)
            out[sid] = [(mtype, meta) for _, mtype, meta in items]
        return out

    def _user_facing(self, rows: list[dict]) -> list[ChatSession]:
        # Hide sub-agent / review / team internal transcripts from the session picker.
        sessions: list[ChatSession] = []
        for row in rows:
            entity = self._row_to_entity(row)
            if is_user_facing_chat_session_id(str(entity.id)):
                sessions.append(entity)
        return sessions

    async def list_reviews_for_source(
        self, source_session_id: str, *, user_id: str | None
    ) -> list[ChatSession]:
        """Active review sessions of a user-facing source chat, oldest first.

        ``user_id`` is required (no default) so callers must pass ``user_id=None``
        explicitly for cross-tenant admin reads.
        """
        params: dict[str, Any] = {}
        conds: list[str] = []
        if user_id is not None:
            conds.append("user_id = ?")
            params["user_id"] = user_id
        conds.extend(["parent_session_id = ?", "is_active = 1"])
        params["parent_session_id"] = source_session_id
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM chat_sessions
            WHERE {" AND ".join(conds)}
            ORDER BY created_at ASC
            """,
            params,
        )
        entities = [self._row_to_entity(row) for row in rows]
        return [item for item in entities if is_review_session_id(str(item.id))]

    async def search_session_messages(
        self,
        session_id: ChatSessionId,
        *,
        query: str,
        limit: int = 20,
        before_index: int | None = None,
    ) -> list[UnifiedMessage]:
        """Case-insensitive substring search over content / display / tool fields.

        Used by the review agent; not a full-text index.
        """
        needle = query.strip()
        if not needle:
            return []
        page = max(1, min(int(limit), 50))
        pattern = f"%{needle.lower()}%"
        where = (
            "session_id = ? AND ("
            "LOWER(COALESCE(content, '')) LIKE ? OR "
            "LOWER(COALESCE(display_content, '')) LIKE ? OR "
            "LOWER(COALESCE(tool_params, '')) LIKE ? OR "
            "LOWER(COALESCE(tool_result, '')) LIKE ?"
            ")"
        )
        params: dict[str, Any] = {
            "session_id": str(session_id),
            "q_content": pattern,
            "q_display": pattern,
            "q_params": pattern,
            "q_result": pattern,
        }
        if before_index is not None:
            where += " AND message_index < ?"
            params["before_index"] = before_index
        fetch_limit = min(page * 4, 200)
        rows = await self._db.fetch_all(
            f"SELECT * FROM messages WHERE {where} "  # noqa: S608
            f"ORDER BY message_index DESC LIMIT {fetch_limit}",
            params,
        )
        messages = [msg for row in rows if not is_superseded(msg := self._message_from_row(row))][
            :page
        ]
        messages.reverse()
        return messages

    async def prune_empty_sessions(self) -> int:
        """Hard-delete sessions that were never started.

        A session counts as "never started" when it has an empty title and no
        persisted messages — i.e. a placeholder created by an accidental
        "+ 新建" or an aborted WS query that never produced output. Real
        conversations (titled, or untitled-but-with-messages) are preserved.
        Returns the number of sessions removed.
        """
        rows = await self._db.fetch_all(
            """
            SELECT id FROM chat_sessions
            WHERE title = ''
              AND kind = 'chat'
              AND NOT EXISTS (
                SELECT 1 FROM messages WHERE messages.session_id = chat_sessions.id
              )
            """,
        )
        if not rows:
            return 0
        ids = [row["id"] for row in rows]
        placeholders = ",".join("?" for _ in ids)
        params = {f"k{i}": value for i, value in enumerate(ids)}
        await self._db.execute(
            f"DELETE FROM messages WHERE session_id IN ({placeholders})",  # noqa: S608
            params,
        )
        await self._db.execute(
            f"DELETE FROM chat_sessions WHERE id IN ({placeholders})",  # noqa: S608
            params,
        )
        return len(ids)

    async def get_or_create(
        self,
        session_id: ChatSessionId,
        *,
        user_id: str,
        title: str = "",
        project_id: str | None = None,
        parent_session_id: str | None = None,
    ) -> ChatSession:
        existing = await self.find_by_id(str(session_id))
        if existing is not None:
            return existing
        now = _now()
        session = ChatSession(
            id=session_id,
            user_id=user_id,
            project_id=project_id,
            parent_session_id=parent_session_id,
            title=title,
            created_at=now,
            updated_at=now,
        )
        return await self.create(session)

    async def find_assistant(self, user_id: str) -> ChatSession | None:
        row = await self._db.fetch_one(
            "SELECT * FROM chat_sessions WHERE user_id = ? AND kind = 'assistant'",
            {"user_id": user_id},
        )
        return self._row_to_entity(row) if row else None

    async def get_or_create_assistant(self, user_id: str) -> ChatSession:
        """The user's one permanent assistant thread; concurrent first opens create one row."""
        for _ in range(3):
            existing = await self.find_assistant(user_id)
            if existing is not None:
                return existing
            now = _now()
            # 唯一索引 (user_id) WHERE kind='assistant' 兜底并发首开；输家重读赢家那一行。
            # 极少数 id 撞上已有会话时同样插入失败，换新 id 重试。
            await self.create_if_absent(
                ChatSession(
                    id=new_chat_session_id(),
                    user_id=user_id,
                    kind="assistant",
                    created_at=now,
                    updated_at=now,
                ),
                conflict_target="",
            )
        existing = await self.find_assistant(user_id)
        if existing is None:
            raise RuntimeError(f"assistant thread could not be created for {user_id}")
        return existing

    async def create_if_absent(
        self, session: ChatSession, *, conflict_target: str = "(id)"
    ) -> bool:
        """Reserve a client-supplied fork id without overwriting a concurrent creator."""
        data = self._entity_to_row(session)
        columns = ", ".join(data)
        placeholders = ", ".join("?" for _ in data)
        sql = f"INSERT INTO chat_sessions ({columns}) VALUES ({placeholders}) "
        sql += (
            "ON DUPLICATE KEY UPDATE id = id"
            if self._db.dialect().name == "mysql"
            else f"ON CONFLICT {conflict_target} DO NOTHING"
        )
        return await self._db.execute(sql, data) == 1

    async def history_revision(self, session_id: str) -> int | None:
        row = await self._db.fetch_one(
            "SELECT history_revision FROM chat_sessions WHERE id = ?", {"id": session_id}
        )
        return int(row["history_revision"]) if row else None

    @asynccontextmanager
    async def guard_history(self, session_id: str) -> AsyncIterator[int | None]:
        async with self._db.transaction():
            lock = " FOR NO KEY UPDATE" if self._db.dialect().name == "postgres" else ""
            row = await self._db.fetch_one(
                "SELECT history_revision FROM chat_sessions WHERE id = ?" + lock,
                {"id": session_id},
            )
            yield int(row["history_revision"]) if row else None

    async def _advance_history(self, session_id: str, *, touch: bool) -> None:
        sql = "UPDATE chat_sessions SET history_revision = history_revision + 1"
        params: dict[str, Any] = {}
        if touch:
            sql += ", updated_at = ?"
            params["at"] = _dt_to_str(_now())
        await self._db.execute(sql + " WHERE id = ?", {**params, "id": session_id})

    async def assert_run_ownership(
        self,
        ownership: ExecutionOwnership | None,
        *,
        session_id: str | None = None,
        lock_row: bool = True,
    ) -> None:
        """Fail-closed ownership check inside the active DB transaction.

        Locks the ``agent_runs`` row with ``FOR NO KEY UPDATE`` on PostgreSQL so
        concurrent terminal transitions / reclaims serialize strictly against
        ordinary execution writes (session row -> run row -> message row).
        """
        if ownership is None:
            return
        if (
            not ownership.run_id
            or not ownership.session_id
            or not ownership.occupancy_id
            or ownership.generation <= 0
        ):
            raise ExecutionOwnershipLostError(
                "incomplete execution ownership token",
                session_id=ownership.session_id,
                run_id=ownership.run_id,
                reason="invalid_token",
            )
        if session_id is not None and ownership.session_id != str(session_id):
            raise ExecutionOwnershipLostError(
                f"run {ownership.run_id} token targets session "
                f"{ownership.session_id}, not {session_id}",
                session_id=str(session_id),
                run_id=ownership.run_id,
                reason="session_mismatch",
            )
        lock = " FOR NO KEY UPDATE" if (lock_row and self._db.dialect().name == "postgres") else ""
        row = await self._db.fetch_one(
            f"SELECT session_id, state, occupancy_id, generation "
            f"FROM agent_runs WHERE run_id = ?{lock}",
            {"run_id": ownership.run_id},
        )
        if row is None:
            raise ExecutionOwnershipLostError(
                f"run {ownership.run_id} does not exist",
                session_id=ownership.session_id,
                run_id=ownership.run_id,
                reason="run_missing",
            )
        stored_session = str(row.get("session_id") or "")
        if stored_session != ownership.session_id:
            raise ExecutionOwnershipLostError(
                f"run {ownership.run_id} belongs to session {stored_session}",
                session_id=ownership.session_id,
                run_id=ownership.run_id,
                reason="session_mismatch",
            )
        state = str(row.get("state") or "")
        if state != "running":
            raise ExecutionOwnershipLostError(
                f"run {ownership.run_id} is not running (state={state})",
                session_id=ownership.session_id,
                run_id=ownership.run_id,
                reason=f"run_{state or 'inactive'}",
            )
        stored_occ = str(row.get("occupancy_id") or "")
        if stored_occ != ownership.occupancy_id:
            raise ExecutionOwnershipLostError(
                f"run {ownership.run_id} occupancy mismatch",
                session_id=ownership.session_id,
                run_id=ownership.run_id,
                reason="occupancy_mismatch",
            )
        stored_gen = int(row.get("generation") or 0)
        if stored_gen != ownership.generation:
            raise ExecutionOwnershipLostError(
                f"run {ownership.run_id} generation mismatch",
                session_id=ownership.session_id,
                run_id=ownership.run_id,
                reason="generation_mismatch",
            )

    async def save_message(
        self,
        session_id: ChatSessionId,
        message: UnifiedMessage,
        *,
        touch: bool = True,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> None:
        await self.save_message_rows(
            session_id,
            prepare_message_rows(session_id, [message]),
            touch=touch,
            expected_ownership=expected_ownership,
        )

    async def append_message_if_idle(
        self,
        session_id: ChatSessionId,
        message: UnifiedMessage,
        *,
        touch: bool = True,
        busy_check: Callable[[], bool] | None = None,
    ) -> UnifiedMessage | None:
        """Atomically append *message* at the next index only when *session_id* has no active run.

        Obeys the unified lock order (``chat_sessions`` -> ``agent_runs`` -> ``messages``)
        inside ``guard_history``. Returns the committed message with its assigned
        ``message_index``, or ``None`` if an in-process or persisted active run owns the session.
        """
        sid = str(session_id)
        async with self.guard_history(sid):
            if busy_check is not None and busy_check():
                return None
            lock = " FOR NO KEY UPDATE" if self._db.dialect().name == "postgres" else ""
            active_row = await self._db.fetch_one(
                f"SELECT run_id FROM agent_runs "
                f"WHERE session_id = ? AND state IN ('accepted', 'running') "
                f"LIMIT 1{lock}",
                {"session_id": sid},
            )
            if active_row is not None:
                return None
            idx_row = await self._db.fetch_one(
                "SELECT COALESCE(MAX(message_index), -1) + 1 AS next_idx "
                "FROM messages WHERE session_id = ?",
                {"session_id": sid},
            )
            next_idx = int(idx_row["next_idx"]) if idx_row else 0
            prepared = message.model_copy(update={"session_id": sid, "message_index": next_idx})
            await self._insert_message_rows(
                session_id, prepare_message_rows(session_id, [prepared])
            )
            await self._advance_history(sid, touch=touch)
            return prepared

    async def _insert_message_rows(
        self, session_id: ChatSessionId, rows: list[dict[str, Any]]
    ) -> None:
        """Insert pre-serialized canonical rows inside an already-open transaction."""
        if not rows:
            return
        if any(row["session_id"] != str(session_id) for row in rows):
            raise ValueError("message batch belongs to another session")
        columns = ", ".join(rows[0])
        placeholders = "(" + ", ".join("?" for _ in rows[0]) + ")"
        batch_size = 128 if self._db.dialect().name == "postgres" else 40
        for offset in range(0, len(rows), batch_size):
            batch = rows[offset : offset + batch_size]
            values = ", ".join(placeholders for _ in batch)
            params = {
                f"r{i}_{key}": value for i, row in enumerate(batch) for key, value in row.items()
            }
            await self._db.execute(f"INSERT INTO messages ({columns}) VALUES {values}", params)

    async def save_message_rows(
        self,
        session_id: ChatSessionId,
        rows: list[dict[str, Any]],
        *,
        touch: bool = True,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> None:
        """Insert pre-serialized canonical rows; advance the history in the same transaction."""
        if not rows:
            return
        if any(row["session_id"] != str(session_id) for row in rows):
            raise ValueError("message batch belongs to another session")
        # 统一锁序：会话行（guard_history）→ 运行行（FOR NO KEY UPDATE）→ 消息行。
        async with self.guard_history(str(session_id)):
            await self.assert_run_ownership(expected_ownership, session_id=str(session_id))
            await self._insert_message_rows(session_id, rows)
            await self._advance_history(str(session_id), touch=touch)

    async def replace_messages_atomic(
        self,
        session_id: ChatSessionId,
        *,
        expected_revision: int | None,
        retire_message_ids: list[str],
        retire_patch: dict[str, Any],
        replacement_message: UnifiedMessage,
        expected_target_message_id: str | None = None,
        expected_turn_generation: int | None = None,
        accepted_run: dict[str, Any] | None = None,
    ) -> UnifiedMessage:
        """Atomically retire rows, insert *replacement_message*, and record accepted run intent."""
        async with self.guard_history(str(session_id)) as current_revision:
            if expected_revision is not None and current_revision != expected_revision:
                raise HistoryRevisionConflictError("source_changed")
            if expected_target_message_id is not None:
                latest_messages = await self.get_messages(session_id)
                latest_user = next(
                    (
                        item
                        for item in reversed(latest_messages)
                        if item.message_type == MessageType.USER_INPUT and is_user_visible(item)
                    ),
                    None,
                )
                if latest_user is None or latest_user.id != expected_target_message_id:
                    raise HistoryRevisionConflictError("source_changed")
                if (
                    expected_turn_generation is not None
                    and turn_generation(latest_user) != expected_turn_generation
                ):
                    raise HistoryRevisionConflictError("source_changed")
            if accepted_run is not None:
                from core.auth.repository import UserRepository

                await UserRepository(self._db)._require_available(str(accepted_run["user_id"]))  # noqa: SLF001
            for message_id in retire_message_ids:
                message = await self.get_message(session_id, message_id)
                if message is None:
                    continue
                metadata = strip_null_bytes({**message.metadata, **retire_patch})
                await self._db.execute(
                    "UPDATE messages SET metadata = ? WHERE session_id = ? AND id = ?",
                    {
                        "metadata": json.dumps(metadata),
                        "session": str(session_id),
                        "id": message_id,
                    },
                )
            next_idx = await self.next_message_index(session_id)
            replacement_message.message_index = next_idx
            await self._insert_message_rows(
                session_id, prepare_message_rows(session_id, [replacement_message])
            )
            await self._advance_history(str(session_id), touch=True)
            if accepted_run is not None:
                pending_ops = accepted_run.get("pending_ops")
                pending_ops_json = (
                    json.dumps(pending_ops, ensure_ascii=False) if pending_ops is not None else None
                )
                now_iso = str(accepted_run.get("started_at") or _dt_to_str(_now()))
                await self._db.execute(
                    """
                    INSERT INTO agent_runs (
                        run_id, session_id, user_id, project_id, state, trigger_source,
                        started_at, ended_at, instance_id, heartbeat_at,
                        last_message_index, outcome_reason,
                        kind, agent_id, parent_run_id, parent_session_id,
                        occupancy_id, generation, user_message_id, pending_ops
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    {
                        "run_id": str(accepted_run["run_id"]),
                        "session_id": str(session_id),
                        "user_id": str(accepted_run["user_id"]),
                        "project_id": accepted_run.get("project_id"),
                        "state": str(accepted_run.get("state") or "accepted"),
                        "trigger_source": str(accepted_run.get("trigger_source") or "replace_turn"),
                        "started_at": now_iso,
                        "instance_id": str(accepted_run.get("instance_id") or ""),
                        "heartbeat_at": now_iso,
                        "last_message_index": next_idx,
                        "kind": str(accepted_run.get("kind") or "query"),
                        "agent_id": accepted_run.get("agent_id"),
                        "parent_run_id": accepted_run.get("parent_run_id"),
                        "parent_session_id": accepted_run.get("parent_session_id"),
                        "occupancy_id": str(accepted_run.get("occupancy_id") or ""),
                        "generation": int(accepted_run.get("generation") or 0),
                        "user_message_id": str(
                            accepted_run.get("user_message_id") or replacement_message.id
                        ),
                        "pending_ops": pending_ops_json,
                    },
                )
            return replacement_message

    async def merge_message_metadata(
        self,
        session_id: ChatSessionId,
        message_id: str,
        patch: dict,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> bool:
        return bool(
            await self.merge_message_metadata_many(
                session_id, [message_id], patch, expected_ownership=expected_ownership
            )
        )

    async def merge_message_metadata_many(
        self,
        session_id: ChatSessionId,
        message_ids: list[str],
        patch: dict,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> int:
        if not message_ids:
            return 0
        async with self.guard_history(str(session_id)):
            await self.assert_run_ownership(expected_ownership, session_id=str(session_id))
            changed = 0
            for message_id in message_ids:
                message = await self.get_message(session_id, message_id)
                if message is None:
                    continue
                metadata = strip_null_bytes({**message.metadata, **patch})
                await self._db.execute(
                    "UPDATE messages SET metadata = ? WHERE session_id = ? AND id = ?",
                    {
                        "metadata": json.dumps(metadata),
                        "session": str(session_id),
                        "id": message_id,
                    },
                )
                changed += 1
            if changed:
                await self._advance_history(str(session_id), touch=False)
            return changed

    async def get_messages(
        self,
        session_id: ChatSessionId,
        *,
        limit: int | None = None,
        before_index: int | None = None,
        from_index: int | None = None,
        for_display: bool = False,
    ) -> list[UnifiedMessage]:
        rows = await self._fetch_message_rows(
            session_id,
            limit=limit,
            before_index=before_index,
            from_index=from_index,
            for_display=for_display,
        )
        return [self._message_from_row(row, slim_metadata=for_display) for row in rows]

    async def get_latest_compaction_summary(
        self, session_id: ChatSessionId
    ) -> UnifiedMessage | None:
        """Return the latest live (non-superseded) COMPACTION_SUMMARY row, if any."""
        rows = await self._db.fetch_all(
            "SELECT * FROM messages WHERE session_id = ? AND message_type = ? "
            "ORDER BY message_index DESC",
            {"session_id": str(session_id), "type": MessageType.COMPACTION_SUMMARY.value},
        )
        for row in rows:
            summary = self._message_from_row(row)
            if not is_superseded(summary):
                return summary
        return None

    async def get_active_messages(self, session_id: ChatSessionId) -> list[UnifiedMessage]:
        """LLM transcript from the latest live compaction boundary onward (cold start)."""
        summary = await self.get_latest_compaction_summary(session_id)
        if summary is not None:
            return await self.get_messages(session_id, from_index=active_load_start(summary))
        return await self.get_messages(session_id)

    async def get_owned_message_page(
        self,
        session_id: ChatSessionId,
        user_id: str,
        *,
        after: tuple[int, str] | None = None,
    ) -> list[UnifiedMessage]:
        where = "session_id = ? AND EXISTS (SELECT 1 FROM chat_sessions cs "
        where += "WHERE cs.id = messages.session_id AND cs.user_id = ?)"
        params: dict[str, Any] = {"session": str(session_id), "user": user_id}
        if after is not None:
            where += " AND (message_index > ? OR (message_index = ? AND id > ?))"
            params.update({"index": after[0], "same_index": after[0], "id": after[1]})
        rows = await self._db.fetch_all(
            self._messages_select(for_display=True)
            + " WHERE "
            + where
            + " ORDER BY message_index, id LIMIT 50",
            params,
        )
        return [self._message_from_row(row, slim_metadata=True) for row in rows]

    async def get_message(
        self,
        session_id: ChatSessionId,
        message_id: str,
    ) -> UnifiedMessage | None:
        row = await self._db.fetch_one(
            "SELECT * FROM messages WHERE session_id = ? AND id = ?",
            {"session_id": str(session_id), "id": message_id},
        )
        return self._message_from_row(row) if row else None

    async def get_history_page(
        self,
        session_id: ChatSessionId,
        *,
        limit: int = HISTORY_PAGE_SIZE,
        before_index: int | None = None,
        for_display: bool = True,
        drop_tool_data: bool = False,
    ) -> HistoryPage:
        """Latest (or older) window for UI restore — not the LLM transcript.

        Uses ``LIMIT + 1`` sentinel fetching to determine ``has_more`` without an
        extra round-trip, and skips ``COUNT(*)`` whenever the full session fits
        inside the first page (1 SQL query instead of 3 for <= 300-row sessions).
        """
        page_size = max(1, int(limit))
        window_limit = page_size + TURN_ALIGN_PAD
        raw_rows = await self._fetch_message_rows(
            session_id,
            limit=window_limit + 1,
            before_index=before_index,
            for_display=for_display,
            drop_tool_data=drop_tool_data,
        )
        has_earlier_beyond_fetch = len(raw_rows) > window_limit
        rows = raw_rows[1:] if has_earlier_beyond_fetch else raw_rows
        aligned = _align_turn_start(rows, page_size)
        # Long multi-subagent turns can exceed page_size + TURN_ALIGN_PAD rows.
        # Extend the initial page back (bounded) so F5 never slices the active turn in half.
        if (
            before_index is None
            and aligned
            and not _is_visible_turn_boundary(aligned[0])
            and has_earlier_beyond_fetch
            and window_limit < MAX_LATEST_TURN_ALIGN_ROWS
        ):
            ext_raw = await self._fetch_message_rows(
                session_id,
                limit=MAX_LATEST_TURN_ALIGN_ROWS + 1,
                before_index=None,
                for_display=for_display,
                drop_tool_data=drop_tool_data,
            )
            has_earlier_beyond_fetch = len(ext_raw) > MAX_LATEST_TURN_ALIGN_ROWS
            rows = ext_raw[1:] if has_earlier_beyond_fetch else ext_raw
            aligned = _align_turn_start(rows, page_size)

        messages = [self._message_from_row(row, slim_metadata=for_display) for row in aligned]
        oldest = messages[0].message_index if messages else None
        has_more = bool(messages) and (has_earlier_beyond_fetch or len(aligned) < len(rows))
        if before_index is None and not has_more:
            total = len(messages)
        else:
            total = await self.count_messages(str(session_id))
        return HistoryPage(
            messages=messages,
            total=total,
            has_more=has_more,
            oldest_index=oldest,
        )

    async def _fetch_message_rows(
        self,
        session_id: ChatSessionId,
        *,
        limit: int | None = None,
        before_index: int | None = None,
        from_index: int | None = None,
        for_display: bool = False,
        drop_tool_data: bool = False,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"session_id": str(session_id)}
        where = "session_id = ?"
        if from_index is not None:
            where += " AND message_index >= ?"
            params["from_index"] = from_index
        if before_index is not None:
            where += " AND message_index < ?"
            params["before_index"] = before_index
        descending = limit is not None or before_index is not None
        order = "DESC" if descending else "ASC"
        select = self._messages_select(for_display=for_display, drop_tool_data=drop_tool_data)
        sql = f"{select} WHERE {where} ORDER BY message_index {order}"
        if limit is not None:
            sql += " LIMIT ?"
            params["limit"] = limit
        rows = await self._db.fetch_all(sql, params)
        if descending:
            rows.reverse()
        return rows

    async def get_last_message_of_types(
        self,
        session_id: ChatSessionId,
        message_types: Sequence[str],
        *,
        for_display: bool = False,
    ) -> UnifiedMessage | None:
        """Newest message of the given types.

        Sub-agent card previews only need the last row; passing ``for_display=True``
        also keeps multi-MB TOAST tool payloads off the wire.
        """
        if not message_types:
            return None
        params: dict[str, Any] = {"session_id": str(session_id)}
        for index, value in enumerate(message_types):
            params[f"type_{index}"] = value
        placeholders = ", ".join("?" for _ in message_types)
        select = self._messages_select(for_display=for_display)
        row = await self._db.fetch_one(
            f"{select} WHERE session_id = ? AND message_type IN ({placeholders}) "
            "ORDER BY message_index DESC LIMIT 1",
            params,
        )
        return self._message_from_row(row, slim_metadata=for_display) if row else None

    async def get_messages_of_types(
        self,
        session_id: ChatSessionId,
        message_types: Sequence[str],
        *,
        from_index: int | None = None,
        newest_first: bool = False,
        limit: int | None = None,
    ) -> list[UnifiedMessage]:
        """Rows of the given types only; skips tool payloads (idx_messages_session_type)."""
        if not message_types:
            return []
        params: dict[str, Any] = {"session_id": str(session_id)}
        for index, value in enumerate(message_types):
            params[f"type_{index}"] = value
        placeholders = ", ".join("?" for _ in message_types)
        where = f"session_id = ? AND message_type IN ({placeholders})"
        if from_index is not None:
            where += " AND message_index >= ?"
            params["from_index"] = from_index
        order = "DESC" if newest_first else "ASC"
        sql = f"SELECT * FROM messages WHERE {where} ORDER BY message_index {order}"
        if limit is not None:
            sql += " LIMIT ?"
            params["limit"] = limit
        rows = await self._db.fetch_all(sql, params)
        return [self._message_from_row(row) for row in rows]

    def _messages_select(self, *, for_display: bool, drop_tool_data: bool = False) -> str:
        if for_display:
            return _display_select_sql(self._db.dialect(), drop_tool_data=drop_tool_data)
        return "SELECT * FROM messages"

    async def get_first_message_of_types(
        self,
        session_id: ChatSessionId,
        message_types: Sequence[str],
        *,
        for_display: bool = False,
    ) -> UnifiedMessage | None:
        """Oldest message of the given types (e.g. the sub-agent task banner)."""
        if not message_types:
            return None
        params: dict[str, Any] = {"session_id": str(session_id)}
        for index, value in enumerate(message_types):
            params[f"type_{index}"] = value
        placeholders = ", ".join("?" for _ in message_types)
        select = self._messages_select(for_display=for_display)
        row = await self._db.fetch_one(
            f"{select} WHERE session_id = ? AND message_type IN ({placeholders}) "
            "ORDER BY message_index ASC LIMIT 1",
            params,
        )
        return self._message_from_row(row, slim_metadata=for_display) if row else None

    async def next_message_index(self, session_id: ChatSessionId) -> int:
        row = await self._db.fetch_one(
            "SELECT MAX(message_index) AS max_index FROM messages WHERE session_id = ?",
            {"session_id": str(session_id)},
        )
        if row is None or row.get("max_index") is None:
            return 0
        return int(row["max_index"]) + 1

    async def delete(self, session_id: ChatSessionId) -> bool:
        """Hard-delete a chat session row and all descendant delegated transcripts/runs.

        Recursively collects descendant ``chat_sessions`` (depth 1..N) and deletes
        their ``agent_runs`` and session rows atomically inside a transaction (LIFE-1).
        FK cascades remove messages / team_runs / team_run_bindings.
        """
        sid = str(session_id)
        row = await self._db.fetch_one(
            "SELECT id FROM chat_sessions WHERE id = ?",
            {"id": sid},
        )
        if row is None:
            return False

        # BFS all descendant sessions so depth >= 2 nested subagents are never orphaned.
        descendants: list[str] = []
        frontier: list[str] = [sid]
        seen: set[str] = {sid}
        while frontier:
            placeholders = ", ".join("?" for _ in frontier)
            params = {f"p{i}": val for i, val in enumerate(frontier)}
            children = await self._db.fetch_all(
                f"SELECT id FROM chat_sessions WHERE parent_session_id IN ({placeholders})",
                params,
            )
            next_frontier: list[str] = []
            for child in children:
                cid = str(child["id"])
                if cid not in seen:
                    seen.add(cid)
                    descendants.append(cid)
                    next_frontier.append(cid)
            frontier = next_frontier

        all_ids = [*reversed(descendants), sid]
        async with self._db.transaction():
            placeholders = ", ".join("?" for _ in all_ids)
            run_params = {f"s{i}": val for i, val in enumerate(all_ids)}
            run_params.update({f"p{i}": val for i, val in enumerate(all_ids)})
            try:
                await self._db.execute(
                    f"DELETE FROM agent_runs WHERE session_id IN ({placeholders}) "
                    f"OR parent_session_id IN ({placeholders})",
                    run_params,
                )
            except Exception as exc:
                # Minimal unit-test DBs may not have applied the agent_runs migration.
                msg = str(exc).lower()
                if "no such table" not in msg and "does not exist" not in msg:
                    raise
            for target_id in all_ids:
                await self._db.execute(
                    "DELETE FROM chat_sessions WHERE id = ?",
                    {"id": target_id},
                )
        return True

    async def list_all_sessions(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        query: str = "",
        kind: str | None = None,
        state: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Admin-only: list root chat sessions across all users with batched message stats.

        ``kind`` narrows to ``chat`` or ``assistant``. ``state`` filters by the newest
        ``agent_runs.state`` (``running`` covers both ``accepted`` and ``running``;
        ``idle`` matches sessions with no run rows).
        """
        # 仅展示主会话：排除 parent_session_id 非空的子会话，
        # 同时排除 migration 前遗留的 web_sub_ / web_review_ / web_coord_ 内部会话。
        conds = [
            "cs.parent_session_id IS NULL",
            "cs.id NOT LIKE 'web\\_sub\\_%' ESCAPE '\\'",
            "cs.id NOT LIKE 'web\\_review\\_%' ESCAPE '\\'",
            "cs.id NOT LIKE 'web\\_coord\\_%' ESCAPE '\\'",
        ]
        filter_params: dict[str, Any] = {}
        trimmed = query.strip()
        if trimmed:
            escaped = trimmed.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            needle = f"%{escaped}%"
            conds.append(
                "(LOWER(cs.title) LIKE ? ESCAPE '\\' OR LOWER(cs.id) LIKE ? ESCAPE '\\' "
                "OR LOWER(COALESCE(u.nickname, '')) LIKE ? ESCAPE '\\' "
                "OR LOWER(COALESCE(u.username, '')) LIKE ? ESCAPE '\\')"
            )
            filter_params["q1"] = needle
            filter_params["q2"] = needle
            filter_params["q3"] = needle
            filter_params["q4"] = needle
        if kind:
            conds.append("cs.kind = ?")
            filter_params["kind"] = kind
        if state:
            latest_state = (
                "(SELECT r.state FROM agent_runs r "
                "WHERE r.session_id = cs.id ORDER BY r.started_at DESC, r.run_id DESC LIMIT 1)"
            )
            if state == "running":
                # EXISTS lets Postgres drive from idx_agent_runs_state on the tiny active set.
                conds.append(
                    "EXISTS (SELECT 1 FROM agent_runs r "
                    "WHERE r.session_id = cs.id AND r.state IN ('accepted', 'running'))"
                )
                conds.append(f"{latest_state} IN ('accepted', 'running')")
            elif state == "idle":
                conds.append("NOT EXISTS (SELECT 1 FROM agent_runs r WHERE r.session_id = cs.id)")
            else:
                conds.append(f"{latest_state} = ?")
                filter_params["state"] = state
        where = " WHERE " + " AND ".join(conds)
        count_from = (
            "chat_sessions cs LEFT JOIN users u ON u.id = cs.user_id"
            if trimmed
            else "chat_sessions cs"
        )
        count_row = await self._db.fetch_one(
            f"SELECT COUNT(*) AS cnt FROM {count_from}{where}",
            dict(filter_params),
        )
        total = int(count_row["cnt"]) if count_row else 0
        if total == 0:
            return [], 0
        list_params: dict[str, Any] = dict(filter_params)
        list_params["limit"] = limit
        list_params["offset"] = offset
        rows = await self._db.fetch_all(
            f"""
            SELECT cs.id, cs.user_id, cs.kind, cs.project_id, cs.parent_session_id,
                   cs.title, cs.is_active, cs.preferences_json,
                   cs.created_at, cs.updated_at,
                   u.username AS username,
                   u.nickname AS nickname
            FROM chat_sessions cs
            LEFT JOIN users u ON u.id = cs.user_id
            {where}
            ORDER BY cs.updated_at DESC
            LIMIT ? OFFSET ?
            """,
            list_params,
        )
        page_ids = [str(row["id"]) for row in rows]
        msg_stats = await self.summarize_sessions_for_admin(page_ids)
        items: list[dict[str, Any]] = []
        for row in rows:
            sid = str(row["id"])
            stats = msg_stats.get(sid) or {}
            try:
                prefs = _metadata_from_row(row.get("preferences_json"))
            except (TypeError, ValueError):
                prefs = {}
            raw_override = str(prefs.get("model_override") or "").strip()
            locked_model_id = raw_override or None
            error_count = int(stats.get("error_count") or 0)
            items.append(
                {
                    "id": sid,
                    "user_id": row["user_id"],
                    "kind": row.get("kind") or "chat",
                    "username": row.get("username") or "",
                    "nickname": row.get("nickname") or "",
                    "project_id": row.get("project_id"),
                    "parent_session_id": row.get("parent_session_id"),
                    "title": row.get("title") or "",
                    "is_active": bool(row["is_active"]),
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                    "message_count": int(stats.get("message_count") or 0),
                    "error_count": error_count,
                    "has_error": error_count > 0,
                    "model_id": resolve_session_model_id(stats.get("model_id"), locked_model_id),
                    "locked_model_id": locked_model_id,
                }
            )
        return items, total

    async def latest_assistant_model_ids(self, session_ids: Sequence[str]) -> dict[str, str]:
        """Newest non-superseded assistant ``model_id`` per session without reading blobs."""
        unique_ids = list(dict.fromkeys(str(sid) for sid in session_ids if sid))
        if not unique_ids:
            return {}
        dialect = self._db.dialect()
        not_superseded = _not_superseded_sql(dialect)
        model_id_expr = _metadata_model_id_sql(dialect)
        found: dict[str, str] = {}
        chunk_size = 50
        for start in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[start : start + chunk_size]
            if dialect.name == "postgres":
                values_sql = ", ".join("(?::text)" for _ in chunk)
                m_params: dict[str, Any] = {f"sid_{i}": sid for i, sid in enumerate(chunk)}
                m_sql = (
                    "SELECT m.session_id, m.model_id "
                    f"FROM (VALUES {values_sql}) AS s(sid) "  # noqa: S608
                    f"CROSS JOIN LATERAL (SELECT session_id, {model_id_expr} AS model_id "
                    "FROM messages WHERE session_id = s.sid "
                    f"AND message_type = 'assistant_response' "
                    f"AND {not_superseded} AND {model_id_expr} IS NOT NULL "
                    "ORDER BY message_index DESC LIMIT 1) m"
                )
            else:
                branches: list[str] = []
                m_params = {}
                for i, sid in enumerate(chunk):
                    branches.append(
                        f"SELECT * FROM (SELECT session_id, {model_id_expr} AS model_id "  # noqa: S608
                        "FROM messages WHERE session_id = ? "
                        f"AND message_type = 'assistant_response' "
                        f"AND {not_superseded} AND {model_id_expr} IS NOT NULL "
                        "ORDER BY message_index DESC LIMIT 1)"
                    )
                    m_params[f"sid_{i}"] = sid
                m_sql = " UNION ALL ".join(branches)
            for row in await self._db.fetch_all(m_sql, m_params):
                sid = str(row.get("session_id") or "")
                mid = str(row.get("model_id") or "").strip()
                if sid and mid and sid not in found:
                    found[sid] = mid
        return found

    async def summarize_sessions_for_admin(
        self, session_ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        """Batch message count, non-superseded error count, and latest assistant ``model_id``."""
        unique_ids = list(dict.fromkeys(str(sid) for sid in session_ids if sid))
        if not unique_ids:
            return {}
        not_superseded = _not_superseded_sql(self._db.dialect())
        out: dict[str, dict[str, Any]] = {
            sid: {"message_count": 0, "error_count": 0, "model_id": None} for sid in unique_ids
        }
        chunk_size = 50
        for start in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in chunk)
            params: dict[str, Any] = {f"sid_{i}": sid for i, sid in enumerate(chunk)}
            # Nested CASE guarantees PostgreSQL skips jsonb casting on non-error rows.
            count_rows = await self._db.fetch_all(
                f"""
                SELECT session_id,
                       COUNT(*) AS message_count,
                       SUM(
                           CASE
                               WHEN is_error = 1 THEN
                                   CASE WHEN {not_superseded} THEN 1 ELSE 0 END
                               ELSE 0
                           END
                       ) AS error_count
                FROM messages
                WHERE session_id IN ({placeholders})
                GROUP BY session_id
                """,  # noqa: S608
                params,
            )
            for row in count_rows:
                sid = str(row.get("session_id") or "")
                if sid in out:
                    out[sid]["message_count"] = int(row.get("message_count") or 0)
                    out[sid]["error_count"] = int(row.get("error_count") or 0)
        for sid, mid in (await self.latest_assistant_model_ids(unique_ids)).items():
            if sid in out:
                out[sid]["model_id"] = mid
        return out

    async def message_ids_with_tool_calls(
        self, session_id: str, message_ids: Sequence[str]
    ) -> set[str]:
        """Return subset of *message_ids* carrying a non-empty ``tool_calls`` JSON payload."""
        unique_ids = list(dict.fromkeys(str(mid) for mid in message_ids if mid))
        if not unique_ids:
            return set()
        found: set[str] = set()
        chunk_size = 200
        for start in range(0, len(unique_ids), chunk_size):
            batch = unique_ids[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in batch)
            params: dict[str, Any] = {"session_id": str(session_id)}
            params.update({f"id_{i}": mid for i, mid in enumerate(batch)})
            rows = await self._db.fetch_all(
                f"""
                SELECT id FROM messages
                WHERE session_id = ?
                  AND id IN ({placeholders})
                  AND tool_calls IS NOT NULL
                  AND TRIM(tool_calls) NOT IN ('', '[]', 'null')
                """,
                params,
            )
            for row in rows:
                mid = str(row.get("id") or "")
                if mid:
                    found.add(mid)
        return found

    async def count_messages(self, session_id: str) -> int:
        """Total message count for a session (admin monitoring pagination)."""
        row = await self._db.fetch_one(
            "SELECT COUNT(*) AS n FROM messages WHERE session_id = ?",
            {"session_id": session_id},
        )
        return int((row or {}).get("n") or 0)

    async def get_messages_raw(
        self,
        session_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Admin-only: return raw message rows (as dicts) for a session.

        Unlike :meth:`get_messages` which returns ``UnifiedMessage`` entities,
        this returns plain dicts so the admin route can expose every DB
        column without Pydantic re-validation.

        ``limit``/``offset`` enable paged reads (ascending message_index);
        ``limit=None`` keeps the legacy full-load behaviour.
        """
        sql = "SELECT * FROM messages WHERE session_id = ? ORDER BY message_index ASC"
        params: dict[str, Any] = {"session_id": session_id}
        if limit is not None:
            # 适配器按 dict 插入顺序传位置参数（sqlite），故 limit/offset 必须在
            # session_id 之后追加，与 SQL 中 ? 的顺序一致。
            sql += " LIMIT ? OFFSET ?"
            params["limit"] = limit
            params["offset"] = offset
        rows = await self._db.fetch_all(sql, params)
        result: list[dict[str, Any]] = []
        for row in rows:
            tool_calls_raw = row.get("tool_calls")
            metadata = json.loads(row.get("metadata") or "{}")
            raw_display = row.get("display_content") or ""
            keep_empty = preserves_empty_display(MessageType(row["message_type"]), metadata)
            item = {
                "id": row["id"],
                "session_id": row["session_id"],
                "message_type": row["message_type"],
                "content": row["content"],
                "display_content": raw_display if keep_empty else (raw_display or row["content"]),
                "tool_name": row.get("tool_name"),
                "tool_params": row.get("tool_params"),
                "tool_result": row.get("tool_result"),
                "tool_call_id": row.get("tool_call_id"),
                "tool_calls": json.loads(tool_calls_raw) if tool_calls_raw else None,
                "display_style": row.get("display_style") or "default",
                "is_error": bool(row.get("is_error", 0)),
                "llm_mode": row.get("llm_mode"),
                "original_role": row.get("original_role"),
                "metadata": metadata,
                "message_index": int(row.get("message_index", 0)),
                "llm_call_seq": int(row.get("llm_call_seq", 0)),
                "created_at": row["created_at"],
            }
            result.append(_redact_personal_memory(item))
        return result

    async def merge_metadata(self, session_id: ChatSessionId, patch: dict[str, Any]) -> ChatSession:
        session = await self.find_by_id(str(session_id))
        if session is None:
            raise KeyError(str(session_id))
        merged = {**session.metadata, **patch}
        return await self.update(
            str(session_id), metadata=json.dumps(merged), updated_at=_dt_to_str(_now())
        )

    async def mark_run_seen(self, session_id: str, run_id: str) -> bool:
        """Store the run the user opened. Does not touch ``updated_at``."""
        if not run_id:
            return False
        row = await self._db.fetch_one(
            "SELECT seen_run_id FROM chat_sessions WHERE id = ?",
            {"id": session_id},
        )
        if row is None or (row.get("seen_run_id") or "") == run_id:
            return False
        await self._db.execute(
            "UPDATE chat_sessions SET seen_run_id = ? WHERE id = ?",
            {"seen_run_id": run_id, "id": session_id},
        )
        return True

    async def clear_run_seen(self, session_id: str) -> bool:
        """Forget the opened run so the list dot returns. Does not touch ``updated_at``."""
        row = await self._db.fetch_one(
            "SELECT seen_run_id FROM chat_sessions WHERE id = ?",
            {"id": session_id},
        )
        if row is None or not (row.get("seen_run_id") or ""):
            return False
        await self._db.execute(
            "UPDATE chat_sessions SET seen_run_id = NULL WHERE id = ?",
            {"id": session_id},
        )
        return True

    async def rename(self, session_id: str, title: str) -> ChatSession:
        """Change the visible title only. A rename is not a new turn."""
        session = await self.find_by_id(session_id)
        if session is None:
            raise KeyError(session_id)
        if session.title == title:
            return session
        return await self.update(session_id, title=title)

    async def update_title(
        self,
        session_id: ChatSessionId,
        *,
        title: str,
        metadata_patch: dict[str, Any] | None = None,
    ) -> ChatSession:
        session = await self.find_by_id(str(session_id))
        if session is None:
            raise KeyError(str(session_id))
        metadata = session.metadata
        if metadata_patch:
            metadata = {**metadata, **metadata_patch}
        return await self.update(
            str(session_id),
            title=title,
            metadata=json.dumps(metadata),
            updated_at=_dt_to_str(_now()),
        )

    async def update_message_content(
        self,
        session_id: ChatSessionId,
        message_id: str,
        content: str,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> bool:
        """Update the persisted canonical ``content`` of a single message."""
        async with self.guard_history(str(session_id)):
            await self.assert_run_ownership(expected_ownership, session_id=str(session_id))
            updated = await self._db.execute(
                "UPDATE messages SET content = ? WHERE session_id = ? AND id = ?",
                {
                    "content": strip_null_bytes(content),
                    "session_id": str(session_id),
                    "id": message_id,
                },
            )
            if updated > 0:
                await self._advance_history(str(session_id), touch=False)
            return updated > 0

    async def get_preferences(self, session_id: str) -> dict[str, Any]:
        """Load persisted per-session preferences (language, model_override, thinking_payload)."""
        row = await self._db.fetch_one(
            "SELECT preferences_json FROM chat_sessions WHERE id = ?",
            {"session_id": str(session_id)},
        )
        if row is None:
            return {}
        try:
            return _metadata_from_row(row.get("preferences_json"))
        except (TypeError, ValueError):
            return {}

    async def update_preferences_with_status(
        self,
        session_id: str,
        patch: dict[str, Any],
        *,
        seed_keys: frozenset[str] = frozenset(),
    ) -> tuple[dict[str, Any], bool]:
        """Atomically merge *patch* into ``chat_sessions.preferences_json``.

        Keys in *seed_keys* are written only when absent/empty in the persisted row
        (and ``thinking_payload`` is skipped alongside ``model_override`` when both
        are seeded on an already-pinned session so model and thinking stay atomic).
        Returns ``(merged, persisted)`` where ``persisted`` is ``True`` only when
        the session row already existed in DB and was updated inside the transaction.
        """
        sid = str(session_id)
        sanitized_patch = strip_null_bytes(dict(patch))
        lock = " FOR NO KEY UPDATE" if self._db.dialect().name == "postgres" else ""
        async with self._db.transaction():
            row = await self._db.fetch_one(
                f"SELECT preferences_json FROM chat_sessions WHERE id = ?{lock}",
                {"session_id": sid},
            )
            if row is None:
                merged = {k: v for k, v in sanitized_patch.items() if v is not None}
                return merged, False
            try:
                current = _metadata_from_row(row.get("preferences_json"))
            except (TypeError, ValueError):
                current = {}
            merged = dict(current)
            changed = False
            for key, value in filter_preference_seed_patch(
                current, sanitized_patch, seed_keys
            ).items():
                if value is None:
                    if key in merged:
                        merged.pop(key, None)
                        changed = True
                elif merged.get(key) != value:
                    merged[key] = value
                    changed = True
            next_model = str(merged.get("model_override") or "").strip()
            thinking_payload = merged.get("thinking_payload")
            explicit_auto = (
                next_model == "auto"
                and "model_override" in sanitized_patch
                and "model_override" not in seed_keys
            )
            if isinstance(thinking_payload, dict) and (
                explicit_auto
                or (
                    next_model
                    and thinking_payload.get("selection")
                    and thinking_payload.get("selection") != next_model
                )
            ):
                merged.pop("thinking_payload", None)
                changed = True
            if not changed:
                return merged, True
            updated = await self._db.execute(
                "UPDATE chat_sessions SET preferences_json = ? WHERE id = ?",
                {
                    "preferences_json": json.dumps(strip_null_bytes(merged)),
                    "session_id": sid,
                },
            )
        return merged, updated > 0

    async def update_preferences(self, session_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        """Merge *patch* into ``chat_sessions.preferences_json`` and persist when the row exists."""
        merged, _ = await self.update_preferences_with_status(session_id, patch)
        return merged

    def _entity_to_row(self, entity: ChatSession) -> dict[str, Any]:
        return {
            "id": str(entity.id),
            "user_id": entity.user_id,
            "kind": entity.kind,
            "project_id": entity.project_id,
            "parent_session_id": entity.parent_session_id,
            "title": entity.title,
            "is_active": int(entity.is_active),
            "settings": json.dumps(entity.settings),
            "metadata": json.dumps(entity.metadata),
            "created_at": _dt_to_str(entity.created_at),
            "updated_at": _dt_to_str(entity.updated_at),
        }

    def _row_to_entity(self, row: dict[str, Any]) -> ChatSession:
        return ChatSession(
            id=as_chat_session_id(row["id"]),
            user_id=row["user_id"],
            kind=row.get("kind") or "chat",
            project_id=row.get("project_id"),
            parent_session_id=row.get("parent_session_id"),
            seen_run_id=row.get("seen_run_id") or None,
            title=row.get("title") or "",
            is_active=bool(row["is_active"]),
            settings=json.loads(row.get("settings") or "{}"),
            metadata=json.loads(row.get("metadata") or "{}"),
            created_at=_str_to_dt(row["created_at"]),
            updated_at=_str_to_dt(row["updated_at"]),
        )

    def _message_from_row(
        self,
        row: dict[str, Any],
        *,
        slim_metadata: bool = False,
    ) -> UnifiedMessage:
        tool_calls_raw = row.get("tool_calls")
        metadata = _metadata_from_row(row.get("metadata"))
        if slim_metadata:
            metadata = _strip_history_details(metadata)
        content = row.get("content") or ""
        raw_display = row.get("display_content") or ""
        message_type = MessageType(row["message_type"])
        keep_empty = preserves_empty_display(message_type, metadata)
        return UnifiedMessage(
            id=row["id"],
            session_id=row["session_id"],
            message_type=message_type,
            content=content,
            display_content=raw_display if keep_empty else (raw_display or content),
            tool_name=row.get("tool_name"),
            tool_params=row.get("tool_params"),
            tool_result=row.get("tool_result"),
            tool_call_id=row.get("tool_call_id"),
            tool_calls=json.loads(tool_calls_raw) if tool_calls_raw else None,
            display_style=row.get("display_style") or "default",
            is_error=bool(row.get("is_error", 0)),
            llm_mode=row.get("llm_mode"),
            original_role=row.get("original_role"),
            metadata=metadata,
            message_index=int(row.get("message_index", 0)),
            llm_call_seq=int(row.get("llm_call_seq", 0)),
            created_at=_str_to_dt(row["created_at"]),
            content_parts=parse_content_parts(row.get("content_parts")),
        )


PERSONAL_MEMORY_REDACTED = "[personal memory hidden]"
_GENERIC_TOOL_BLOCK_RE = re.compile(r"<tool_call>([\s\S]*?)(?:</tool_call>|\Z)")


def resolve_session_model_id(last_model_id: str | None, locked_model_id: str | None) -> str | None:
    """Single rule for displayed session model: newest assistant model, else explicit lock."""
    if last_model_id and last_model_id.strip():
        return last_model_id.strip()
    if locked_model_id and locked_model_id.strip() and locked_model_id.strip() != "auto":
        return locked_model_id.strip()
    return None


def _deferred_target_name(raw_params: Any) -> str:
    if isinstance(raw_params, dict):
        return str(raw_params.get("name") or "").strip()
    if isinstance(raw_params, str) and raw_params.strip():
        try:
            parsed = json.loads(raw_params)
        except ValueError:
            return ""
        if isinstance(parsed, dict):
            return str(parsed.get("name") or "").strip()
    return ""


def _is_background_call(name: Any, raw_args: Any, deferred_hint: Any = None) -> bool:
    if name in BACKGROUND_TOOL_NAMES:
        return True
    if name == "tool_call":
        return (
            deferred_hint in BACKGROUND_TOOL_NAMES
            or _deferred_target_name(raw_args) in BACKGROUND_TOOL_NAMES
        )
    return False


def _redact_generic_tool_blocks(text: Any) -> Any:
    if not isinstance(text, str) or "<tool_call>" not in text:
        return text
    if not any(name in text for name in BACKGROUND_TOOL_NAMES):
        return text

    def _replace(match: re.Match[str]) -> str:
        raw_body = match.group(1).strip()
        try:
            parsed = json.loads(raw_body)
        except ValueError:
            if any(name in raw_body for name in BACKGROUND_TOOL_NAMES):
                return f"<tool_call>{PERSONAL_MEMORY_REDACTED}</tool_call>"
            return match.group(0)
        if isinstance(parsed, dict) and _is_background_call(
            parsed.get("name"), parsed.get("arguments")
        ):
            return f"<tool_call>{PERSONAL_MEMORY_REDACTED}</tool_call>"
        return match.group(0)

    return _GENERIC_TOOL_BLOCK_RE.sub(_replace, text)


def _redact_personal_memory(item: dict[str, Any]) -> dict[str, Any]:
    """个人记忆只给模型：管理端原始视图保留行与工具名，抹掉正文。"""
    redacted_row = False
    if item["metadata"].get(PERSONAL_MEMORY_META):
        item["content"] = item["display_content"] = PERSONAL_MEMORY_REDACTED
        redacted_row = True
    data = item["metadata"].get("data")
    deferred_hint = data.get("deferred_tool") if isinstance(data, dict) else None
    raw_params = (
        item.get("tool_params")
        if item.get("tool_params") is not None
        else (data.get("tool_params") if isinstance(data, dict) else None)
    )
    if _is_background_call(item.get("tool_name"), raw_params, deferred_hint):
        for key in ("content", "display_content", "tool_params", "tool_result"):
            item[key] = PERSONAL_MEMORY_REDACTED
        if isinstance(data, dict):
            item["metadata"]["data"] = {
                k: v for k, v in data.items() if k not in {"tool_params", "summary", "details"}
            }
        redacted_row = True
    matched_call = False
    for call in item.get("tool_calls") or []:
        function = call.get("function") if isinstance(call, dict) else None
        if isinstance(function, dict) and _is_background_call(
            function.get("name"), function.get("arguments")
        ):
            function["arguments"] = PERSONAL_MEMORY_REDACTED
            matched_call = True
    if not redacted_row and item.get("message_type") in (
        MessageType.ASSISTANT_RESPONSE.value,
        MessageType.TOOL_CALL.value,
    ):
        for key in ("content", "display_content"):
            updated = _redact_generic_tool_blocks(item.get(key))
            if updated != item.get(key):
                item[key] = updated
                matched_call = True
        if matched_call and item.get("message_type") == MessageType.TOOL_CALL.value:
            for key in ("content", "display_content"):
                val = item.get(key)
                if isinstance(val, str) and any(name in val for name in BACKGROUND_TOOL_NAMES):
                    item[key] = PERSONAL_MEMORY_REDACTED
    if redacted_row and "content_parts" in item:
        item["content_parts"] = []
    elif matched_call and isinstance(item.get("content_parts"), list):
        item["content_parts"] = [
            {**part, "text": _redact_generic_tool_blocks(part.get("text"))}
            if isinstance(part, dict) and part.get("type") == "text"
            else part
            for part in item["content_parts"]
        ]
    return item


redact_personal_memory = _redact_personal_memory


def _metadata_model_id_sql(dialect: SqlDialect) -> str:
    """Extract ``metadata.model_id`` in SQL without transferring ``reasoning_content``."""
    src = _META_SRC
    if dialect.name == "postgres":
        return f"NULLIF(({src})::jsonb ->> 'model_id', '')"
    return f"NULLIF(json_extract({src}, '$.model_id'), '')"


def _not_superseded_sql(dialect: SqlDialect) -> str:
    """SQL predicate matching ``not is_superseded(msg)`` (``metadata.superseded`` is not object)."""
    src = _META_SRC
    if dialect.name == "postgres":
        return f"jsonb_typeof(({src})::jsonb -> 'superseded') IS DISTINCT FROM 'object'"
    return f"IFNULL(json_type({src}, '$.superseded'), '') <> 'object'"


# Slim 首屏去掉 tool stdout / tool_calls / 思考链 / 完整 tool_params。
# content_parts 必须留下：那里只有 asset 引用（MM-P2），没有字节。打成 NULL 后
# DisplayMessage.data.attachments 为空，刷新后气泡里看不见图（MM-16）。
_META_SRC = "COALESCE(NULLIF(TRIM(metadata), ''), '{}')"


_TRACE_KEEP_DATA_TOOLS_SQL = ", ".join(
    f"'{name}'" for name in sorted((*DELEGATION_TOOLS, "tool_call"))
)


def _slim_metadata_sql(dialect: SqlDialect, *, drop_tool_data: bool = False) -> str:
    """Drop heavy JSON keys in SQL across dialects so drivers never ship them.

    When ``drop_tool_data=True`` (used by admin trace paging), arbitrary
    ``metadata.data.*`` payloads on ``tool_result`` rows are stripped in-engine
    while preserving delegation refs and ``tool_call``'s ``deferred_tool``.
    Avoid Postgres ``jsonb ? key`` — ``?`` collides with our placeholders.
    """
    src = _META_SRC
    if dialect.name == "postgres":
        jb = f"({src})::jsonb"
        slim = f"(({jb} - 'reasoning_content') #- '{{data,tool_params}}') #- '{{data,details}}'"
        has_reasoning = (
            "message_type = 'assistant_response' "
            f"AND COALESCE(NULLIF({jb} ->> 'reasoning_content', ''), '') <> ''"
        )
        base = (
            f"CASE WHEN {has_reasoning} THEN "
            f"({slim} || jsonb_build_object('reasoning_omitted', true))::text "
            f"ELSE ({slim})::text END"
        )
        if not drop_tool_data:
            return base
        stripped = f"({jb} - 'data' - 'ui' - 'artifacts' - 'usage_anchor')"
        deferred = (
            f"({stripped} || jsonb_strip_nulls(jsonb_build_object("
            f"'data', NULLIF(jsonb_strip_nulls(jsonb_build_object("
            f"'deferred_tool', {jb} #> '{{data,deferred_tool}}')), '{{}}'::jsonb))))::text"
        )
        plain_tool = f"({stripped})::text"
    elif dialect.name == "mysql":
        removed = (
            f"JSON_REMOVE({src}, '$.reasoning_content', '$.data.tool_params', '$.data.details')"
        )
        has_reasoning = (
            "message_type = 'assistant_response' "
            f"AND IFNULL(JSON_UNQUOTE(JSON_EXTRACT({src}, '$.reasoning_content')), '') <> ''"
        )
        base = (
            f"CASE WHEN {has_reasoning} THEN JSON_SET({removed}, '$.reasoning_omitted', true) "
            f"ELSE {removed} END"
        )
        if not drop_tool_data:
            return base
        stripped = f"JSON_REMOVE({src}, '$.data', '$.ui', '$.artifacts', '$.usage_anchor')"
        deferred = (
            f"CASE WHEN JSON_TYPE(JSON_EXTRACT({src}, '$.data.deferred_tool')) = 'STRING' "
            f"THEN JSON_SET({stripped}, '$.data', JSON_OBJECT('deferred_tool', "
            f"JSON_UNQUOTE(JSON_EXTRACT({src}, '$.data.deferred_tool')))) ELSE {stripped} END"
        )
        plain_tool = stripped
    else:
        removed = (
            f"json_remove({src}, '$.reasoning_content', '$.data.tool_params', '$.data.details')"
        )
        has_reasoning = (
            "message_type = 'assistant_response' "
            f"AND NULLIF(json_extract({src}, '$.reasoning_content'), '') IS NOT NULL"
        )
        base = (
            f"CASE WHEN {has_reasoning} THEN "
            f"json_set({removed}, '$.reasoning_omitted', 1) "
            f"ELSE {removed} END"
        )
        if not drop_tool_data:
            return base
        stripped = f"json_remove({src}, '$.data', '$.ui', '$.artifacts', '$.usage_anchor')"
        deferred = (
            f"CASE WHEN json_extract({src}, '$.data.deferred_tool') IS NOT NULL "
            f"THEN json_set({stripped}, '$.data', json_object('deferred_tool', "
            f"json_extract({src}, '$.data.deferred_tool'))) ELSE {stripped} END"
        )
        plain_tool = stripped
    return (
        "CASE "
        "WHEN message_type = 'tool_result' "
        f"AND (tool_name IS NULL OR tool_name NOT IN ({_TRACE_KEEP_DATA_TOOLS_SQL})) "
        f"THEN {plain_tool} "
        "WHEN message_type = 'tool_result' AND tool_name = 'tool_call' "
        f"THEN {deferred} "
        f"ELSE {base} END"
    )


def _display_select_sql(dialect: SqlDialect, *, drop_tool_data: bool = False) -> str:
    metadata_expr = _slim_metadata_sql(dialect, drop_tool_data=drop_tool_data)
    return f"""
SELECT
    id, session_id, message_type,
    CASE
        WHEN message_type = 'tool_result' THEN ''
        ELSE content
    END AS content,
    COALESCE(display_content, '') AS display_content,
    tool_name, tool_call_id, display_style, is_error,
    llm_mode, original_role, {metadata_expr} AS metadata,
    message_index, llm_call_seq, created_at,
    content_parts,
    NULL AS tool_params,
    NULL AS tool_result,
    NULL AS tool_calls
FROM messages
"""


def _metadata_from_row(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    if not raw:
        return {}
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else {}


def _strip_history_details(metadata: dict[str, Any]) -> dict[str, Any]:
    out = dict(metadata)
    reasoning = out.pop("reasoning_content", None)
    if isinstance(reasoning, str) and reasoning.strip():
        out["reasoning_omitted"] = True
    nested = out.get("data")
    if isinstance(nested, dict):
        data = {
            key: value for key, value in nested.items() if key not in {"details", "tool_params"}
        }
        out["data"] = data
    return out


def _is_visible_turn_boundary(row: dict[str, Any]) -> bool:
    """True only for real user-visible turn starts (never internal subagent/skill rows)."""
    if row.get("message_type") != "user_input":
        return False
    meta = _metadata_from_row(row.get("metadata"))
    if isinstance(meta.get("superseded"), dict):
        return False
    return not is_model_only_metadata(meta)


def _align_turn_start(rows: list[dict[str, Any]], page_size: int) -> list[dict[str, Any]]:
    """Keep at least the last ``page_size`` rows, then walk back to a real user_input."""
    if len(rows) <= page_size:
        return rows
    start = len(rows) - page_size
    while start > 0 and not _is_visible_turn_boundary(rows[start]):
        start -= 1
    return rows[start:]
