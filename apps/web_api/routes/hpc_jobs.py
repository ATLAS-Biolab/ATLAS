"""HPC / sandbox job index REST routes."""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.filesystem.service import INTERNAL_WORKSPACE_DIRS, FilesystemService
from core.hpc.apps import hpc_canonical_app_id
from core.hpc.jobs import HpcJobIndexService, HpcJobRecord, client_owns_service
from core.projects.repository import ProjectRepository
from core.providers.container import SandboxWorkspace
from core.providers.hpc import HpcClient, JobState
from core.providers.remote_compute import RemoteComputeError
from core.remote_compute.spec import resolve_remote_ssh_job_target
from core.session.ids import as_chat_session_id
from core.session.repository import SessionRepository
from core.tools.paths import (
    PathEscapeError,
    WorkspaceScope,
    normalize_workspace_path,
    resolve_workspace_path,
)
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from apps.web_api.routes.filesystem import (
    _chat_session_scope_for_request,
    _scope_for_request,
    get_fs,
    get_projects,
    get_sessions,
)
from apps.web_api.routes.sessions import require_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/hpc/jobs", tags=["hpc"])

_TERMINAL_STATES = {state.value for state in JobState if state.is_terminal()}
_MAX_FILES_LIMIT = 200
_MAX_FILES_DEPTH = 6


def _with_official_app(item: dict, hpc_client: HpcClient | None = None) -> dict:
    """Panel shows the catalog id. Jobs submitted before a rename normalize via the backend."""
    app = item.get("app")
    if not isinstance(app, str) or not app:
        return item
    official = hpc_canonical_app_id(hpc_client, app)
    if official == app:
        return item
    shown = dict(item)
    shown["app"] = official
    return shown


def _labeled_row(
    record: HpcJobRecord,
    scope: WorkspaceScope,
    label: str,
    hpc_client: HpcClient | None = None,
) -> dict[str, Any]:
    row = record.to_dict()
    row["scope_kind"] = scope.kind
    row["scope_id"] = scope.id
    row["scope_label"] = label
    return _with_official_app(row, hpc_client)


def _is_previewable_virtual_path(virtual_path: str) -> bool:
    parts = [part for part in virtual_path.replace("\\", "/").split("/") if part]
    return bool(parts) and not any(part in INTERNAL_WORKSPACE_DIRS for part in parts)


def _read_tail_bytes(path: Path, max_bytes: int) -> tuple[str, bool]:
    size = path.stat().st_size
    truncated = size > max_bytes
    with path.open("rb") as fh:
        if truncated:
            fh.seek(size - max_bytes)
        raw = fh.read(max_bytes)
    if truncated:
        nl = raw.find(b"\n")
        if 0 <= nl < 256:
            raw = raw[nl + 1 :]
    return raw.decode("utf-8", errors="replace"), truncated


def _read_disk_log(
    storage_root: str,
    ws_scope: WorkspaceScope,
    record: HpcJobRecord,
    max_bytes: int,
) -> tuple[str, str, bool]:
    """Return (text, previewable_virtual_path, truncated) from workspace disk."""
    candidates: list[str] = []
    out_dir = (record.output_dir or "").rstrip("/")
    log_path = (record.log_path or "").strip()
    if log_path and log_path.rstrip("/") != out_dir:
        candidates.append(log_path)
    if out_dir:
        fallback = f"{out_dir}/job.log"
        if fallback not in candidates:
            candidates.append(fallback)
    for virtual in candidates:
        try:
            target = resolve_workspace_path(storage_root, ws_scope, virtual)
        except (PathEscapeError, ValueError):
            continue
        if not target.is_file():
            continue
        text, truncated = _read_tail_bytes(target, max_bytes)
        preview_path = virtual if _is_previewable_virtual_path(virtual) else ""
        return text, preview_path, truncated
    return "", "", False


