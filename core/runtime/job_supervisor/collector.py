"""Artifact collection, quota rescan, and completion intake for ``JobSupervisor`` (RT-3.2)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.distributed.coordinator import DistributedLockError
from core.hpc.apps import resolve_hpc_app_catalog
from core.hpc.jobs import HpcJobRecord
from core.orchestration.turn_replace import callback_matches_origin
from core.providers.hpc import JobHandle
from core.runtime.job_supervisor.helpers import (
    _COLLECT_UNREACHABLE,
    _MAX_CACHED_SCOPES,
    _REDIS_LOCK_WAIT_S,
    _TERMINAL_STATES,
    _collect_should_retry,
    _earliest_item_age_seconds,
    _payload_user_id,
    _sandbox_job_touches_data,
    _scope_from_payload,
)
from core.session.ids import as_chat_session_id
from core.tools.paths import WorkspaceScope, conversation_scope, is_data_virtual_path, user_scope

logger = logging.getLogger(__name__)
_UNSET = object()


def _collect_member_scopes(
    *scopes: WorkspaceScope | None,
    record: Any = None,
    payload: dict[str, Any] | None = None,
    items: list[dict[str, Any]] | None = None,
) -> list[WorkspaceScope]:
    """Extract unique ``member`` workspace scopes from pointer scopes, records, or payloads."""
    found: dict[str, WorkspaceScope] = {}

    def _add(kind: object, ident: object) -> None:
        if kind == "member" and isinstance(ident, str) and "/" in ident and ident not in found:
            found[ident] = WorkspaceScope(kind="member", id=ident)

    for sc in scopes:
        if sc is not None:
            _add(sc.kind, sc.id)
    if record is not None:
        _add(getattr(record, "workspace_kind", ""), getattr(record, "workspace_id", ""))
    if isinstance(payload, dict):
        ws = payload.get("workspace")
        if isinstance(ws, dict):
            _add(ws.get("kind"), ws.get("id"))
        _add(payload.get("workspace_kind"), payload.get("workspace_id"))
    for item in items or ():
        if isinstance(item, dict):
            _add(item.get("workspace_kind"), item.get("workspace_id"))
    return list(found.values())


class JobCollectorMixin:
    """Collects completed job outputs and validates completion callbacks."""

    async def _is_project_access_revoked(
        self,
        session_id: str,
        scope: WorkspaceScope | None = None,
        *,
        session: Any = _UNSET,
        record: Any = None,
        payload: dict[str, Any] | None = None,
        items: list[dict[str, Any]] | None = None,
    ) -> bool:
        """True when the job belongs to a project the user can no longer access."""
        checker = getattr(self, "_can_access_project", None)
        if checker is None:
            return False
        cached = self._session_scopes.get(session_id) if session_id else None
        for member_sc in _collect_member_scopes(
            scope, cached, record=record, payload=payload, items=items
        ):
            project_id, user_id = member_sc.id.split("/", 1)
            if not await checker(project_id, user_id):
                return True
        if not session_id:
            return False
        if session is _UNSET:
            session = await self._sessions.find_by_id(session_id)
        if session is not None and session.project_id:
            return not await checker(session.project_id, session.user_id)
        return False

    async def _reap_member_scopes(self, scopes: list[WorkspaceScope]) -> None:
        reaper = getattr(self, "_member_reaper", None)
        if reaper is None:
            return
        for member_sc in scopes:
            try:
                await reaper(member_sc)
            except Exception:
                logger.warning("job_supervisor.reap_member_failed scope=%s", member_sc.id)

    def _cache_session_scope(self, session_id: str, scope: WorkspaceScope) -> None:
        if not session_id:
            return
        if (
            session_id not in self._session_scopes
            and len(self._session_scopes) >= _MAX_CACHED_SCOPES
        ):
            self._session_scopes.pop(next(iter(self._session_scopes)), None)
        self._session_scopes[session_id] = scope

    @contextlib.asynccontextmanager
    async def _acquire_session_lock(self, session_id: str):
        """Ref-counted per-session lock so slow DB I/O on one session never stalls others."""
        key = session_id or "_"
        lock, waiters = self._session_locks.get(key, (asyncio.Lock(), 0))
        self._session_locks[key] = (lock, waiters + 1)
        try:
            async with lock:
                yield
        finally:
            cur = self._session_locks.get(key)
            if cur is not None:
                cur_lock, cur_waiters = cur
                if cur_waiters <= 1:
                    self._session_locks.pop(key, None)
                else:
                    self._session_locks[key] = (cur_lock, cur_waiters - 1)

    @contextlib.asynccontextmanager
    async def _acquire_collect_lock(self, job_id: str):
        """Serialize in-process artifact collect per job_id so two tasks never corrupt `.part`."""
        key = job_id or "_"
        lock, waiters = self._collect_locks.get(key, (asyncio.Lock(), 0))
        self._collect_locks[key] = (lock, waiters + 1)
        try:
            async with lock:
                yield
        finally:
            cur = self._collect_locks.get(key)
            if cur is not None:
                cur_lock, cur_waiters = cur
                if cur_waiters <= 1:
                    self._collect_locks.pop(key, None)
                else:
                    self._collect_locks[key] = (cur_lock, cur_waiters - 1)

    async def drop_deferred_jobs(self, session_id: str, job_ids: set[str]) -> None:
        if not job_ids:
            return
        async with self._session_delivery_guard(session_id):
            scope = await self._resolve_session_scope(session_id)
            if scope is not None:
                self._job_index.mark_reported_many(scope, job_ids)
            pending = self._orphan_pending.get(session_id)
            if pending:
                remaining = [
                    item for item in pending if str(item.get("job_id") or "") not in job_ids
                ]
                if remaining:
                    self._orphan_pending[session_id] = remaining
                else:
                    self._orphan_pending.pop(session_id, None)

    def _cancel_coalesce_timer(self, session_id: str) -> None:
        timer = self._coalesce_tasks.pop(session_id, None)
        if timer is not None and not timer.done():
            timer.cancel()
        self._coalesce_first_seen.pop(session_id, None)

    def _schedule_coalesce_flush(self, session_id: str, delay: float) -> None:
        prev = self._coalesce_tasks.pop(session_id, None)
        if prev is not None and not prev.done():
            prev.cancel()

        async def _flush() -> None:
            try:
                await asyncio.sleep(delay)
                self._coalesce_tasks.pop(session_id, None)
                self._coalesce_first_seen.pop(session_id, None)
                await self._try_deliver_session(session_id, flush_now=True)
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001 — background timer must not crash loop
                logger.exception("job wake coalesce flush failed session=%s", session_id)

        task = asyncio.create_task(_flush())
        self._coalesce_tasks[session_id] = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _cancel_stall_timer(self, session_id: str) -> None:
        timer = self._stall_tasks.pop(session_id, None)
        if timer is not None and not timer.done():
            timer.cancel()
        self._stall_first_seen.pop(session_id, None)

    def _schedule_stall_flush(self, session_id: str, held_items: list[dict[str, Any]]) -> None:
        """Arm a straggler timeout so 1 stuck sibling never holds completed jobs hostage forever."""
        if self._closed or self._barrier_stall_seconds <= 0 or not held_items:
            return
        prev = self._stall_tasks.pop(session_id, None)
        if prev is not None and not prev.done():
            prev.cancel()
        loop = asyncio.get_running_loop()
        now_mono = loop.time()
        first_seen = self._stall_first_seen.setdefault(session_id, now_mono)
        elapsed_mono = max(0.0, now_mono - first_seen)
        disk_age = _earliest_item_age_seconds(held_items)
        elapsed = max(elapsed_mono, disk_age)
        remaining_cap = max(0.0, self._barrier_max_hold_seconds - elapsed)
        delay = min(self._barrier_stall_seconds, remaining_cap)

        async def _flush() -> None:
            try:
                if delay > 0:
                    await asyncio.sleep(delay)
                self._stall_tasks.pop(session_id, None)
                self._stall_first_seen.pop(session_id, None)
                await self._try_deliver_session(session_id, flush_now=True, flush_stragglers=True)
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001 — background timer must not crash loop
                logger.exception("job wake stall flush failed session=%s", session_id)

        task = asyncio.create_task(_flush())
        self._stall_tasks[session_id] = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @contextlib.asynccontextmanager
    async def _session_delivery_guard(self, session_id: str):
        """Serialize delivery for *session_id* across coroutines (and Redis when enabled)."""
        use_distributed = (
            self._distributed is not None
            and getattr(self._distributed, "mode", "memory") != "memory"
        )
        async with self._acquire_session_lock(session_id):
            if not use_distributed:
                yield
                return
            loop = asyncio.get_running_loop()
            deadline = loop.time() + _REDIS_LOCK_WAIT_S
            backoff = 0.05
            while True:
                cm = self._distributed.lock(f"job-wake:{session_id}", ttl=30)
                try:
                    await cm.__aenter__()
                except DistributedLockError:
                    if loop.time() >= deadline:
                        raise
                    await asyncio.sleep(min(backoff, max(0.01, deadline - loop.time())))
                    backoff = min(backoff * 1.5, 0.25)
                    continue
                try:
                    yield
                finally:
                    await cm.__aexit__(None, None, None)
                return

    async def _resolve_session_scope(self, session_id: str) -> WorkspaceScope | None:
        cached = self._session_scopes.get(session_id)
        if cached is not None:
            return cached
        if not session_id:
            return None
        session = await self._sessions.find_by_id(session_id)
        if session is not None and getattr(session, "user_id", None):
            scope = conversation_scope(user_id=str(session.user_id), session_id=session_id)
            self._cache_session_scope(session_id, scope)
            return scope
        # Fallback: scan storage root in a worker thread if session metadata lacks user_id.
        root = Path(self._storage_root).expanduser().resolve()
        matches = await asyncio.to_thread(
            lambda: list(root.glob(f"users/*/sessions/{session_id}/.hpc/jobs.json"))
        )
        for index in matches:
            try:
                rel = index.relative_to(root)
            except ValueError:
                continue
            if len(rel.parts) >= 4 and rel.parts[0] == "users":
                scope = conversation_scope(user_id=rel.parts[1], session_id=session_id)
                self._cache_session_scope(session_id, scope)
                return scope
        return None

    async def _origin_retired(self, session_id: str, record: HpcJobRecord | None) -> bool:
        if record is None or not record.origin_message_id or not session_id:
            return False
        origin = await self._sessions.get_message(
            as_chat_session_id(session_id),
            record.origin_message_id,
        )
        return not callback_matches_origin(record, origin)

    async def _collect_item(self, item: dict[str, Any]) -> dict[str, Any] | None:
        catalog = resolve_hpc_app_catalog(self._hpc_client)
        app_id = str(item.get("app") or "")
        if catalog is None or not app_id:
            return {"skipped": True}
        pointer = {
            "job_id": item.get("job_id") or "",
            "service": item.get("service") or "",
            "app": app_id,
            "state": item.get("state") or "",
            "message": item.get("message") or "",
            "output_dir": item.get("output_dir") or "",
            "log_path": item.get("log_path") or "",
            "stage_dir": item.get("stage_dir") or "",
            "storage_root": item.get("storage_root") or self._storage_root,
            "workspace_kind": item.get("workspace_kind") or "",
            "workspace_id": item.get("workspace_id") or "",
        }
        if isinstance(item.get("_raw_job"), dict):
            pointer["_raw_job"] = item["_raw_job"]
        try:
            async with self._collect_sem:
                outcome = await catalog.collect_app(pointer)
        except Exception:  # noqa: BLE001 — retry while Hub still completing I/O
            logger.exception("hpc collect failed job=%s", item.get("job_id"))
            return None
        if self._quota is not None and outcome.bytes_written:
            output_dir = str(pointer["output_dir"] or "")
            owner = str(item.get("user_id") or "")
            if is_data_virtual_path(output_dir) and owner:
                await self._quota.record_pointer("user", owner, outcome.bytes_written)
            else:
                await self._quota.record_pointer(
                    str(pointer["workspace_kind"]),
                    str(pointer["workspace_id"]),
                    outcome.bytes_written,
                )
        return outcome.to_dict()

    async def _rescan_sandbox_workspace(
        self, payload: dict[str, Any], record: HpcJobRecord | None = None
    ) -> None:
        """后台作业的写入不经过任何拦截入口，结束后排队重扫它的工作区。

        账号行要扫个人技能和资料盘。只有作业的命令或工作目录点到 ``/data`` 才排队；
        两者都看不出来时仍排队，避免漏记。
        """
        workspace = payload.get("workspace")
        if self._quota is None:
            return
        if record is not None and record.workspace_kind and record.workspace_id:
            ws_kind = record.workspace_kind
            ws_id = record.workspace_id
            owner = record.user_id
        elif isinstance(workspace, dict):
            ws_kind = str(workspace.get("kind") or "")
            ws_id = str(workspace.get("id") or "")
            owner = str(workspace.get("user_id") or "")
        else:
            return
        await self._quota.mark_pointer_dirty(ws_kind, ws_id)
        if owner and _sandbox_job_touches_data(record, payload):
            await self._quota.mark_dirty(user_scope(owner))

    async def handle_completed(
        self,
        payload: dict[str, Any],
        *,
        retry_collect: bool = True,
        give_up: bool = False,
        require_known_record: bool = False,
    ) -> dict[str, Any]:
        """Collect (HPC), mark the pointer reported, then notify and wake the session.

        ``give_up`` ends the wait for outputs: whatever is still missing is named in
        the notice and the job is reported anyway. When ``require_known_record`` is
        True (external HTTP callback), unindexed or mismatched job IDs are rejected.
        """
        job_id = str(payload.get("job_id") or "")
        if not job_id:
            return {"ok": False, "error": "job_id required"}
        session_id = str(payload.get("session_id") or "")
        scope = _scope_from_payload(payload, session_id)
        record = self._job_index.get(scope, job_id) if scope is not None else None
        if require_known_record:
            workspace = (
                payload.get("workspace") if isinstance(payload.get("workspace"), dict) else {}
            )
            effective_user_id = _payload_user_id(payload, workspace, scope)
            if (
                scope is None
                or record is None
                or not record.is_sandbox
                or (record.session_id and record.session_id != session_id)
                or (record.user_id and effective_user_id != record.user_id)
            ):
                return {"ok": False, "unknown_job": True}
        if await self._is_project_access_revoked(session_id, scope, record=record, payload=payload):
            if session_id:
                self._session_scopes.pop(session_id, None)
            return {"ok": True, "woken": False, "revoked": True}
        if record is not None and record.reported:
            return {"ok": True, "duplicate": True}
        if record is not None and record.collected:
            if scope is not None and session_id:
                self._cache_session_scope(session_id, scope)
            if await self._origin_retired(session_id, record):
                if scope is not None:
                    self._job_index.mark_reported_many(scope, {job_id})
                return {"ok": True, "woken": False, "superseded": True}
            if not session_id:
                if scope is not None:
                    self._job_index.mark_reported_many(scope, {job_id})
                return {"ok": True, "woken": False}
            return await self._try_deliver_session(session_id)
        kind = str((record.kind if record else payload.get("kind")) or "sandbox")
        hub_state = str(payload.get("state") or (record.state if record else "unknown"))
        state = hub_state
        log_path = str(payload.get("log_path") or (record.log_path if record else ""))
        message = str(payload.get("message") or "")
        output_dir = str(payload.get("output_dir") or (record.output_dir if record else ""))
        error = str(payload.get("error") or "")
        exit_code = payload.get("exit_code")
        collect_pending = False
        collect_abandoned = False
        did_write_disk = False
        if kind == "sandbox":
            did_write_disk = True
            await self._rescan_sandbox_workspace(payload, record)
        async with self._acquire_collect_lock(job_id):
            if scope is not None:
                latest = self._job_index.get(scope, job_id)
                if latest is not None:
                    record = latest
                    if record.reported:
                        return {"ok": True, "duplicate": True}
                    if record.collected:
                        if await self._is_project_access_revoked(
                            session_id, scope, record=record, payload=payload
                        ):
                            if session_id:
                                self._session_scopes.pop(session_id, None)
                            return {"ok": True, "woken": False, "revoked": True}
                        if session_id:
                            self._cache_session_scope(session_id, scope)
                        if await self._origin_retired(session_id, record):
                            self._job_index.mark_reported_many(scope, {job_id})
                            return {"ok": True, "woken": False, "superseded": True}
                        if not session_id:
                            self._job_index.mark_reported_many(scope, {job_id})
                            return {"ok": True, "woken": False}
                        return await self._try_deliver_session(session_id)
            if await self._is_project_access_revoked(
                session_id, scope, record=record, payload=payload
            ):
                if session_id:
                    self._session_scopes.pop(session_id, None)
                if did_write_disk:
                    await self._reap_member_scopes(
                        _collect_member_scopes(scope, record=record, payload=payload)
                    )
                return {"ok": True, "woken": False, "revoked": True}
            if kind not in {"sandbox", "remote_ssh"} and record is not None:
                outcome: dict[str, Any] | None = None
                delays = self.collect_retry_delays if retry_collect else (0.0,)
                for attempt_idx, delay in enumerate(delays):
                    if delay:
                        await asyncio.sleep(delay)
                    if attempt_idx > 0 and await self._is_project_access_revoked(
                        session_id, scope, record=record, payload=payload
                    ):
                        if session_id:
                            self._session_scopes.pop(session_id, None)
                        if did_write_disk:
                            await self._reap_member_scopes(
                                _collect_member_scopes(scope, record=record, payload=payload)
                            )
                        return {"ok": True, "woken": False, "revoked": True}
                    collect_req: dict[str, Any] = {
                        "job_id": job_id,
                        "service": record.service,
                        "app": record.app,
                        "state": hub_state,
                        "message": message,
                        "log_path": record.log_path or log_path,
                        "output_dir": record.output_dir or output_dir,
                        "stage_dir": record.stage_dir,
                        "storage_root": self._storage_root,
                        "workspace_kind": record.workspace_kind,
                        "workspace_id": record.workspace_id,
                        "user_id": record.user_id,
                    }
                    if attempt_idx == 0 and isinstance(payload.get("_raw_job"), dict):
                        collect_req["_raw_job"] = payload["_raw_job"]
                    did_write_disk = True
                    outcome = await self._collect_item(collect_req)
                    if not _collect_should_retry(hub_state, outcome):
                        break
                if outcome and not outcome.get("skipped"):
                    state = str(outcome.get("state") or state)
                    log_path = str(outcome.get("log_path") or log_path)
                    error = str(outcome.get("error") or error)
                    message = error or str(outcome.get("message") or "") or message
                    output_dir = str(outcome.get("output_dir") or output_dir)
                    if outcome.get("exit_code") is not None:
                        exit_code = outcome.get("exit_code")
                collect_pending = _collect_should_retry(hub_state, outcome)
                if collect_pending and give_up:
                    collect_pending = False
                    collect_abandoned = True
                    error = error or _COLLECT_UNREACHABLE
                    message = error
                    logger.warning("hpc collect gave up job=%s: %s", job_id, error)
                elif not collect_pending and error:
                    collect_abandoned = True
            if await self._is_project_access_revoked(
                session_id, scope, record=record, payload=payload
            ):
                if session_id:
                    self._session_scopes.pop(session_id, None)
                if did_write_disk:
                    await self._reap_member_scopes(
                        _collect_member_scopes(scope, record=record, payload=payload)
                    )
                return {"ok": True, "woken": False, "revoked": True}
            if collect_pending:
                if scope is not None:
                    self._job_index.update(
                        scope,
                        job_id,
                        state=hub_state,
                        message=message or "waiting for outputs",
                        log_path=log_path,
                        output_dir=output_dir,
                    )
                return {"ok": False, "collect_pending": True}
            if scope is not None:
                if session_id:
                    self._cache_session_scope(session_id, scope)
                terminal_patch: dict[str, Any] = {
                    "state": state,
                    "message": message,
                    "log_path": log_path,
                    "output_dir": output_dir,
                    "queue": None,
                }
                if exit_code is not None:
                    terminal_patch["exit_code"] = exit_code
                if payload.get("started_at"):
                    terminal_patch["started_at"] = str(payload["started_at"])
                if payload.get("finished_at"):
                    terminal_patch["finished_at"] = str(payload["finished_at"])
                elif state in _TERMINAL_STATES and not (record and record.finished_at):
                    terminal_patch["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
                existing = record if record is not None else self._job_index.get(scope, job_id)
                if existing is not None:
                    if collect_abandoned:
                        if existing.reported:
                            return {"ok": True, "duplicate": True}
                        record = (
                            self._job_index.update(
                                scope,
                                job_id,
                                collected=False,
                                reported=True,
                                **terminal_patch,
                            )
                            or existing
                        )
                    else:
                        updated, transitioned = self._job_index.mark_collected_if_unreported(
                            scope,
                            job_id,
                            **terminal_patch,
                        )
                        if not transitioned:
                            return {"ok": True, "duplicate": True}
                        record = updated or existing
                else:
                    workspace = (
                        payload.get("workspace")
                        if isinstance(payload.get("workspace"), dict)
                        else {}
                    )
                    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
                    record = self._job_index.record(
                        scope,
                        handle=JobHandle(
                            service=str(payload.get("service") or kind), job_id=job_id
                        ),
                        job_name=str(payload.get("job_name") or job_id),
                        state=state,
                        submitted_at=now_iso,
                        message=message,
                        kind=kind,
                        session_id=session_id,
                        log_path=log_path,
                        user_id=str(workspace.get("user_id") or payload.get("user_id") or ""),
                        collected=True,
                        reported=False,
                        output_dir=output_dir,
                        workspace_kind=str(workspace.get("kind") or ""),
                        workspace_id=str(workspace.get("id") or ""),
                    )
                    if exit_code is not None or terminal_patch.get("finished_at"):
                        record = (
                            self._job_index.update(
                                scope,
                                job_id,
                                exit_code=exit_code,
                                finished_at=terminal_patch.get("finished_at", now_iso),
                            )
                            or record
                        )
                total = len(self._job_index.list(scope))
            else:
                total = None
        args: dict[str, Any] = {
            "job_id": job_id,
            "service": str(record.service if record else "sandbox"),
            "kind": kind,
            "state": state,
            "log_path": log_path,
        }
        if total is not None:
            args["count"] = total
        if session_id:
            event = self._publisher.session_updated(session_id=session_id, job=args)
            await self._fanout.publish(session_id, event.model_dump(mode="json"))
        if await self._origin_retired(session_id, record):
            if scope is not None:
                self._job_index.mark_reported_many(scope, {job_id})
            return {"ok": True, "woken": False, "superseded": True}
        if not session_id:
            if scope is not None:
                self._job_index.mark_reported_many(scope, {job_id})
            return {"ok": True, "woken": False}
        if scope is None or collect_abandoned:
            workspace = (
                payload.get("workspace") if isinstance(payload.get("workspace"), dict) else {}
            )
            fallback_item = {
                "job_id": job_id,
                "state": state,
                "kind": kind,
                "log_path": log_path,
                "output_dir": output_dir,
                "message": message,
                "error": error,
                "exit_code": exit_code,
                "wake_depth": record.wake_depth if record is not None else 0,
                "batch_id": record.batch_id if record is not None else "",
                "wake_policy": "each",
                "user_id": (
                    record.user_id
                    if record is not None and record.user_id
                    else str(workspace.get("user_id") or payload.get("user_id") or "")
                ),
                "workspace_kind": (
                    record.workspace_kind
                    if record is not None and record.workspace_kind
                    else str(workspace.get("kind") or "")
                ),
                "workspace_id": (
                    record.workspace_id
                    if record is not None and record.workspace_id
                    else str(workspace.get("id") or "")
                ),
                "origin_message_id": record.origin_message_id if record is not None else "",
                "origin_generation": record.origin_generation if record is not None else 0,
            }
            async with self._acquire_session_lock(session_id):
                self._orphan_pending.setdefault(session_id, []).append(fallback_item)
        return await self._try_deliver_session(session_id, flush_now=collect_abandoned)
