"""HPC, remote SSH, and sandbox job watchers & reconciliation (RT-3.2)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from typing import Any

from core.hpc.follow import follow_until_terminal
from core.hpc.jobs import HpcJobRecord, client_owns_service
from core.providers.container import SandboxRuntime, SandboxWorkspace
from core.providers.hpc import HpcClient, JobHandle, JobState, JobStatus
from core.providers.remote_compute import RemoteComputeError, RemoteJobHandle
from core.remote_compute.spec import (
    compute_host_credentials_from_secret,
    compute_host_spec_from_binding,
)
from core.resources.models import ResourceScopeType
from core.runtime.job_supervisor.helpers import (
    _TERMINAL_STATES,
    _ids_from_scope,
    _trusted_item_identity,
    _write_progress_log,
)
from core.tools.base import ToolExecutionContext
from core.tools.paths import WorkspaceScope, conversation_scope, resolve_workspace_path

logger = logging.getLogger(__name__)


class JobWatcherMixin:
    """Reconciles sandbox/HPC/SSH jobs and drives async follow loops."""

    async def reconcile_sandbox_jobs(
        self,
        items: list[dict[str, Any]],
        runtime: SandboxRuntime | None,
    ) -> list[dict[str, Any]]:
        """If the runner already reached a terminal state, finish the pointer + wake."""
        for item in items:
            if str(item.get("kind") or item.get("service") or "") != "sandbox":
                continue
            if item.get("reported"):
                continue
            job_id = str(item.get("job_id") or "")
            if not job_id:
                continue
            user_id, session_id, scope = _trusted_item_identity(item)
            if item.get("collected"):
                if session_id:
                    if (
                        scope is not None
                        and user_id
                        and scope == conversation_scope(user_id=user_id, session_id=session_id)
                    ):
                        self._cache_session_scope(session_id, scope)
                    await self._try_deliver_session(session_id)
                    refreshed = self._job_index.get(scope, job_id) if scope is not None else None
                    if refreshed is not None:
                        item["reported"] = refreshed.reported
                continue
            current_state = str(item.get("state") or "")
            if current_state in _TERMINAL_STATES:
                polled: dict[str, Any] = {
                    "state": current_state,
                    "exit_code": item.get("exit_code"),
                    "log_path": item.get("log_path") or "",
                    "message": item.get("message") or "",
                }
            else:
                if runtime is None:
                    continue
                # Derive sandbox workspace authoritatively from the session DB row (never trust
                # tampered workspace_id fields inside .hpc/jobs.json).
                job_ws: SandboxWorkspace | None = None
                if session_id:
                    sess = await self._sessions.find_by_id(session_id)
                    if sess is not None and sess.project_id:
                        job_ws = SandboxWorkspace(
                            kind="member",
                            id=f"{sess.project_id}/{sess.user_id}",
                            user_id=sess.user_id,
                        )
                    elif sess is not None:
                        job_ws = SandboxWorkspace(
                            kind="session",
                            id=f"{sess.user_id}/{session_id}",
                            user_id=sess.user_id,
                        )
                    elif user_id:
                        job_ws = SandboxWorkspace(
                            kind="session", id=f"{user_id}/{session_id}", user_id=user_id
                        )
                elif scope is not None and scope.kind in {"user", "session", "member"}:
                    job_ws = SandboxWorkspace(kind=scope.kind, id=scope.id, user_id=user_id or None)
                try:
                    try:
                        polled = await runtime.poll_job(job_id, workspace=job_ws)
                    except TypeError:
                        polled = await runtime.poll_job(job_id)
                except Exception:  # noqa: BLE001 — list endpoint must stay up
                    logger.exception("sandbox job poll failed job=%s", job_id)
                    continue
            state = str(polled.get("state") or "")
            if state not in _TERMINAL_STATES:
                continue
            await self.handle_completed(
                {
                    "job_id": job_id,
                    "state": state,
                    "exit_code": polled.get("exit_code"),
                    "log_path": polled.get("log_path") or item.get("log_path") or "",
                    "message": polled.get("message") or "",
                    "session_id": session_id,
                    "user_id": user_id,
                    "workspace": {
                        "kind": scope.kind if scope is not None else (item.get("scope_kind") or ""),
                        "id": scope.id if scope is not None else (item.get("scope_id") or ""),
                        "user_id": user_id,
                    },
                    "kind": "sandbox",
                }
            )
            item["state"] = state
            refreshed = self._job_index.get(scope, job_id) if scope is not None else None
            item["reported"] = refreshed.reported if refreshed is not None else True
            if polled.get("exit_code") is not None:
                item["exit_code"] = polled["exit_code"]
            if polled.get("log_path"):
                item["log_path"] = polled["log_path"]
            if polled.get("message"):
                item["message"] = polled["message"]
        return items

    def _nudge_idle_collected(self, item: dict[str, Any]) -> None:
        """Schedule delivery for an already-collected pointer without re-following Hub."""
        user_id, session_id, scope = _trusted_item_identity(item)
        if not session_id:
            return
        if (
            scope is not None
            and user_id
            and scope == conversation_scope(user_id=user_id, session_id=session_id)
        ):
            self._cache_session_scope(session_id, scope)
        if (
            self._closed
            or self._active.is_running(session_id)
            or self._active.review_holder(session_id) is not None
            or session_id in self._coalesce_tasks
        ):
            return
        self._schedule_background(self._try_deliver_session(session_id))

    async def reconcile_hpc_jobs(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """If a one-shot poll shows terminal, collect + wake once (restart / missed follow)."""
        for item in items:
            kind = str(item.get("kind") or item.get("service") or "hpc")
            if kind in {"sandbox", "remote_ssh"}:
                continue
            if item.get("reported") or str(item.get("state") or "") not in _TERMINAL_STATES:
                continue
            job_id = str(item.get("job_id") or "")
            if not job_id:
                continue
            user_id, session_id, scope = _trusted_item_identity(item)
            if item.get("collected"):
                if session_id:
                    if (
                        scope is not None
                        and user_id
                        and scope == conversation_scope(user_id=user_id, session_id=session_id)
                    ):
                        self._cache_session_scope(session_id, scope)
                    await self._try_deliver_session(session_id)
                    refreshed = self._job_index.get(scope, job_id) if scope is not None else None
                    if refreshed is not None:
                        item["reported"] = refreshed.reported
                continue
            if job_id in self._watching:
                continue
            result = await self.handle_completed(
                {
                    "job_id": job_id,
                    "state": str(item.get("state") or ""),
                    "exit_code": item.get("exit_code"),
                    "log_path": str(item.get("log_path") or ""),
                    "output_dir": str(item.get("output_dir") or ""),
                    "message": str(item.get("message") or ""),
                    "session_id": session_id,
                    "user_id": user_id,
                    "workspace": {
                        "kind": scope.kind if scope is not None else (item.get("scope_kind") or ""),
                        "id": scope.id if scope is not None else (item.get("scope_id") or ""),
                        "user_id": user_id,
                    },
                    "kind": "hpc",
                },
                retry_collect=False,
            )
            if result.get("collect_pending"):
                continue
            record = self._job_index.get(scope, job_id) if scope is not None else None
            if record is not None:
                item["reported"] = record.reported
                item["state"] = record.state
                item["message"] = record.message
                if record.log_path:
                    item["log_path"] = record.log_path
            else:
                item["reported"] = True
        return items

    def watch_hpc(self, accepted: dict[str, Any], ctx: ToolExecutionContext) -> None:
        """Poll ``HpcClient`` (job REST) until terminal, then collect + wake."""
        client = ctx.tool_services.hpc_client or self._hpc_client
        if client is None:
            return
        snapshot = {
            **dict(accepted),
            "session_id": ctx.session_id,
            "user_id": ctx.user_id,
            "storage_root": ctx.storage_root,
            "workspace_kind": ctx.workspace_scope.kind,
            "workspace_id": ctx.workspace_scope.id,
            "_fresh_submit": True,
        }
        self._start_follow(snapshot, client)

    def ensure_follows(self, items: list[dict[str, Any]], client: HpcClient) -> int:
        """Start follow tasks for uncollected, unreported HPC rows. Does not collect or wait."""
        started = 0
        for item in items:
            if str(item.get("kind") or item.get("service") or "hpc") in {"sandbox", "remote_ssh"}:
                continue
            if item.get("reported"):
                continue
            if item.get("collected"):
                self._nudge_idle_collected(item)
                continue
            service = str(item.get("service") or "")
            if not client_owns_service(client, service):
                continue
            job_id = str(item.get("job_id") or "")
            if not job_id:
                continue
            user_id, session_id, _ = _trusted_item_identity(item)
            snapshot = {
                "job_id": job_id,
                "service": service or client.name,
                "state": str(item.get("state") or ""),
                "session_id": session_id,
                "user_id": user_id,
                "storage_root": self._storage_root,
                "workspace_kind": str(item.get("workspace_kind") or item.get("scope_kind") or ""),
                "workspace_id": str(item.get("workspace_id") or item.get("scope_id") or ""),
                "log_path": str(item.get("log_path") or ""),
                "output_dir": str(item.get("output_dir") or ""),
                "app": str(item.get("app") or ""),
                "stage_dir": str(item.get("stage_dir") or ""),
            }
            if self._start_follow(snapshot, client):
                started += 1
        return started

    def resume_all_open_jobs(
        self,
        hpc_client: HpcClient | None = None,
        container_runtime: SandboxRuntime | None = None,
        *,
        poll_s: float | None = None,
    ) -> int:
        """Unified boot recovery across pending deliveries, HPC, remote SSH, and sandbox jobs."""
        started = 0
        pending_sessions: dict[str, WorkspaceScope] = {}
        sandbox_items: list[tuple[WorkspaceScope, HpcJobRecord]] = []
        for scope, record in self._job_index.iter_unreported_records():
            user_id, session_id = _ids_from_scope(scope, record)
            if not session_id:
                continue
            self._cache_session_scope(session_id, scope)
            if record.collected:
                pending_sessions[session_id] = scope
                continue
            if record.is_sandbox:
                if container_runtime is not None:
                    sandbox_items.append((scope, record))
                continue
            if record.is_remote_ssh:
                if self._remote_compute is None:
                    continue
                raw_handle = record.input.get("remote_handle")
                if not isinstance(raw_handle, dict):
                    continue
                snapshot: dict[str, Any] = {
                    "job_id": record.job_id,
                    "service": record.service,
                    "session_id": session_id,
                    "user_id": user_id,
                    "storage_root": self._storage_root,
                    "workspace_kind": record.workspace_kind,
                    "workspace_id": record.workspace_id,
                    "log_path": record.log_path,
                    "output_dir": record.output_dir,
                    "remote_handle": raw_handle,
                }
                if poll_s is not None:
                    snapshot["poll_s"] = poll_s
                if self._start_remote_ssh_follow(snapshot):
                    started += 1
                continue
            effective_hpc = hpc_client if hpc_client is not None else self._hpc_client
            if effective_hpc is None or not client_owns_service(effective_hpc, record.service):
                continue
            hpc_snapshot: dict[str, Any] = {
                "job_id": record.job_id,
                "service": record.service,
                "session_id": session_id,
                "user_id": user_id,
                "storage_root": self._storage_root,
                "workspace_kind": record.workspace_kind,
                "workspace_id": record.workspace_id,
                "log_path": record.log_path,
                "output_dir": record.output_dir,
                "app": record.app,
                "stage_dir": record.stage_dir,
            }
            if poll_s is not None:
                hpc_snapshot["poll_s"] = poll_s
            if self._start_follow(hpc_snapshot, effective_hpc):
                started += 1

        for session_id in pending_sessions:
            if self._schedule_background(self._try_deliver_session(session_id, flush_now=True)):
                started += 1
        if sandbox_items and container_runtime is not None:
            for scope, record in sandbox_items:
                if self._schedule_background(
                    self._reconcile_sandbox_record(scope, record, container_runtime)
                ):
                    started += 1
        return started

    def _schedule_background(self, coro: Awaitable[Any]) -> bool:
        try:
            task = asyncio.create_task(coro)
        except RuntimeError:
            close = getattr(coro, "close", None)
            if callable(close):
                close()
            return False
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _reconcile_sandbox_record(
        self,
        scope: WorkspaceScope,
        record: HpcJobRecord,
        runtime: SandboxRuntime,
    ) -> None:
        user_id, session_id = _ids_from_scope(scope, record)
        if not session_id:
            return
        item = {
            "job_id": record.job_id,
            "kind": "sandbox",
            "service": record.service or "sandbox",
            "state": record.state,
            "collected": record.collected,
            "reported": record.reported,
            "exit_code": record.exit_code,
            "log_path": record.log_path,
            "message": record.message,
            "session_id": session_id,
            "user_id": user_id,
            "scope_kind": scope.kind,
            "scope_id": scope.id,
            "workspace_kind": record.workspace_kind,
            "workspace_id": record.workspace_id,
        }
        try:
            await self.reconcile_sandbox_jobs([item], runtime)
        except Exception:  # noqa: BLE001 — boot reconcile must stay resilient
            logger.exception("sandbox boot reconcile failed job=%s", record.job_id)

    def resume_open_jobs(self, client: HpcClient, *, poll_s: float | None = None) -> int:
        """Restart in-process follows after API boot (panel poll alone does not wake)."""
        started = 0
        for scope, record in self._job_index.iter_open_hpc_records():
            if not client_owns_service(client, record.service):
                continue
            user_id, session_id = _ids_from_scope(scope, record)
            if not session_id:
                continue
            self._cache_session_scope(session_id, scope)
            snapshot: dict[str, Any] = {
                "job_id": record.job_id,
                "service": record.service,
                "session_id": session_id,
                "user_id": user_id,
                "storage_root": self._storage_root,
                "workspace_kind": record.workspace_kind,
                "workspace_id": record.workspace_id,
                "log_path": record.log_path,
                "output_dir": record.output_dir,
                "app": record.app,
                "stage_dir": record.stage_dir,
            }
            if poll_s is not None:
                snapshot["poll_s"] = poll_s
            if self._start_follow(snapshot, client):
                started += 1
        return started

    def watch_remote_ssh(self, accepted: dict[str, Any], ctx: ToolExecutionContext) -> None:
        """Follow a remote SSH background job until terminal, then wake the session."""
        if self._remote_compute is None:
            return
        snapshot = {
            **dict(accepted),
            "session_id": ctx.session_id,
            "user_id": ctx.user_id,
            "storage_root": ctx.storage_root,
            "workspace_kind": ctx.workspace_scope.kind,
            "workspace_id": ctx.workspace_scope.id,
        }
        self._start_remote_ssh_follow(snapshot)

    def ensure_remote_ssh_follows(self, items: list[dict[str, Any]]) -> int:
        if self._remote_compute is None:
            return 0
        started = 0
        for item in items:
            if str(item.get("kind") or "") != "remote_ssh" or item.get("reported"):
                continue
            if item.get("collected"):
                self._nudge_idle_collected(item)
                continue
            raw_handle = (item.get("input") or {}).get("remote_handle")
            if not isinstance(raw_handle, dict):
                continue
            user_id, session_id, _ = _trusted_item_identity(item)
            snapshot = {
                "job_id": str(item.get("job_id") or ""),
                "service": str(item.get("service") or ""),
                "session_id": session_id,
                "user_id": user_id,
                "storage_root": self._storage_root,
                "workspace_kind": str(item.get("workspace_kind") or item.get("scope_kind") or ""),
                "workspace_id": str(item.get("workspace_id") or item.get("scope_id") or ""),
                "log_path": str(item.get("log_path") or ""),
                "output_dir": str(item.get("output_dir") or ""),
                "remote_handle": raw_handle,
            }
            if self._start_remote_ssh_follow(snapshot):
                started += 1
        return started

    def resume_open_remote_ssh_jobs(self, *, poll_s: float | None = None) -> int:
        if self._remote_compute is None:
            return 0
        started = 0
        for scope, record in self._job_index.iter_open_remote_ssh_records():
            user_id, session_id = _ids_from_scope(scope, record)
            raw_handle = record.input.get("remote_handle")
            if not session_id or not isinstance(raw_handle, dict):
                continue
            snapshot: dict[str, Any] = {
                "job_id": record.job_id,
                "service": record.service,
                "session_id": session_id,
                "user_id": user_id,
                "storage_root": self._storage_root,
                "workspace_kind": record.workspace_kind,
                "workspace_id": record.workspace_id,
                "log_path": record.log_path,
                "output_dir": record.output_dir,
                "remote_handle": raw_handle,
            }
            if poll_s is not None:
                snapshot["poll_s"] = poll_s
            if self._start_remote_ssh_follow(snapshot):
                started += 1
        return started

    def _start_remote_ssh_follow(self, snapshot: dict[str, Any]) -> bool:
        job_id = str(snapshot.get("job_id") or "")
        if not job_id or job_id in self._watching or self._remote_compute is None:
            return False
        self._watching.add(job_id)
        try:
            task = asyncio.create_task(self._follow_remote_ssh(snapshot))
        except RuntimeError:
            self._watching.discard(job_id)
            return False
        self._tasks.add(task)

        def _done(done: asyncio.Task[Any]) -> None:
            self._tasks.discard(done)
            self._watching.discard(job_id)

        task.add_done_callback(_done)
        return True

    async def _follow_remote_ssh(self, snapshot: dict[str, Any]) -> None:
        provider = self._remote_compute
        if provider is None or self._resources is None or self._resource_secrets is None:
            return
        job_id = str(snapshot.get("job_id") or "")
        service = str(snapshot.get("service") or "ssh")
        raw_handle = snapshot.get("remote_handle")
        if not isinstance(raw_handle, dict):
            return
        handle = RemoteJobHandle.from_dict(raw_handle)
        scope = conversation_scope(
            user_id=str(snapshot.get("user_id") or ""),
            session_id=str(snapshot.get("session_id") or ""),
        )
        _non_retryable_ssh_codes = frozenset(
            {
                "host_not_found",
                "host_forbidden",
                "missing_credentials",
                "invalid_credentials",
                "ssrf_blocked",
                "host_key_mismatch",
                "invalid_host",
            }
        )
        owner_user_id = str(snapshot.get("user_id") or "")
        delay = max(float(snapshot.get("poll_s") or self._remote_poll_seconds), 0.5)
        last_state = ""
        consecutive_errors = 0
        while True:
            try:
                binding = await self._resources.find_by_id(handle.host_id)
                allowed_binding = (
                    binding is not None
                    and binding.enabled
                    and binding.kind == "compute_host"
                    and (
                        binding.scope.type == ResourceScopeType.PUBLIC
                        or (
                            binding.scope.type == ResourceScopeType.USER
                            and bool(owner_user_id)
                            and binding.scope.user_id == owner_user_id
                        )
                    )
                )
                if not allowed_binding:
                    await self.handle_completed(
                        {
                            "job_id": job_id,
                            "state": JobState.UNKNOWN.value,
                            "message": f"compute_host {handle.host_slug} is not accessible",
                            "log_path": handle.log_path,
                            "output_dir": handle.workdir,
                            "session_id": str(snapshot.get("session_id") or ""),
                            "user_id": owner_user_id,
                            "kind": "remote_ssh",
                        },
                        retry_collect=False,
                    )
                    return
                assert binding is not None
                spec = compute_host_spec_from_binding(binding)
                secret_payload = await self._resource_secrets.get(binding.credentials_ref)
                creds = compute_host_credentials_from_secret(spec, secret_payload)
                status = await provider.poll_job(spec, creds, handle)
                consecutive_errors = 0
            except Exception as exc:  # noqa: BLE001 — tolerate transient SSH drops
                is_fatal = (
                    isinstance(exc, RemoteComputeError) and exc.code in _non_retryable_ssh_codes
                )
                consecutive_errors += 1
                logger.warning(
                    "remote_ssh poll failed job=%s attempt=%s fatal=%s: %s",
                    job_id,
                    consecutive_errors,
                    is_fatal,
                    exc,
                )
                if is_fatal or consecutive_errors >= 12:
                    msg = (
                        str(exc)
                        if is_fatal
                        else (
                            f"lost SSH connectivity to {handle.host_slug} after "
                            f"{consecutive_errors} poll attempts: {exc}"
                        )
                    )
                    await self.handle_completed(
                        {
                            "job_id": job_id,
                            "state": JobState.FAILED.value,
                            "message": msg,
                            "log_path": handle.log_path,
                            "output_dir": handle.workdir,
                            "session_id": str(snapshot.get("session_id") or ""),
                            "user_id": owner_user_id,
                            "kind": "remote_ssh",
                        },
                        retry_collect=False,
                    )
                    return
                await asyncio.sleep(min(delay * consecutive_errors, 60.0))
                continue

            if status.state.value != last_state:
                last_state = status.state.value
                self._job_index.update(scope, job_id, state=last_state, message=status.message)
                session_id = str(snapshot.get("session_id") or "")
                if session_id:
                    event = self._publisher.session_updated(
                        session_id=session_id,
                        job={
                            "job_id": job_id,
                            "service": service,
                            "kind": "remote_ssh",
                            "state": last_state,
                        },
                    )
                    await self._fanout.publish(session_id, event.model_dump(mode="json"))

            if status.state.is_terminal():
                await self.handle_completed(
                    {
                        "job_id": job_id,
                        "state": status.state.value,
                        "exit_code": status.exit_code,
                        "message": status.message,
                        "log_path": handle.log_path,
                        "output_dir": handle.workdir,
                        "session_id": str(snapshot.get("session_id") or ""),
                        "user_id": str(snapshot.get("user_id") or ""),
                        "kind": "remote_ssh",
                    },
                    retry_collect=False,
                )
                return
            await asyncio.sleep(delay)

    def _start_follow(self, snapshot: dict[str, Any], client: HpcClient) -> bool:
        job_id = str(snapshot.get("job_id") or "")
        if not job_id or job_id in self._watching or self._hpc_poller.is_watching(job_id):
            return False
        if self._hpc_client is None:
            self._hpc_client = client
        service = str(snapshot.get("service") or client.name)
        handle = JobHandle(service=service, job_id=job_id)
        delay = max(float(snapshot.get("poll_s") or 10.0), 0.5)
        initial_state = str(snapshot.get("state") or "").strip()
        initial_delay = (
            min(2.0, delay * 0.5)
            if snapshot.get("_fresh_submit")
            and delay >= 2.0
            and initial_state in {JobState.PENDING.value, JobState.RUNNING.value}
            else None
        )
        raw_log_path = str(snapshot.get("log_path") or "").strip()
        sync_job_log = raw_log_path.endswith("/job.log")

        async def on_log_tick(log_text: str) -> None:
            ws_kind = str(snapshot.get("workspace_kind") or "")
            ws_id = str(snapshot.get("workspace_id") or "")
            if self._storage_root and ws_kind and ws_id:
                try:
                    ws_scope = WorkspaceScope(kind=ws_kind, id=ws_id)  # type: ignore[arg-type]
                    dest = resolve_workspace_path(self._storage_root, ws_scope, raw_log_path)
                    await asyncio.to_thread(_write_progress_log, dest, log_text)
                except Exception:  # noqa: BLE001 — disk log sync is best-effort
                    logger.debug("hpc log disk sync failed job=%s", job_id, exc_info=True)
            sid = str(snapshot.get("session_id") or "")
            if sid and raw_log_path:
                event = self._publisher.session_updated(
                    session_id=sid,
                    workspace_paths=[raw_log_path],
                )
                await self._fanout.publish(sid, event.model_dump(mode="json"))

        self._hpc_snapshots[job_id] = {**dict(snapshot), "service": service}
        registered = self._hpc_poller.register(
            job_id,
            handle=handle,
            client=client,
            poll_s=delay,
            initial_state=initial_state,
            initial_delay_s=initial_delay,
            log_interval_s=self.log_sync_interval_s if sync_job_log else 0.0,
            on_log_tick=on_log_tick if sync_job_log else None,
        )
        if not registered:
            self._hpc_snapshots.pop(job_id, None)
            return False
        self._watching.add(job_id)
        return True

    async def _on_hpc_status_batch(self, updates: list[tuple[str, JobStatus]]) -> None:
        """Apply a batch poll tick's state/queue transitions with ONE index write per session."""
        by_scope: dict[WorkspaceScope, dict[str, dict[str, Any]]] = {}
        events: list[tuple[str, dict[str, Any]]] = []
        for job_id, status in updates:
            snapshot = self._hpc_snapshots.get(job_id)
            if snapshot is None:
                continue
            scope = conversation_scope(
                user_id=str(snapshot.get("user_id") or ""),
                session_id=str(snapshot.get("session_id") or ""),
            )
            patch: dict[str, Any] = {
                "state": status.state.value,
                "message": status.message,
                "queue": (
                    status.queue.to_dict()
                    if status.state is JobState.PENDING and status.queue is not None
                    else None
                ),
            }
            if status.started_at:
                patch["started_at"] = status.started_at
            if status.finished_at:
                patch["finished_at"] = status.finished_at
            if status.exit_code is not None:
                patch["exit_code"] = status.exit_code
            by_scope.setdefault(scope, {})[job_id] = patch
            sid = str(snapshot.get("session_id") or "")
            if sid:
                event_args: dict[str, Any] = {
                    "job_id": job_id,
                    "service": str(snapshot.get("service") or ""),
                    "kind": "hpc",
                    "state": status.state.value,
                }
                if patch["queue"] is not None:
                    event_args["queue"] = patch["queue"]
                events.append((sid, event_args))
        for scope, patches in by_scope.items():
            self._job_index.update_many(scope, patches)
        for sid, event_args in events:
            event = self._publisher.session_updated(session_id=sid, job=event_args)
            await self._fanout.publish(sid, event.model_dump(mode="json"))

    async def _on_hpc_terminal(self, job_id: str, status: JobStatus) -> None:
        """Collect outputs and deliver wake after the central batch poller sees a terminal state."""
        snapshot = self._hpc_snapshots.pop(job_id, None)
        try:
            if snapshot is None:
                return
            delay = max(float(snapshot.get("poll_s") or 10.0), 0.5)
            payload: dict[str, Any] = {
                "job_id": job_id,
                "state": status.state.value,
                "message": status.message,
                "exit_code": status.exit_code,
                "started_at": status.started_at,
                "finished_at": status.finished_at,
                "log_path": str(snapshot.get("log_path") or ""),
                "output_dir": str(snapshot.get("output_dir") or ""),
                "session_id": str(snapshot.get("session_id") or ""),
                "user_id": str(snapshot.get("user_id") or ""),
                "kind": "hpc",
            }
            if isinstance(status.raw, dict) and isinstance(status.raw.get("artifacts"), list):
                payload["_raw_job"] = status.raw
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self.collect_give_up_s
            wait = delay
            first = True
            while not self._closed:
                give_up = loop.time() >= deadline
                try:
                    result = await self.handle_completed(
                        payload, retry_collect=first, give_up=give_up
                    )
                except Exception:  # noqa: BLE001 — retry while Hub finishes I/O
                    logger.exception("hpc follow collect failed job=%s", job_id)
                    if give_up:
                        return
                    result = {"collect_pending": True}
                first = False
                # Drop cached _raw_job after first attempt so retries fetch fresh URLs/artifacts.
                payload.pop("_raw_job", None)
                if not result.get("collect_pending"):
                    return
                logger.info("hpc collect pending job=%s; retry in %.1fs", job_id, wait)
                await asyncio.sleep(wait)
                wait = min(wait * 2, max(self.collect_backoff_max_s, delay))
        finally:
            self._watching.discard(job_id)

    async def _follow_hpc(self, snapshot: dict[str, Any], client: HpcClient) -> None:
        if self._hpc_client is None:
            self._hpc_client = client
        job_id = str(snapshot.get("job_id") or "")
        service = str(snapshot.get("service") or client.name)
        handle = JobHandle(service=service, job_id=job_id)
        scope = conversation_scope(
            user_id=str(snapshot.get("user_id") or ""),
            session_id=str(snapshot.get("session_id") or ""),
        )

        async def on_status(status: JobStatus) -> None:
            patch: dict[str, Any] = {
                "state": status.state.value,
                "message": status.message,
                "queue": (
                    status.queue.to_dict()
                    if status.state is JobState.PENDING and status.queue is not None
                    else None
                ),
            }
            if status.started_at:
                patch["started_at"] = status.started_at
            if status.finished_at:
                patch["finished_at"] = status.finished_at
            if status.exit_code is not None:
                patch["exit_code"] = status.exit_code
            self._job_index.update(scope, job_id, **patch)
            session_id = str(snapshot.get("session_id") or "")
            if session_id:
                event_args: dict[str, Any] = {
                    "job_id": job_id,
                    "service": service,
                    "kind": "hpc",
                    "state": status.state.value,
                }
                if patch["queue"] is not None:
                    event_args["queue"] = patch["queue"]
                event = self._publisher.session_updated(
                    session_id=session_id,
                    job=event_args,
                )
                await self._fanout.publish(session_id, event.model_dump(mode="json"))

        raw_log_path = str(snapshot.get("log_path") or "").strip()
        sync_job_log = raw_log_path.endswith("/job.log")

        async def on_log_tick(log_text: str) -> None:
            ws_kind = str(snapshot.get("workspace_kind") or "")
            ws_id = str(snapshot.get("workspace_id") or "")
            if self._storage_root and ws_kind and ws_id:
                try:
                    ws_scope = WorkspaceScope(kind=ws_kind, id=ws_id)  # type: ignore[arg-type]
                    dest = resolve_workspace_path(self._storage_root, ws_scope, raw_log_path)
                    await asyncio.to_thread(_write_progress_log, dest, log_text)
                except Exception:  # noqa: BLE001 — disk log sync is best-effort
                    logger.debug("hpc log disk sync failed job=%s", job_id, exc_info=True)
            session_id = str(snapshot.get("session_id") or "")
            if session_id and raw_log_path:
                event = self._publisher.session_updated(
                    session_id=session_id,
                    workspace_paths=[raw_log_path],
                )
                await self._fanout.publish(session_id, event.model_dump(mode="json"))

        delay = max(float(snapshot.get("poll_s") or 10.0), 0.5)
        initial_state = str(snapshot.get("state") or "").strip()
        initial_delay = (
            min(2.0, delay * 0.5)
            if snapshot.get("_fresh_submit")
            and delay >= 2.0
            and initial_state in {JobState.PENDING.value, JobState.RUNNING.value}
            else None
        )
        status = await follow_until_terminal(
            client,
            handle,
            poll_s=delay,
            initial_state=initial_state,
            initial_delay_s=initial_delay,
            on_status=on_status,
            log_interval_s=self.log_sync_interval_s if sync_job_log else 0.0,
            on_log_tick=on_log_tick if sync_job_log else None,
        )
        payload: dict[str, Any] = {
            "job_id": job_id,
            "state": status.state.value,
            "message": status.message,
            "exit_code": status.exit_code,
            "started_at": status.started_at,
            "finished_at": status.finished_at,
            "log_path": str(snapshot.get("log_path") or ""),
            "output_dir": str(snapshot.get("output_dir") or ""),
            "session_id": str(snapshot.get("session_id") or ""),
            "user_id": str(snapshot.get("user_id") or ""),
            "kind": "hpc",
        }
        if isinstance(status.raw, dict) and isinstance(status.raw.get("artifacts"), list):
            payload["_raw_job"] = status.raw
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.collect_give_up_s
        wait = delay
        first = True
        while True:
            give_up = loop.time() >= deadline
            try:
                result = await self.handle_completed(payload, retry_collect=first, give_up=give_up)
            except Exception:  # noqa: BLE001 — the report itself failed; try again later
                logger.exception("hpc follow collect failed job=%s", job_id)
                if give_up:
                    # 指针仍是未汇报：下次 API 启动或面板刷新会重新跟随这条作业。
                    return
                result = {"collect_pending": True}
            first = False
            payload.pop("_raw_job", None)
            if not result.get("collect_pending"):
                return
            logger.info("hpc collect pending job=%s; retry in %.1fs", job_id, wait)
            await asyncio.sleep(wait)
            wait = min(wait * 2, max(self.collect_backoff_max_s, delay))