def _scan_output_files(
    storage_root: str,
    ws_scope: WorkspaceScope,
    output_dir: str,
    *,
    max_depth: int = _MAX_FILES_DEPTH,
    limit: int = _MAX_FILES_LIMIT,
) -> dict[str, Any]:
    raw_dir = (output_dir or "").strip()
    if not raw_dir:
        return {"output_dir": "", "exists": False, "files": [], "truncated": False}
    try:
        normalized = normalize_workspace_path(storage_root, ws_scope, raw_dir).rstrip("/")
        root_path = resolve_workspace_path(storage_root, ws_scope, normalized)
    except (PathEscapeError, ValueError):
        return {"output_dir": raw_dir, "exists": False, "files": [], "truncated": False}
    if not root_path.is_dir():
        return {"output_dir": normalized, "exists": False, "files": [], "truncated": False}
    # Avoid recursively scanning an entire project root when output_dir is bare /workspace.
    effective_depth = 1 if normalized in {"/workspace", "/data"} else max_depth
    files: list[dict[str, Any]] = []
    truncated = False
    stack: list[tuple[Path, int]] = [(root_path, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name.lower())
        except OSError:
            continue
        dirs_next: list[tuple[Path, int]] = []
        for entry in entries:
            if entry.name in INTERNAL_WORKSPACE_DIRS or entry.name.startswith("."):
                continue
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if depth + 1 < effective_depth:
                        dirs_next.append((Path(entry.path), depth + 1))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if len(files) >= limit:
                truncated = True
                stack.clear()
                break
            rel = Path(entry.path).relative_to(root_path).as_posix()
            virtual = f"{normalized}/{rel}"
            ext = Path(entry.name).suffix.lower()
            files.append(
                {
                    "name": entry.name,
                    "path": virtual,
                    "rel_path": rel,
                    "size": st.st_size,
                    "updated_at": datetime.fromtimestamp(st.st_mtime, UTC).isoformat(
                        timespec="seconds"
                    ),
                    "ext": ext,
                }
            )
        for child_dir in reversed(dirs_next):
            stack.append(child_dir)
    return {
        "output_dir": normalized,
        "exists": True,
        "files": files,
        "truncated": truncated,
    }


def get_job_index(request: Request) -> HpcJobIndexService:
    return request.app.state.container.hpc_job_index


def get_hpc_client(request: Request) -> HpcClient:
    return request.app.state.container.hpc_client


async def _session_label(sessions: SessionRepository, session_id: str | None) -> str:
    chat_id = as_chat_session_id(session_id or "")
    session = await sessions.find_by_id(str(chat_id))
    return ((session.title or "").strip() if session is not None else "") or str(chat_id)


@router.get("")
async def list_hpc_jobs(
    request: Request,
    session_id: str | None = None,
    job_index: HpcJobIndexService = Depends(get_job_index),
    hpc_client: HpcClient = Depends(get_hpc_client),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """List HPC / sandbox job pointers for the current chat session."""
    _, user = auth_ctx
    scope = await _chat_session_scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        session_id=session_id,
        write=False,
    )
    label = await _session_label(sessions, session_id)
    container = request.app.state.container
    skip_ids = (
        container.job_wake.freshly_watched_hpc_ids() if container.job_wake is not None else None
    )
    items = await job_index.list_refreshed_labeled(
        [(scope, label)],
        hpc_client,
        skip_job_ids=skip_ids,
    )
    if container.job_wake is not None:
        if container.container_runtime is not None:
            items = await container.job_wake.reconcile_sandbox_jobs(
                items, container.container_runtime
            )
        # HPC collect is TOS/NAS I/O; do not await it on the panel GET (24×200MB
        # jobs would pin the UI on「加载任务…」). Follow pulls in the background.
        container.job_wake.ensure_follows(items, hpc_client)
        container.job_wake.ensure_remote_ssh_follows(items)
    return {"items": [_with_official_app(item, hpc_client) for item in items]}


@router.get("/{job_id}")
async def get_hpc_job(
    job_id: str,
    request: Request,
    session_id: str | None = None,
    job_index: HpcJobIndexService = Depends(get_job_index),
    hpc_client: HpcClient = Depends(get_hpc_client),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """Refresh and return one job pointer for the current chat session."""
    _, user = auth_ctx
    scope = await _chat_session_scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        session_id=session_id,
        write=False,
    )
    record = await job_index.refresh_one(scope, job_id, hpc_client)
    if record is None:
        raise HTTPException(status_code=404, detail="job not found")
    label = await _session_label(sessions, session_id)
    container = request.app.state.container
    if record.is_remote_ssh and not record.is_terminal:
        record = await _refresh_remote_ssh_record(
            container, job_index, scope, record, user_id=user.id
        )
    row = _labeled_row(record, scope, label, hpc_client)
    if container.job_wake is not None:
        if record.is_sandbox and not record.is_terminal:
            if container.container_runtime is not None:
                reconciled = await container.job_wake.reconcile_sandbox_jobs(
                    [row], container.container_runtime
                )
                row = _with_official_app(reconciled[0], hpc_client)
        elif record.is_remote_ssh:
            container.job_wake.ensure_remote_ssh_follows([row])
        elif not record.is_sandbox:
            container.job_wake.ensure_follows([row], hpc_client)
    return {"item": row}


@router.get("/{job_id}/log")
async def get_hpc_job_log(
    job_id: str,
    request: Request,
    session_id: str | None = None,
    project_id: str | None = None,
    tail_kb: int = Query(default=64, ge=1, le=512),
    job_index: HpcJobIndexService = Depends(get_job_index),
    hpc_client: HpcClient = Depends(get_hpc_client),
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """Fetch live or workspace-persisted tail log for a job."""
    _, user = auth_ctx
    scope = await _chat_session_scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        session_id=session_id,
        write=False,
    )
    record = job_index.get(scope, job_id)
    if record is None:
        raise HTTPException(status_code=404, detail="job not found")
    if record.is_remote_ssh:
        live = await _safe_fetch_remote_ssh_log(
            request.app.state.container, record, tail_kb, user_id=user.id
        )
        return {
            "job_id": job_id,
            "log": live,
            "log_path": "",
            "source": "live" if live else "empty",
            "truncated": False,
        }
    ws_scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=project_id,
        session_id=session_id,
        write=False,
    )
    max_bytes = tail_kb * 1024
    disk_text, preview_path, disk_truncated = await run_in_threadpool(
        _read_disk_log, fs.storage_root, ws_scope, record, max_bytes
    )
    can_live = not record.is_sandbox and client_owns_service(hpc_client, record.service)
    if can_live and not record.is_terminal:
        live = await _safe_fetch_live_log(hpc_client, record, tail_kb)
        if live:
            return {
                "job_id": job_id,
                "log": live,
                "log_path": preview_path,
                "source": "live",
                "truncated": False,
            }
    if disk_text:
        return {
            "job_id": job_id,
            "log": disk_text,
            "log_path": preview_path,
            "source": "disk",
            "truncated": disk_truncated,
        }
    if can_live:
        live = await _safe_fetch_live_log(hpc_client, record, tail_kb)
        if live:
            return {
                "job_id": job_id,
                "log": live,
                "log_path": preview_path,
                "source": "live",
                "truncated": False,
            }
    return {
        "job_id": job_id,
        "log": "",
        "log_path": preview_path,
        "source": "empty",
        "truncated": False,
    }


