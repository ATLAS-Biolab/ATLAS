"""Atomic stream.snapshot assembly & subagent orphan/reclaim logic (RT-3.2)."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from core.messages.db_store import DbMessageStore
from core.messages.history import HistoryPage
from core.messages.models import MessageType as CoreMessageType
from core.monitoring import get_logger
from core.runtime.history_projection import (
    latest_subagent_progress_message,
    project_history_messages,
)
from core.runtime.preferences import project_session_preferences
from core.runtime.recovery import reclaim_interrupted_runs
from core.runtime.runs import AgentRunState
from core.session.ids import ChatSessionId
from core.tools.paths import WorkspaceScope, session_scope

logger = get_logger(__name__)

_PROGRESS_MESSAGE_TYPES = (
    CoreMessageType.TOOL_CALL.value,
    CoreMessageType.TOOL_RESULT.value,
    CoreMessageType.ASSISTANT_RESPONSE.value,
)
_SYNTHETIC_SUBAGENT_CARD_FLAG = "synthetic_subagent_card"


class SessionSnapshotBuilder:
    """Read-side snapshot hydration, orphan subagent collection, and stale run reclamation."""

    def __init__(
        self,
        *,
        sessions: Any,
        publisher: Any,
        permission_bridge: Any,
        active_queries: Any = None,
        fanout: Any = None,
        agent_runs: Any = None,
        agent_manager: Any = None,
        projects: Any = None,
        is_single_instance: bool = True,
        instance_id: str = "",
        run_stale_after_seconds: int = 60,
        mounted_mcp_loader: Callable[[Any], list[dict[str, Any]]] | None = None,
    ) -> None:
        self._sessions = sessions
        self._publisher = publisher
        self._permission_bridge = permission_bridge
        self._active_queries = active_queries
        self._fanout = fanout
        self._agent_runs = agent_runs
        self._agent_manager = agent_manager
        self._projects = projects
        self._is_single_instance = bool(is_single_instance)
        self._instance_id = instance_id
        self._run_stale_after_seconds = max(1, int(run_stale_after_seconds))
        self._mounted_mcp_loader = mounted_mcp_loader

    def set_instance_id(self, instance_id: str) -> None:
        if instance_id:
            self._instance_id = instance_id

    def set_single_instance(self, is_single_instance: bool) -> None:
        self._is_single_instance = bool(is_single_instance)

    async def _session_exists(self, session_id: str) -> bool:
        return await self._sessions.find_by_id(session_id) is not None

    def _mounted_mcp_payload(self, query_session: Any) -> list[dict[str, Any]]:
        if self._mounted_mcp_loader is not None:
            return self._mounted_mcp_loader(query_session)
        return []

    async def build_snapshot(
        self,
        chat_id: ChatSessionId,
        *,
        messages: list[Any] | None = None,
        page: HistoryPage | None = None,
        snapshot_seq: int | None = None,
        seq_before_db: int | None = None,
        epoch_before_db: str | None = None,
        preferences: dict[str, Any] | None = None,
        queued_messages: list[dict[str, Any]] | None = None,
        collect_orphans: Callable[..., Any] | None = None,
        reclaim_runs: Callable[..., Any] | None = None,
    ):
        """Build one atomic `stream.snapshot` StreamEvent for initial load or reconnect."""
        snapshot, _epoch = await self.build_snapshot_with_epoch(
            chat_id,
            messages=messages,
            page=page,
            snapshot_seq=snapshot_seq,
            seq_before_db=seq_before_db,
            epoch_before_db=epoch_before_db,
            preferences=preferences,
            queued_messages=queued_messages,
            collect_orphans=collect_orphans,
            reclaim_runs=reclaim_runs,
        )
        return snapshot

    async def build_snapshot_with_epoch(
        self,
        chat_id: ChatSessionId,
        *,
        messages: list[Any] | None = None,
        page: HistoryPage | None = None,
        snapshot_seq: int | None = None,
        seq_before_db: int | None = None,
        epoch_before_db: str | None = None,
        preferences: dict[str, Any] | None = None,
        queued_messages: list[dict[str, Any]] | None = None,
        collect_orphans: Callable[..., Any] | None = None,
        reclaim_runs: Callable[..., Any] | None = None,
    ) -> tuple[Any, str | None]:
        """Build one atomic `(stream.snapshot, topic_epoch)` pair for SSE hydration.

        Main messages stay strictly main-session only (no synthetic subagent rows).
        In-flight streaming items carry their real `item_id` (`msg_...`), and live /
        unanchored sub-agent runs are delivered in `active_runs`.
        """
        chat_key = str(chat_id)
        if seq_before_db is not None:
            db_start_epoch = epoch_before_db
            db_start_seq = seq_before_db
        elif self._fanout is not None:
            db_start_epoch, db_start_seq = self._fanout.topic_cursor(chat_key)
        else:
            db_start_epoch, db_start_seq = None, 0
        if messages is None:
            messages = await self._sessions.get_messages(chat_id)
        if page is None:
            page = HistoryPage.from_messages(messages)
        active = self._active_queries.get(chat_key) if self._active_queries is not None else None
        legacy_mode = self._agent_runs is None
        scope: WorkspaceScope | None = None
        if legacy_mode and (
            self._agent_manager is not None or (active is None and self._is_single_instance)
        ):
            session = await self._sessions.find_by_id(chat_key)
            scope = await self._session_workspace_scope(session) if session is not None else None

        reclaimed_summaries: list[dict[str, Any]] | None = None
        if active is None and self._is_single_instance:
            if not legacy_mode:
                if hasattr(self._agent_runs, "claim_running_children_interrupted"):
                    live_child_ids = (
                        self._agent_manager.active_run_ids()
                        if self._agent_manager is not None
                        and hasattr(self._agent_manager, "active_run_ids")
                        else []
                    )
                    with contextlib.suppress(Exception):
                        claimed = await self._agent_runs.claim_running_children_interrupted(
                            chat_key,
                            reason="session idle on restore",
                            exclude_run_ids=live_child_ids or (),
                        )
                        if claimed:
                            await reclaim_interrupted_runs(
                                self._agent_runs,
                                DbMessageStore(self._sessions),
                                runs=claimed,
                                reason="session idle on restore",
                                session_exists=self._session_exists,
                            )
                elif hasattr(self._agent_runs, "mark_running_children_interrupted"):
                    live_child_ids = (
                        self._agent_manager.active_run_ids()
                        if self._agent_manager is not None
                        and hasattr(self._agent_manager, "active_run_ids")
                        else []
                    )
                    try:
                        await self._agent_runs.mark_running_children_interrupted(
                            chat_key,
                            reason="session idle on restore",
                            exclude_run_ids=live_child_ids or (),
                        )
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "stream.restore.reclaim_children_failed",
                            chat_id=chat_key,
                            error=str(exc),
                        )
            elif scope is not None:
                reclaimer = (
                    reclaim_runs
                    if reclaim_runs is not None
                    else self._reclaim_running_subagent_runs
                )
                reclaimed_summaries = await reclaimer(
                    chat_id,
                    scope=scope,
                    reason="session idle on restore",
                    send=None,
                )

        is_querying = active is not None
        if not is_querying and not self._is_single_instance and self._agent_runs is not None:
            with contextlib.suppress(Exception):
                latest = await self._agent_runs.latest_for_session(chat_key)
                is_querying = latest is not None and latest.state in {
                    AgentRunState.ACCEPTED.value,
                    AgentRunState.RUNNING.value,
                }

        event_log_rows_cache: list[dict[str, Any]] | None = None
        if legacy_mode:
            if reclaimed_summaries is not None:
                event_log_rows_cache = reclaimed_summaries
            elif scope is not None:
                event_log_rows_cache = await self._load_event_log_summaries(
                    chat_id,
                    scope=scope,
                    limit=50,
                )
            else:
                event_log_rows_cache = []

        async def _load_legacy_event_log_map() -> dict[str, dict[str, Any]]:
            nonlocal event_log_rows_cache
            if event_log_rows_cache is None:
                event_log_rows_cache = await self._load_event_log_summaries(chat_id, limit=50)
            return {
                str(row.get("run_id") or "").strip(): row
                for row in event_log_rows_cache
                if str(row.get("run_id") or "").strip()
            }

        event_log_by_run = (
            {
                str(row.get("run_id") or "").strip(): row
                for row in event_log_rows_cache
                if str(row.get("run_id") or "").strip()
            }
            if event_log_rows_cache is not None
            else None
        )
        serialized, projected_run_ids = await project_history_messages(
            messages,
            chat_id=chat_key,
            sessions=self._sessions,
            agent_runs=self._agent_runs,
            agent_manager=self._agent_manager,
            active_queries=self._active_queries,
            event_log_summaries=event_log_by_run,
            event_log_loader=None if event_log_by_run is not None else _load_legacy_event_log_map,
            is_single_instance=self._is_single_instance,
        )
        anchored = _anchored_subagent_run_ids(messages) | projected_run_ids
        effective_event_log_rows = event_log_rows_cache or []

        # Collect DB-backed orphan subagent runs BEFORE entering the synchronous
        # in-memory snapshot section so no await splits seq/streaming/permissions.
        collector = (
            collect_orphans if collect_orphans is not None else self._collect_orphan_subagent_runs
        )
        orphan_runs = await collector(
            chat_id,
            messages,
            anchored=anchored,
            seen_run_ids=set(),
            event_log_summaries=effective_event_log_rows,
        )

        raw_prefs = preferences
        if raw_prefs is None and hasattr(self._sessions, "get_preferences"):
            raw_prefs = await self._sessions.get_preferences(chat_key)
        effective_queued: list[dict[str, Any]] | None = (
            list(queued_messages) if queued_messages is not None else None
        )

        # ── Atomic synchronous snapshot section (zero awaits) ───────────────────
        # Re-read live occupancy, sequence head, streaming buffers, and pending
        # permissions in one event-loop turn, and fold any main-session items
        # completed during the DB await so skipping seq <= effective_seq on the
        # live SSE tail loses zero messages and duplicates zero deltas.
        active = self._active_queries.get(chat_key) if self._active_queries is not None else None
        if active is not None:
            is_querying = True
        elif self._is_single_instance:
            # If the turn finished during the DB await above, clear is_querying
            # so a client skipping seq <= effective_seq is never stuck on querying=True.
            is_querying = False
        cur_epoch, cur_seq = (
            self._fanout.topic_cursor(chat_key) if self._fanout is not None else (None, 0)
        )
        effective_seq = snapshot_seq if snapshot_seq is not None else cur_seq
        effective_epoch = cur_epoch if effective_seq > 0 else None
        if self._fanout is not None and effective_seq > 0:
            if cur_epoch != db_start_epoch:
                gap_events = self._fanout.local_events_after(chat_key, 0)
            elif effective_seq > db_start_seq:
                gap_events = self._fanout.local_events_after(chat_key, db_start_seq)
            else:
                gap_events = []
            if gap_events:
                index_by_id = {
                    str(row.get("id")): idx for idx, row in enumerate(serialized) if row.get("id")
                }
                for ev in gap_events:
                    if ev.get("session_id") != chat_key:
                        continue
                    etype = ev.get("type")
                    payload = ev.get("payload") or {}
                    if etype == "run.state" and active is None:
                        is_querying = payload.get("state") in {
                            "accepted",
                            "running",
                            "waiting_subagents",
                        }
                    elif etype == "item.completed":
                        item = payload.get("item")
                        if isinstance(item, dict) and item.get("id"):
                            iid = str(item["id"])
                            if iid in index_by_id:
                                serialized[index_by_id[iid]] = item
                            else:
                                index_by_id[iid] = len(serialized)
                                serialized.append(item)
                    elif etype == "turn.replaced":
                        removed = set(payload.get("removed_message_ids") or [])
                        if removed:
                            serialized = [
                                row for row in serialized if str(row.get("id") or "") not in removed
                            ]
                            index_by_id = {
                                str(row.get("id")): idx
                                for idx, row in enumerate(serialized)
                                if row.get("id")
                            }
                        um = payload.get("user_message")
                        if isinstance(um, dict) and um.get("id"):
                            uid = str(um["id"])
                            if uid in index_by_id:
                                serialized[index_by_id[uid]] = um
                            else:
                                index_by_id[uid] = len(serialized)
                                serialized.append(um)
                    elif etype == "session.updated" and "queued_messages" in payload:
                        raw_q = payload.get("queued_messages")
                        if isinstance(raw_q, list):
                            effective_queued = list(raw_q)

        synced_tool_call_ids = {
            str(row.get("tool_call_id"))
            for row in serialized
            if row.get("message_type") == CoreMessageType.TOOL_RESULT.value
            and row.get("tool_call_id")
        }
        streaming_items: list[dict[str, Any]] = []
        active_runs: list[dict[str, Any]] = []
        seen_run_ids: set[str] = set()

        if active is not None:
            main_run_id = active.run_id or active.correlation_id or f"run_{chat_key[-12:]}"
            active_runs.append(
                {
                    "run_id": main_run_id,
                    "session_id": chat_key,
                    "state": (
                        "accepted"
                        if active.phase == "accepted"
                        else (
                            "waiting_subagents"
                            if active.phase == "waiting_subagents"
                            else "running"
                        )
                    ),
                    "phase": active.phase,
                    "iteration": active.iteration,
                    "tool_name": active.tool_name,
                }
            )
            seen_run_ids.add(main_run_id)
            for tool_payload in list(active.pending_tool_calls.values()):
                tcid = str(tool_payload.get("tool_call_id") or "")
                if tcid and tcid in synced_tool_call_ids:
                    continue
                item_id = str(tool_payload.get("id") or "")
                if not item_id:
                    continue
                streaming_items.append(
                    {
                        "item_id": item_id,
                        "message_type": str(tool_payload.get("message_type") or "tool_call"),
                        "display_content": str(tool_payload.get("display_content") or ""),
                        "display_style": str(tool_payload.get("display_style") or "tool_call"),
                        "tool_name": tool_payload.get("tool_name"),
                        "tool_call_id": tcid or None,
                        "data": dict(tool_payload.get("data") or {}),
                    }
                )
            if active.streaming_item_id and (active.streaming_text or active.streaming_reasoning):
                streaming_items.append(
                    {
                        "item_id": active.streaming_item_id,
                        "message_type": CoreMessageType.ASSISTANT_RESPONSE.value,
                        "text": active.streaming_text,
                        "text_done": active.streaming_text_done,
                        "reasoning": active.streaming_reasoning,
                        "reasoning_done": active.streaming_reasoning_done,
                    }
                )
            for rid, sub in list(active.subagent_live.items()):
                if not rid or rid in seen_run_ids:
                    continue
                seen_run_ids.add(rid)
                active_runs.append(
                    {
                        "run_id": rid,
                        "session_id": str(sub.get("session_id") or f"web_sub_{rid}"),
                        "state": _normalize_run_state(str(sub.get("status") or "running")),
                        "agent_id": sub.get("agent_id"),
                        "agent_name": sub.get("agent_name"),
                        "parent_run_id": sub.get("parent_run_id") or main_run_id,
                        "parent_tool_call_id": sub.get("parent_tool_call_id"),
                        "output": sub.get("output"),
                        "progress_message": sub.get("progress"),
                    }
                )

        for orphan in orphan_runs:
            oid = str(orphan.get("run_id") or "")
            if oid and oid in seen_run_ids:
                continue
            if oid:
                seen_run_ids.add(oid)
            active_runs.append(orphan)

        pending_permissions = self._permission_bridge.pending_request_payloads(
            chat_key, drain_outbound=True
        )
        qs = (
            active.query_session
            if active is not None and active.query_session is not None
            else (
                self._active_queries.session(chat_key) if self._active_queries is not None else None
            )
        )
        mounted_mcp = self._mounted_mcp_payload(qs) if qs is not None else None
        projected_prefs = project_session_preferences(raw_prefs) if raw_prefs is not None else None
        return (
            self._publisher.snapshot(
                session_id=chat_key,
                snapshot_seq=effective_seq,
                messages=serialized,
                streaming_items=streaming_items,
                active_runs=active_runs,
                pending_permissions=pending_permissions,
                has_more=page.has_more,
                oldest_index=page.oldest_index,
                total=page.total,
                querying=is_querying,
                mounted_mcp=mounted_mcp,
                preferences=projected_prefs,
                queued_messages=effective_queued,
            ),
            effective_epoch,
        )

    async def restore_history(
        self,
        chat_id: ChatSessionId,
        send: Any,
        *,
        messages: list[Any] | None = None,
        page: HistoryPage | None = None,
        on_stream_snapshot: Callable[..., None] | None = None,
        collect_orphans: Callable[..., Any] | None = None,
        reclaim_runs: Callable[..., Any] | None = None,
    ) -> None:
        """Send one atomic `stream.snapshot` to bring a subscriber up to date."""
        snapshot = await self.build_snapshot(
            chat_id,
            messages=messages,
            page=page,
            collect_orphans=collect_orphans,
            reclaim_runs=reclaim_runs,
        )
        if on_stream_snapshot is not None:
            on_stream_snapshot()
        await send(snapshot)

    async def _collect_orphan_subagent_runs(
        self,
        chat_id: ChatSessionId,
        messages: list[Any],
        *,
        anchored: set[str],
        seen_run_ids: set[str],
        event_log_summaries: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Collect unanchored sub-agent runs (live or historical) without polluting messages[]."""
        summaries: list[dict[str, Any]] = []
        seen_summary_ids: set[str] = set()
        if self._agent_runs is not None and hasattr(self._agent_runs, "list_for_parent_session"):
            with contextlib.suppress(Exception):
                db_children = await self._agent_runs.list_for_parent_session(str(chat_id), limit=50)
                for child in db_children:
                    rid = str(child.run_id or "").strip()
                    if not rid or rid in seen_summary_ids:
                        continue
                    seen_summary_ids.add(rid)
                    summaries.append(
                        {
                            "run_id": rid,
                            "agent_id": str(child.agent_id or ""),
                            "session_id": str(child.session_id or ""),
                            "parent_run_id": str(getattr(child, "parent_run_id", "") or "") or None,
                            "state": _normalize_run_state(str(child.state or "running")),
                            "output": "",
                            "created_at": child.started_at.isoformat() if child.started_at else "",
                        }
                    )
        ev_rows = (
            event_log_summaries
            if event_log_summaries is not None
            else await self._load_event_log_summaries(chat_id, limit=50)
        )
        for ev in ev_rows:
            rid = str(ev.get("run_id") or "").strip()
            if not rid or rid in seen_summary_ids:
                continue
            seen_summary_ids.add(rid)
            summaries.append(ev)

        if not summaries:
            return []

        coverage = _cancelled_delegation_coverage(messages)
        window_start = getattr(messages[0], "created_at", None) if messages else None
        out: list[dict[str, Any]] = []
        for summary in summaries:
            run_id = str(summary.get("run_id") or "")
            agent_id = str(summary.get("agent_id") or "")
            if not run_id or run_id in anchored or run_id in seen_run_ids:
                continue
            status = _normalize_run_state(str(summary.get("state") or "running"))
            run_created = _parse_iso_dt(str(summary.get("created_at") or ""))
            if run_created is not None and window_start is not None and run_created < window_start:
                continue
            if run_created is not None and _covered_by_cancelled_delegation(
                agent_id, run_created, coverage
            ):
                continue
            sub_sid = str(summary.get("session_id") or "").strip() or f"web_sub_{run_id}"
            progress = await self._latest_subagent_progress_message(run_id, session_id=sub_sid)
            output = str(summary.get("output") or "").strip()
            if not output and status in {"cancelled", "failed", "interrupted"}:
                output = _progress_text(progress)
            agent_name = (
                self._agent_manager.resolve_agent_name(agent_id)
                if self._agent_manager is not None
                and hasattr(self._agent_manager, "resolve_agent_name")
                else ""
            )
            seen_run_ids.add(run_id)
            out.append(
                {
                    "run_id": run_id,
                    "session_id": sub_sid,
                    "state": status,
                    "agent_id": agent_id or None,
                    "agent_name": agent_name or None,
                    "parent_run_id": summary.get("parent_run_id"),
                    "output": output or None,
                    "progress_message": progress,
                    "created_at": str(summary.get("created_at") or "") or None,
                }
            )
        return out

    async def _load_event_log_summaries(
        self,
        chat_id: ChatSessionId,
        *,
        scope: WorkspaceScope | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Read legacy EventLog summaries off the asyncio event loop."""
        if self._agent_manager is None:
            return []
        resolved_scope = scope
        if resolved_scope is None:
            session = await self._sessions.find_by_id(str(chat_id))
            if session is None:
                return []
            resolved_scope = await self._session_workspace_scope(session)
            if resolved_scope is None:
                return []
        from core.runtime import EventLog

        storage_root = self._agent_manager._storage_root  # noqa: SLF001
        log = EventLog(storage_root, resolved_scope, session_id=str(chat_id))
        try:
            return await asyncio.to_thread(
                log.list_run_summaries,
                limit=limit,
                session_id=str(chat_id),
            )
        except Exception:
            return []

    async def _session_workspace_scope(self, session: Any) -> WorkspaceScope | None:
        """Workspace of the session creator; project sessions need a live membership."""
        if session.project_id is None:
            return session_scope(session.user_id, str(session.id))
        if self._projects is None:
            return None
        member = await self._projects.get_member(str(session.project_id), session.user_id)
        return member.workspace_scope() if member is not None else None

    async def _reclaim_running_subagent_runs(
        self,
        chat_id: ChatSessionId,
        *,
        scope: WorkspaceScope,
        reason: str,
        send: Any | None = None,
    ) -> list[dict[str, Any]] | None:
        """Mark stuck running/pending subagent runs as interrupted/cancelled in SSOT + EventLog.

        Used when a session is idle on restore or starts a new parent query.
        Returns the post-reclaim EventLog summaries list when ``agent_manager`` is
        attached so callers can reuse it without re-scanning disk.
        """
        if self._agent_runs is not None:
            live_child_ids = (
                self._agent_manager.active_run_ids()
                if self._agent_manager is not None
                and hasattr(self._agent_manager, "active_run_ids")
                else []
            )
            reclaim_kwargs: dict[str, Any] = {
                "reason": reason,
                "exclude_run_ids": live_child_ids or (),
            }
            if not self._is_single_instance:
                reclaim_kwargs["instance_id"] = self._instance_id or None
                reclaim_kwargs["stale_after_seconds"] = self._run_stale_after_seconds
            if hasattr(self._agent_runs, "claim_running_children_interrupted"):
                try:
                    claimed = await self._agent_runs.claim_running_children_interrupted(
                        str(chat_id),
                        **reclaim_kwargs,
                    )
                    if claimed:
                        await reclaim_interrupted_runs(
                            self._agent_runs,
                            DbMessageStore(self._sessions),
                            runs=claimed,
                            reason=reason,
                            session_exists=self._session_exists,
                        )
                except Exception as exc:  # noqa: BLE001 — non-fatal pre-query reclaim
                    logger.warning(
                        "ws.query.reclaim_children_failed",
                        chat_id=str(chat_id),
                        error=str(exc),
                    )
            elif hasattr(self._agent_runs, "mark_running_children_interrupted"):
                try:
                    await self._agent_runs.mark_running_children_interrupted(
                        str(chat_id),
                        **reclaim_kwargs,
                    )
                except Exception as exc:  # noqa: BLE001 — non-fatal pre-query reclaim
                    logger.warning(
                        "ws.query.reclaim_children_failed",
                        chat_id=str(chat_id),
                        error=str(exc),
                    )
            # SSOT is agent_runs; never scan or append NAS EventLog on every query/restore.
            return None
        if self._agent_manager is None:
            return None
        from datetime import datetime

        from core.runtime import EventLog, RunEvent

        storage_root = self._agent_manager._storage_root  # noqa: SLF001
        log = EventLog(storage_root, scope, session_id=str(chat_id))
        now = datetime.now(UTC).isoformat()
        try:
            summaries = await asyncio.to_thread(
                log.list_run_summaries,
                limit=50,
                session_id=str(chat_id),
            )
        except Exception:
            return []
        for summary in summaries:
            state = str(summary.get("state") or "").lower()
            if state not in {"running", "pending", "queued"}:
                continue
            run_id = str(summary.get("run_id") or "")
            agent_id = str(summary.get("agent_id") or "")
            if not run_id:
                continue
            output = str(summary.get("output") or "").strip()
            if not output:
                progress = await self._latest_subagent_progress_message(run_id)
                output = _progress_text(progress)
            await asyncio.to_thread(
                log.append,
                RunEvent(
                    run_id=run_id,
                    event_type="cancelled",
                    payload={
                        "run_id": run_id,
                        "kind": summary.get("kind") or "subagent",
                        "agent_id": agent_id,
                        "state": "cancelled",
                        "input": "",
                        "output": output,
                        "error": reason,
                        "parent_run_id": None,
                        "created_at": now,
                        "updated_at": now,
                        "session_id": str(chat_id),
                    },
                ),
            )
            summary["state"] = "cancelled"
            if output:
                summary["output"] = output
            summary["updated_at"] = now
            if send is not None and agent_id:
                await send(
                    self._publisher.run_state(
                        session_id=f"web_sub_{run_id}",
                        root_session_id=str(chat_id),
                        run_id=run_id,
                        state="cancelled",
                        agent_id=agent_id,
                        output=output or None,
                    )
                )
        return summaries

    async def _latest_subagent_progress_message(
        self,
        run_id: str,
        *,
        session_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Latest tool/assistant row from the sub-agent session for card preview."""
        resolved_sid = (session_id or "").strip()
        if (
            not resolved_sid
            and self._agent_runs is not None
            and hasattr(self._agent_runs, "find_by_id")
        ):
            with contextlib.suppress(Exception):
                row = await self._agent_runs.find_by_id(run_id)
                if row is not None and getattr(row, "session_id", None):
                    resolved_sid = str(row.session_id).strip()
        return await latest_subagent_progress_message(
            self._sessions,
            run_id,
            session_id=resolved_sid or None,
        )


def _progress_text(progress: dict[str, Any] | None) -> str:
    """Best-effort preview text from a sub-session progress message payload."""
    if not isinstance(progress, dict):
        return ""
    content = str(progress.get("display_content") or progress.get("content") or "").strip()
    if content:
        return content
    # 工具进度不再拼中文预览：合成卡会带上 tool_name / message_type，
    # 由前端 `enums.tool.*` 渲染。
    return ""


def _parse_iso_dt(value: str) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


_NON_TERMINAL_SUBAGENT_STATES = frozenset({"running", "pending", "queued"})


def _is_non_terminal_subagent_state(value: Any) -> bool:
    return str(value or "").strip().lower() in _NON_TERMINAL_SUBAGENT_STATES


def _anchored_subagent_run_ids(messages: list[Any]) -> set[str]:
    """Run ids already finalized in parent-session delegate/call_agent/call_subagent results.

    In-turn async ``delegate`` persists a launch ``tool_result`` with ``status="running"``.
    Those non-terminal launch anchors are intentionally excluded here so history restore
    merges the terminal EventLog card onto the anchored turn instead of freezing it at
    ``running``.
    """
    anchored: set[str] = set()
    for msg in messages:
        if getattr(msg, "message_type", None) != CoreMessageType.TOOL_RESULT:
            continue
        if getattr(msg, "tool_name", None) not in {"delegate", "call_agent", "call_subagent"}:
            continue
        meta = getattr(msg, "metadata", None)
        data = meta.get("data") if isinstance(meta, dict) else None
        if isinstance(data, dict):
            top_status = data.get("status")
            run_id = data.get("run_id")
            if (
                isinstance(run_id, str)
                and run_id.strip()
                and not _is_non_terminal_subagent_state(top_status)
            ):
                anchored.add(run_id.strip())
            for item in data.get("subagent_runs") or []:
                if not isinstance(item, dict):
                    continue
                ref_id = item.get("run_id")
                ref_status = item.get("status") or top_status
                if (
                    isinstance(ref_id, str)
                    and ref_id.strip()
                    and not _is_non_terminal_subagent_state(ref_status)
                ):
                    anchored.add(ref_id.strip())
        text = str(getattr(msg, "content", "") or getattr(msg, "display_content", "") or "").strip()
        if not (text.startswith("[") or text.startswith("{")):
            continue
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            continue
        items = [parsed] if isinstance(parsed, dict) else parsed
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            run_id = item.get("run_id")
            if (
                isinstance(run_id, str)
                and run_id.strip()
                and not _is_non_terminal_subagent_state(item.get("status"))
            ):
                anchored.add(run_id.strip())
    return anchored


def _cancelled_delegation_coverage(
    messages: list[Any],
) -> list[tuple[set[str], datetime, datetime | None]]:
    """Windows where a cancelled call_* already covers agents (no run_id persisted)."""
    windows: list[tuple[set[str], datetime, datetime | None]] = []
    for i, msg in enumerate(messages):
        if getattr(msg, "message_type", None) != CoreMessageType.TOOL_RESULT:
            continue
        if getattr(msg, "tool_name", None) not in {"delegate", "call_agent", "call_subagent"}:
            continue
        if not getattr(msg, "is_error", False):
            continue
        meta = getattr(msg, "metadata", None)
        data = meta.get("data") if isinstance(meta, dict) else None
        if not isinstance(data, dict):
            data = {}
        if isinstance(data.get("run_id"), str) and data["run_id"].strip():
            continue
        content = str(getattr(msg, "content", "") or "")
        if content.strip().startswith("["):
            # Multi-run JSON already carries run_ids — handled by anchored set.
            continue
        agents = _agent_ids_from_tool_params(data.get("tool_params"))
        if not agents:
            params_raw = getattr(msg, "tool_params", None)
            if isinstance(params_raw, str) and params_raw.strip():
                try:
                    agents = _agent_ids_from_tool_params(json.loads(params_raw))
                except json.JSONDecodeError:
                    agents = set()
        if not agents:
            agents = _agent_ids_from_delegation_meta(data)
        if not agents:
            continue
        start = getattr(msg, "created_at", None)
        if not isinstance(start, datetime):
            continue
        end: datetime | None = None
        for later in messages[i + 1 :]:
            if getattr(later, "message_type", None) == CoreMessageType.USER_INPUT:
                created = getattr(later, "created_at", None)
                if isinstance(created, datetime):
                    end = created
                break
        windows.append((agents, start, end))
    return windows


def _agent_ids_from_delegation_meta(data: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    aid = str(data.get("agent_id") or "").strip()
    if aid:
        out.add(aid)
    refs = data.get("subagent_runs")
    if not isinstance(refs, list):
        return out
    for item in refs:
        if not isinstance(item, dict):
            continue
        ref_id = str(item.get("agent_id") or "").strip()
        if ref_id:
            out.add(ref_id)
    return out


def _agent_ids_from_tool_params(tool_params: Any) -> set[str]:
    if not isinstance(tool_params, dict):
        return set()
    out: set[str] = set()
    tasks = tool_params.get("tasks")
    if isinstance(tasks, list):
        for item in tasks:
            if isinstance(item, dict):
                aid = str(item.get("agent_id") or "").strip()
                if aid:
                    out.add(aid)
    aid = str(tool_params.get("agent_id") or "").strip()
    if aid:
        out.add(aid)
    return out


def _covered_by_cancelled_delegation(
    agent_id: str,
    run_created: datetime,
    windows: list[tuple[set[str], datetime, datetime | None]],
) -> bool:
    if not agent_id:
        return False
    for agents, start, end in windows:
        if agent_id not in agents:
            continue
        if run_created < start:
            continue
        if end is not None and run_created > end:
            continue
        return True
    return False


def _normalize_run_state(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s == "accepted":
        return "accepted"
    if s in {"running", "pending", "queued", "start"}:
        return "running"
    if s == "waiting_subagents":
        return "waiting_subagents"
    if s in {"done", "succeeded", "completed"}:
        return "done"
    if s in {"cancelled", "canceled"}:
        return "cancelled"
    if s == "interrupted":
        return "interrupted"
    if s in {"failed", "error", "timed_out", "timeout"}:
        return "failed"
    return "running"


SessionSnapshotMixin = SessionSnapshotBuilder
