"""Docker background container execution, restart recovery, and container cleanup."""

from __future__ import annotations

import asyncio
import json
import re
import shlex
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from core.config.models import SandboxProfileConfig
from core.container.jobs import BackgroundJobManager
from core.providers.container import SandboxResourceLimits, SandboxWorkspace

from apps.sandbox_runner.backends.docker.spec import DockerSpecBuilder, shell_join, workspace_path

# Strict charset & max 53 chars so ``atlas-job-{job_id}`` never truncates past 63 chars.
BACKGROUND_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,52}$")


async def force_remove(container_name: str) -> None:
    cleanup = await asyncio.create_subprocess_exec(
        "docker",
        "rm",
        "-f",
        container_name,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await cleanup.wait()


async def force_remove_many(container_ids: list[str]) -> None:
    cleanup = await asyncio.create_subprocess_exec(
        "docker",
        "rm",
        "-f",
        *container_ids,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await cleanup.wait()


async def cleanup_exited_containers(
    *, is_available: bool, skip_names: set[str] | None = None
) -> int:
    """Remove exited/dead ATLAS-managed containers; never touches running or uncollected ones."""
    if not is_available:
        return 0
    skip = skip_names or set()
    cmd = [
        "docker",
        "ps",
        "-a" if skip else "-aq",
        "--filter",
        "label=atlas.managed=true",
        "--filter",
        "status=exited",
        "--filter",
        "status=dead",
    ]
    if skip:
        cmd.extend(["--format", "{{.ID}}\t{{.Names}}"])
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await proc.communicate()
    if proc.returncode != 0:
        return 0
    ids: list[str] = []
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        raw = line.strip()
        if not raw:
            continue
        cid, _, cname = raw.partition("\t")
        if cname and cname in skip:
            continue
        ids.append(cid.strip())
    if not ids:
        return 0
    await force_remove_many(ids)
    return len(ids)


class DockerBackgroundController:
    """Manages detached Docker background jobs, restart recovery, and callbacks."""

    def __init__(
        self,
        *,
        storage_root: Path,
        spec: DockerSpecBuilder,
        job_manager: BackgroundJobManager,
        default_timeout_seconds: float,
        build_docker_args: Callable[..., list[str]],
        callback_poster: Callable[..., Awaitable[bool]],
        force_remove_fn: Callable[[str], Awaitable[None]] = force_remove,
    ) -> None:
        self._storage_root = storage_root
        self._spec = spec
        self._job_manager = job_manager
        self._default_timeout_seconds = default_timeout_seconds
        self._build_docker_args = build_docker_args
        self._callback_poster = callback_poster
        self._force_remove = force_remove_fn

    def prepare_background_args(
        self,
        *,
        ws_path: Path,
        job_id: str,
        image: str | None,
        workspace: SandboxWorkspace,
        command: list[str],
        workdir: str | None,
        env: dict[str, str] | None,
        limits: SandboxResourceLimits | None,
        container_name: str,
        kind: str = "background",
        session_id: str = "",
        log_path: str = "",
        timeout_seconds: float | None = None,
        started_at: int | None = None,
        has_secret_egress: bool = False,
        profile: SandboxProfileConfig | None = None,
    ) -> list[str]:
        self._spec.prepare_job_log_dir(ws_path, job_id)
        extra_labels = {
            "atlas.user_id": workspace.user_id or "",
            "atlas.session_id": session_id,
            "atlas.log_path": log_path,
            "atlas.timeout_s": str(int(timeout_seconds or self._default_timeout_seconds)),
            "atlas.started_at": str(int(started_at if started_at is not None else time.time())),
            "atlas.secret_egress": "1" if has_secret_egress else "0",
        }
        return self._build_docker_args(
            image=image,
            profile=profile,
            workspace=workspace,
            command=command,
            workdir=workdir,
            env=env,
            limits=limits,
            detached=True,
            container_name=container_name,
            kind=kind,
            job_id=job_id,
            extra_labels=extra_labels,
        )

    async def start(
        self,
        *,
        profile: SandboxProfileConfig,
        command: list[str],
        workspace: SandboxWorkspace,
        job_id: str,
        timeout: float,
        workdir: str | None,
        env: dict[str, str] | None,
        limits: SandboxResourceLimits | None,
        callback_url: str | None,
        callback_token: str | None,
        session_id: str | None,
    ) -> dict[str, Any]:
        if not BACKGROUND_JOB_ID_RE.fullmatch(job_id):
            raise ValueError(f"invalid background job_id: {job_id!r}")

        async def _reclaim(rec: dict[str, Any]) -> None:
            name = rec.get("container_name")
            if name:
                await self._force_remove(str(name))

        await self._job_manager.reclaim_slot(job_id, workspace=workspace, on_reclaim=_reclaim)
        ws_path = workspace_path(self._storage_root, workspace)
        log_rel = f".jobs/{job_id}"
        log_dir = shlex.quote(f"/workspace/{log_rel}")
        stdout_log = shlex.quote(f"/workspace/{log_rel}/stdout.log")
        stderr_log = shlex.quote(f"/workspace/{log_rel}/stderr.log")
        wrapped = [
            "sh",
            "-lc",
            f"mkdir -p {log_dir} && ({shell_join(command)}) > {stdout_log} 2> {stderr_log}",
        ]
        container_name = f"atlas-job-{job_id}"
        started_at = int(time.time())
        has_secret_egress = bool(env and "ATLAS_SECRET_EGRESS_CA" in env)
        args = await asyncio.to_thread(
            self.prepare_background_args,
            ws_path=ws_path,
            job_id=job_id,
            image=profile.image,
            profile=profile,
            workspace=workspace,
            command=wrapped,
            workdir=workdir,
            env=env,
            limits=limits,
            container_name=container_name,
            kind="background",
            session_id=session_id or "",
            log_path=f"/workspace/{log_rel}/stdout.log",
            timeout_seconds=timeout,
            started_at=started_at,
            has_secret_egress=has_secret_egress,
        )
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_bytes, stderr_bytes = await proc.communicate()
        if proc.returncode not in (0, None):
            return {
                "job_id": job_id,
                "state": "failed",
                "exit_code": proc.returncode,
                "stderr": stderr_bytes.decode("utf-8", errors="replace"),
                "log_path": f"/workspace/{log_rel}/stdout.log",
            }
        record = self._job_manager.register(
            job_id,
            {
                "job_id": job_id,
                "container_name": container_name,
                "state": "running",
                "exit_code": None,
                "message": "",
                "log_path": f"/workspace/{log_rel}/stdout.log",
                "session_id": session_id or "",
                "callback_url": callback_url or "",
                "callback_token": callback_token or "",
                "callback_sent": False,
                "workspace": {
                    "kind": workspace.kind,
                    "id": workspace.id,
                    "user_id": workspace.user_id or "",
                },
                "stdout_launch": stdout_bytes.decode("utf-8", errors="replace").strip(),
            },
        )
        await self._job_manager.spawn_watcher(record, self.await_job(job_id, timeout))
        return {
            "job_id": job_id,
            "state": "running",
            "log_path": record["log_path"],
            "runtime": "docker",
        }

    async def recover(
        self, *, is_available: bool, callback_url: str = "", callback_token: str = ""
    ) -> int:
        """Recover running or uncollected exited background jobs from Docker container labels."""
        if not is_available:
            return 0
        ps = await asyncio.create_subprocess_exec(
            "docker",
            "ps",
            "-aq",
            "--filter",
            "label=atlas.managed=true",
            "--filter",
            "label=atlas.kind=background",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        ps_out, _ = await ps.communicate()
        if ps.returncode != 0:
            return 0
        ids = [
            line.strip()
            for line in ps_out.decode("utf-8", errors="replace").splitlines()
            if line.strip()
        ]
        if not ids:
            return 0
        insp = await asyncio.create_subprocess_exec(
            "docker",
            "inspect",
            *ids,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        insp_out, _ = await insp.communicate()
        containers: list[Any] = []
        raw_json = insp_out.decode("utf-8", errors="replace").strip()
        if raw_json:
            try:
                parsed = json.loads(raw_json)
                if isinstance(parsed, list):
                    containers = parsed
            except json.JSONDecodeError:
                containers = []
        if not containers and insp.returncode != 0:
            # Fallback to per-container inspect when one ID disappeared mid-batch.
            for cid in ids:
                single = await asyncio.create_subprocess_exec(
                    "docker",
                    "inspect",
                    cid,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                one_out, _ = await single.communicate()
                if single.returncode != 0:
                    continue
                try:
                    one_parsed = json.loads(one_out.decode("utf-8", errors="replace") or "[]")
                except json.JSONDecodeError:
                    continue
                if isinstance(one_parsed, list):
                    containers.extend(one_parsed)
        now = time.time()
        recovered = 0
        for item in containers:
            if not isinstance(item, dict):
                continue
            labels = (item.get("Config") or {}).get("Labels") or {}
            state_info = item.get("State") or {}
            job_id = str(labels.get("atlas.job_id") or "").strip()
            container_name = str(item.get("Name") or "").lstrip("/") or str(item.get("Id") or "")
            if not job_id or job_id in self._job_manager.jobs:
                continue
            ws_kind, _, ws_id = str(labels.get("atlas.workspace") or "").partition(":")
            if ws_kind not in {"user", "session", "member"} or not ws_id:
                # Legacy/corrupted container without valid tenant metadata cannot be scoped.
                if not bool(state_info.get("Running")):
                    await self._force_remove(container_name)
                continue
            status = str(state_info.get("Status") or "").lower()
            running = bool(state_info.get("Running")) or status in {"running", "restarting"}
            had_secret_egress = str(labels.get("atlas.secret_egress") or "0") == "1"
            record = self._job_manager.register(
                job_id,
                {
                    "job_id": job_id,
                    "container_name": container_name,
                    "state": "running" if running else "failed",
                    "exit_code": None,
                    "message": "",
                    "log_path": str(
                        labels.get("atlas.log_path") or f"/workspace/.jobs/{job_id}/stdout.log"
                    ),
                    "session_id": str(labels.get("atlas.session_id") or ""),
                    "callback_url": callback_url,
                    "callback_token": callback_token,
                    "callback_sent": False,
                    "workspace": {
                        "kind": ws_kind,
                        "id": ws_id,
                        "user_id": str(labels.get("atlas.user_id") or ""),
                    },
                    "recovered": True,
                    "had_secret_egress": had_secret_egress,
                },
            )
            if running:
                try:
                    timeout_s = float(
                        labels.get("atlas.timeout_s") or self._default_timeout_seconds
                    )
                except ValueError:
                    timeout_s = self._default_timeout_seconds
                try:
                    started_at = float(labels.get("atlas.started_at") or now)
                except ValueError:
                    started_at = now
                remaining = max(1.0, (started_at + timeout_s) - now)
                await self._job_manager.spawn_watcher(record, self.await_job(job_id, remaining))
            else:
                raw_exit = state_info.get("ExitCode")
                try:
                    exit_code = int(raw_exit) if raw_exit is not None else 1
                except (TypeError, ValueError):
                    exit_code = 1
                state_error = str(state_info.get("Error") or "").strip()
                oom_killed = bool(state_info.get("OOMKilled"))
                failed_status = status in {"dead", "created"} or oom_killed or bool(state_error)
                record["exit_code"] = exit_code if (not failed_status or exit_code != 0) else 1
                record["state"] = "failed" if failed_status or exit_code != 0 else "completed"
                if oom_killed:
                    record["message"] = "sandbox container killed (OOM)"
                elif status in {"dead", "created"}:
                    record["message"] = f"sandbox container ended in state {status}"
                elif state_error:
                    record["message"] = state_error
                elif had_secret_egress and record["state"] != "completed":
                    record["message"] = (
                        "sandbox runner restarted; protected egress credentials were revoked"
                    )

                async def _remove_after_callback(rec: dict[str, Any]) -> None:
                    await self._force_remove(str(rec["container_name"]))

                await self._job_manager.spawn_callback(
                    record,
                    poster=self._callback_poster,
                    on_success=_remove_after_callback,
                )
            recovered += 1
        return recovered

    async def await_job(self, job_id: str, timeout: float) -> None:
        record = self._job_manager.jobs.get(job_id)
        if record is None:
            return
        wait = await asyncio.create_subprocess_exec(
            "docker",
            "wait",
            str(record["container_name"]),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_bytes, _ = await asyncio.wait_for(wait.communicate(), timeout=timeout)
        except TimeoutError:
            wait.kill()
            await wait.wait()
            await self._force_remove(str(record["container_name"]))
            if record.get("state") == "cancelled":
                return
            record["state"] = "timeout"
            record["exit_code"] = 124
            record["message"] = "sandbox execution timed out"
        except asyncio.CancelledError:
            wait.kill()
            await wait.wait()
            return
        else:
            if record.get("state") == "cancelled":
                return
            text = stdout_bytes.decode("utf-8", errors="replace").strip()
            try:
                record["exit_code"] = int(text.splitlines()[-1]) if text else 0
            except ValueError:
                record["exit_code"] = 1
            record["state"] = "completed" if record["exit_code"] == 0 else "failed"
            if record.get("had_secret_egress") and record["state"] != "completed":
                record["message"] = (
                    "sandbox runner restarted; protected egress credentials were revoked"
                )
            await self._force_remove(str(record["container_name"]))
        await self._job_manager.fire_callback(record, poster=self._callback_poster)