async def _safe_fetch_live_log(client: HpcClient, record: HpcJobRecord, tail_kb: int) -> str:
    try:
        return await client.fetch_log(record.handle(), tail_kb=tail_kb)
    except Exception:  # noqa: BLE001 — log drawer degrades gracefully
        logger.debug("hpc fetch_log failed job=%s", record.job_id, exc_info=True)
        return ""


async def _refresh_remote_ssh_record(
    container: Any,
    job_index: HpcJobIndexService,
    scope: WorkspaceScope,
    record: HpcJobRecord,
    *,
    user_id: str,
) -> HpcJobRecord:
    provider = getattr(container, "remote_compute", None)
    if provider is None:
        return record
    try:
        spec, creds, handle = await resolve_remote_ssh_job_target(
            record,
            resources=getattr(container, "resources", None),
            resource_secrets=getattr(container, "resource_secrets", None),
            user_id=user_id,
        )
        status = await provider.poll_job(spec, creds, handle)
    except Exception:  # noqa: BLE001 — detail refresh degrades gracefully
        logger.debug("remote_ssh poll failed job=%s", record.job_id, exc_info=True)
        return record
    patch: dict[str, Any] = {
        "state": status.state.value,
        "message": status.message,
    }
    if status.exit_code is not None:
        patch["exit_code"] = status.exit_code
    if status.state.is_terminal() and not record.finished_at:
        patch["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    return job_index.update(scope, record.job_id, **patch) or record


async def _safe_fetch_remote_ssh_log(
    container: Any, record: HpcJobRecord, tail_kb: int, *, user_id: str
) -> str:
    provider = getattr(container, "remote_compute", None)
    if provider is None:
        return ""
    try:
        spec, creds, handle = await resolve_remote_ssh_job_target(
            record,
            resources=getattr(container, "resources", None),
            resource_secrets=getattr(container, "resource_secrets", None),
            user_id=user_id,
        )
        return await provider.fetch_log(spec, creds, handle, tail_kb=tail_kb)
    except Exception:  # noqa: BLE001 — log drawer degrades gracefully
        logger.debug("remote_ssh fetch_log failed job=%s", record.job_id, exc_info=True)
        return ""


@router.get("/{job_id}/files")
async def get_hpc_job_files(
    job_id: str,
    session_id: str | None = None,
    project_id: str | None = None,
    job_index: HpcJobIndexService = Depends(get_job_index),
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """List workspace files under a job's output directory."""
    _, user = auth_ctx
    scope = await _chat_session_scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        session_id=session_id,
        write=False,
    )
    record = job_index.get(scope, job_id)
    if record is None:
        raise HTTPException(status_code=404, detail="job not found")
    if record.is_remote_ssh:
        return {
            "job_id": job_id,
            "output_dir": record.output_dir,
            "exists": False,
            "files": [],
            "truncated": False,
            "remote": True,
            "remote_host": str(record.input.get("host") or ""),
        }
    ws_scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=project_id,
        session_id=session_id,
        write=False,
    )
    scanned = await run_in_threadpool(
        _scan_output_files, fs.storage_root, ws_scope, record.output_dir
    )
    return {"job_id": job_id, **scanned}


