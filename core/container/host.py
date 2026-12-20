"""Host subprocess runtime — trusted test-double ContainerRuntime."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.config.exec_timeouts import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
    clamp_timeout_seconds,
)
from core.config.models import DEFAULT_EXEC_MAX_OUTPUT_BYTES, DEFAULT_EXEC_MAX_SPILL_BYTES
from core.container.jobs import BackgroundJobManager, build_bounded_exec_payload
from core.container.output_cap import communicate_bounded
from core.jobs.callback import post_job_finished
from core.providers.container import SandboxResourceLimits, SandboxWorkspace
from core.providers.secret_egress import SecretEgressContext
from core.tools.output_budget import TOOL_OUTPUTS_VIRTUAL_PREFIX, ensure_safe_spill_dir


class HostRuntime:
    uses_workspace_mount = False
    supports_secret_egress = False

    def __init__(
        self,
        *,
        storage_root: str | None = None,
        max_output_bytes: int = DEFAULT_EXEC_MAX_OUTPUT_BYTES,
        max_spill_bytes: int = DEFAULT_EXEC_MAX_SPILL_BYTES,
    ) -> None:
        self._job_manager = BackgroundJobManager()
        self._jobs = self._job_manager.jobs
        self._bg_tasks = self._job_manager.bg_tasks
        self._storage_root = storage_root
        self._max_output_bytes = max(0, int(max_output_bytes))
        self._max_spill_bytes = max(0, int(max_spill_bytes))

    def _spill_base_dir(self, workspace: SandboxWorkspace, workdir: str | None) -> Path | None:
        if self._storage_root:
            from core.tools.paths import WorkspaceScope, workspace_root

            return workspace_root(
                self._storage_root, WorkspaceScope(kind=workspace.kind, id=workspace.id)
            )
        return Path(workdir) if workdir else None

    async def exec(
        self,
        *,
        image: str | None = None,
        profile_id: str | None = None,
        command: list[str],
        workspace: SandboxWorkspace,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
        workdir: str | None = None,
        timeout_seconds: float | None = None,
        limits: SandboxResourceLimits | None = None,
        secret_egress: SecretEgressContext | None = None,
    ) -> dict[str, Any]:
        del image, profile_id, limits
        if secret_egress is not None:
            raise RuntimeError("secret egress is not supported by HostRuntime")
        timeout = clamp_timeout_seconds(
            timeout_seconds,
            default=DEFAULT_TIMEOUT_SECONDS,
            maximum=MAX_TIMEOUT_SECONDS,
        )
        exec_spill_id = f"exec_{uuid4().hex[:8]}"
        spill_base = self._spill_base_dir(workspace, workdir)

        def _spill_factory(stream_name: str):
            assert spill_base is not None
            spill_dir = ensure_safe_spill_dir(spill_base)
            if spill_dir is None:
                raise OSError("unsafe symlink in workspace spill path")
            filename = f"{exec_spill_id}_{stream_name}.log"
            host_path = spill_dir / filename
            if host_path.is_symlink():
                raise OSError("unsafe symlink at spill target")
            virtual_path = f"{TOOL_OUTPUTS_VIRTUAL_PREFIX}/{filename}"
            return host_path, virtual_path, None

        proc = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE if stdin is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=workdir,
            env=env,
        )
        try:
            stdout_res, stderr_res = await communicate_bounded(
                proc,
                stdin_bytes=stdin.encode("utf-8") if stdin is not None else None,
                timeout=timeout,
                max_output_bytes=self._max_output_bytes,
                max_spill_bytes=self._max_spill_bytes,
                spill_factory=_spill_factory if spill_base is not None else None,
            )
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return {
                "exit_code": 124,
                "stdout": "",
                "stderr": "sandbox execution timed out",
                "runtime": "host",
            }
        except asyncio.CancelledError:
            proc.kill()
            await proc.wait()
            raise
        return build_bounded_exec_payload(
            exit_code=proc.returncode or 0,
            stdout_res=stdout_res,
            stderr_res=stderr_res,
            runtime_name="host",
            include_host_spill_path=True,
        )

    async def start_background(
        self,
        *,
        image: str | None = None,
        profile_id: str | None = None,
        command: list[str],
        workspace: SandboxWorkspace,
        job_id: str,
        timeout_seconds: float | None = None,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        limits: SandboxResourceLimits | None = None,
        callback_url: str | None = None,
        callback_token: str | None = None,
        session_id: str | None = None,
        secret_egress: SecretEgressContext | None = None,
    ) -> dict[str, Any]:
        del image, profile_id, limits
        if secret_egress is not None:
            raise RuntimeError("secret egress is not supported by HostRuntime")

        async def _cleanup(rec: dict[str, Any]) -> None:
            self._close_handles(rec)

        await self._job_manager.reclaim_slot(job_id, on_reclaim=_cleanup)
        timeout = clamp_timeout_seconds(
            timeout_seconds,
            default=DEFAULT_TIMEOUT_SECONDS,
            maximum=MAX_TIMEOUT_SECONDS,
        )
        job_dir = Path(workdir or ".") / ".jobs" / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        stdout_handle = (job_dir / "stdout.log").open("wb")
        stderr_handle = (job_dir / "stderr.log").open("wb")
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=stdout_handle,
            stderr=stderr_handle,
            cwd=workdir,
            env=env,
        )
        log_path = f"/workspace/.jobs/{job_id}/stdout.log"
        record = self._job_manager.register(
            job_id,
            {
                "job_id": job_id,
                "proc": proc,
                "stdout_handle": stdout_handle,
                "stderr_handle": stderr_handle,
                "state": "running",
                "exit_code": None,
                "message": "",
                "log_path": log_path,
                "session_id": session_id or "",
                "callback_url": callback_url or "",
                "callback_token": callback_token or "",
                "callback_sent": False,
                "workspace": {
                    "kind": workspace.kind,
                    "id": workspace.id,
                    "user_id": workspace.user_id or "",
                },
            },
        )
        await self._job_manager.spawn_watcher(record, self._await_background(job_id, timeout))
        return {
            "job_id": job_id,
            "state": "running",
            "log_path": log_path,
            "runtime": "host",
        }

    async def poll_job(
        self, job_id: str, *, workspace: SandboxWorkspace | None = None
    ) -> dict[str, Any]:
        return self._job_manager.poll(job_id, workspace=workspace)

    async def cancel_job(
        self, job_id: str, *, workspace: SandboxWorkspace | None = None
    ) -> dict[str, Any]:
        async def _stop(record: dict[str, Any]) -> None:
            proc = record.get("proc")
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            self._close_handles(record)

        return await self._job_manager.cancel(
            job_id, workspace=workspace, on_stop=_stop, poster=post_job_finished
        )

    async def filesystem(
        self,
        *,
        workspace: SandboxWorkspace,
        operation: str,
        parameters: dict[str, Any],
        profile_id: str | None = None,
        timeout_seconds: float | None = None,
        limits: SandboxResourceLimits | None = None,
    ) -> dict[str, Any]:
        del workspace, operation, parameters, profile_id, timeout_seconds, limits
        raise RuntimeError("HostRuntime filesystem execution is disabled")

    async def _await_background(self, job_id: str, timeout: float) -> None:
        record = self._jobs.get(job_id)
        if record is None:
            return
        proc = record["proc"]
        try:
            returncode = await asyncio.wait_for(proc.wait(), timeout=timeout)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            record["state"] = "timeout"
            record["exit_code"] = 124
            record["message"] = "sandbox execution timed out"
        except asyncio.CancelledError:
            return
        else:
            if record.get("state") == "cancelled":
                self._close_handles(record)
                return
            record["exit_code"] = int(returncode or 0)
            record["state"] = "completed" if record["exit_code"] == 0 else "failed"
        self._close_handles(record)
        await self._job_manager.fire_callback(record, poster=post_job_finished)

    async def revoke_plugin_credentials(self, user_id: str, pack_id: str) -> None:
        del user_id, pack_id

    @staticmethod
    def _close_handles(record: dict[str, Any]) -> None:
        for key in ("stdout_handle", "stderr_handle"):
            handle = record.get(key)
            if handle is not None:
                handle.close()
                record[key] = None
