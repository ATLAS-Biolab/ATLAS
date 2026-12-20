"""Built-in agent tools for user-managed remote SSH compute hosts (Tool Protocol)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.filesystem.quota import StorageQuotaExceededError, note_workspace_write
from core.filesystem.service import INTERNAL_WORKSPACE_DIRS
from core.hpc.jobs import HpcJobIndexService
from core.providers.hpc import JobHandle, JobResources, JobState
from core.providers.remote_compute import (
    ComputeHostCredentials,
    ComputeHostSpec,
    RemoteComputeError,
    RemoteComputeProvider,
    RemoteJobHandle,
    RemoteJobSpec,
)
from core.remote_compute.spec import (
    compute_host_credentials_from_secret,
    compute_host_spec_from_binding,
)
from core.resources.models import ResourceBinding, ResourceScope, ResourceScopeType
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput, ToolServices
from core.tools.builtin.hpc_tools import job_index_scope, record_job_index
from core.tools.paths import (
    PathEscapeError,
    is_data_virtual_path,
    normalize_workspace_path,
    resolve_workspace_path,
)
from core.tools.registry import ToolRegistry
from core.tools.remark import REMARK_PROPERTY, apply_remark

SSH_TOOL_NAMES: frozenset[str] = frozenset(
    {"ssh_hosts", "ssh_exec", "ssh_submit", "ssh_job", "ssh_sync"}
)


class SshHostsTool:
    name = "ssh_hosts"
    description = (
        "List enabled remote SSH compute hosts (cached specs, GPU, scheduler, notes). Read-only."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=60.0,
    )

    def __init__(
        self,
        *,
        remote_compute: RemoteComputeProvider | None = None,
        resource_repository: Any | None = None,
        resource_secrets: Any | None = None,
    ) -> None:
        self._remote_compute = remote_compute
        self._resource_repository = resource_repository
        self._resource_secrets = resource_secrets

    def get_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "host": {
                    "type": "string",
                    "description": "Host slug or resource_id",
                },
                "refresh": {
                    "type": "boolean",
                    "default": False,
                    "description": "Live SSH probe (requires host)",
                },
            },
            "additionalProperties": False,
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        bindings = await _list_user_compute_hosts(ctx, bound_repo=self._resource_repository)
        target = str(parameters.get("host") or "").strip()
        refresh = bool(parameters.get("refresh"))

        if target:
            binding = _match_host(bindings, target)
            if binding is None:
                yield _error_output(f"unknown compute_host: {target}")
                return
            if refresh:
                try:
                    provider = _require_provider(ctx, bound_provider=self._remote_compute)
                    spec, creds = await _resolve_spec_and_creds(
                        ctx, binding, bound_secrets=self._resource_secrets
                    )
                    probed = await provider.probe(spec, creds, trust_on_first_use=False)
                    payload = probed.to_dict()
                    payload["slug"] = binding.slug
                    payload["resource_id"] = binding.id
                    yield ToolOutput(
                        summary=f"probed {binding.slug}: {probed.hostname or spec.host}",
                        details=json.dumps(payload, ensure_ascii=False, indent=2),
                        details_format="json",
                    )
                    return
                except RemoteComputeError as exc:
                    yield _error_output(f"{exc.code}: {exc}")
                    return
            entry = _host_view(binding)
            yield ToolOutput(
                summary=f"host {binding.slug} ({entry['host']}:{entry['port']})",
                details=json.dumps(entry, ensure_ascii=False, indent=2),
                details_format="json",
            )
            return

        views = [_host_view(item) for item in bindings]
        summary = (
            f"{len(views)} SSH compute host(s)" if views else "no SSH compute hosts configured"
        )
        yield ToolOutput(
            summary=summary,
            details=json.dumps(views, ensure_ascii=False, indent=2),
            details_format="json",
        )


class SshExecTool:
    name = "ssh_exec"
    description = (
        "Run a short non-interactive shell command on a host from ssh_hosts "
        "(requires confirmation; use ssh_submit for long jobs)."
    )
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="confirm",
        timeout_seconds=None,
    )

    def __init__(
        self,
        *,
        remote_compute: RemoteComputeProvider | None = None,
        resource_repository: Any | None = None,
        resource_secrets: Any | None = None,
    ) -> None:
        self._remote_compute = remote_compute
        self._resource_repository = resource_repository
        self._resource_secrets = resource_secrets

    def get_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "command": {"type": "string"},
                "workdir": {"type": "string", "description": "Default: host workdir"},
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 600,
                    "default": 120,
                },
                "env": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Non-secret vars",
                },
                **REMARK_PROPERTY,
            },
            "required": ["host", "command", "remark"],
            "additionalProperties": False,
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return True

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        try:
            provider = _require_provider(ctx, bound_provider=self._remote_compute)
            binding = await _require_host_binding(
                ctx, str(parameters.get("host") or ""), bound_repo=self._resource_repository
            )
            spec, creds = await _resolve_spec_and_creds(
                ctx, binding, bound_secrets=self._resource_secrets
            )
            command = str(parameters.get("command") or "")
            workdir = str(parameters.get("workdir") or "").strip() or None
            timeout_s = parameters.get("timeout_seconds")
            env = parameters.get("env") if isinstance(parameters.get("env"), dict) else None
            result = await provider.exec(
                spec,
                creds,
                command=command,
                workdir=workdir,
                timeout_s=float(timeout_s) if timeout_s is not None else None,
                env={str(k): str(v) for k, v in env.items()} if env else None,
            )
        except RemoteComputeError as exc:
            yield apply_remark(_error_output(f"{exc.code}: {exc}"), parameters)
            return

        lines = [
            f"[{spec.slug}] $ {command}",
            f"exit_code={result.exit_code} duration={result.duration_s}s",
        ]
        if result.stdout.strip():
            lines.extend(["--- stdout ---", result.stdout.rstrip()])
        if result.stderr.strip():
            lines.extend(["--- stderr ---", result.stderr.rstrip()])
        if not result.stdout.strip() and not result.stderr.strip():
            lines.append("(no stdout/stderr)")
        if result.truncated:
            lines.append("(output truncated to fit context budget)")
        summary = f"ssh_exec[{spec.slug}] exit {result.exit_code}"
        yield apply_remark(
            ToolOutput(
                summary=summary,
                details="\n".join(lines),
                details_format="text",
                is_error=result.exit_code != 0,
            ),
            parameters,
        )


class SshSubmitTool:
    name = "ssh_submit"
    description = (
        "Submit an async job on an ssh_hosts host (Slurm/detached; requires confirmation). "
        "Returns job_id; notifies (no polling)."
    )
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="confirm",
        timeout_seconds=None,
    )

    def __init__(
        self,
        *,
        remote_compute: RemoteComputeProvider | None = None,
        resource_repository: Any | None = None,
        resource_secrets: Any | None = None,
        hpc_job_index: Any | None = None,
    ) -> None:
        self._remote_compute = remote_compute
        self._resource_repository = resource_repository
        self._resource_secrets = resource_secrets
        self._hpc_job_index = hpc_job_index

    def get_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "job_name": {"type": "string"},
                "command": {"type": "string"},
                "workdir": {"type": "string"},
                "scheduler": {
                    "type": "string",
                    "enum": ["auto", "slurm", "none"],
                    "default": "auto",
                },
                "push_files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Upload /workspace|/data to workdir",
                },
                "resources": {
                    "type": "object",
                    "description": "Slurm only",
                    "properties": {
                        "cpus": {"type": "integer", "minimum": 1},
                        "gpus": {"type": "integer", "minimum": 0},
                        "mem_gb": {"type": "number", "minimum": 0.5},
                        "walltime_s": {"type": "integer", "minimum": 60},
                        "queue": {"type": "string", "description": "Slurm partition"},
                    },
                },
                "env": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Non-secret",
                },
                **REMARK_PROPERTY,
            },
            "required": ["host", "command", "remark"],
            "additionalProperties": False,
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return True

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        try:
            provider = _require_provider(ctx, bound_provider=self._remote_compute)
            binding = await _require_host_binding(
                ctx, str(parameters.get("host") or ""), bound_repo=self._resource_repository
            )
            spec, creds = await _resolve_spec_and_creds(
                ctx, binding, bound_secrets=self._resource_secrets
            )
            workdir = str(parameters.get("workdir") or "").strip() or spec.workdir
            push_list = parameters.get("push_files") or []
            pushed_files: list[str] = []
            if isinstance(push_list, list) and push_list:
                local_pairs = _collect_local_push_paths(ctx, [str(p) for p in push_list])
                sync_res = await provider.push_files(
                    spec, creds, local_paths=local_pairs, remote_dir=workdir
                )
                if sync_res.errors:
                    yield apply_remark(
                        _error_output("push failed before submit: " + "; ".join(sync_res.errors)),
                        parameters,
                    )
                    return
                pushed_files = list(sync_res.files)

            job_name = str(parameters.get("job_name") or "").strip() or f"ssh_{uuid4().hex[:6]}"
            job_id = _allocate_job_id(
                ctx, f"ssh_{uuid4().hex[:8]}", bound_job_index=self._hpc_job_index
            )
            sched_raw = str(parameters.get("scheduler") or "auto").strip().lower()
            scheduler = sched_raw if sched_raw in {"auto", "slurm", "none"} else "auto"
            resources = JobResources.from_dict(
                parameters.get("resources") if isinstance(parameters.get("resources"), dict) else {}
            )
            env_raw = parameters.get("env") if isinstance(parameters.get("env"), dict) else {}
            job_spec = RemoteJobSpec(
                job_id=job_id,
                job_name=job_name,
                command=str(parameters.get("command") or ""),
                workdir=workdir,
                scheduler=scheduler,  # type: ignore[arg-type]
                resources=resources,
                env={str(k): str(v) for k, v in env_raw.items()},
            )
            handle = await provider.submit_job(spec, creds, job_spec)
        except (RemoteComputeError, PathEscapeError) as exc:
            code = exc.code if isinstance(exc, RemoteComputeError) else "path_error"
            yield apply_remark(_error_output(f"{code}: {exc}"), parameters)
            return

        now = datetime.now(UTC).isoformat(timespec="seconds")
        initial_state = (
            JobState.PENDING.value if handle.backend == "slurm" else JobState.RUNNING.value
        )
        job_meta = handle.to_dict()
        await record_job_index(
            ctx,
            handle=JobHandle(service=f"ssh:{spec.slug}", job_id=handle.job_id),
            job_name=job_name,
            state=initial_state,
            submitted_at=now,
            message=f"{handle.backend} job {handle.backend_job_id} on {spec.slug}",
            kind="remote_ssh",
            log_path=handle.log_path,
            app=f"ssh:{spec.slug}",
            output_dir=handle.workdir,
            input={"remote_handle": job_meta, "host": spec.slug, "backend": handle.backend},
            workspace_kind=ctx.workspace_scope.kind,
            workspace_id=ctx.workspace_scope.id,
            hpc_job_index=self._hpc_job_index,
        )
        watch = ctx.turn_capabilities.remote_ssh_job_watch
        if callable(watch):
            watch(
                {
                    "job_id": handle.job_id,
                    "service": f"ssh:{spec.slug}",
                    "remote_handle": job_meta,
                    "log_path": handle.log_path,
                    "output_dir": handle.workdir,
                },
                ctx,
            )

        out = {
            "job_id": handle.job_id,
            "host": spec.slug,
            "backend": handle.backend,
            "backend_job_id": handle.backend_job_id,
            "state": initial_state,
            "workdir": handle.workdir,
            "remote_run_dir": handle.remote_run_dir,
            "log_path": handle.log_path,
            "pushed_files": pushed_files,
        }
        yield apply_remark(
            ToolOutput(
                summary=f"submitted {handle.job_id} on {spec.slug} ({handle.backend})",
                details=json.dumps(out, ensure_ascii=False, indent=2),
                details_format="json",
                extra_data={
                    "job": {
                        "job_id": handle.job_id,
                        "service": f"ssh:{spec.slug}",
                        "kind": "remote_ssh",
                        "state": initial_state,
                    }
                },
            ),
            parameters,
        )


class SshJobTool:
    name = "ssh_job"
    description = (
        "Inspect status/logs or cancel an ssh_submit job (status and logs both return "
        "state and log_tail). Do not poll."
    )
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="confirm",
        timeout_seconds=60.0,
    )

    def __init__(
        self,
        *,
        remote_compute: RemoteComputeProvider | None = None,
        resource_repository: Any | None = None,
        resource_secrets: Any | None = None,
        hpc_job_index: Any | None = None,
    ) -> None:
        self._remote_compute = remote_compute
        self._resource_repository = resource_repository
        self._resource_secrets = resource_secrets
        self._hpc_job_index = hpc_job_index

    @staticmethod
    def metadata_for(parameters: dict[str, Any] | None) -> ToolMetadata:
        action = str((parameters or {}).get("action") or "status").strip().lower()
        if action == "cancel":
            return SshJobTool.metadata
        return ToolMetadata(
            read_only=True,
            concurrency_safe=True,
            permission_tier="auto",
            timeout_seconds=60.0,
        )

    def get_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "action": {
                    "type": "string",
                    "enum": ["status", "logs", "cancel"],
                    "default": "status",
                },
                "tail_kb": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 512,
                    "default": 64,
                    "description": "Log tail in KiB",
                },
                **REMARK_PROPERTY,
            },
            "required": ["job_id", "remark"],
            "additionalProperties": False,
        }

    async def needs_permission(self, parameters: dict) -> bool:
        return str(parameters.get("action") or "status").strip().lower() == "cancel"

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        job_id = str(parameters.get("job_id") or "").strip()
        action = str(parameters.get("action") or "status").strip().lower()
        tail_kb = int(parameters.get("tail_kb") or 64)
        index = (
            self._hpc_job_index
            if self._hpc_job_index is not None
            else ctx.tool_services.hpc_job_index
        )
        record = (
            index.get(job_index_scope(ctx), job_id)
            if isinstance(index, HpcJobIndexService)
            else None
        )
        if record is None or not record.is_remote_ssh:
            yield apply_remark(_error_output(f"unknown remote SSH job: {job_id}"), parameters)
            return
        raw_handle = record.input.get("remote_handle")
        if not isinstance(raw_handle, dict):
            yield apply_remark(_error_output(f"missing handle metadata for {job_id}"), parameters)
            return
        handle = RemoteJobHandle.from_dict(raw_handle)
        try:
            provider = _require_provider(ctx, bound_provider=self._remote_compute)
            binding = await _require_host_binding(
                ctx, handle.host_id or handle.host_slug, bound_repo=self._resource_repository
            )
            spec, creds = await _resolve_spec_and_creds(
                ctx, binding, bound_secrets=self._resource_secrets
            )
            if action == "cancel":
                was_reported = record.reported
                if not was_reported:
                    index.update(
                        job_index_scope(ctx),
                        job_id,
                        collected=True,
                        reported=True,
                    )
                try:
                    await provider.cancel_job(spec, creds, handle)
                except Exception:
                    if not was_reported:
                        index.update(
                            job_index_scope(ctx),
                            job_id,
                            allow_regress=True,
                            collected=record.collected,
                            reported=False,
                        )
                    raise
                next_state = JobState.CANCELLED.value
                next_message = "cancelled"
                try:
                    status = await provider.poll_job(spec, creds, handle)
                    if status.state.is_terminal():
                        next_state = status.state.value
                    if status.message:
                        next_message = status.message
                except Exception:  # noqa: BLE001 — cancel already issued
                    pass
                patch: dict[str, Any] = {
                    "state": next_state,
                    "message": next_message,
                    "collected": True,
                    "reported": True,
                }
                if not record.finished_at:
                    patch["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
                index.update(job_index_scope(ctx), job_id, **patch)
                payload = {
                    "job_id": job_id,
                    "action": "cancel",
                    "state": next_state,
                    "message": next_message,
                }
                yield apply_remark(
                    ToolOutput(
                        summary=f"cancelled {job_id} ({next_state})",
                        details=json.dumps(payload, ensure_ascii=False, indent=2),
                        details_format="json",
                        extra_data={
                            "job": {
                                "job_id": job_id,
                                "service": record.service,
                                "kind": "remote_ssh",
                                "state": next_state,
                            }
                        },
                    ),
                    parameters,
                )
                return

            status = await provider.poll_job(spec, creds, handle)
            index.update(
                job_index_scope(ctx),
                job_id,
                state=status.state.value,
                message=status.message,
            )
            log_tail = await provider.fetch_log(spec, creds, handle, tail_kb=tail_kb)
            payload = {
                "job_id": job_id,
                "host": handle.host_slug,
                "backend": handle.backend,
                "backend_job_id": handle.backend_job_id,
                "state": status.state.value,
                "exit_code": status.exit_code,
                "message": status.message,
                "log_path": handle.log_path,
                "log_tail": log_tail,
            }
            yield apply_remark(
                ToolOutput(
                    summary=f"ssh_job {job_id}: {status.state.value}",
                    details=json.dumps(payload, ensure_ascii=False, indent=2),
                    details_format="json",
                ),
                parameters,
            )
        except RemoteComputeError as exc:
            yield apply_remark(_error_output(f"{exc.code}: {exc}"), parameters)


class SshSyncTool:
    name = "ssh_sync"
    description = "Sync files with a host from ssh_hosts (pull checks storage quota)."
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="confirm",
        timeout_seconds=None,
    )

    def __init__(
        self,
        *,
        remote_compute: RemoteComputeProvider | None = None,
        resource_repository: Any | None = None,
        resource_secrets: Any | None = None,
        storage_quota: Any | None = None,
    ) -> None:
        self._remote_compute = remote_compute
        self._resource_repository = resource_repository
        self._resource_secrets = resource_secrets
        self._storage_quota = storage_quota

    def get_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "host": {"type": "string"},
                "direction": {"type": "string", "enum": ["push", "pull"]},
                "paths": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"type": "string"},
                    "description": "push: /workspace|/data; pull: remote",
                },
                "remote_dir": {
                    "type": "string",
                    "description": "push target (default: host workdir)",
                },
                "local_dir": {
                    "type": "string",
                    "default": "/workspace",
                    "description": "pull target (/workspace|/data)",
                },
                **REMARK_PROPERTY,
            },
            "required": ["host", "direction", "paths", "remark"],
            "additionalProperties": False,
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return True

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        direction = str(parameters.get("direction") or "").strip().lower()
        raw_paths = parameters.get("paths") or []
        paths = [str(p).strip() for p in raw_paths if str(p).strip()]
        if direction not in {"push", "pull"} or not paths:
            yield apply_remark(
                _error_output("direction (push|pull) and paths are required"), parameters
            )
            return
        try:
            provider = _require_provider(ctx, bound_provider=self._remote_compute)
            binding = await _require_host_binding(
                ctx, str(parameters.get("host") or ""), bound_repo=self._resource_repository
            )
            spec, creds = await _resolve_spec_and_creds(
                ctx, binding, bound_secrets=self._resource_secrets
            )

            if direction == "push":
                remote_dir = str(parameters.get("remote_dir") or "").strip() or spec.workdir
                local_pairs = _collect_local_push_paths(ctx, paths)
                result = await provider.push_files(
                    spec, creds, local_paths=local_pairs, remote_dir=remote_dir
                )
            else:
                local_virtual = (
                    str(parameters.get("local_dir") or "/workspace").strip() or "/workspace"
                )
                canonical_local = normalize_workspace_path(
                    ctx.storage_root,
                    ctx.workspace_scope,
                    local_virtual,
                    user_id=ctx.user_id,
                )
                if not (
                    canonical_local == "/workspace"
                    or canonical_local.startswith("/workspace/")
                    or canonical_local == "/data"
                    or canonical_local.startswith("/data/")
                ):
                    raise PathEscapeError(
                        "pull destination must be under /workspace or /data "
                        f"(read-only mount denied): {local_virtual}"
                    )
                local_dest = resolve_workspace_path(
                    ctx.storage_root,
                    ctx.workspace_scope,
                    canonical_local,
                    user_id=ctx.user_id,
                )
                remaining_bytes = await _remaining_quota_bytes(ctx, bound_quota=self._storage_quota)
                result = await provider.pull_files(
                    spec,
                    creds,
                    remote_paths=paths,
                    local_dir=local_dest,
                    max_bytes=remaining_bytes,
                )
                if result.bytes_written > 0:
                    await _record_pull_quota(
                        ctx,
                        canonical_local,
                        result.bytes_written,
                        bound_quota=self._storage_quota,
                    )
                    note_workspace_write(ctx.ports, personal=is_data_virtual_path(canonical_local))
        except (RemoteComputeError, PathEscapeError, StorageQuotaExceededError) as exc:
            code = exc.code if isinstance(exc, RemoteComputeError) else "sync_error"
            yield apply_remark(_error_output(f"{code}: {exc}"), parameters)
            return

        payload = result.to_dict()
        payload["host"] = spec.slug
        summary = (
            f"ssh_sync {direction} [{spec.slug}]: {len(result.files)} file(s), "
            f"{result.total_bytes} bytes"
        )
        yield apply_remark(
            ToolOutput(
                summary=summary,
                details=json.dumps(payload, ensure_ascii=False, indent=2),
                details_format="json",
                is_error=bool(result.errors) and not result.files,
            ),
            parameters,
        )


def register_ssh_tools(registry: ToolRegistry, *, services: ToolServices | None = None) -> int:
    """Register all built-in remote SSH compute tools into ``registry``."""
    remote = services.remote_compute if services is not None else None
    repo = services.resource_repository if services is not None else None
    secrets = services.resource_secrets if services is not None else None
    job_index = services.hpc_job_index if services is not None else None
    quota = services.storage_quota if services is not None else None
    tools = (
        SshHostsTool(remote_compute=remote, resource_repository=repo, resource_secrets=secrets),
        SshExecTool(remote_compute=remote, resource_repository=repo, resource_secrets=secrets),
        SshSubmitTool(
            remote_compute=remote,
            resource_repository=repo,
            resource_secrets=secrets,
            hpc_job_index=job_index,
        ),
        SshJobTool(
            remote_compute=remote,
            resource_repository=repo,
            resource_secrets=secrets,
            hpc_job_index=job_index,
        ),
        SshSyncTool(
            remote_compute=remote,
            resource_repository=repo,
            resource_secrets=secrets,
            storage_quota=quota,
        ),
    )
    for tool in tools:
        registry.register(tool)
    return len(tools)


def _require_provider(
    ctx: ToolExecutionContext, *, bound_provider: RemoteComputeProvider | None = None
) -> RemoteComputeProvider:
    provider = bound_provider if bound_provider is not None else ctx.tool_services.remote_compute
    if provider is None:
        raise RemoteComputeError(
            "not_configured",
            "remote SSH compute is disabled on this deployment",
        )
    return provider


async def _list_user_compute_hosts(
    ctx: ToolExecutionContext, *, bound_repo: Any | None = None
) -> list[ResourceBinding]:
    repo = bound_repo if bound_repo is not None else ctx.tool_services.resource_repository
    if repo is None:
        return []
    found: list[ResourceBinding] = []
    if ctx.user_id:
        user_items = await repo.list_for_scope(
            ResourceScope(type=ResourceScopeType.USER, user_id=ctx.user_id),
            enabled_only=True,
        )
        found.extend(item for item in user_items if item.kind == "compute_host")
    public_items = await repo.list_for_scope(
        ResourceScope(type=ResourceScopeType.PUBLIC),
        enabled_only=True,
    )
    seen = {item.slug for item in found}
    for item in public_items:
        if item.kind == "compute_host" and item.slug not in seen:
            found.append(item)
    return found


def _match_host(bindings: list[ResourceBinding], selector: str) -> ResourceBinding | None:
    token = selector.strip()
    for item in bindings:
        if item.id == token or item.slug == token or item.name == token:
            return item
    return None


async def _require_host_binding(
    ctx: ToolExecutionContext, selector: str, *, bound_repo: Any | None = None
) -> ResourceBinding:
    bindings = await _list_user_compute_hosts(ctx, bound_repo=bound_repo)
    match = _match_host(bindings, selector)
    if match is None:
        known = ", ".join(item.slug for item in bindings) or "(none)"
        raise RemoteComputeError(
            "host_not_found",
            f"compute_host {selector!r} not found or disabled; available: {known}",
        )
    return match


async def _resolve_spec_and_creds(
    ctx: ToolExecutionContext,
    binding: ResourceBinding,
    *,
    bound_secrets: Any | None = None,
) -> tuple[ComputeHostSpec, ComputeHostCredentials]:
    spec = compute_host_spec_from_binding(binding)
    secret_store = (
        bound_secrets if bound_secrets is not None else ctx.tool_services.resource_secrets
    )
    payload = (
        await secret_store.get(binding.credentials_ref)
        if secret_store is not None and binding.credentials_ref
        else None
    )
    creds = compute_host_credentials_from_secret(spec, payload)
    return spec, creds


def _host_view(binding: ResourceBinding) -> dict[str, Any]:
    cfg = binding.config or {}
    return {
        "resource_id": binding.id,
        "slug": binding.slug,
        "name": binding.name,
        "host": cfg.get("host", ""),
        "port": cfg.get("port", 22),
        "username": cfg.get("username", ""),
        "auth_type": cfg.get("auth_type", "generated_key"),
        "workdir": cfg.get("workdir", "~"),
        "scheduler": cfg.get("scheduler", "auto"),
        "host_key_trusted": bool(cfg.get("host_key_fingerprint")),
        "health_status": binding.health_status.value,
        "notes": cfg.get("notes", ""),
        "probe": cfg.get("probe"),
    }


def _collect_local_push_paths(
    ctx: ToolExecutionContext, virtual_paths: list[str]
) -> list[tuple[Path, str]]:
    import os
    import stat

    from core.tools.paths import DATA_ROOT, data_root, normalize_workspace_path, workspace_root

    pairs: list[tuple[Path, str]] = []
    for raw in virtual_paths:
        canonical = normalize_workspace_path(ctx.storage_root, ctx.workspace_scope, raw)
        if not (
            canonical == "/workspace"
            or canonical.startswith("/workspace/")
            or canonical == DATA_ROOT
            or canonical.startswith(f"{DATA_ROOT}/")
        ):
            raise RemoteComputeError(
                "path_error", f"push paths must be under /workspace or /data: {raw}"
            )
        if canonical == DATA_ROOT or canonical.startswith(f"{DATA_ROOT}/"):
            base = data_root(ctx.storage_root, ctx.user_id).resolve()
            rel_str = canonical.removeprefix(DATA_ROOT).lstrip("/")
        else:
            base = workspace_root(ctx.storage_root, ctx.workspace_scope).resolve()
            rel_str = canonical.removeprefix("/workspace").lstrip("/")
        rel_parts = [p for p in rel_str.split("/") if p]
        if any(p in INTERNAL_WORKSPACE_DIRS for p in rel_parts):
            raise RemoteComputeError("path_error", f"internal platform path is forbidden: {raw}")
        # Check every lexical component for symlinks BEFORE calling .resolve().
        cur = base
        for part in rel_parts:
            cur = cur / part
            if cur.is_symlink():
                raise RemoteComputeError("path_error", f"symlinks are not allowed in sync: {raw}")
        resolved = resolve_workspace_path(
            ctx.storage_root,
            ctx.workspace_scope,
            canonical,
            user_id=ctx.user_id,
        )
        if any(p in INTERNAL_WORKSPACE_DIRS for p in resolved.parts):
            raise RemoteComputeError("path_error", f"internal platform path is forbidden: {raw}")
        try:
            st = resolved.lstat()
        except OSError as exc:
            raise RemoteComputeError("path_error", f"workspace path not found: {raw}") from exc
        if stat.S_ISLNK(st.st_mode):
            raise RemoteComputeError("path_error", f"symlinks are not allowed in sync: {raw}")
        if stat.S_ISREG(st.st_mode):
            pairs.append((resolved, resolved.name))
        elif stat.S_ISDIR(st.st_mode):
            base_name = resolved.name
            for dirpath, dirnames, filenames in os.walk(resolved, followlinks=False):
                current = Path(dirpath)
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if d not in INTERNAL_WORKSPACE_DIRS and not (current / d).is_symlink()
                )
                for fname in sorted(filenames):
                    child = current / fname
                    try:
                        cst = child.lstat()
                    except OSError:
                        continue
                    if stat.S_ISLNK(cst.st_mode) or not stat.S_ISREG(cst.st_mode):
                        continue
                    rel = f"{base_name}/{child.relative_to(resolved).as_posix()}"
                    pairs.append((child, rel))
        else:
            raise RemoteComputeError("path_error", f"workspace path not found: {raw}")
    return pairs


async def _remaining_quota_bytes(
    ctx: ToolExecutionContext, *, bound_quota: Any | None = None
) -> int | None:
    quota = bound_quota if bound_quota is not None else ctx.tool_services.storage_quota
    if quota is None or not ctx.user_id:
        return None
    status = await quota.status(ctx.user_id)
    if status.quota_bytes is None:
        return None
    return max(0, int(status.quota_bytes) - int(status.used_bytes))


async def _record_pull_quota(
    ctx: ToolExecutionContext,
    local_virtual: str,
    bytes_written: int,
    *,
    bound_quota: Any | None = None,
) -> None:
    quota = bound_quota if bound_quota is not None else ctx.tool_services.storage_quota
    if quota is None or bytes_written <= 0:
        return
    if is_data_virtual_path(local_virtual) and ctx.user_id:
        await quota.record_pointer("user", ctx.user_id, bytes_written)
    else:
        await quota.record_pointer(ctx.workspace_scope.kind, ctx.workspace_scope.id, bytes_written)


def _allocate_job_id(
    ctx: ToolExecutionContext, preferred: str, *, bound_job_index: Any | None = None
) -> str:
    index = bound_job_index if bound_job_index is not None else ctx.tool_services.hpc_job_index
    if isinstance(index, HpcJobIndexService):
        return index.allocate_job_id(job_index_scope(ctx), preferred)
    return preferred


def _error_output(message: str) -> ToolOutput:
    return ToolOutput(summary=message[:120], details=message, is_error=True)