@router.post("/{job_id}/cancel")
async def cancel_hpc_job(
    job_id: str,
    request: Request,
    session_id: str | None = None,
    job_index: HpcJobIndexService = Depends(get_job_index),
    hpc_client: HpcClient = Depends(get_hpc_client),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """Cancel an active HPC or sandbox job belonging to this session."""
    _, user = auth_ctx
    scope = await _chat_session_scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        session_id=session_id,
        write=True,
    )
    record = job_index.get(scope, job_id)
    if record is None:
        raise HTTPException(status_code=404, detail="job not found")
    label = await _session_label(sessions, session_id)
    if record.is_terminal:
        return {"item": _labeled_row(record, scope, label, hpc_client), "cancelled": False}
    container = request.app.state.container
    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
    next_state = JobState.CANCELLED.value
    next_message = "cancelled by user"
    was_reported = record.reported
    if (
        not record.is_sandbox
        and not record.is_remote_ssh
        and not client_owns_service(hpc_client, record.service)
    ):
        raise HTTPException(status_code=400, detail="job belongs to another compute service")
    if record.is_remote_ssh:
        provider = getattr(container, "remote_compute", None)
        if provider is None:
            raise HTTPException(status_code=503, detail="remote SSH compute is disabled")
        try:
            spec, creds, handle = await resolve_remote_ssh_job_target(
                record,
                resources=getattr(container, "resources", None),
                resource_secrets=getattr(container, "resource_secrets", None),
                user_id=user.id,
            )
        except RemoteComputeError as exc:
            status_code = (
                403
                if exc.code == "host_forbidden"
                else (404 if exc.code == "host_not_found" else 400)
            )
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    if record.is_sandbox and container.container_runtime is None:
        raise HTTPException(status_code=503, detail="sandbox runtime is disabled")
    # Mark reported before cancelling so synchronous sandbox callbacks or a racing
    # HPC/SSH follow poll do not trigger an unrequested LLM wake for a manual user stop.
    if not was_reported:
        job_index.update(scope, job_id, collected=True, reported=True)
    if record.is_sandbox:
        # Derive workspace authoritatively from the authenticated (user, session) — never trust
        # unverified workspace_id values read from .hpc/jobs.json.
        cancel_ws: SandboxWorkspace | None = None
        ws_scope = await _scope_for_request(
            user=user,
            projects=projects,
            sessions=sessions,
            project_id=None,
            session_id=session_id,
            write=True,
        )
        if ws_scope.kind in {"user", "session", "member"}:
            cancel_ws = SandboxWorkspace(kind=ws_scope.kind, id=ws_scope.id, user_id=user.id)
        assert container.container_runtime is not None
        try:
            try:
                cancel_res = await container.container_runtime.cancel_job(
                    job_id, workspace=cancel_ws
                )
            except TypeError:
                cancel_res = await container.container_runtime.cancel_job(job_id)
        except Exception as exc:  # noqa: BLE001
            if not was_reported:
                job_index.update(
                    scope,
                    job_id,
                    allow_regress=True,
                    collected=record.collected,
                    reported=False,
                )
            raise HTTPException(status_code=502, detail=f"cancel failed: {exc}") from exc
        if isinstance(cancel_res, dict):
            raw_state = str(cancel_res.get("state") or "")
            if raw_state in _TERMINAL_STATES:
                next_state = raw_state
            if cancel_res.get("message"):
                next_message = str(cancel_res["message"])
    elif record.is_remote_ssh:
        try:
            await provider.cancel_job(spec, creds, handle)
        except Exception as exc:  # noqa: BLE001
            if not was_reported:
                job_index.update(
                    scope,
                    job_id,
                    allow_regress=True,
                    collected=record.collected,
                    reported=False,
                )
            raise HTTPException(status_code=502, detail=f"cancel failed: {exc}") from exc
        try:
            status = await provider.poll_job(spec, creds, handle)
            if status.state.value in _TERMINAL_STATES:
                next_state = status.state.value
            if status.message:
                next_message = status.message
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            await hpc_client.cancel(record.handle())
        except Exception as exc:  # noqa: BLE001
            if not was_reported:
                job_index.update(
                    scope,
                    job_id,
                    allow_regress=True,
                    collected=record.collected,
                    reported=False,
                )
            raise HTTPException(status_code=502, detail=f"cancel failed: {exc}") from exc
        try:
            status = await hpc_client.poll(record.handle())
            if status.state.value in _TERMINAL_STATES:
                next_state = status.state.value
            if status.message:
                next_message = status.message
        except Exception:  # noqa: BLE001
            pass
    updated = job_index.update(
        scope,
        job_id,
        state=next_state,
        message=next_message,
        queue=None,
        finished_at=now_iso,
        collected=True,
        reported=True,
    )
    final_record = updated or record
    if getattr(container, "job_wake", None) is not None:
        if not final_record.is_sandbox and not final_record.is_remote_ssh:
            container.job_wake.unwatch_hpc(job_id)
        if final_record.batch_id and session_id:
            container.job_wake.nudge_session(str(as_chat_session_id(session_id)))
    if getattr(container, "fanout", None) is not None and session_id:
        chat_key = str(as_chat_session_id(session_id))
        event = container.publisher.session_updated(
            session_id=chat_key,
            job={
                "job_id": job_id,
                "service": final_record.service,
                "kind": final_record.kind,
                "state": final_record.state,
            },
        )
        await container.fanout.publish(chat_key, event.model_dump(mode="json"))
    return {"item": _labeled_row(final_record, scope, label, hpc_client), "cancelled": True}
