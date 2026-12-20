"""Shared background-job lifecycle manager and bounded exec payload builder.

Eliminates duplicated job slot tracking, workspace ownership validation,
callback delivery, and stdout/stderr truncation formatting across sandbox
backends (Docker, Host, future K8s/E2B/Modal adapters).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from core.container.output_cap import BoundedStreamResult
from core.container.tasks import (
    TERMINAL_SANDBOX_JOB_STATES,
    duplicate_active_job_error,
    spawn_detached,
)
from core.jobs.callback import post_job_finished
from core.providers.container import SandboxWorkspace


def build_bounded_exec_payload(
    *,
    exit_code: int,
    stdout_res: BoundedStreamResult,
    stderr_res: BoundedStreamResult,
    runtime_name: str,
    image: str | None = None,
    include_host_spill_path: bool = False,
) -> dict[str, Any]:
    """Assemble a standard exec result dict with bounded stream truncation metadata."""
    payload: dict[str, Any] = {
        "exit_code": exit_code,
        "stdout": stdout_res.text,
        "stderr": stderr_res.text,
        "runtime": runtime_name,
    }
    if image is not None:
        payload["image"] = image
    for prefix, res in (("stdout", stdout_res), ("stderr", stderr_res)):
        if not res.truncated:
            continue
        payload[f"{prefix}_truncated"] = True
        payload[f"{prefix}_total_bytes"] = res.total_bytes
        if res.spill_path:
            payload[f"{prefix}_spill_path"] = res.spill_path
        if include_host_spill_path and res.spill_host_path:
            payload[f"{prefix}_spill_host_path"] = res.spill_host_path
        if res.spill_capped:
            payload[f"{prefix}_spill_capped"] = True
    return payload


class BackgroundJobManager:
    """In-memory background job registry with tenant checks and completion callbacks."""

    def __init__(
        self,
        *,
        callback_poster: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        self.jobs: dict[str, dict[str, Any]] = {}
        self.bg_tasks: set[asyncio.Task[Any]] = set()
        self._callback_poster = callback_poster

    @staticmethod
    def matches_workspace(record: dict[str, Any], workspace: SandboxWorkspace | None) -> bool:
        if workspace is None:
            return True
        ws = record.get("workspace")
        if not isinstance(ws, dict):
            return False
        return (
            str(ws.get("kind") or "") == workspace.kind and str(ws.get("id") or "") == workspace.id
        )

    async def reclaim_slot(
        self,
        job_id: str,
        *,
        workspace: SandboxWorkspace | None = None,
        on_reclaim: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        record = self.jobs.get(job_id)
        if record is None:
            return
        state = str(record.get("state") or "")
        if state not in TERMINAL_SANDBOX_JOB_STATES:
            raise duplicate_active_job_error(job_id, state)
        if workspace is not None and not self.matches_workspace(record, workspace):
            raise duplicate_active_job_error(job_id, state)
        task = record.get("task")
        if isinstance(task, asyncio.Task) and not task.done():
            task.cancel()
        if on_reclaim is not None:
            await on_reclaim(record)
        self.jobs.pop(job_id, None)

    def register(self, job_id: str, record: dict[str, Any]) -> dict[str, Any]:
        self.jobs[job_id] = record
        return record

    async def spawn_watcher(self, record: dict[str, Any], coro: Any) -> asyncio.Task[Any]:
        return await spawn_detached(self.bg_tasks, coro, bind=record)

    async def spawn_callback(
        self,
        record: dict[str, Any],
        *,
        poster: Callable[..., Awaitable[Any]] | None = None,
        on_success: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> asyncio.Task[Any]:
        async def _deliver() -> None:
            ok = await self.fire_callback(record, poster=poster)
            if ok and on_success is not None:
                await on_success(record)

        return await spawn_detached(self.bg_tasks, _deliver())

    def poll(self, job_id: str, *, workspace: SandboxWorkspace | None = None) -> dict[str, Any]:
        record = self.jobs.get(job_id)
        if record is None or not self.matches_workspace(record, workspace):
            return {"job_id": job_id, "state": "unknown", "message": "job not found"}
        return {
            "job_id": job_id,
            "state": record["state"],
            "exit_code": record.get("exit_code"),
            "message": record.get("message") or "",
            "log_path": record.get("log_path") or "",
        }

    async def cancel(
        self,
        job_id: str,
        *,
        workspace: SandboxWorkspace | None = None,
        on_stop: Callable[[dict[str, Any]], Awaitable[None]],
        poster: Callable[..., Awaitable[Any]] | None = None,
    ) -> dict[str, Any]:
        record = self.jobs.get(job_id)
        if record is None or not self.matches_workspace(record, workspace):
            return {"job_id": job_id, "state": "unknown", "message": "job not found"}
        if record["state"] in TERMINAL_SANDBOX_JOB_STATES:
            return self.poll(job_id, workspace=workspace)
        # Transition state and cancel the watcher BEFORE stopping the container/process so
        # the watcher cannot observe exit-137 and race to fire a spurious "failed" callback.
        record["state"] = "cancelled"
        record["message"] = "cancelled"
        task = record.get("task")
        if isinstance(task, asyncio.Task) and not task.done():
            task.cancel()
        await on_stop(record)
        await self.fire_callback(record, poster=poster)
        return self.poll(job_id, workspace=workspace)

    async def fire_callback(
        self,
        record: dict[str, Any],
        *,
        poster: Callable[..., Awaitable[Any]] | None = None,
    ) -> bool:
        if record.get("callback_sent"):
            return True
        record["callback_sent"] = True
        send = poster or self._callback_poster or post_job_finished
        try:
            await send(
                url=str(record.get("callback_url") or ""),
                token=str(record.get("callback_token") or ""),
                payload={
                    "job_id": record["job_id"],
                    "state": record["state"],
                    "exit_code": record.get("exit_code"),
                    "log_path": record.get("log_path") or "",
                    "message": record.get("message") or "",
                    "session_id": record.get("session_id") or "",
                    "workspace": record.get("workspace") or {},
                },
            )
            return True
        except Exception:  # noqa: BLE001 — callback is best-effort
            record["callback_sent"] = False
            record["message"] = f"{record.get('message') or ''} callback failed".strip()
            return False
