"""Non-executing sandbox fake for WebSocket tool-flow tests."""

from __future__ import annotations

import ast
from typing import Any

from core.providers.container import SandboxWorkspace


class ScriptedSandboxRuntime:
    uses_workspace_mount = True
    supports_secret_egress = False

    def __init__(self) -> None:
        self.background_jobs: dict[str, dict[str, Any]] = {}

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
        limits: Any = None,
        secret_egress: Any = None,
    ) -> dict[str, Any]:
        del image, profile_id, workspace, env, workdir, timeout_seconds, limits
        if secret_egress is not None:
            raise RuntimeError("secret egress is not supported by ScriptedSandboxRuntime")
        stdout = ""
        if (
            len(command) == 3
            and command[:2] in (["bash", "-lc"], ["sh", "-lc"])
            and command[2].strip().startswith("echo ")
        ):
            stdout = f"{command[2].strip().removeprefix('echo ').strip()}\n"
        elif command == ["python", "-"] and stdin:
            module = ast.parse(stdin)
            for node in module.body:
                if (
                    isinstance(node, ast.Expr)
                    and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Name)
                    and node.value.func.id == "print"
                ):
                    values = [ast.literal_eval(argument) for argument in node.value.args]
                    stdout += " ".join(str(value) for value in values) + "\n"
        return {
            "exit_code": 0,
            "stdout": stdout,
            "stderr": "",
            "runtime": "sandbox-fake",
        }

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
        limits: Any = None,
        callback_url: str | None = None,
        callback_token: str | None = None,
        session_id: str | None = None,
        secret_egress: Any = None,
    ) -> dict[str, Any]:
        del image, profile_id, command, timeout_seconds, workdir, env, limits
        if secret_egress is not None:
            raise RuntimeError("secret egress is not supported by ScriptedSandboxRuntime")
        record = {
            "job_id": job_id,
            "state": "running",
            "log_path": f"/workspace/.jobs/{job_id}/stdout.log",
            "session_id": session_id or "",
            "callback_url": callback_url or "",
            "callback_token": callback_token or "",
            "workspace": workspace,
        }
        self.background_jobs[job_id] = record
        return {
            "job_id": job_id,
            "state": "running",
            "log_path": record["log_path"],
            "runtime": "sandbox-fake",
        }

    async def poll_job(
        self, job_id: str, *, workspace: SandboxWorkspace | None = None
    ) -> dict[str, Any]:
        record = self.background_jobs.get(job_id)
        if record is None:
            return {"job_id": job_id, "state": "unknown", "message": "job not found"}
        if workspace is not None:
            owner = record.get("workspace")
            if isinstance(owner, SandboxWorkspace) and (
                owner.kind != workspace.kind or owner.id != workspace.id
            ):
                return {"job_id": job_id, "state": "unknown", "message": "job not found"}
        return dict(record)

    async def cancel_job(
        self, job_id: str, *, workspace: SandboxWorkspace | None = None
    ) -> dict[str, Any]:
        record = self.background_jobs.get(job_id)
        if record is None:
            return {"job_id": job_id, "state": "unknown", "message": "job not found"}
        if workspace is not None:
            owner = record.get("workspace")
            if isinstance(owner, SandboxWorkspace) and (
                owner.kind != workspace.kind or owner.id != workspace.id
            ):
                return {"job_id": job_id, "state": "unknown", "message": "job not found"}
        record["state"] = "cancelled"
        return dict(record)

    async def filesystem(
        self,
        *,
        workspace: SandboxWorkspace,
        operation: str,
        parameters: dict[str, Any],
        profile_id: str | None = None,
        timeout_seconds: float | None = None,
        limits: Any = None,
    ) -> dict[str, Any]:
        del workspace, operation, parameters, profile_id, timeout_seconds, limits
        return {"ok": False, "error": "filesystem not scripted"}

    async def revoke_plugin_credentials(self, user_id: str, pack_id: str) -> None:
        del user_id, pack_id
