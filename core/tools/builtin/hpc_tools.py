"""HPC meta tools — catalog + submit / poll / cancel via HpcClient Port."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from core.filesystem.quota import StorageQuotaExceededError
from core.hpc.apps import (
    HpcAppFailed,
    HpcJobAccepted,
    attach_hpc_catalog_tools,
    hpc_submit_description,
    hpc_submit_schema_properties,
    resolve_hpc_app_catalog,
)
from core.hpc.jobs import HpcJobIndexService
from core.providers.hpc import HpcClient, JobHandle, JobResources, JobSpec, JobState, JobStatus
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput, ToolServices
from core.tools.output_budget import strip_ansi
from core.tools.paths import WorkspaceScope, conversation_scope, is_data_virtual_path

_RAW_SUBMIT_KEYS = frozenset(
    {
        "job_name",
        "script",
        "workdir",
        "service",
        "resources",
        "idempotency_key",
        "app",
        "input",
        "batch_id",
        "wake_policy",
        "batch_items",
    }
)
_CORE_SUBMIT_SCHEMA_KEYS = frozenset(
    {
        "app",
        "job_name",
        "script",
        "workdir",
        "service",
        "resources",
        "idempotency_key",
        "batch_id",
        "wake_policy",
        "batch_items",
    }
)
_SAFE_JOB_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _validate_job_id(raw: object) -> str | None:
    job_id = str(raw or "").strip()
    if not job_id or job_id in {".", ".."} or not _SAFE_JOB_ID_RE.fullmatch(job_id):
        return None
    return job_id


_MAX_BATCH_SUBMIT_ITEMS = 100
_BATCH_SUBMIT_CONCURRENCY = 4
_HIDDEN_JOB_INPUT_KEYS = frozenset(
    {"output_dir", "dest", "cpu", "files", "runner", "workdir", "service", "resources"}
)
_JOB_INPUT_VALUE_MAX = 240
_HPC_LIST_DESC_MAX_CHARS = 140
_HPC_STATUS_LOG_MAX_LINES = 80
_HPC_STATUS_LOG_MAX_CHARS = 4_000


def _compact_app_summary(raw: dict[str, Any]) -> dict[str, Any]:
    """Keep id/name/tags/extra flags intact while trimming long prose for hpc_list."""
    item = dict(raw)
    desc = " ".join(str(item.get("description") or "").split())
    if len(desc) > _HPC_LIST_DESC_MAX_CHARS:
        cut = desc[: _HPC_LIST_DESC_MAX_CHARS - 1]
        if " " in cut[len(cut) // 2 :]:
            cut = cut.rsplit(" ", 1)[0]
        desc = cut.rstrip(" ,;:") + "…"
    item["description"] = desc
    return item


def _format_compact_json_array(items: list[dict[str, Any]]) -> str:
    if not items:
        return "[]"
    lines = [json.dumps(item, ensure_ascii=False, separators=(",", ":")) for item in items]
    return "[\n" + ",\n".join(lines) + "\n]"


def _collapse_cr_progress(text: str) -> str:
    """Keep only the final frame of carriage-return progress bar lines (e.g. tqdm)."""
    if "\r" not in text:
        return text
    normalized = text.replace("\r\n", "\n")
    if "\r" not in normalized:
        return normalized
    return "\n".join(line.rsplit("\r", 1)[-1] for line in normalized.split("\n"))


def _bound_hpc_log_tail(raw_log: str | None, *, log_path: str | None = None) -> str:
    """Strip ANSI/progress noise and keep only the trailing lines/chars of an HPC log."""
    cleaned = _collapse_cr_progress(strip_ansi(str(raw_log or "")))
    if not cleaned:
        return ""
    lines = cleaned.splitlines()
    clipped = False
    if len(lines) > _HPC_STATUS_LOG_MAX_LINES:
        lines = lines[-_HPC_STATUS_LOG_MAX_LINES:]
        clipped = True
    tail = "\n".join(lines)
    if len(tail) > _HPC_STATUS_LOG_MAX_CHARS:
        tail = tail[-_HPC_STATUS_LOG_MAX_CHARS:]
        nl = tail.find("\n")
        if 0 < nl <= len(tail) // 2:
            tail = tail[nl + 1 :]
        clipped = True
    if not clipped:
        return tail
    kept_lines = len(tail.splitlines())
    loc = f"; full log at {log_path}" if log_path else ""
    return f"[log_tail clipped to last {kept_lines} lines / {len(tail):,} chars{loc}]\n{tail}"


def public_job_input(raw: dict[str, Any] | None) -> dict[str, Any]:
    """作业面板展示用：去掉内部键，过长值截断。"""
    if not raw:
        return {}
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if key in _HIDDEN_JOB_INPUT_KEYS:
            continue
        out[key] = _clip_job_input_value(value)
    return out


def _clip_job_input_value(value: Any) -> Any:
    if isinstance(value, str):
        return value[:_JOB_INPUT_VALUE_MAX] + "…" if len(value) > _JOB_INPUT_VALUE_MAX else value
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    try:
        text = json.dumps(value, ensure_ascii=False)
    except TypeError:
        text = str(value)
    if len(text) > _JOB_INPUT_VALUE_MAX:
        return text[:_JOB_INPUT_VALUE_MAX] + "…"
    return value


class HpcListTool:
    name = "hpc_list"
    description = "List available platform HPC compute apps with IDs and summaries. Read-only."
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=30.0,
    )

    def __init__(
        self,
        client: HpcClient | None = None,
        *,
        hpc_job_index: Any | None = None,
        storage_quota: Any | None = None,
    ) -> None:
        self._client = client
        self._hpc_job_index = hpc_job_index
        self._storage_quota = storage_quota

    def get_schema(self) -> dict:
        return {"type": "object", "properties": {}, "additionalProperties": False}

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        del parameters
        client = _optional_hpc_client(ctx, self._client)
        catalog = resolve_hpc_app_catalog(client)
        raw_apps = await catalog.list_apps() if catalog is not None else ()
        apps = [app.summary() for app in raw_apps]
        compact = [_compact_app_summary(item) for item in apps]
        summary = f"{len(apps)} HPC app(s)" if apps else "no HPC apps registered"
        yield ToolOutput(
            summary=summary,
            details=_format_compact_json_array(compact),
            details_format="json",
            extra_data={"apps": compact},
        )


class HpcDetailTool:
    name = "hpc_detail"
    description = (
        "Get an HPC app's input schema, resource defaults, outputs, and examples. Read-only."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=30.0,
    )

    def __init__(
        self,
        client: HpcClient | None = None,
        *,
        hpc_job_index: Any | None = None,
        storage_quota: Any | None = None,
    ) -> None:
        self._client = client
        self._hpc_job_index = hpc_job_index
        self._storage_quota = storage_quota

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "App ID from hpc_list"},
            },
            "required": ["app"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        app_id = str(parameters.get("app") or "").strip()
        client = _optional_hpc_client(ctx, self._client)
        catalog = resolve_hpc_app_catalog(client)
        app = await catalog.get_app(app_id) if catalog is not None else None
        if app is None:
            known_apps = await catalog.list_apps() if catalog is not None else ()
            known = ", ".join(item.id for item in known_apps) or "(none)"
            yield ToolOutput(
                summary=f"unknown HPC app: {app_id}",
                details=f"unknown HPC app {app_id!r}; known: {known}",
                is_error=True,
            )
            return
        payload = app.detail()
        yield ToolOutput(
            summary=f"{app.name} ({app.id})",
            details=json.dumps(payload, ensure_ascii=False, indent=2),
            details_format="json",
            extra_data={"app": payload},
        )


class HpcSubmitTool:
    name = "hpc_submit"
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="confirm",
        timeout_seconds=600.0,
    )
    _default_description = (
        "Submit an async HPC job (catalog app: app+input; raw job: job_name+script). "
        "Requires confirmation; returns job_id and notifies on completion (no polling)."
    )

    def __init__(
        self,
        client: HpcClient | None = None,
        *,
        hpc_job_index: Any | None = None,
        storage_quota: Any | None = None,
    ) -> None:
        self._client = client
        self._hpc_job_index = hpc_job_index
        self._storage_quota = storage_quota

    @property
    def description(self) -> str:
        return hpc_submit_description(self._client) or self._default_description

    def get_schema(self) -> dict:
        props: dict[str, Any] = {
            "app": {
                "type": "string",
                "description": "App ID from hpc_list",
            },
            "input": {
                "type": "object",
                "description": "App inputs per hpc_detail",
            },
        }
        for key, spec in hpc_submit_schema_properties(self._client).items():
            if key not in _CORE_SUBMIT_SCHEMA_KEYS and isinstance(spec, dict):
                props[key] = spec
        props.update(
            {
                "job_name": {
                    "type": "string",
                    "description": "Raw-job name (with script; omit app)",
                },
                "script": {
                    "type": "string",
                    "description": "Raw-job script (omit app)",
                },
                "workdir": {
                    "type": "string",
                    "default": "/workspace",
                    "description": "Per-job output dir; resolves relative inputs",
                },
                "resources": {
                    "type": "object",
                    "description": "Raw-job only; ignored with app (extra keys pass through)",
                    "properties": {
                        "cpus": {"type": "integer"},
                        "gpus": {"type": "integer"},
                        "mem_gb": {"type": "number"},
                        "walltime_s": {"type": "integer"},
                        "queue": {"type": "string"},
                    },
                },
                "idempotency_key": {
                    "type": "string",
                    "description": "Dedup key (raw jobs only)",
                },
                "batch_id": {
                    "type": "string",
                    "description": (
                        "Optional batch group ID shared across related jobs "
                        "(used with wake_policy='barrier')"
                    ),
                },
                "wake_policy": {
                    "type": "string",
                    "enum": ["each", "barrier"],
                    "description": (
                        "Wake behavior: 'each' wakes per finished job (default for single submit); "
                        "'barrier' silently collects each sibling and wakes once when the whole "
                        "batch finishes (or early on fail-fast). Default 'barrier' for batch_items."
                    ),
                },
                "batch_items": {
                    "type": "array",
                    "maxItems": _MAX_BATCH_SUBMIT_ITEMS,
                    "items": {"type": "object"},
                    "description": (
                        "Submit multiple independent jobs for the same heavy single-target app "
                        "(e.g. AF3/Boltz-2) in one confirmation with shared batch_id & barrier wake. "
                        "Each item may specify input/workdir/mode/command/input_files. "
                        "For apps with in_job_batch=true (e.g. Vina/ADMET-AI), prefer a SINGLE job "
                        "with a directory/SDF/CSV input instead of batch_items."
                    ),
                },
            }
        )
        backends = getattr(self._client, "backends", None)
        if isinstance(backends, tuple | list) and len(backends) > 1:
            backend_names = [
                str(getattr(b, "name", "")).strip()
                for b in backends
                if str(getattr(b, "name", "")).strip()
            ]
            props["service"] = {
                "type": "string",
                **({"enum": backend_names} if backend_names else {}),
                "description": "Optional target HPC backend id (raw jobs on multi-backend setups)",
            }
        return {"type": "object", "properties": props}

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return True

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        if blocked := await _quota_full(ctx, bound_quota=self._storage_quota):
            yield blocked
            return
        app_id = str(parameters.get("app") or "").strip()
        if isinstance(parameters.get("batch_items"), list):
            yield await _submit_app_batch(
                parameters,
                ctx,
                bound_client=self._client,
                bound_job_index=self._hpc_job_index,
            )
            return
        if app_id:
            yield await _submit_app(
                parameters,
                ctx,
                bound_client=self._client,
                bound_job_index=self._hpc_job_index,
            )
            return
        yield await _submit_raw(
            parameters,
            ctx,
            bound_client=self._client,
            bound_job_index=self._hpc_job_index,
        )


class HpcStatusTool:
    name = "hpc_status"
    description = (
        "Get an HPC job's state, usage, and log tail. Read-only; on-demand only (do not poll)."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=60.0,
    )

    def __init__(
        self,
        client: HpcClient | None = None,
        *,
        hpc_job_index: Any | None = None,
        storage_quota: Any | None = None,
    ) -> None:
        self._client = client
        self._hpc_job_index = hpc_job_index
        self._storage_quota = storage_quota

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "service": {"type": "string", "description": "Target HPC backend ID"},
            },
            "required": ["job_id"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        client = _hpc_client(ctx, self._client)
        job_id = _validate_job_id(parameters.get("job_id"))
        if job_id is None:
            yield ToolOutput(
                summary="invalid job_id",
                details="job_id must be 1-128 characters of [A-Za-z0-9._-] and cannot be '.' or '..'.",
                is_error=True,
            )
            return
        index = _job_index(ctx, self._hpc_job_index)
        record = _lookup_record(ctx, job_id, bound_job_index=self._hpc_job_index)
        if not isinstance(index, HpcJobIndexService) or record is None:
            yield ToolOutput(
                summary="job not found",
                details=f"HPC job '{job_id}' was not found in this session's job index.",
                is_error=True,
            )
            return
        stored_service = record.service if record is not None else ""
        handle = JobHandle(
            service=str(stored_service or parameters.get("service") or client.name),
            job_id=job_id,
        )
        status, log, usage = await asyncio.gather(
            client.poll(handle),
            client.fetch_log(handle),
            client.get_usage(handle),
        )
        payload: dict = {
            "job_id": handle.job_id,
            "state": status.state,
            "message": status.message,
            "log_tail": log,
            "usage": None if usage is None else usage.__dict__,
        }
        if record is not None:
            payload["app"] = record.app
            payload["output_dir"] = record.output_dir
            payload["log_path"] = record.log_path
        is_watching_fn = ctx.turn_capabilities.hpc_job_is_watching
        actively_collecting = bool(callable(is_watching_fn) and is_watching_fn(handle.job_id))
        if (
            status.state.is_terminal()
            and record is not None
            and record.app
            and not record.collected
            and not actively_collecting
        ):
            outcome = await _collect_pointer(
                ctx,
                record,
                status.state.value,
                status.message,
                bound_client=self._client,
                bound_quota=self._storage_quota,
            )
            if outcome is not None:
                if not outcome.error:
                    index = _job_index(ctx, self._hpc_job_index)
                    if isinstance(index, HpcJobIndexService):
                        index.update(job_index_scope(ctx), handle.job_id, collected=True)
                payload.update(
                    {
                        "state": outcome.state,
                        "output_dir": outcome.output_dir,
                        "artifacts": list(outcome.artifacts),
                        "error": outcome.error,
                        "log_tail": outcome.log_tail or log,
                        "log_path": outcome.log_path,
                        "exit_code": outcome.exit_code,
                    }
                )
        payload["log_tail"] = _bound_hpc_log_tail(
            payload.get("log_tail"),
            log_path=str(payload.get("log_path") or "") or None,
        )
        yield ToolOutput(
            summary=f"hpc {handle.job_id}: {payload['state']}",
            details=json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            details_format="json",
        )


class HpcCancelTool:
    name = "hpc_cancel"
    description = "Cancel a pending or running HPC job. Requires user confirmation."
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="confirm",
        timeout_seconds=60.0,
    )

    def __init__(
        self,
        client: HpcClient | None = None,
        *,
        hpc_job_index: Any | None = None,
    ) -> None:
        self._client = client
        self._hpc_job_index = hpc_job_index

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "service": {"type": "string", "description": "Target HPC backend ID"},
            },
            "required": ["job_id"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return True

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        client = _hpc_client(ctx, self._client)
        job_id = _validate_job_id(parameters.get("job_id"))
        if job_id is None:
            yield ToolOutput(
                summary="invalid job_id",
                details="job_id must be 1-128 characters of [A-Za-z0-9._-] and cannot be '.' or '..'.",
                is_error=True,
            )
            return
        index = _job_index(ctx, self._hpc_job_index)
        record = _lookup_record(ctx, job_id, bound_job_index=self._hpc_job_index)
        if not isinstance(index, HpcJobIndexService) or record is None:
            yield ToolOutput(
                summary="job not found",
                details=f"HPC job '{job_id}' was not found in this session's job index.",
                is_error=True,
            )
            return
        stored = record.service if record is not None else ""
        handle = JobHandle(
            service=str(stored or parameters.get("service") or client.name),
            job_id=job_id,
        )
        was_reported = bool(record.reported) if record is not None else True
        if isinstance(index, HpcJobIndexService) and record is not None and not was_reported:
            index.update(job_index_scope(ctx), job_id, collected=True, reported=True)
        try:
            await client.cancel(handle)
        except Exception:
            if isinstance(index, HpcJobIndexService) and record is not None and not was_reported:
                index.update(
                    job_index_scope(ctx),
                    job_id,
                    allow_regress=True,
                    collected=record.collected,
                    reported=False,
                )
            raise
        status = await client.poll(handle)
        _sync_cancel_index(ctx, job_id, status, handle.service, bound_job_index=self._hpc_job_index)
        yield ToolOutput(
            summary=f"hpc cancelled: {handle.job_id}",
            details=json.dumps({"state": status.state, "message": status.message}),
            details_format="json",
            extra_data={
                "job": {
                    "job_id": job_id,
                    "service": handle.service,
                    "kind": "hpc",
                    "state": status.state.value,
                    "message": status.message,
                }
            },
        )


def register_hpc_tools(
    registry,
    client: HpcClient,
    *,
    services: ToolServices | None = None,
) -> None:
    job_index = services.hpc_job_index if services is not None else None
    quota = services.storage_quota if services is not None else None
    registry.register(HpcListTool(client=client))
    registry.register(HpcDetailTool(client=client))
    registry.register(HpcSubmitTool(client=client, hpc_job_index=job_index, storage_quota=quota))
    registry.register(HpcStatusTool(client=client, hpc_job_index=job_index, storage_quota=quota))
    registry.register(HpcCancelTool(client=client, hpc_job_index=job_index))
    attach_hpc_catalog_tools(registry, client)


def _optional_hpc_client(
    ctx: ToolExecutionContext, bound_client: HpcClient | None = None
) -> HpcClient | None:
    client = ctx.tool_services.hpc_client
    return client if client is not None else bound_client


def _job_index(ctx: ToolExecutionContext, bound_job_index: Any | None = None) -> Any | None:
    return bound_job_index if bound_job_index is not None else ctx.tool_services.hpc_job_index


def _hpc_client(ctx: ToolExecutionContext, bound_client: HpcClient | None = None) -> HpcClient:
    client = _optional_hpc_client(ctx, bound_client)
    if client is None:
        raise RuntimeError("hpc_client not configured")
    return client


def _app_input(parameters: dict) -> dict:
    raw = parameters.get("input")
    if isinstance(raw, dict):
        return dict(raw)
    return {k: v for k, v in parameters.items() if k not in _RAW_SUBMIT_KEYS}


def _catalog_payload(parameters: dict, *, client: HpcClient | None = None) -> dict:
    extra = {k: v for k, v in parameters.items() if k not in _RAW_SUBMIT_KEYS}
    raw_input = parameters.get("input")
    plugin_keys = set(hpc_submit_schema_properties(client)) - _CORE_SUBMIT_SCHEMA_KEYS
    collides = isinstance(raw_input, dict) and bool(plugin_keys.intersection(raw_input))
    if (extra or collides) and isinstance(raw_input, dict):
        payload: dict[str, Any] = {**extra, "input": dict(raw_input)}
    elif extra:
        payload = dict(extra)
    elif isinstance(raw_input, dict):
        payload = dict(raw_input)
    else:
        payload = {}
    workdir = str(parameters.get("workdir") or "").strip()
    explicit_out = str(payload.get("output_dir") or "").strip()
    if not explicit_out and isinstance(raw_input, dict):
        explicit_out = str(raw_input.get("output_dir") or "").strip()
    if explicit_out and not str(payload.get("output_dir") or "").strip():
        payload["output_dir"] = explicit_out
    elif workdir and not explicit_out:
        payload["output_dir"] = workdir
    return payload


async def _submit_app(
    parameters: dict,
    ctx: ToolExecutionContext,
    *,
    bound_client: HpcClient | None = None,
    bound_job_index: Any | None = None,
) -> ToolOutput:
    app_id = str(parameters.get("app") or "").strip()
    client = _optional_hpc_client(ctx, bound_client)
    catalog = resolve_hpc_app_catalog(client)
    if catalog is None:
        return ToolOutput(
            summary="HPC app catalog not registered",
            details="HPC backend does not provide an app catalog",
            is_error=True,
        )
    app = await catalog.get_app(app_id)
    if app is None:
        known = ", ".join(item.id for item in await catalog.list_apps()) or "(none)"
        return ToolOutput(
            summary=f"unknown HPC app: {app_id}",
            details=f"unknown HPC app {app_id!r}; known: {known}",
            is_error=True,
        )
    if str(parameters.get("script") or "").strip():
        return ToolOutput(
            summary=f"hpc_submit {app_id} failed",
            details="script is only for raw submission without app",
            is_error=True,
        )
    catalog_payload = _catalog_payload(parameters, client=client)
    try:
        accepted = await catalog.submit_app(app, catalog_payload, ctx)
    except HpcAppFailed as exc:
        payload = dict(exc.payload)
        return ToolOutput(
            summary=f"hpc_submit {app_id} failed",
            details=json.dumps(payload, indent=2, default=str, ensure_ascii=False),
            details_format="json",
            is_error=True,
        )
    except Exception as exc:
        return ToolOutput(summary=f"hpc_submit {app_id} failed", details=str(exc), is_error=True)
    panel_input = (
        accepted.display_input if accepted.display_input is not None else _app_input(parameters)
    )
    batch_id = str(parameters.get("batch_id") or "").strip()
    wake_policy = _resolve_wake_policy(parameters.get("wake_policy"), has_batch=bool(batch_id))
    return await _accepted_output(
        ctx,
        accepted,
        job_name=app.job_name or app.id,
        input=public_job_input(panel_input),
        batch_id=batch_id,
        wake_policy=wake_policy,
        bound_client=bound_client,
        bound_job_index=bound_job_index,
    )


def _resolve_wake_policy(raw: Any, *, has_batch: bool, default_for_batch: str = "each") -> str:
    value = str(raw or "").strip().lower()
    if value in {"each", "barrier"}:
        return value if (value != "barrier" or has_batch) else "each"
    return default_for_batch if has_batch else "each"


async def _submit_app_batch(
    parameters: dict,
    ctx: ToolExecutionContext,
    *,
    bound_client: HpcClient | None = None,
    bound_job_index: Any | None = None,
) -> ToolOutput:
    app_id = str(parameters.get("app") or "").strip()
    if not app_id:
        return ToolOutput(
            summary="hpc_submit batch_items requires app",
            details="Set `app` from hpc_list when using `batch_items`.",
            is_error=True,
        )
    raw_items = parameters.get("batch_items")
    if not isinstance(raw_items, list) or not raw_items:
        return ToolOutput(
            summary=f"hpc_submit {app_id} batch failed",
            details="batch_items must be a non-empty list of job parameter objects.",
            is_error=True,
        )
    if len(raw_items) > _MAX_BATCH_SUBMIT_ITEMS:
        return ToolOutput(
            summary=f"hpc_submit {app_id} batch failed",
            details=f"batch_items exceeds maximum of {_MAX_BATCH_SUBMIT_ITEMS} jobs per call.",
            is_error=True,
        )
    client = _optional_hpc_client(ctx, bound_client)
    catalog = resolve_hpc_app_catalog(client)
    if catalog is None:
        return ToolOutput(
            summary="HPC app catalog not registered",
            details="HPC backend does not provide an app catalog",
            is_error=True,
        )
    app = await catalog.get_app(app_id)
    if app is None:
        known = ", ".join(item.id for item in await catalog.list_apps()) or "(none)"
        return ToolOutput(
            summary=f"unknown HPC app: {app_id}",
            details=f"unknown HPC app {app_id!r}; known: {known}",
            is_error=True,
        )

    batch_id = str(parameters.get("batch_id") or "").strip() or f"batch_{uuid.uuid4().hex[:8]}"
    wake_policy = _resolve_wake_policy(
        parameters.get("wake_policy"),
        has_batch=True,
        default_for_batch="barrier",
    )
    base_workdir = str(parameters.get("workdir") or "").strip() or f"/workspace/jobs/{batch_id}"
    sem = asyncio.Semaphore(_BATCH_SUBMIT_CONCURRENCY)
    quota_hit = asyncio.Event()
    submitted: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    async def _submit_one(idx: int, raw_item: Any) -> None:
        if quota_hit.is_set():
            failed.append({"index": idx, "error": "skipped after user queued-job quota limit"})
            return
        if not isinstance(raw_item, dict):
            failed.append({"index": idx, "error": "batch item must be an object"})
            return
        item_params: dict[str, Any] = {"app": app.id, **raw_item}
        if base_workdir and not str(item_params.get("workdir") or "").strip():
            item_params["workdir"] = f"{base_workdir.rstrip('/')}/item_{idx + 1:03d}"
        catalog_payload = _catalog_payload(item_params, client=client)
        async with sem:
            if quota_hit.is_set():
                failed.append({"index": idx, "error": "skipped after user queued-job quota limit"})
                return
            try:
                accepted = await catalog.submit_app(app, catalog_payload, ctx)
            except Exception as exc:  # noqa: BLE001 — isolate per-item failure
                if getattr(exc, "code", "") == "quota_exceeded" or "quota_exceeded" in str(exc):
                    quota_hit.set()
                failed.append({"index": idx, "error": str(exc)})
                return
        panel_input = (
            accepted.display_input
            if accepted.display_input is not None
            else _app_input(item_params)
        )
        out = await _accepted_output(
            ctx,
            accepted,
            job_name=f"{app.job_name or app.id} #{idx + 1}",
            input=public_job_input(panel_input),
            batch_id=batch_id,
            wake_policy=wake_policy,
            bound_client=bound_client,
            bound_job_index=bound_job_index,
        )
        job_info = (out.extra_data or {}).get("job") or {"job_id": accepted.job_id}
        submitted.append({"index": idx, **job_info})

    await asyncio.gather(*(_submit_one(i, item) for i, item in enumerate(raw_items)))
    submitted.sort(key=lambda r: int(r["index"]))
    failed.sort(key=lambda r: int(r["index"]))

    lines = [
        f"hpc batch `{batch_id}` ({app.id}, wake_policy={wake_policy}): "
        f"{len(submitted)}/{len(raw_items)} submitted, {len(failed)} failed.",
    ]
    for row in submitted[:20]:
        lines.append(
            f"- [{row['index']}] job_id={row['job_id']} state={row.get('state')} "
            f"output_dir={row.get('output_dir')}"
        )
    if len(submitted) > 20:
        lines.append(f"... and {len(submitted) - 20} more submitted job(s)")
    for err in failed[:10]:
        lines.append(f"- [{err['index']}] FAILED: {err['error']}")
    if wake_policy == "barrier" and submitted:
        lines.append(
            "You will be notified ONCE when the entire batch finishes (or early on fail-fast). "
            "Do not sleep or poll."
        )
    elif submitted:
        lines.append("You will be notified as jobs finish. Do not sleep or poll.")
    return ToolOutput(
        summary=f"hpc batch {batch_id}: {len(submitted)}/{len(raw_items)} submitted",
        details="\n".join(lines),
        details_format="text",
        is_error=(len(submitted) == 0),
        extra_data={
            "batch_id": batch_id,
            "wake_policy": wake_policy,
            "submitted": submitted,
            "failed": failed,
            **({"job": submitted[0]} if submitted else {}),
        },
    )


async def _submit_raw(
    parameters: dict,
    ctx: ToolExecutionContext,
    *,
    bound_client: HpcClient | None = None,
    bound_job_index: Any | None = None,
) -> ToolOutput:
    if not str(parameters.get("job_name") or "").strip() or not str(parameters.get("script") or ""):
        return ToolOutput(
            summary="hpc_submit needs app or job_name+script",
            details="Set `app` from hpc_list, or pass job_name and script for a raw job.",
            is_error=True,
        )
    client = _hpc_client(ctx, bound_client)
    raw_resources = parameters.get("resources")
    target_service = str(parameters.get("service") or "").strip()
    meta: dict[str, Any] = {"service": target_service} if target_service else {}
    spec = JobSpec(
        job_name=str(parameters.get("job_name") or ""),
        script=str(parameters.get("script") or ""),
        workdir=str(parameters.get("workdir") or "/workspace"),
        resources=JobResources.from_dict(raw_resources if isinstance(raw_resources, dict) else {}),
        idempotency_key=str(parameters.get("idempotency_key") or "") or None,
        meta=meta,
    )
    handle = await client.submit(spec)
    accepted = HpcJobAccepted(
        job_id=handle.job_id,
        service=handle.service,
        app="",
        state=JobState.PENDING.value,
        output_dir=str(parameters.get("workdir") or "/workspace"),
        log_path="",
    )
    batch_id = str(parameters.get("batch_id") or "").strip()
    wake_policy = _resolve_wake_policy(parameters.get("wake_policy"), has_batch=bool(batch_id))
    return await _accepted_output(
        ctx,
        accepted,
        job_name=spec.job_name,
        input=public_job_input(
            {"command": spec.script} if spec.script else None,
        ),
        batch_id=batch_id,
        wake_policy=wake_policy,
        bound_client=bound_client,
        bound_job_index=bound_job_index,
    )


def job_index_scope(ctx: ToolExecutionContext) -> WorkspaceScope:
    """Pointer index lives next to todos, not on the project/user workspace disk."""
    return conversation_scope(user_id=ctx.user_id, session_id=ctx.session_id)


async def _accepted_output(
    ctx: ToolExecutionContext,
    accepted: HpcJobAccepted,
    *,
    job_name: str,
    input: dict[str, Any] | None = None,
    batch_id: str = "",
    wake_policy: str = "each",
    bound_client: HpcClient | None = None,
    bound_job_index: Any | None = None,
) -> ToolOutput:
    submitted_at = datetime.now(UTC).isoformat(timespec="seconds")
    client = _optional_hpc_client(ctx, bound_client)
    canonical_fn = getattr(client, "canonical_service", None)
    if accepted.service and callable(canonical_fn):
        try:
            service = str(canonical_fn(accepted.service) or accepted.service)
        except Exception:  # noqa: BLE001 — preserve backend-reported service on lookup error
            service = accepted.service
    elif accepted.service and not accepted.service.startswith(("http://", "https://")):
        service = accepted.service
    else:
        service = str(getattr(client, "name", "") or accepted.service)
    handle = JobHandle(service=service, job_id=accepted.job_id)
    await record_job_index(
        ctx,
        handle=handle,
        job_name=job_name,
        state=accepted.state,
        submitted_at=submitted_at,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        log_path=accepted.log_path,
        app=accepted.app,
        output_dir=accepted.output_dir,
        input=input,
        stage_dir=accepted.stage_dir,
        workspace_kind=ctx.workspace_scope.kind,
        workspace_id=ctx.workspace_scope.id,
        batch_id=batch_id,
        wake_policy=wake_policy,
        hpc_job_index=bound_job_index,
    )
    watch = ctx.turn_capabilities.hpc_job_watch
    if callable(watch):
        watch({**accepted.to_dict(), "service": service, "job_name": job_name}, ctx)
    payload: dict[str, Any] = {
        "job_id": accepted.job_id,
        "kind": "hpc",
        "state": accepted.state,
        "app": accepted.app,
        "output_dir": accepted.output_dir,
        "service": service,
    }
    if batch_id:
        payload["batch_id"] = batch_id
        payload["wake_policy"] = wake_policy
    details = "\n".join(
        [
            f"hpc job {accepted.job_id} submitted",
            f"state: {accepted.state}",
            f"output_dir: {accepted.output_dir}",
            *(accepted.note.splitlines() if accepted.note else ()),
            "You will be notified when this job finishes. Do not sleep or poll.",
        ]
    )
    return ToolOutput(
        summary=f"hpc job {accepted.job_id} submitted",
        details=details,
        details_format="text",
        extra_data={"job": payload},
    )


def _sync_cancel_index(
    ctx: ToolExecutionContext,
    job_id: str,
    status: JobStatus,
    service: str,
    *,
    bound_job_index: Any | None = None,
) -> None:
    """Write cancel poll result onto the session pointer index (marking reported=True)."""
    del service
    record = _lookup_record(ctx, job_id, bound_job_index=bound_job_index)
    if record is None:
        return
    index = _job_index(ctx, bound_job_index)
    if isinstance(index, HpcJobIndexService):
        index.update(
            job_index_scope(ctx),
            job_id,
            state=status.state.value,
            message=status.message,
            collected=True,
            reported=True,
        )


async def _quota_full(
    ctx: ToolExecutionContext, *, bound_quota: Any | None = None
) -> ToolOutput | None:
    """结果大小提交时未知：已用满才拒绝提交，拉回时不拒收。"""
    quota = bound_quota if bound_quota is not None else ctx.tool_services.storage_quota
    if quota is None:
        return None
    try:
        await quota.check(ctx.user_id, 1)
    except StorageQuotaExceededError as exc:
        return ToolOutput(summary="storage quota exceeded", details=str(exc), is_error=True)
    return None


def _lookup_record(ctx: ToolExecutionContext, job_id: str, *, bound_job_index: Any | None = None):
    service = _job_index(ctx, bound_job_index)
    if not isinstance(service, HpcJobIndexService):
        return None
    return service.get(job_index_scope(ctx), job_id)


async def _collect_pointer(
    ctx: ToolExecutionContext,
    record,
    state: str,
    message: str,
    *,
    bound_client: HpcClient | None = None,
    bound_quota: Any | None = None,
):
    catalog = resolve_hpc_app_catalog(_optional_hpc_client(ctx, bound_client))
    if catalog is None or not record.app:
        return None
    pointer = {
        "job_id": record.job_id,
        "service": record.service,
        "app": record.app,
        "state": state,
        "message": message,
        "output_dir": record.output_dir,
        "stage_dir": record.stage_dir,
        "storage_root": ctx.storage_root,
        "workspace_kind": record.workspace_kind or ctx.workspace_scope.kind,
        "workspace_id": record.workspace_id or ctx.workspace_scope.id,
    }
    try:
        outcome = await catalog.collect_app(pointer)
    except Exception:
        return None
    quota = bound_quota if bound_quota is not None else ctx.tool_services.storage_quota
    if quota is not None and outcome.bytes_written:
        output_dir = str(record.output_dir or "")
        if is_data_virtual_path(output_dir) and ctx.user_id:
            await quota.record_pointer("user", ctx.user_id, outcome.bytes_written)
        else:
            await quota.record_pointer(
                pointer["workspace_kind"], pointer["workspace_id"], outcome.bytes_written
            )
    return outcome


async def record_job_index(
    ctx: ToolExecutionContext,
    *,
    handle: JobHandle,
    job_name: str,
    state: str,
    submitted_at: str,
    message: str = "",
    kind: str = "hpc",
    session_id: str = "",
    log_path: str = "",
    user_id: str = "",
    app: str = "",
    output_dir: str = "",
    input: dict[str, Any] | None = None,
    stage_dir: str = "",
    workspace_kind: str = "",
    workspace_id: str = "",
    batch_id: str = "",
    wake_policy: str = "each",
    hpc_job_index: Any | None = None,
) -> None:
    """Append the submitted job to the session pointer index."""
    scope = job_index_scope(ctx)
    owner = user_id or ctx.user_id
    chat_id = session_id or ctx.session_id
    ident = ctx.turn_identity
    selection = ident.personal_model_selection
    record_personal_job = ctx.turn_capabilities.record_personal_job
    if isinstance(selection, str) and callable(record_personal_job):
        await record_personal_job(chat_id, handle.job_id, ctx.user_id, selection)
    service = _job_index(ctx, hpc_job_index)
    wake_depth = max(0, ident.job_wake_depth)
    if isinstance(service, HpcJobIndexService):
        service.record(
            scope,
            handle=handle,
            job_name=job_name,
            state=state,
            submitted_at=submitted_at,
            message=message,
            kind=kind,
            session_id=chat_id,
            log_path=log_path,
            user_id=owner,
            wake_depth=wake_depth,
            batch_id=batch_id,
            wake_policy=wake_policy,
            app=app,
            output_dir=output_dir,
            input=input,
            stage_dir=stage_dir,
            workspace_kind=workspace_kind,
            workspace_id=workspace_id,
            origin_message_id=ctx.origin_message_id,
            origin_generation=ctx.origin_generation,
        )
