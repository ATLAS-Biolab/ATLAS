"""Main-agent run index.

`ActiveQueryRegistry` knows what is running *right now* in this process; this
table answers the questions that outlive a process: which runs existed, how long
they took, how they ended, and which ones were left hanging by a restart.

Deliberately not stored here: the agent's working state. That is already in
``messages`` — `IterationLoop` persists each assistant turn and `ToolExecutor`
each tool_result as they happen — so a resume only needs the run index to know
*which* sessions to pick up.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from core.auth.errors import AuthError
from core.auth.repository import UserRepository
from core.messages.models import UnifiedMessage
from core.providers.storage import DatabaseAdapter
from core.runtime.models import AgentRunState

logger = logging.getLogger(__name__)


class RunStartError(RuntimeError):
    """Raised when the authoritative run record cannot be persisted before execution."""


@dataclass(frozen=True)
class RunFinalization:
    """Authoritative outcome returned by ``AgentRunRepository.finalize``."""

    run: AgentRun | None
    state: AgentRunState
    transitioned: bool
    persisted: bool = True


def new_agent_run_id() -> str:
    return f"arun_{uuid4().hex[:12]}"


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


@dataclass
class AgentRun:
    run_id: str
    session_id: str
    user_id: str
    project_id: str | None
    state: str
    trigger_source: str
    started_at: datetime
    ended_at: datetime | None = None
    instance_id: str = ""
    heartbeat_at: datetime | None = None
    last_message_index: int = 0
    outcome_reason: str = ""
    # Unified run-tree fields
    kind: str = "query"
    agent_id: str | None = None
    parent_run_id: str | None = None
    parent_session_id: str | None = None
    # Execution ownership fencing & accepted-turn intent
    occupancy_id: str = ""
    generation: int = 0
    user_message_id: str | None = None
    pending_ops: dict[str, Any] | None = None

    def elapsed_seconds(self) -> float:
        end = self.ended_at or _now()
        return max(0.0, (end - self.started_at).total_seconds())


@dataclass(frozen=True)
class SessionRunSummary:
    """Aggregated run counts plus the newest ``AgentRun`` entity for one session."""

    run_count: int = 0
    subagent_count: int = 0
    latest_run: AgentRun | None = None


class RunLifecycle:
    """Shared persistence boundary for interactive, wake and delegated runs."""

    def __init__(self, runs: AgentRunRepository) -> None:
        self._runs = runs

    async def start(self, **kwargs: Any) -> AgentRun:
        try:
            return await self._runs.start(**kwargs)
        except AuthError:
            raise
        except Exception as exc:
            raise RunStartError(str(exc)) from exc

    async def activate(
        self,
        run_id: str,
        *,
        instance_id: str,
        occupancy_id: str = "",
        generation: int = 0,
        clear_pending_ops: bool = False,
        user_id: str | None = None,
    ) -> AgentRun | None:
        try:
            return await self._runs.activate(
                run_id,
                instance_id=instance_id,
                occupancy_id=occupancy_id,
                generation=generation,
                clear_pending_ops=clear_pending_ops,
                user_id=user_id,
            )
        except AuthError:
            raise
        except Exception as exc:
            raise RunStartError(str(exc)) from exc

    async def finalize_accepted(
        self,
        run_id: str,
        *,
        occupancy_id: str,
        generation: int,
        state: AgentRunState,
        outcome_reason: str = "",
        last_message_index: int = 0,
    ) -> RunFinalization | None:
        try:
            return await self._runs.finalize_accepted(
                run_id,
                occupancy_id=occupancy_id,
                generation=generation,
                state=state,
                outcome_reason=outcome_reason,
                last_message_index=last_message_index,
            )
        except Exception:
            logger.exception("runtime.accepted_run_outcome_unconfirmed run_id=%s", run_id)
            return RunFinalization(state=state, persisted=False, transitioned=False, run=None)

    async def finalize(
        self,
        run_id: str,
        *,
        state: AgentRunState,
        outcome_reason: str = "",
        last_message_index: int = 0,
    ) -> RunFinalization:
        try:
            return await self._runs.finalize(
                run_id,
                state=state,
                outcome_reason=outcome_reason,
                last_message_index=last_message_index,
            )
        except Exception:
            logger.exception("runtime.run_outcome_unconfirmed run_id=%s", run_id)
            return RunFinalization(
                run=None, state=AgentRunState.FAILED, transitioned=False, persisted=False
            )


class AgentRunRepository:
    table = "agent_runs"

    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    async def start(
        self,
        *,
        session_id: str,
        user_id: str,
        project_id: str | None,
        instance_id: str,
        trigger_source: str = "user",
        run_id: str | None = None,
        kind: str = "query",
        agent_id: str | None = None,
        parent_run_id: str | None = None,
        parent_session_id: str | None = None,
        state: AgentRunState = AgentRunState.RUNNING,
        occupancy_id: str = "",
        generation: int = 0,
        user_message_id: str | None = None,
        pending_ops: dict[str, Any] | None = None,
        last_message_index: int = 0,
    ) -> AgentRun:
        if not state.is_active():
            raise ValueError("start() requires an active run state (accepted/running)")
        now = _now()
        run = AgentRun(
            run_id=run_id or new_agent_run_id(),
            session_id=session_id,
            user_id=user_id,
            project_id=project_id,
            state=state.value,
            trigger_source=trigger_source,
            started_at=now,
            instance_id=instance_id,
            heartbeat_at=now,
            last_message_index=last_message_index,
            kind=kind,
            agent_id=agent_id,
            parent_run_id=parent_run_id,
            parent_session_id=parent_session_id,
            occupancy_id=occupancy_id,
            generation=generation,
            user_message_id=user_message_id,
            pending_ops=dict(pending_ops) if pending_ops is not None else None,
        )
        pending_ops_json = (
            json.dumps(run.pending_ops, ensure_ascii=False) if run.pending_ops is not None else None
        )
        async with UserRepository(self._db).guard_available_user(user_id):
            await self._db.execute(
                f"""
                INSERT INTO {self.table} (
                    run_id, session_id, user_id, project_id, state, trigger_source,
                    started_at, ended_at, instance_id, heartbeat_at,
                    last_message_index, outcome_reason,
                    kind, agent_id, parent_run_id, parent_session_id,
                    occupancy_id, generation, user_message_id, pending_ops
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                {
                    "run_id": run.run_id,
                    "session_id": session_id,
                    "user_id": user_id,
                    "project_id": project_id,
                    "state": run.state,
                    "trigger_source": trigger_source,
                    "started_at": now.isoformat(),
                    "instance_id": instance_id,
                    "heartbeat_at": now.isoformat(),
                    "last_message_index": last_message_index,
                    "kind": kind,
                    "agent_id": agent_id,
                    "parent_run_id": parent_run_id,
                    "parent_session_id": parent_session_id,
                    "occupancy_id": occupancy_id,
                    "generation": generation,
                    "user_message_id": user_message_id,
                    "pending_ops": pending_ops_json,
                },
            )
        return run

    async def activate(
        self,
        run_id: str,
        *,
        instance_id: str,
        occupancy_id: str = "",
        generation: int = 0,
        clear_pending_ops: bool = False,
        user_id: str | None = None,
    ) -> AgentRun | None:
        """Atomically transition an ``accepted`` run owned by *(occupancy_id, generation)*."""
        now_iso = _now().isoformat()
        set_pending = ", pending_ops = NULL" if clear_pending_ops else ""
        owner_clause = ""
        params: dict[str, Any] = {
            "state": AgentRunState.RUNNING.value,
            "instance_id": instance_id,
            "heartbeat_at": now_iso,
            "occupancy_id": occupancy_id,
            "generation": generation,
            "run_id": run_id,
            "prev_state": AgentRunState.ACCEPTED.value,
        }
        if occupancy_id or generation > 0:
            owner_clause = " AND occupancy_id = ? AND generation = ?"
            params["expected_occupancy_id"] = occupancy_id
            params["expected_generation"] = generation
        sql = f"""
                UPDATE {self.table}
                   SET state = ?, instance_id = ?, heartbeat_at = ?,
                       occupancy_id = ?, generation = ?{set_pending}
                 WHERE run_id = ? AND state = ?{owner_clause}
                RETURNING *
                """
        if user_id:
            async with UserRepository(self._db).guard_available(user_id):
                row = await self._db.fetch_one(sql, params)
                return self._to_run(row) if row is not None else None
        async with self._db.transaction():
            row = await self._db.fetch_one(sql, params)
            return self._to_run(row) if row is not None else None

    async def finalize_accepted(
        self,
        run_id: str,
        *,
        occupancy_id: str,
        generation: int,
        state: AgentRunState,
        outcome_reason: str = "",
        last_message_index: int = 0,
    ) -> RunFinalization | None:
        """Conditionally finalize an ``accepted`` row ONLY for its original owner.

        Never touches a run that has already transitioned to ``running`` or to a
        committed terminal state. Returns ``None`` if *run_id* was never persisted.
        """
        if not AgentRunState.is_terminal(state):
            raise ValueError(f"finalize_accepted requires terminal state, got {state!r}")
        now_iso = _now().isoformat()
        async with self._db.transaction():
            row = await self._db.fetch_one(
                f"""
                UPDATE {self.table}
                   SET state = ?, ended_at = ?, heartbeat_at = ?,
                       last_message_index = ?, outcome_reason = ?
                 WHERE run_id = ?
                   AND state = ?
                   AND occupancy_id = ?
                   AND generation = ?
                RETURNING *
                """,
                {
                    "state": state.value,
                    "ended_at": now_iso,
                    "heartbeat_at": now_iso,
                    "last_message_index": last_message_index,
                    "outcome_reason": outcome_reason,
                    "run_id": run_id,
                    "prev_state": AgentRunState.ACCEPTED.value,
                    "occupancy_id": occupancy_id,
                    "generation": generation,
                },
            )
            if row is not None:
                return RunFinalization(
                    state=state,
                    persisted=True,
                    transitioned=True,
                    run=self._to_run(row),
                )
            existing_row = await self._db.fetch_one(
                f"SELECT * FROM {self.table} WHERE run_id = ?",
                {"run_id": run_id},
            )
            if existing_row is None:
                return None
            existing = self._to_run(existing_row)
            return RunFinalization(
                state=AgentRunState(existing.state),
                persisted=True,
                transitioned=False,
                run=existing,
            )

    async def update_pending_ops(self, run_id: str, pending_ops: dict[str, Any] | None) -> None:
        """Update or clear post-commit pending operations metadata on *run_id*."""
        if not run_id:
            return
        payload = json.dumps(pending_ops, ensure_ascii=False) if pending_ops is not None else None
        await self._db.execute(
            f"UPDATE {self.table} SET pending_ops = ? WHERE run_id = ?",
            {"pending_ops": payload, "run_id": run_id},
        )

    async def finish(
        self,
        run_id: str,
        *,
        state: AgentRunState,
        outcome_reason: str = "",
        last_message_index: int = 0,
    ) -> bool:
        """Transition a ``running`` row to terminal *state*; return True iff updated."""
        return (
            await self.finalize(
                run_id,
                state=state,
                outcome_reason=outcome_reason,
                last_message_index=last_message_index,
            )
        ).transitioned

    async def finalize(
        self,
        run_id: str,
        *,
        state: AgentRunState,
        outcome_reason: str = "",
        last_message_index: int = 0,
    ) -> RunFinalization:
        """Atomically commit terminal *state* and return the DB-authoritative outcome."""
        if not state.is_terminal():
            raise ValueError("expected terminal run state")
        now = _now().isoformat()
        # RETURNING 把结果与 CAS 绑定，避免已提交后又因单独回读失败而误报。
        async with self._db.transaction():
            row = await self._db.fetch_one(
                f"""
                UPDATE {self.table}
                   SET state = ?, ended_at = ?, heartbeat_at = ?,
                       outcome_reason = ?, last_message_index = ?
                 WHERE run_id = ? AND state IN (?, ?)
                RETURNING *
                """,
                {
                    "state": state.value,
                    "ended_at": now,
                    "heartbeat_at": now,
                    "outcome_reason": outcome_reason,
                    "last_message_index": last_message_index,
                    "run_id": run_id,
                    "prev_running": AgentRunState.RUNNING.value,
                    "prev_accepted": AgentRunState.ACCEPTED.value,
                },
            )
            if row is not None:
                return RunFinalization(run=self._to_run(row), state=state, transitioned=True)
            stored = await self.find_by_id(run_id)
            if stored is None or not AgentRunState(stored.state).is_terminal():
                return RunFinalization(
                    run=None, state=AgentRunState.FAILED, transitioned=False, persisted=False
                )
            return RunFinalization(
                run=stored, state=AgentRunState(stored.state), transitioned=False
            )

    async def update_last_message_index(self, run_id: str, last_message_index: int) -> None:
        """Advance ``last_message_index`` after persisting a recovery notice."""
        if not run_id or last_message_index <= 0:
            return
        await self._db.execute(
            f"""
            UPDATE {self.table}
               SET last_message_index = ?
             WHERE run_id = ? AND last_message_index < ?
            """,
            {
                "last_message_index": last_message_index,
                "run_id": run_id,
                "prev_index": last_message_index,
            },
        )

    async def heartbeat(self, run_ids: list[str]) -> None:
        """Refresh liveness for runs still held by this process.

        A stale ``heartbeat_at`` is how the next boot recognises runs whose
        owning process died without finishing them.
        """
        if not run_ids:
            return
        params: dict[str, Any] = {"heartbeat_at": _now().isoformat()}
        placeholders = []
        for index, run_id in enumerate(run_ids):
            key = f"run_{index}"
            params[key] = run_id
            placeholders.append("?")
        await self._db.execute(
            f"""
            UPDATE {self.table}
               SET heartbeat_at = ?
             WHERE run_id IN ({", ".join(placeholders)})
               AND state IN ('accepted', 'running')
            """,
            params,
        )

    async def find_by_id(self, run_id: str) -> AgentRun | None:
        """Fetch a single agent_run row by run_id, or None if not found."""
        row = await self._db.fetch_one(
            f"SELECT * FROM {self.table} WHERE run_id = ?",
            {"run_id": run_id},
        )
        return self._to_run(row) if row is not None else None

    async def find_by_ids(self, run_ids: Sequence[str]) -> dict[str, AgentRun]:
        """Batch-fetch agent_run rows by run_id for authoritative history projection."""
        unique = list(dict.fromkeys(str(rid).strip() for rid in run_ids if str(rid or "").strip()))
        if not unique:
            return {}
        found: dict[str, AgentRun] = {}
        chunk_size = 200
        for start in range(0, len(unique), chunk_size):
            chunk = unique[start : start + chunk_size]
            params: dict[str, Any] = {}
            placeholders: list[str] = []
            for idx, rid in enumerate(chunk):
                params[f"rid_{idx}"] = rid
                placeholders.append("?")
            rows = await self._db.fetch_all(
                f"SELECT * FROM {self.table} WHERE run_id IN ({', '.join(placeholders)})",
                params,
            )
            for row in rows:
                run = self._to_run(row)
                found[run.run_id] = run
        return found

    async def list_active(self, *, limit: int = 200) -> list[AgentRun]:
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM {self.table}
             WHERE state IN (?, ?)
             ORDER BY started_at ASC
             LIMIT {int(limit)}
            """,
            {
                "running": AgentRunState.RUNNING.value,
                "accepted": AgentRunState.ACCEPTED.value,
            },
        )
        return [self._to_run(row) for row in rows]

    async def list_active_for_user(self, user_id: str, *, limit: int = 100) -> list[AgentRun]:
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM {self.table}
             WHERE state IN (?, ?) AND user_id = ?
             ORDER BY started_at ASC
             LIMIT {int(limit)}
            """,
            {
                "running": AgentRunState.RUNNING.value,
                "accepted": AgentRunState.ACCEPTED.value,
                "user_id": user_id,
            },
        )
        return [self._to_run(row) for row in rows]

    async def outcome_at_message(self, message: UnifiedMessage) -> str | None:
        """Known outcome of the run containing a historical answer (not proof of completion)."""
        row = await self._db.fetch_one(
            "SELECT state FROM agent_runs WHERE session_id = ? AND started_at <= ? "
            "AND last_message_index >= ? ORDER BY started_at DESC LIMIT 1",
            {
                "session": message.session_id,
                "at": message.created_at.isoformat(),
                "index": message.message_index,
            },
        )
        return str(row["state"]) if row else None

    async def latest_for_session(self, session_id: str) -> AgentRun | None:
        """Newest run for this chat, including terminal ones.

        The open transcript keeps showing this outcome until the next user
        message starts another row.
        """
        row = await self._db.fetch_one(
            f"""
            SELECT * FROM {self.table}
             WHERE session_id = ?
             ORDER BY started_at DESC
             LIMIT 1
            """,
            {"session_id": session_id},
        )
        return self._to_run(row) if row is not None else None

    async def list_for_session(
        self,
        session_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[AgentRun]:
        """Newest-first run index for one chat (main-agent turns)."""
        page = max(1, min(int(limit), 100))
        start = max(0, int(offset))
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM {self.table}
             WHERE session_id = ?
             ORDER BY started_at DESC
             LIMIT {page} OFFSET {start}
            """,
            {"session_id": session_id},
        )
        return [self._to_run(row) for row in rows]

    async def _fetch_latest_per_session(
        self, session_ids: Sequence[str], *, columns: str
    ) -> dict[str, dict[str, Any]]:
        """Indexed Top-1 row per session ordered by ``started_at DESC, run_id DESC``."""
        unique_ids = list(dict.fromkeys(str(sid) for sid in session_ids if sid))
        if not unique_ids:
            return {}
        found: dict[str, dict[str, Any]] = {}
        dialect_name = self._db.dialect().name
        chunk_size = 50
        for start in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[start : start + chunk_size]
            if dialect_name == "postgres":
                values_sql = ", ".join("(?::text)" for _ in chunk)
                params: dict[str, Any] = {f"sid_{i}": sid for i, sid in enumerate(chunk)}
                sql = (
                    "SELECT r.* "
                    f"FROM (VALUES {values_sql}) AS s(sid) "  # noqa: S608
                    f"CROSS JOIN LATERAL (SELECT {columns} FROM {self.table} "
                    "WHERE session_id = s.sid ORDER BY started_at DESC, run_id DESC LIMIT 1) r"
                )
            else:
                branches: list[str] = []
                params = {}
                for i, sid in enumerate(chunk):
                    branches.append(
                        f"SELECT * FROM (SELECT {columns} FROM {self.table} "  # noqa: S608
                        "WHERE session_id = ? ORDER BY started_at DESC, run_id DESC LIMIT 1)"
                    )
                    params[f"sid_{i}"] = sid
                sql = " UNION ALL ".join(branches)
            for row in await self._db.fetch_all(sql, params):
                item = dict(row)
                session_id = str(item.get("session_id") or "")
                if session_id and session_id not in found:
                    found[session_id] = item
        return found

    async def latest_states_for_sessions(
        self, session_ids: list[str]
    ) -> dict[str, tuple[str, str]]:
        """Newest ``(state, run_id)`` per session via indexed Top-1 batch query."""
        rows = await self._fetch_latest_per_session(
            session_ids, columns="session_id, run_id, state"
        )
        return {
            sid: (str(item.get("state") or ""), str(item.get("run_id") or ""))
            for sid, item in rows.items()
        }

    async def latest_for_sessions(self, session_ids: Sequence[str]) -> dict[str, AgentRun]:
        """Newest full ``AgentRun`` entity per session via indexed Top-1 batch query."""
        rows = await self._fetch_latest_per_session(session_ids, columns="*")
        return {sid: self._to_run(item) for sid, item in rows.items()}

    async def summarize_for_sessions(
        self, session_ids: Sequence[str]
    ) -> dict[str, SessionRunSummary]:
        """Batch run count, delegated subagent count, and newest ``AgentRun`` per session."""
        unique_ids = list(dict.fromkeys(str(sid) for sid in session_ids if sid))
        if not unique_ids:
            return {}
        run_counts: dict[str, int] = dict.fromkeys(unique_ids, 0)
        sub_counts: dict[str, int] = dict.fromkeys(unique_ids, 0)
        chunk_size = 50
        for start in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in chunk)
            id_params: dict[str, Any] = {f"sid_{i}": sid for i, sid in enumerate(chunk)}
            run_rows = await self._db.fetch_all(
                f"SELECT session_id, COUNT(*) AS cnt FROM {self.table} "  # noqa: S608
                f"WHERE session_id IN ({placeholders}) GROUP BY session_id",
                id_params,
            )
            for row in run_rows:
                item = dict(row)
                sid = str(item.get("session_id") or "")
                if sid in run_counts:
                    run_counts[sid] = int(item.get("cnt") or 0)
            sub_rows = await self._db.fetch_all(
                f"SELECT parent_session_id, COUNT(*) AS cnt FROM {self.table} "  # noqa: S608
                f"WHERE parent_session_id IN ({placeholders}) GROUP BY parent_session_id",
                dict(id_params),
            )
            for row in sub_rows:
                item = dict(row)
                psid = str(item.get("parent_session_id") or "")
                if psid in sub_counts:
                    sub_counts[psid] = int(item.get("cnt") or 0)
        latest_by_sid = await self.latest_for_sessions(unique_ids)
        return {
            sid: SessionRunSummary(
                run_count=run_counts[sid],
                subagent_count=sub_counts[sid],
                latest_run=latest_by_sid.get(sid),
            )
            for sid in unique_ids
        }

    async def count_started_since(self, since: datetime) -> int:
        row = await self._db.fetch_one(
            f"SELECT COUNT(*) AS total FROM {self.table} WHERE started_at >= ?",
            {"started_at": since.isoformat()},
        )
        if row is None:
            return 0
        return int(dict(row).get("total") or 0)

    async def _claim_running_rows(
        self,
        *,
        where_sql: str,
        where_params: dict[str, Any],
        reason: str,
    ) -> list[AgentRun]:
        """Atomically transition matching active (``accepted``/``running``) rows to ``interrupted``.

        Multi-dialect safe (SQLite / PostgreSQL): selects candidates then claims
        each row with ``WHERE run_id = ? AND state IN ('running', 'accepted')`` so
        concurrent reapers/restarts never double-claim the same run.
        """
        rows = await self._db.fetch_all(
            f"SELECT * FROM {self.table} WHERE {where_sql}",
            where_params,
        )
        claimed: list[AgentRun] = []
        now_iso = _now().isoformat()
        for row in rows:
            run = self._to_run(row)
            # Re-evaluate the full eligibility predicate atomically inside UPDATE so a run
            # whose heartbeat refreshed or state changed between SELECT and UPDATE is never
            # mis-reclaimed.
            update_params: dict[str, Any] = {
                "__claim_state": AgentRunState.INTERRUPTED.value,
                "__claim_ended_at": now_iso,
                "__claim_reason": reason,
                "__claim_run_id": run.run_id,
            }
            for k, v in where_params.items():
                update_params[f"__w_{k}"] = v
            updated = await self._db.execute(
                f"""
                UPDATE {self.table}
                   SET state = ?, ended_at = ?, outcome_reason = ?
                 WHERE run_id = ? AND ({where_sql})
                """,
                update_params,
            )
            if updated > 0:
                run.state = AgentRunState.INTERRUPTED.value
                run.ended_at = _parse_dt(now_iso)
                run.outcome_reason = reason
                claimed.append(run)
        return claimed

    async def claim_stale_interrupted(
        self,
        *,
        instance_id: str,
        stale_after_seconds: int,
        reason: str = "process_restart",
        reclaim_all: bool = False,
        exclude_run_ids: Sequence[str] | None = (),
        heartbeat_only: bool = False,
    ) -> list[AgentRun]:
        """Atomically claim and return stale active rows transitioned to ``interrupted``."""
        cutoff = (_now() - timedelta(seconds=max(1, stale_after_seconds))).isoformat()
        excluded = list(
            dict.fromkeys(
                str(rid).strip() for rid in (exclude_run_ids or ()) if str(rid or "").strip()
            )
        )
        where_parts = ["state IN (?, ?)"]
        where_params: dict[str, Any] = {
            "prev_running": AgentRunState.RUNNING.value,
            "prev_accepted": AgentRunState.ACCEPTED.value,
        }
        if not reclaim_all:
            if heartbeat_only:
                where_parts.append("heartbeat_at < ?")
                where_params["heartbeat_at"] = cutoff
            else:
                where_parts.append("(instance_id = ? OR heartbeat_at < ?)")
                where_params["instance_id"] = instance_id
                where_params["heartbeat_at"] = cutoff
        if excluded:
            placeholders = []
            for idx, rid in enumerate(excluded):
                where_params[f"excl_{idx}"] = rid
                placeholders.append("?")
            where_parts.append(f"run_id NOT IN ({', '.join(placeholders)})")
        return await self._claim_running_rows(
            where_sql=" AND ".join(where_parts),
            where_params=where_params,
            reason=reason,
        )

    async def mark_stale_interrupted(
        self,
        *,
        instance_id: str,
        stale_after_seconds: int,
        reason: str = "process_restart",
        reclaim_all: bool = False,
        exclude_run_ids: Sequence[str] = (),
        heartbeat_only: bool = False,
    ) -> int:
        """Close out runs that no live process owns any more."""
        claimed = await self.claim_stale_interrupted(
            instance_id=instance_id,
            stale_after_seconds=stale_after_seconds,
            reason=reason,
            reclaim_all=reclaim_all,
            exclude_run_ids=exclude_run_ids,
            heartbeat_only=heartbeat_only,
        )
        return len(claimed)

    async def claim_instance_interrupted(
        self,
        instance_id: str,
        *,
        reason: str = "process_restart",
        reclaim_all: bool = False,
    ) -> list[AgentRun]:
        """Atomically claim all still-active rows owned by *instance_id* (graceful shutdown)."""
        where_sql = "state IN (?, ?)" if reclaim_all else "state IN (?, ?) AND instance_id = ?"
        where_params: dict[str, Any] = {
            "prev_running": AgentRunState.RUNNING.value,
            "prev_accepted": AgentRunState.ACCEPTED.value,
        }
        if not reclaim_all:
            where_params["instance_id"] = instance_id
        return await self._claim_running_rows(
            where_sql=where_sql,
            where_params=where_params,
            reason=reason,
        )

    async def mark_instance_interrupted(
        self,
        instance_id: str,
        *,
        reason: str = "process_restart",
        reclaim_all: bool = False,
    ) -> int:
        """Close all still-running rows owned by *instance_id* (graceful shutdown)."""
        claimed = await self.claim_instance_interrupted(
            instance_id,
            reason=reason,
            reclaim_all=reclaim_all,
        )
        return len(claimed)

    async def claim_running_children_interrupted(
        self,
        parent_session_id: str,
        *,
        reason: str = "parent_session_idle",
        exclude_run_ids: Sequence[str] | None = (),
        instance_id: str | None = None,
        stale_after_seconds: int | None = None,
    ) -> list[AgentRun]:
        """Atomically claim lingering ``running`` subagent rows when *parent_session_id* is idle.

        In multi-instance deployments, pass ``instance_id`` and/or ``stale_after_seconds``
        so a peer pod's actively heartbeating subagent is never clobbered.
        """
        excluded = list(
            dict.fromkeys(
                str(rid).strip() for rid in (exclude_run_ids or ()) if str(rid or "").strip()
            )
        )
        where_parts = ["parent_session_id = ?", "state IN (?, ?)"]
        where_params: dict[str, Any] = {
            "parent_session_id": parent_session_id,
            "prev_running": AgentRunState.RUNNING.value,
            "prev_accepted": AgentRunState.ACCEPTED.value,
        }
        if instance_id and stale_after_seconds is not None:
            cutoff = (_now() - timedelta(seconds=max(1, stale_after_seconds))).isoformat()
            where_parts.append("(instance_id = ? OR heartbeat_at < ?)")
            where_params["instance_id"] = instance_id
            where_params["heartbeat_at"] = cutoff
        elif instance_id:
            where_parts.append("instance_id = ?")
            where_params["instance_id"] = instance_id
        elif stale_after_seconds is not None:
            cutoff = (_now() - timedelta(seconds=max(1, stale_after_seconds))).isoformat()
            where_parts.append("heartbeat_at < ?")
            where_params["heartbeat_at"] = cutoff
        if excluded:
            placeholders = []
            for idx, rid in enumerate(excluded):
                where_params[f"excl_{idx}"] = rid
                placeholders.append("?")
            where_parts.append(f"run_id NOT IN ({', '.join(placeholders)})")
        return await self._claim_running_rows(
            where_sql=" AND ".join(where_parts),
            where_params=where_params,
            reason=reason,
        )

    async def mark_running_children_interrupted(
        self,
        parent_session_id: str,
        *,
        reason: str = "parent_session_idle",
        exclude_run_ids: Sequence[str] | None = (),
        instance_id: str | None = None,
        stale_after_seconds: int | None = None,
    ) -> int:
        """Close lingering ``running`` subagent rows when *parent_session_id* is idle."""
        claimed = await self.claim_running_children_interrupted(
            parent_session_id,
            reason=reason,
            exclude_run_ids=exclude_run_ids,
            instance_id=instance_id,
            stale_after_seconds=stale_after_seconds,
        )
        return len(claimed)

    async def list_for_parent_session(
        self,
        parent_session_id: str,
        *,
        limit: int = 50,
    ) -> list[AgentRun]:
        """List the newest delegated subagent runs for *parent_session_id* (chronological order)."""
        rows = await self._db.fetch_all(
            f"""
            SELECT * FROM {self.table}
             WHERE parent_session_id = ?
             ORDER BY started_at DESC
             LIMIT {max(1, min(int(limit), 200))}
            """,
            {"parent_session_id": parent_session_id},
        )
        runs = [self._to_run(row) for row in rows]
        runs.reverse()
        return runs

    async def delete_for_parent_session(self, parent_session_id: str) -> None:
        await self._db.execute(
            f"DELETE FROM {self.table} WHERE parent_session_id = ?",
            {"parent_session_id": parent_session_id},
        )

    def _to_run(self, row: Any) -> AgentRun:
        data = dict(row)
        started = _parse_dt(data.get("started_at")) or _now()
        raw_pending = data.get("pending_ops")
        pending_ops: dict[str, Any] | None = None
        if isinstance(raw_pending, dict):
            pending_ops = dict(raw_pending)
        elif isinstance(raw_pending, str) and raw_pending.strip():
            try:
                parsed = json.loads(raw_pending)
                if isinstance(parsed, dict):
                    pending_ops = parsed
            except ValueError:
                pending_ops = None
        return AgentRun(
            run_id=str(data.get("run_id") or ""),
            session_id=str(data.get("session_id") or ""),
            user_id=str(data.get("user_id") or ""),
            project_id=data.get("project_id") or None,
            state=str(data.get("state") or AgentRunState.RUNNING.value),
            trigger_source=str(data.get("trigger_source") or "user"),
            started_at=started,
            ended_at=_parse_dt(data.get("ended_at")),
            instance_id=str(data.get("instance_id") or ""),
            heartbeat_at=_parse_dt(data.get("heartbeat_at")),
            last_message_index=int(data.get("last_message_index") or 0),
            outcome_reason=str(data.get("outcome_reason") or ""),
            kind=str(data.get("kind") or "query"),
            agent_id=data.get("agent_id") or None,
            parent_run_id=data.get("parent_run_id") or None,
            parent_session_id=data.get("parent_session_id") or None,
            occupancy_id=str(data.get("occupancy_id") or ""),
            generation=int(data.get("generation") or 0),
            user_message_id=data.get("user_message_id") or None,
            pending_ops=pending_ops,
        )
