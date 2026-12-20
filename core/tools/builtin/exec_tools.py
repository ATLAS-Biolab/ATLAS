"""Builtin execution tools."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from core.config.exec_timeouts import (
    DEFAULT_TIMEOUT_SECONDS,
    clamp_timeout_minutes,
    sanitize_job_id,
)
from core.config.models import DEFAULT_EXEC_MAX_OUTPUT_BYTES, DEFAULT_EXEC_MAX_SPILL_BYTES
from core.container.output_cap import cap_and_spill_text, format_truncation_notice
from core.filesystem.quota import note_workspace_write
from core.providers.container import SandboxRuntime
from core.skills.mounts import (
    agent_skill_ids_from_ports,
    effective_plugin_pack_ids_from_ports,
    skill_visibility_scope_from_ports,
)
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.builtin.shell_quota import refuse_exec_if_quota_full, shell_may_write
from core.tools.containerized import ContainerizedTool
from core.tools.output_budget import (
    TOOL_OUTPUTS_DIR_NAME,
    TOOL_OUTPUTS_VIRTUAL_PREFIX,
    relocate_exec_spill_path,
    strip_ansi,
    write_spill_text,
)
from core.tools.paths import (
    PathEscapeError,
    materialize_virtual_paths,
    mentions_personal_data,
    redact_host_paths,
    resolve_workspace_path,
    workspace_root,
)
from core.tools.remark import REMARK_PROPERTY, apply_remark


def _format_truncated_stream(
    raw: str,
    *,
    stream_name: str,
    total_bytes: int,
    spill_path: str | None,
    spill_capped: bool,
    ctx: ToolExecutionContext,
) -> tuple[str, dict[str, Any] | None]:
    redacted = strip_ansi(
        redact_host_paths(raw, ctx.storage_root, ctx.workspace_scope, user_id=ctx.user_id)
    ).rstrip()
    notice = format_truncation_notice(
        stream_name, total_bytes=total_bytes, spill_path=spill_path, spill_capped=spill_capped
    )
    meta = (
        {
            "stream": stream_name,
            "path": spill_path,
            "total_bytes": total_bytes,
            "capped": spill_capped,
        }
        if spill_path
        else None
    )
    return (f"{notice}\n{redacted}" if redacted else notice), meta


def _prepare_stream_for_output(
    raw: str,
    *,
    stream_name: str,
    result: dict[str, Any] | None,
    ctx: ToolExecutionContext,
    exec_spill_id: str,
    max_output_bytes: int,
) -> tuple[str, dict[str, Any] | None]:
    if bool(result and result.get(f"{stream_name}_truncated")) and result is not None:
        total_bytes = int(result.get(f"{stream_name}_total_bytes") or len(raw.encode("utf-8")))
        spill_path = relocate_exec_spill_path(
            ctx.storage_root,
            ctx.workspace_scope,
            stream_name=stream_name,
            exec_spill_id=exec_spill_id,
            spill_path=result.get(f"{stream_name}_spill_path"),
            spill_host_path=result.get(f"{stream_name}_spill_host_path"),
        )
        return _format_truncated_stream(
            raw,
            stream_name=stream_name,
            total_bytes=total_bytes,
            spill_path=spill_path,
            spill_capped=bool(result.get(f"{stream_name}_spill_capped")),
            ctx=ctx,
        )

    # Fallback cap + workspace spill for mock/legacy runtimes that did not bound stdout/stderr.
    if max_output_bytes > 0 and len(raw.encode("utf-8", errors="replace")) > max_output_bytes:
        ws_root = workspace_root(ctx.storage_root, ctx.workspace_scope)
        capped = cap_and_spill_text(
            raw,
            stream_name=stream_name,
            max_bytes=max_output_bytes,
            max_spill_bytes=DEFAULT_EXEC_MAX_SPILL_BYTES,
            spill_dir=ws_root / ".jobs" / TOOL_OUTPUTS_DIR_NAME,
            virtual_spill_dir=TOOL_OUTPUTS_VIRTUAL_PREFIX,
            filename=f"{exec_spill_id}_{stream_name}.log",
        )
        return _format_truncated_stream(
            capped.text,
            stream_name=stream_name,
            total_bytes=capped.total_bytes,
            spill_path=capped.spill_path,
            spill_capped=capped.spill_capped,
            ctx=ctx,
        )

    cleaned = strip_ansi(
        redact_host_paths(raw, ctx.storage_root, ctx.workspace_scope, user_id=ctx.user_id)
    ).rstrip()
    return cleaned, None


def _format_exec_output(
    *,
    kind: str,
    command_or_label: str,
    exit_code: int,
    stdout: str,
    stderr: str,
    ctx: ToolExecutionContext,
    result: dict[str, Any] | None = None,
    max_output_bytes: int = DEFAULT_EXEC_MAX_OUTPUT_BYTES,
) -> ToolOutput:
    exec_spill_id = f"exec_{uuid4().hex[:8]}"
    stdout_text, stdout_spill = _prepare_stream_for_output(
        stdout,
        stream_name="stdout",
        result=result,
        ctx=ctx,
        exec_spill_id=exec_spill_id,
        max_output_bytes=max_output_bytes,
    )
    stderr_text, stderr_spill = _prepare_stream_for_output(
        stderr,
        stream_name="stderr",
        result=result,
        ctx=ctx,
        exec_spill_id=exec_spill_id,
        max_output_bytes=max_output_bytes,
    )
    parts = [f"$ {command_or_label}", f"exit_code={exit_code}"]
    if stdout_text.strip():
        parts.append("--- stdout ---")
        parts.append(stdout_text)
    if stderr_text.strip():
        parts.append("--- stderr ---")
        parts.append(stderr_text)
    if not stdout_text.strip() and not stderr_text.strip():
        parts.append("(no stdout/stderr)")
    body = "\n".join(parts)
    if exit_code == 0:
        summary = f"{kind} exit 0"
    else:
        hint = (stderr_text or stdout_text).strip().splitlines()
        first = hint[0].strip() if hint else "no output"
        if len(first) > 120:
            first = first[:117] + "..."
        summary = f"{kind} exit {exit_code}: {first}"
    # If one stream spilled (>256 KiB) while the sibling stream has >1 KiB content, spill the
    # sibling too so ToolExecutor's existing-spill preview never loses e.g. a stderr traceback.
    if (stdout_spill is None) != (stderr_spill is None):
        s_name, s_text = (
            ("stdout", stdout_text) if stdout_spill is None else ("stderr", stderr_text)
        )
        s_bytes = len(s_text.encode("utf-8", errors="replace"))
        if s_bytes > 1_024 and (
            s_path := write_spill_text(
                ctx.storage_root,
                ctx.workspace_scope,
                tool_name=exec_spill_id,
                ref_id=s_name,
                content=s_text,
                ext="log",
                format_json=False,
                append_nonce=False,
            )
        ):
            s_meta = {"stream": s_name, "path": s_path, "total_bytes": s_bytes, "capped": False}
            if stdout_spill is None:
                stdout_spill = s_meta
            else:
                stderr_spill = s_meta
    exec_spills = [meta for meta in (stdout_spill, stderr_spill) if meta is not None]
    return ToolOutput(
        summary=summary,
        details=body,
        details_format="text",
        is_error=exit_code != 0,
        extra_data={"_exec_spills": exec_spills} if exec_spills else {},
    )


def _is_subagent_context(ctx: ToolExecutionContext) -> bool:
    ident = ctx.turn_identity
    return bool(ident.subagent_run_id) or ident.agent_depth > 0


class BashTool(ContainerizedTool):
    name = "bash"
    description = (
        "Run a shell command in a fresh sandbox process. Set run_in_background for "
        "multi-minute jobs; do not sleep or poll — a completion notice arrives automatically."
    )
    _sync_only_description = "Run a shell command synchronously in a fresh sandbox process."
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="auto",
        timeout_seconds=None,
    )

    def __init__(
        self,
        runtime: SandboxRuntime | None = None,
        *,
        allow_background: bool = True,
        hpc_job_index: Any | None = None,
        storage_quota: Any | None = None,
        plugin_credential_resolver: Any | None = None,
    ) -> None:
        super().__init__(
            runtime=runtime,
            storage_quota=storage_quota,
            plugin_credential_resolver=plugin_credential_resolver,
        )
        self._allow_background = bool(allow_background)
        self._hpc_job_index = hpc_job_index
        if not self._allow_background:
            self.description = self._sync_only_description

    def get_schema(self) -> dict:
        timeout_prop: dict[str, Any] = {"type": "integer", "minimum": 1, "maximum": 60}
        timeout_prop["default"] = 15
        if self._allow_background:
            timeout_prop["description"] = "Foreground wait cap or background TTL"
        properties: dict[str, Any] = {
            "command": {"type": "string"},
            "workdir": {"type": "string", "default": "/workspace"},
            "timeout_minutes": timeout_prop,
        }
        if self._allow_background:
            properties["run_in_background"] = {
                "type": "boolean",
                "default": False,
                "description": "Detach and return job_id immediately",
            }
            properties["background_name"] = {
                "type": "string",
                "description": (
                    "Short ASCII job slug (letters, digits, _, -; ≤64 chars; "
                    "auto-assigned if omitted)"
                ),
            }
        properties["plugin_ids"] = {
            "type": "array",
            "maxItems": 16,
            "items": {"type": "string"},
            "description": "Plugin/skill pack ids to inject credentials for",
        }
        properties.update(REMARK_PROPERTY)
        return {
            "type": "object",
            "properties": properties,
            "required": ["command", "remark"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        command = str(parameters.get("command", ""))
        workdir = parameters.get("workdir")
        timeout_seconds = clamp_timeout_minutes(parameters.get("timeout_minutes"))
        raw_bg = parameters.get("run_in_background")
        run_in_background = (
            raw_bg.strip().lower() == "true" if isinstance(raw_bg, str) else bool(raw_bg)
        )
        if run_in_background and (not self._allow_background or _is_subagent_context(ctx)):
            yield apply_remark(
                ToolOutput(
                    summary="background bash disabled in subagent",
                    details=(
                        "Subagents already run asynchronously in the background and cannot "
                        "launch detached bash jobs (run_in_background=true). Run the command "
                        "synchronously, or invoke multiple bash calls in parallel within one turn."
                    ),
                    details_format="text",
                    is_error=True,
                ),
                parameters,
            )
            return
        try:
            if workdir:
                resolve_workspace_path(
                    ctx.storage_root,
                    ctx.workspace_scope,
                    str(workdir),
                    user_id=ctx.user_id,
                    allowed_plugin_ids=effective_plugin_pack_ids_from_ports(ctx.ports),
                    skill_scope=skill_visibility_scope_from_ports(ctx.ports),
                )
        except PathEscapeError as exc:
            yield ToolOutput(summary="invalid workdir", details=str(exc), is_error=True)
            return
        may_write = shell_may_write(command)
        if may_write:
            if blocked := await refuse_exec_if_quota_full(ctx, storage_quota=self._storage_quota):
                yield apply_remark(blocked, parameters)
                return
            note_workspace_write(ctx.ports, personal=mentions_personal_data(command, workdir))
        try:
            if run_in_background:
                yield apply_remark(
                    await self._start_background(
                        ctx,
                        command=command,
                        workdir=str(workdir) if workdir else "/workspace",
                        timeout_seconds=timeout_seconds,
                        background_name=parameters.get("background_name"),
                        plugin_ids=parameters.get("plugin_ids"),
                    ),
                    parameters,
                )
                return
            result = await self.exec_in_container(
                ctx,
                self._shell_command(command),
                plugin_ids=parameters.get("plugin_ids"),
                workdir=str(workdir) if workdir else "/workspace",
                timeout_seconds=timeout_seconds,
            )
        except Exception as exc:  # noqa: BLE001 — tool boundary; do not abort the turn
            yield apply_remark(
                ToolOutput(
                    summary="background job failed" if run_in_background else "bash failed",
                    details=str(exc),
                    details_format="text",
                    is_error=True,
                ),
                parameters,
            )
            return
        yield apply_remark(
            _format_exec_output(
                kind="bash",
                command_or_label=command,
                exit_code=int(result.get("exit_code", 1)),
                stdout=str(result.get("stdout", "")),
                stderr=str(result.get("stderr", "")),
                ctx=ctx,
                result=result,
            ),
            parameters,
        )

    async def _start_background(
        self,
        ctx: ToolExecutionContext,
        *,
        command: str,
        workdir: str,
        timeout_seconds: float,
        background_name: object,
        plugin_ids: list[str] | None = None,
    ) -> ToolOutput:
        from datetime import UTC, datetime

        from core.hpc.jobs import HpcJobIndexService
        from core.providers.hpc import JobHandle
        from core.tools.builtin.hpc_tools import job_index_scope, public_job_input, record_job_index

        preferred = sanitize_job_id(str(background_name) if background_name else "")
        slug = preferred[:30] if preferred else "bash"
        # 全局唯一不可猜测的运行时 job_id（≤43 字符，保证 atlas-job-{job_id} 不超 63 字符且跨租户不撞车）；
        # 人类/模型可读名称保留在 job_name 字段中。
        candidate = f"{slug}_{uuid4().hex[:12]}"
        job_name = preferred or candidate
        index = self._hpc_job_index or ctx.tool_services.hpc_job_index
        index_scope = job_index_scope(ctx)
        if isinstance(index, HpcJobIndexService):
            job_id = index.allocate_job_id(index_scope, candidate)
        else:
            job_id = candidate
        submitted_at = datetime.now(UTC).isoformat(timespec="seconds")
        job_input = public_job_input({"command": command} if command else None)

        async def _record(jid: str, st: str, lp: str, msg: str) -> None:
            await record_job_index(
                ctx,
                handle=JobHandle(service="sandbox", job_id=jid),
                job_name=job_name,
                state=st,
                submitted_at=submitted_at,
                message=msg,
                kind="sandbox",
                session_id=ctx.session_id,
                log_path=lp,
                user_id=ctx.user_id,
                output_dir=workdir,
                input=job_input,
                workspace_kind=ctx.workspace_scope.kind,
                workspace_id=ctx.workspace_scope.id,
                hpc_job_index=self._hpc_job_index,
            )

        # Pre-register before launch so fast-exiting callbacks pass require_known_record=True.
        await _record(job_id, "running", f"/workspace/.jobs/{job_id}/stdout.log", "")
        try:
            result = await self.start_background_in_container(
                ctx,
                self._shell_command(command),
                job_id=job_id,
                plugin_ids=plugin_ids,
                workdir=workdir,
                timeout_seconds=timeout_seconds,
            )
        except Exception:
            if isinstance(index, HpcJobIndexService):
                index.update(
                    index_scope,
                    job_id,
                    state="failed",
                    message="sandbox background launch failed",
                    collected=True,
                    reported=True,
                )
            raise
        returned_job_id = str(result.get("job_id") or job_id)
        state = str(result.get("state") or "running")
        log_path = str(result.get("log_path") or f"/workspace/.jobs/{returned_job_id}/stdout.log")
        launch_msg = str(result.get("stderr") or result.get("message") or "")
        if returned_job_id != job_id:
            await _record(returned_job_id, state, log_path, launch_msg)
            job_id = returned_job_id
        elif isinstance(index, HpcJobIndexService):
            existing = index.get(index_scope, job_id)
            if existing is not None and not existing.collected and not existing.is_terminal:
                patch = {
                    k: v
                    for k, v, cur in (
                        ("state", state, existing.state),
                        ("log_path", log_path, existing.log_path),
                        ("message", launch_msg, existing.message),
                    )
                    if v and v != cur
                }
                if patch:
                    index.update(index_scope, job_id, **patch)
        payload = {
            "job_id": job_id,
            "kind": "sandbox",
            "state": state,
            "log_path": log_path,
        }
        failed = state in {"failed", "timeout", "cancelled"}
        details = "\n".join(
            [
                f"background job {job_id} started (sandbox bash)",
                f"status: {state}",
                f"log: {log_path}",
                "You will be notified when this job finishes. Do not sleep or poll.",
            ]
        )
        if result.get("stderr"):
            details = f"{details}\n--- stderr ---\n{result.get('stderr')}"
        return ToolOutput(
            summary=(
                f"background job {job_id} failed" if failed else f"background job {job_id} started"
            ),
            details=details,
            details_format="text",
            is_error=failed,
            extra_data={"job": payload},
        )


class PythonTool(ContainerizedTool):
    name = "python"
    description = "Run Python code synchronously in a fresh sandbox process (15 min hard timeout)."
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="auto",
        timeout_seconds=None,
    )

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "workdir": {"type": "string", "default": "/workspace"},
                "plugin_ids": {
                    "type": "array",
                    "maxItems": 16,
                    "items": {"type": "string"},
                    "description": "Plugin/skill pack ids to inject credentials for",
                },
                **REMARK_PROPERTY,
            },
            "required": ["code", "remark"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        code = str(parameters.get("code", ""))
        workdir = str(parameters.get("workdir") or "/workspace")
        try:
            resolve_workspace_path(
                ctx.storage_root,
                ctx.workspace_scope,
                workdir,
                user_id=ctx.user_id,
                allowed_plugin_ids=effective_plugin_pack_ids_from_ports(ctx.ports),
                skill_scope=skill_visibility_scope_from_ports(ctx.ports),
            )
        except PathEscapeError as exc:
            yield ToolOutput(summary="invalid workdir", details=str(exc), is_error=True)
            return
        if blocked := await refuse_exec_if_quota_full(ctx, storage_quota=self._storage_quota):
            yield apply_remark(blocked, parameters)
            return
        note_workspace_write(ctx.ports, personal=mentions_personal_data(code, workdir))
        ws_root = workspace_root(ctx.storage_root, ctx.workspace_scope)
        script_name = f"_atlas_run_{uuid4().hex[:8]}.py"
        script_host = ws_root / script_name
        # HostRuntime has no /workspace mount — rewrite virtual paths inside code.
        uses_mount = bool(getattr(self.runtime, "uses_workspace_mount", False))
        runnable = code
        if not uses_mount:
            runnable = materialize_virtual_paths(
                code,
                ctx.storage_root,
                ctx.workspace_scope,
                user_id=ctx.user_id,
                allowed_plugin_ids=effective_plugin_pack_ids_from_ports(ctx.ports),
                allowed_agent_skill_ids=agent_skill_ids_from_ports(ctx.ports),
            )
        script_host.write_text(runnable, encoding="utf-8")
        command = ["python", "-"] if uses_mount else [sys.executable, str(script_host)]
        try:
            result = await self.exec_in_container(
                ctx,
                command,
                workdir=workdir,
                stdin=code if command[-1] == "-" else None,
                plugin_ids=parameters.get("plugin_ids"),
                timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
            )
        except Exception as exc:  # noqa: BLE001 — tool boundary; do not abort the turn
            yield apply_remark(
                ToolOutput(
                    summary="python failed",
                    details=str(exc),
                    details_format="text",
                    is_error=True,
                ),
                parameters,
            )
            return
        finally:
            script_host.unlink(missing_ok=True)
        label = code.strip().splitlines()[0] if code.strip() else "(empty)"
        label = label[:77] + "..." if len(label) > 80 else label
        yield apply_remark(
            _format_exec_output(
                kind="python",
                command_or_label=label,
                exit_code=int(result.get("exit_code", 1)),
                stdout=str(result.get("stdout", "")),
                stderr=str(result.get("stderr", "")),
                ctx=ctx,
                result=result,
            ),
            parameters,
        )
