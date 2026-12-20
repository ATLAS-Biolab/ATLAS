"""Batch coalescing, barrier stall handling, and wake delivery for ``JobSupervisor`` (RT-3.2)."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from core.hpc.jobs import HpcJobRecord
from core.jobs.callback import format_batch_wake_summary, format_wake_budget_handoff
from core.llm.personal import PERSONAL_PREFIX
from core.messages.models import JOB_CALLBACK_SOURCE, DisplayMessage, MessageType, UnifiedMessage
from core.providers.hpc import JobState
from core.runtime.activity import session_has_pending_interactive_card
from core.runtime.job_supervisor.helpers import (
    _ADAPTIVE_COALESCE_AFTER_WAKES,
    _BARRIER_FAIL_FAST_THRESHOLD,
    _RECENT_CALLBACK_SCAN_LIMIT,
    _format_delivered_wake_content,
    _format_item_notice,
    _record_to_pending_item,
)
from core.session.ids import as_chat_session_id
from core.tools.base import CancelSignal
from core.tools.paths import WorkspaceScope, conversation_scope

if TYPE_CHECKING:
    from core.orchestration.query_session import QuerySession

logger = logging.getLogger(__name__)


class JobDeliveryMixin:
    """Partitions barrier/each pending job items and wakes idle sessions cleanly."""

    async def on_query_finished(self, session_id: str) -> None:
        """After a query unbinds: deliver collected-but-unreported notices if idle."""
        if self._closed:
            return
        await self._try_deliver_session(session_id)

    async def deliver_deferred_for_user_query(
        self,
        session_id: str,
        query_session: QuerySession,
    ) -> None:
        """User is about to speak: fold collected notices (incl. partial barrier) into history."""
        self._cancel_coalesce_timer(session_id)
        self._cancel_stall_timer(session_id)
        async with self._session_delivery_guard(session_id):
            scope, pending, retired_ids = await self._load_pending_items(session_id)
            if scope is not None and retired_ids:
                self._job_index.mark_reported_many(scope, retired_ids)
            orphans = self._orphan_pending.pop(session_id, [])
            combined = [*pending, *orphans]
            if not combined:
                return
            ready, _held_barrier, ff_batches = self._partition_deliverable_pending(
                scope, combined, flush_stragglers=True
            )
            if not ready:
                return
            sibling_open = self._job_index.count_open(scope) if scope is not None else 0
            stragglers = self._open_stragglers(scope, ready)
            persisted_ids, _delivered = await self._persist_pending(
                session_id,
                ready,
                query_session=query_session,
                sibling_open=sibling_open,
                stragglers=stragglers,
                final_wake=False,
            )
            if scope is not None and persisted_ids:
                self._job_index.mark_reported_many(scope, persisted_ids)
            for bid in ff_batches:
                self._fail_fast_fired.add(bid)

    def _partition_deliverable_pending(
        self,
        scope: WorkspaceScope | None,
        pending: list[dict[str, Any]],
        *,
        flush_stragglers: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str]]:
        """Split *pending* into ``(ready_to_deliver, held_at_barrier, fail_fast_batch_ids)``.

        * ``wake_policy == "each"`` (or no ``batch_id``): always ready.
        * ``wake_policy == "barrier"`` with ``batch_id``: held until all siblings in
          the batch finish collecting (``batch_open == 0``), triggered once early via
          fail-fast, OR flushed as ``_partial_progress`` when *flush_stragglers* is set.
        """
        ready: list[dict[str, Any]] = []
        held: list[dict[str, Any]] = []
        fail_fast_batches: set[str] = set()
        barrier_groups: dict[str, list[dict[str, Any]]] = {}
        for item in pending:
            bid = str(item.get("batch_id") or "").strip()
            policy = str(item.get("wake_policy") or "each").strip().lower()
            if policy == "barrier" and bid:
                barrier_groups.setdefault(bid, []).append(item)
            else:
                ready.append(item)
        if not barrier_groups:
            return ready, held, fail_fast_batches

        all_records = self._job_index.list(scope) if scope is not None else []
        for bid, items in barrier_groups.items():
            siblings = [rec for rec in all_records if rec.batch_id == bid]
            batch_open = sum(1 for rec in siblings if not rec.collected and not rec.reported)
            if batch_open == 0:
                ready.extend(items)
                continue
            failed_count = sum(
                1
                for rec in siblings
                if rec.collected and rec.state in {JobState.FAILED.value, JobState.TIMEOUT.value}
            )
            succeeded_count = sum(
                1 for rec in siblings if rec.collected and rec.state == JobState.COMPLETED.value
            )
            already_reported_failure = any(
                rec.reported and rec.state in {JobState.FAILED.value, JobState.TIMEOUT.value}
                for rec in siblings
            )
            if (
                succeeded_count == 0
                and failed_count >= _BARRIER_FAIL_FAST_THRESHOLD
                and bid not in self._fail_fast_fired
                and not already_reported_failure
            ):
                fail_fast_batches.add(bid)
                for item in items:
                    ready.append({**item, "_fail_fast": True})
            elif flush_stragglers:
                for item in items:
                    ready.append({**item, "_partial_progress": True})
            else:
                held.extend(items)
        return ready, held, fail_fast_batches

    def _open_stragglers(
        self,
        scope: WorkspaceScope | None,
        delivered: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """List still-open sibling jobs when flushing partial progress / fail-fast."""
        if scope is None:
            return []
        relevant_batches = {
            str(it.get("batch_id") or "").strip()
            for it in delivered
            if (it.get("_partial_progress") or it.get("_fail_fast"))
            and str(it.get("batch_id") or "").strip()
        }
        want_non_barrier = any(
            bool(it.get("_partial_progress")) and not str(it.get("batch_id") or "").strip()
            for it in delivered
        )
        if not relevant_batches and not want_non_barrier:
            return []
        out: list[dict[str, Any]] = []
        for rec in self._job_index.list(scope):
            if rec.collected or rec.reported:
                continue
            if (
                rec.batch_id
                and rec.batch_id in relevant_batches
                or (want_non_barrier and not (rec.wake_policy == "barrier" and bool(rec.batch_id)))
            ):
                out.append(
                    {
                        "job_id": rec.job_id,
                        "job_name": rec.job_name,
                        "state": rec.state,
                    }
                )
        return out

    def _count_non_barrier_open(self, scope: WorkspaceScope | None) -> int:
        if scope is None:
            return 0
        return sum(
            1
            for rec in self._job_index.list(scope)
            if not rec.collected
            and not rec.reported
            and not (rec.wake_policy == "barrier" and bool(rec.batch_id))
        )

    async def _load_pending_items(
        self, session_id: str
    ) -> tuple[WorkspaceScope | None, list[dict[str, Any]], set[str]]:
        scope = await self._resolve_session_scope(session_id)
        if scope is None:
            return None, [], set()
        records = self._job_index.list_pending_delivery(scope)
        active_items: list[dict[str, Any]] = []
        retired_ids: set[str] = set()
        for rec in records:
            if await self._origin_retired(session_id, rec):
                retired_ids.add(rec.job_id)
                continue
            active_items.append(_record_to_pending_item(rec))
        return scope, active_items, retired_ids

    async def _is_awaiting_user_input(self, session_id: str) -> bool:
        return await session_has_pending_interactive_card(self._sessions, session_id)

    async def _wakes_since_user(self, session_id: str) -> int:
        if self._agent_runs is not None:
            try:
                runs = await self._agent_runs.list_for_session(
                    session_id,
                    limit=max(self._max_total_wakes + 5, 30),
                )
                count = 0
                for run in runs:
                    if getattr(run, "kind", "query") != "query":
                        continue
                    if run.trigger_source == "job_wake":
                        count += 1
                    else:
                        break
                return max(count, self._wakes.get(session_id, 0))
            except Exception:  # noqa: BLE001 — fall back to in-memory counter
                pass
        return self._wakes.get(session_id, 0)

    def _drop_revoked_session(
        self, session_id: str, *, occupancy_id: str | None = None
    ) -> dict[str, Any]:
        if occupancy_id is not None:
            self._active.clear(session_id, occupancy_id=occupancy_id)
        self._orphan_pending.pop(session_id, None)
        self._session_scopes.pop(session_id, None)
        self._cancel_coalesce_timer(session_id)
        self._cancel_stall_timer(session_id)
        return {"ok": True, "woken": False, "revoked": True}

    async def _try_deliver_session(
        self,
        session_id: str,
        *,
        flush_now: bool = False,
        flush_stragglers: bool = False,
    ) -> dict[str, Any]:
        """Single delivery funnel: occupancy -> HITL -> coalescing -> budget -> persist -> wake."""
        if self._closed:
            return {"ok": True, "woken": False, "closed": True}
        async with self._session_delivery_guard(session_id):
            if self._closed:
                return {"ok": True, "woken": False, "closed": True}
            if (
                self._active.is_running(session_id)
                or self._active.review_holder(session_id) is not None
                or (self._defer_wake is not None and self._defer_wake(session_id))
            ):
                return {"ok": True, "woken": False, "busy": True}
            if await self._is_project_access_revoked(session_id):
                return self._drop_revoked_session(session_id)
            scope, disk_pending, retired_ids = await self._load_pending_items(session_id)
            if scope is not None and retired_ids:
                self._job_index.mark_reported_many(scope, retired_ids)
            orphans = list(self._orphan_pending.get(session_id) or [])
            all_pending = [*disk_pending, *orphans]
            if all_pending and await self._is_project_access_revoked(
                session_id, scope, items=all_pending
            ):
                return self._drop_revoked_session(session_id)
            if not all_pending:
                self._cancel_coalesce_timer(session_id)
                self._cancel_stall_timer(session_id)
                return {"ok": True, "woken": False}
            ready_pending, held_barrier, fail_fast_batches = self._partition_deliverable_pending(
                scope, all_pending, flush_stragglers=flush_stragglers
            )
            if not ready_pending:
                self._cancel_coalesce_timer(session_id)
                if held_barrier:
                    self._schedule_stall_flush(session_id, held_barrier)
                    return {"ok": True, "woken": False, "barrier_waiting": True}
                self._cancel_stall_timer(session_id)
                return {"ok": True, "woken": False}
            if await self._is_awaiting_user_input(session_id):
                self._cancel_coalesce_timer(session_id)
                return {"ok": True, "woken": False, "awaiting_user_input": True}

            max_depth = max((int(item.get("wake_depth") or 0) for item in ready_pending), default=0)
            next_wake_depth = max_depth + 1
            wakes_since_user = await self._wakes_since_user(session_id)
            over_depth = self._max_chain_depth > 0 and max_depth >= self._max_chain_depth
            over_total = self._max_total_wakes > 0 and wakes_since_user >= self._max_total_wakes

            has_each_ready = any(
                str(item.get("wake_policy") or "each") != "barrier" or not item.get("batch_id")
                for item in ready_pending
            )
            remaining_each_open = self._count_non_barrier_open(scope)

            # Zero-miss Final-Drain-Barrier: when we are on the LAST automatic wake slot
            # (max_total_wakes - 1) and horizontal fan-out jobs are still running, hold
            # this final slot until remaining_each_open == 0 (or stall timeout fires) so
            # jobs #20..#N are delivered together instead of stalling forever on 1 straggler.
            drain_barrier_active = (
                has_each_ready
                and not fail_fast_batches
                and not over_depth
                and self._max_total_wakes > 1
                and wakes_since_user == self._max_total_wakes - 1
                and remaining_each_open > 0
            )
            if drain_barrier_active and not flush_stragglers:
                self._cancel_coalesce_timer(session_id)
                self._schedule_stall_flush(session_id, ready_pending)
                return {"ok": True, "woken": False, "drain_barrier": True}

            if (
                has_each_ready
                and not fail_fast_batches
                and not drain_barrier_active
                and self._coalesce_seconds > 0
                and not flush_now
                and remaining_each_open > 0
            ):
                loop = asyncio.get_running_loop()
                now = loop.time()
                first_seen = self._coalesce_first_seen.setdefault(session_id, now)
                # Adaptive throttling: after several wakes in one turn, widen the batch window
                # so staggered fan-out jobs compress cleanly into fewer LLM turns.
                effective_window = (
                    min(self._coalesce_seconds * 3.0, max(self._max_coalesce_seconds, 15.0))
                    if wakes_since_user >= _ADAPTIVE_COALESCE_AFTER_WAKES
                    else self._coalesce_seconds
                )
                effective_ceiling = max(self._max_coalesce_seconds, effective_window)
                remaining_ceiling = max(0.0, effective_ceiling - (now - first_seen))
                delay = min(effective_window, remaining_ceiling)
                if delay > 0.01:
                    self._schedule_coalesce_flush(session_id, delay)
                    return {"ok": True, "woken": False, "coalescing": True}
            self._cancel_coalesce_timer(session_id)
            self._cancel_stall_timer(session_id)

            if over_depth or over_total:
                self._orphan_pending.pop(session_id, None)
                await self._emit_budget_handoff(session_id, scope, ready_pending)
                return {"ok": True, "woken": False, "budget_exhausted": True}

            is_final_wake = (
                self._max_chain_depth > 0 and next_wake_depth >= self._max_chain_depth
            ) or (self._max_total_wakes > 0 and wakes_since_user + 1 >= self._max_total_wakes)
            occupied = self._active.claim(
                session_id,
                cancel_signal=CancelSignal(),
                query_session=self.turns.live_query_session(session_id),
            )
            occupancy_id = occupied.occupancy_id
            # Yield once so concurrent handle_completed coroutines finish writing
            # collected=True, reported=False before we snapshot, then persist and
            # flip reported=True atomically INSIDE _session_delivery_guard.
            try:
                await asyncio.sleep(0)
                if self._closed:
                    self._active.clear(session_id, occupancy_id=occupancy_id)
                    return {"ok": True, "woken": False, "closed": True}
                if not self._active.holds(session_id, occupancy_id):
                    return {"ok": True, "woken": False, "stolen": True}
                scope, disk_pending, extra_retired = await self._load_pending_items(session_id)
                if scope is not None and extra_retired:
                    self._job_index.mark_reported_many(scope, extra_retired)
                orphans = self._orphan_pending.pop(session_id, [])
                ready_now, _held_now, ff_now = self._partition_deliverable_pending(
                    scope, [*disk_pending, *orphans], flush_stragglers=flush_stragglers
                )
                if not ready_now:
                    self._active.clear(session_id, occupancy_id=occupancy_id)
                    return {"ok": True, "woken": False}
                if await self._is_project_access_revoked(session_id, scope, items=ready_now):
                    return self._drop_revoked_session(session_id, occupancy_id=occupancy_id)
                if flush_stragglers and drain_barrier_active:
                    ready_now = [
                        {**it, "_partial_progress": True} if not it.get("_fail_fast") else it
                        for it in ready_now
                    ]
                sibling_open = self._job_index.count_open(scope) if scope is not None else 0
                stragglers = self._open_stragglers(scope, ready_now)
                handled_ids, delivered = await self._persist_pending(
                    session_id,
                    ready_now,
                    sibling_open=sibling_open,
                    stragglers=stragglers,
                    final_wake=is_final_wake,
                )
                if (
                    not handled_ids
                    and not delivered
                    and await self._is_project_access_revoked(session_id, scope, items=ready_now)
                ):
                    return self._drop_revoked_session(session_id, occupancy_id=occupancy_id)
                if scope is not None and handled_ids:
                    self._job_index.mark_reported_many(scope, handled_ids)
                for bid in ff_now:
                    self._fail_fast_fired.add(bid)
                while handled_ids or delivered:
                    if not self._active.holds(session_id, occupancy_id):
                        break
                    extra_scope, extra_disk, loop_retired = await self._load_pending_items(
                        session_id
                    )
                    if extra_scope is not None and loop_retired:
                        self._job_index.mark_reported_many(extra_scope, loop_retired)
                    extra_orphans = self._orphan_pending.pop(session_id, [])
                    extra_ready, _extra_held, extra_ff = self._partition_deliverable_pending(
                        extra_scope,
                        [*extra_disk, *extra_orphans],
                        flush_stragglers=flush_stragglers,
                    )
                    if not extra_ready:
                        break
                    if await self._is_project_access_revoked(
                        session_id, extra_scope, items=extra_ready
                    ):
                        return self._drop_revoked_session(session_id, occupancy_id=occupancy_id)
                    extra_sibling = (
                        self._job_index.count_open(extra_scope) if extra_scope is not None else 0
                    )
                    extra_stragglers = self._open_stragglers(extra_scope, extra_ready)
                    extra_handled, extra_delivered = await self._persist_pending(
                        session_id,
                        extra_ready,
                        sibling_open=extra_sibling,
                        stragglers=extra_stragglers,
                        final_wake=is_final_wake,
                    )
                    if not extra_handled and not extra_delivered:
                        if await self._is_project_access_revoked(
                            session_id, extra_scope, items=extra_ready
                        ):
                            return self._drop_revoked_session(session_id, occupancy_id=occupancy_id)
                        break
                    if extra_scope is not None and extra_handled:
                        self._job_index.mark_reported_many(extra_scope, extra_handled)
                    for bid in extra_ff:
                        self._fail_fast_fired.add(bid)
                    delivered.extend(extra_delivered)
                    sibling_open = extra_sibling
                    if extra_stragglers:
                        stragglers = extra_stragglers
            except Exception:
                self._active.clear(session_id, occupancy_id=occupancy_id)
                raise
            if not delivered:
                self._active.clear(session_id, occupancy_id=occupancy_id)
                return {"ok": True, "woken": False}

        return await self._deliver_and_wake(
            session_id,
            delivered=delivered,
            sibling_open=sibling_open,
            stragglers=stragglers,
            occupancy_id=occupancy_id,
            next_wake_depth=next_wake_depth,
            wakes_since_user=wakes_since_user,
            is_final_wake=is_final_wake,
        )

    async def _emit_budget_handoff(
        self,
        session_id: str,
        scope: WorkspaceScope | None,
        pending: list[dict[str, Any]],
    ) -> None:
        """Persist callbacks + deterministic assistant handoff so hitting budget is never silent."""
        sibling_open = self._job_index.count_open(scope) if scope is not None else 0
        persisted_ids, delivered = await self._persist_pending(
            session_id,
            pending,
            sibling_open=sibling_open,
            final_wake=True,
        )
        if scope is not None and persisted_ids:
            self._job_index.mark_reported_many(scope, persisted_ids)
        if not delivered:
            return
        handoff_text = format_wake_budget_handoff(jobs=delivered)
        index = await self._store.next_index(session_id)
        handoff = UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content=handoff_text,
            display_content=handoff_text,
            metadata={"source": "job_wake_budget_handoff"},
            message_index=index,
        )
        await self._store.append(handoff)
        live = self.turns.live_query_session(session_id)
        if live is not None:
            live.ingest_external_message(handoff)
        await self._fanout.publish(
            session_id,
            self._publisher.full_message(DisplayMessage.from_unified(handoff)).model_dump(
                mode="json"
            ),
        )

    async def _deliver_and_wake(
        self,
        session_id: str,
        *,
        delivered: list[dict[str, Any]],
        sibling_open: int,
        stragglers: list[dict[str, Any]] | None = None,
        occupancy_id: str,
        next_wake_depth: int,
        wakes_since_user: int,
        is_final_wake: bool,
    ) -> dict[str, Any]:
        if not self._active.holds(session_id, occupancy_id):
            return {"ok": True, "woken": False, "stolen": True}
        try:
            session = await self._sessions.find_by_id(session_id)
            if not self._active.holds(session_id, occupancy_id):
                return {"ok": True, "woken": False, "stolen": True}
            origin = await self._personal_origin(session_id, delivered)
            if not self._active.holds(session_id, occupancy_id):
                return {"ok": True, "woken": False, "stolen": True}
            user_id = session.user_id if session is not None else "user"
            project_id = session.project_id if session is not None else None
            if await self._is_project_access_revoked(session_id, session=session, items=delivered):
                return self._drop_revoked_session(session_id, occupancy_id=occupancy_id)
            if origin is not None:
                actor, selection = origin
                has_project_access = (
                    await self._can_access_project(project_id, actor)
                    if project_id and actor and self._can_access_project is not None
                    else True
                )
                if (
                    not actor
                    or session is None
                    or (not project_id and actor != user_id)
                    or not has_project_access
                ):
                    self._active.clear(session_id, occupancy_id=occupancy_id)
                    return {"ok": True, "woken": False}
                user_id = actor
            live = self.turns.live_query_session(session_id) if origin is None else None
            query_session = await self.turns.load_query_session(
                session_id,
                session_kind=getattr(session, "kind", "chat") if session is not None else "chat",
                occupancy_id=occupancy_id,
                user_id=user_id if session is not None else None,
                use_live=origin is None,
            )
            if not self._active.holds(session_id, occupancy_id):
                return {"ok": True, "woken": False, "stolen": True}
            wake_model_override: str
            if origin is not None:
                wake_model_override = selection
            else:
                prefs = (
                    await self._sessions.get_preferences(session_id)
                    if hasattr(self._sessions, "get_preferences")
                    else {}
                )
                if not self._active.holds(session_id, occupancy_id):
                    return {"ok": True, "woken": False, "stolen": True}
                pinned = str((prefs or {}).get("model_override") or "").strip()
                live_sel = str((live.effective_model_selection if live else "") or "").strip()
                # 平台任务续跑绝不继承用户全局或会话中途切换的 personal:* BYOK 凭据。
                if pinned and not pinned.startswith(PERSONAL_PREFIX):
                    wake_model_override = pinned
                elif not pinned and live_sel and not live_sel.startswith(PERSONAL_PREFIX):
                    wake_model_override = live_sel
                else:
                    wake_model_override = "auto"
        except Exception:
            self._active.clear(session_id, occupancy_id=occupancy_id)
            raise
        self._wakes[session_id] = wakes_since_user + 1
        wake_content = _format_delivered_wake_content(
            delivered,
            sibling_open=sibling_open,
            stragglers=stragglers,
            final_wake=is_final_wake,
        )
        started = self.turns.start(
            session_id=session_id,
            user_id=user_id,
            project_id=project_id,
            query_session=query_session,
            occupancy_id=occupancy_id,
            content=wake_content,
            persist_user_message=False,
            extra_ports={"job_wake_depth": next_wake_depth},
            strip_personal_defaults=origin is None,
            query_model_override=wake_model_override,
        )
        if not started:
            return {"ok": True, "woken": False, "stolen": True}
        return {"ok": True, "woken": True}

    async def _personal_origin(
        self, session_id: str, pending: list[dict[str, Any]]
    ) -> tuple[str, str] | None:
        if self._claim_personal_job is None:
            return None
        origins = {
            await self._claim_personal_job(session_id, str(item["job_id"]))
            for item in pending
            if not await self._item_origin_retired(session_id, item)
        }
        if origins and origins != {None}:
            if len(origins) == 1:
                return origins.pop()
            return "", ""
        return None

    async def _item_origin_retired(self, session_id: str, item: dict[str, Any]) -> bool:
        job_id = str(item.get("job_id") or "")
        user_id = str(item.get("user_id") or "")
        record = None
        if job_id and user_id and session_id:
            record = self._job_index.get(
                conversation_scope(user_id=user_id, session_id=session_id),
                job_id,
            )
        if record is None and str(item.get("origin_message_id") or ""):
            record = HpcJobRecord(
                job_id=job_id or "deferred",
                service="sandbox",
                job_name=job_id or "deferred",
                state=str(item.get("state") or ""),
                submitted_at="",
                updated_at="",
                origin_message_id=str(item["origin_message_id"]),
                origin_generation=int(item.get("origin_generation") or 0),
            )
        return await self._origin_retired(session_id, record)

    async def _recent_persisted_job_ids(self, session_id: str) -> set[str]:
        """Crash idempotency: job_ids already written to messages avoid duplicate inserts."""
        get_messages = getattr(self._sessions, "get_messages", None)
        if not callable(get_messages):
            return set()
        try:
            recent = await get_messages(
                as_chat_session_id(session_id),
                limit=_RECENT_CALLBACK_SCAN_LIMIT,
            )
        except Exception:  # noqa: BLE001
            return set()
        seen: set[str] = set()
        for msg in recent:
            if msg.metadata.get("source") == JOB_CALLBACK_SOURCE:
                jid = str(msg.metadata.get("job_id") or "").strip()
                if jid:
                    seen.add(jid)
                raw_ids = msg.metadata.get("job_ids")
                if isinstance(raw_ids, list):
                    for extra in raw_ids:
                        extra_id = str(extra or "").strip()
                        if extra_id:
                            seen.add(extra_id)
        return seen

    async def _persist_pending(
        self,
        session_id: str,
        pending: list[dict[str, Any]],
        *,
        query_session: QuerySession | None = None,
        sibling_open: int = 0,
        stragglers: list[dict[str, Any]] | None = None,
        final_wake: bool = False,
    ) -> tuple[set[str], list[dict[str, Any]]]:
        """Persist new job callbacks and return ``(handled_ids, newly_delivered_items)``."""
        if await self._is_project_access_revoked(session_id, items=pending):
            return set(), []
        live = query_session or self.turns.live_query_session(session_id)
        already_persisted = await self._recent_persisted_job_ids(session_id)
        handled_ids: set[str] = set()
        delivered_items: list[dict[str, Any]] = []
        fresh_items: list[dict[str, Any]] = []
        for item in pending:
            job_id = str(item.get("job_id") or "")
            if await self._item_origin_retired(session_id, item):
                if job_id:
                    handled_ids.add(job_id)
                continue
            if job_id and job_id in already_persisted:
                handled_ids.add(job_id)
                continue
            fresh_items.append(item)

        barrier_groups: dict[str, list[dict[str, Any]]] = {}
        individual_items: list[dict[str, Any]] = []
        for item in fresh_items:
            bid = str(item.get("batch_id") or "").strip()
            if bid and str(item.get("wake_policy") or "") == "barrier":
                barrier_groups.setdefault(bid, []).append(item)
            else:
                individual_items.append(item)

        for bid, group in barrier_groups.items():
            group_ids = [str(it.get("job_id") or "") for it in group if str(it.get("job_id") or "")]
            any_fail_fast = any(bool(it.get("_fail_fast")) for it in group)
            any_partial = any(bool(it.get("_partial_progress")) for it in group)
            notice = format_batch_wake_summary(
                jobs=group,
                batch_id=bid,
                sibling_open=sibling_open,
                fail_fast=any_fail_fast,
                partial_progress=any_partial,
                stragglers=stragglers if (any_partial or any_fail_fast) else None,
                final_wake=final_wake,
            )
            states = {str(it.get("state") or "unknown") for it in group}
            agg_state = next(iter(states)) if len(states) == 1 else "mixed"
            unified = await self._persist_notice(
                session_id,
                notice,
                job_id=group_ids[0] if group_ids else bid,
                state=agg_state,
                kind=str(group[0].get("kind") or "hpc"),
                extra_metadata={"batch_id": bid, "job_ids": group_ids},
            )
            for jid in group_ids:
                already_persisted.add(jid)
                handled_ids.add(jid)
            delivered_items.extend(group)
            if live is not None:
                live.ingest_external_message(unified)
            await self._fanout.publish(
                session_id,
                self._publisher.full_message(DisplayMessage.from_unified(unified)).model_dump(
                    mode="json"
                ),
            )

        for item in individual_items:
            job_id = str(item.get("job_id") or "")
            notice = _format_item_notice(
                item,
                sibling_open=sibling_open,
                final_wake=final_wake,
            )
            unified = await self._persist_notice(
                session_id,
                notice,
                job_id=job_id,
                state=str(item["state"]),
                kind=str(item["kind"]),
            )
            if job_id:
                already_persisted.add(job_id)
                handled_ids.add(job_id)
            delivered_items.append(item)
            if live is not None:
                live.ingest_external_message(unified)
            # Silent turn boundary: empty display_content, frontend skips the body.
            await self._fanout.publish(
                session_id,
                self._publisher.full_message(DisplayMessage.from_unified(unified)).model_dump(
                    mode="json"
                ),
            )
        return handled_ids, delivered_items

    async def _persist_notice(
        self,
        session_id: str,
        notice: str,
        *,
        job_id: str,
        state: str,
        kind: str,
        extra_metadata: dict[str, Any] | None = None,
    ) -> UnifiedMessage:
        index = await self._store.next_index(session_id)
        meta: dict[str, Any] = {
            "source": JOB_CALLBACK_SOURCE,
            "job_id": job_id,
            "state": state,
            "kind": kind,
        }
        if extra_metadata:
            meta.update(extra_metadata)
        message = UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.SYSTEM,
            content=notice,
            display_content="",
            metadata=meta,
            message_index=index,
        )
        await self._store.append(message)
        return message
