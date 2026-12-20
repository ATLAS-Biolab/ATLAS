"""Chunked, resumable upload REST.

Staging rules live in ``core.filesystem.upload_staging``; this module maps them to HTTP.
All disk work runs in the threadpool: chunks are megabytes each on NFS, which would
otherwise stall every request on the event loop.
"""

from __future__ import annotations

import errno
import re
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from core.filesystem.quota import StorageQuotaService
from core.filesystem.service import FilesystemService
from core.filesystem.upload_staging import (
    MAX_UPLOAD_FILENAME_BYTES,
    InsufficientStorageError,
    UploadChecksumError,
    UploadDirConflictError,
    UploadError,
    UploadFilenameTooLongError,
    UploadMetadata,
    UploadNotFoundError,
    UploadTargetIsDirectoryError,
    UploadTooLargeError,
    cancel_upload_session,
    create_upload_session,
    finalize_upload,
    normalize_upload_filename,
    read_upload_metadata,
    received_chunks,
    staging_root,
    validate_upload_plan,
    write_chunk,
)
from core.projects.repository import ProjectRepository
from core.session.repository import SessionRepository
from core.tools.paths import quota_scope
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from apps.web_api.routes.filesystem import (
    _scope_for_request,
    get_fs,
    get_projects,
    get_sessions,
)
from apps.web_api.routes.sessions import require_user
from apps.web_api.routes.storage_quota import get_storage_quota, reserve_or_507

router = APIRouter(prefix="/api/filesystem/uploads", tags=["filesystem"])

_T = TypeVar("_T")


class UploadInitRequest(BaseModel):
    directory: str = "/workspace"
    filename: str = Field(min_length=1)
    total_size: int = Field(ge=0)
    chunk_size: int = Field(gt=0)
    total_chunks: int = Field(gt=0)
    project_id: str | None = None
    session_id: str | None = None


class UploadCompleteRequest(BaseModel):
    upload_id: str = Field(min_length=1)


class UploadCancelRequest(BaseModel):
    upload_id: str = Field(min_length=1)


@router.post("/init")
async def init_upload(
    body: UploadInitRequest,
    request: Request,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    quota: StorageQuotaService = Depends(get_storage_quota),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    storage = request.app.state.container.settings.storage
    _call(validate_upload_plan, body.total_size, body.chunk_size, body.total_chunks, storage)
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=body.project_id,
        session_id=body.session_id,
        write=True,
    )
    filename = _safe_upload_filename(body.filename)
    target_path = _join_workspace_path(body.directory, filename)
    try:
        target_file = fs.safe_resolve(scope, target_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    existing = await _in_thread(_file_size, target_file)
    await reserve_or_507(
        quota, quota_scope(scope, target_path, user_id=user.id), body.total_size - existing
    )
    upload_id = secrets.token_urlsafe(18)
    metadata = UploadMetadata(
        user_id=user.id,
        target_path=target_path,
        target_file=str(target_file),
        total_size=body.total_size,
        chunk_size=body.chunk_size,
        total_chunks=body.total_chunks,
        project_id=body.project_id,
        session_id=body.session_id,
    )
    await _in_thread(
        create_upload_session, fs.storage_root, _upload_dir(fs, user.id, upload_id), metadata
    )
    return {"upload_id": upload_id, "path": target_path, "chunk_size": body.chunk_size}


async def _require_upload_scope(
    user: Any,
    projects: ProjectRepository,
    sessions: SessionRepository,
    metadata: UploadMetadata,
) -> None:
    if not metadata.project_id and not metadata.session_id:
        return
    await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=metadata.project_id,
        session_id=metadata.session_id,
        write=True,
    )


@router.get("/{upload_id}")
async def upload_status(
    upload_id: str,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """Resume point: which chunks the server already holds."""
    _, user = auth_ctx
    upload_dir = _upload_dir(fs, user.id, upload_id)
    metadata = await _in_thread(read_upload_metadata, upload_dir, user.id)
    await _require_upload_scope(user, projects, sessions, metadata)
    received = await _in_thread(received_chunks, upload_dir, metadata.total_chunks)
    return {
        "upload_id": upload_id,
        "path": metadata.target_path,
        "total_size": metadata.total_size,
        "chunk_size": metadata.chunk_size,
        "total_chunks": metadata.total_chunks,
        "received": received,
    }


@router.post("/chunk")
async def upload_chunk(
    upload_id: str = Form(...),
    index: int = Form(...),
    chunk: UploadFile = File(...),
    sha256: str | None = Form(None),
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    upload_dir = _upload_dir(fs, user.id, upload_id)
    metadata = await _in_thread(read_upload_metadata, upload_dir, user.id)
    await _require_upload_scope(user, projects, sessions, metadata)
    written = await _in_thread(write_chunk, upload_dir, metadata, index, chunk.file, sha256)
    return {"upload_id": upload_id, "index": index, "bytes": written}


@router.post("/cancel")
async def cancel_upload(
    body: UploadCancelRequest,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    quota: StorageQuotaService = Depends(get_storage_quota),
    auth_ctx=Depends(require_user),
) -> dict:
    """Drop an in-progress upload session and its staging dir."""
    _, user = auth_ctx
    upload_dir = _upload_dir(fs, user.id, body.upload_id)
    try:
        metadata = await _in_thread(read_upload_metadata, upload_dir, user.id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        metadata = None
    await _in_thread(cancel_upload_session, upload_dir, user.id)
    if metadata is not None:
        await _release_reservation(quota, user, projects, sessions, metadata)
    return {"upload_id": body.upload_id, "ok": True, "cancelled": True}


async def _release_reservation(
    quota: StorageQuotaService,
    user: Any,
    projects: ProjectRepository,
    sessions: SessionRepository,
    metadata: UploadMetadata,
) -> None:
    """取消后重扫目标工作区，`init` 的预留随之消除。"""
    try:
        scope = await _scope_for_request(
            user=user,
            projects=projects,
            sessions=sessions,
            project_id=metadata.project_id,
            session_id=metadata.session_id,
            write=True,
        )
    except HTTPException:
        # 已失去访问权：预留留给每日校准，不能因此让取消失败。
        return
    await quota.mark_dirty(quota_scope(scope, metadata.target_path, user_id=user.id))


@router.post("/complete")
async def complete_upload(
    body: UploadCompleteRequest,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    quota: StorageQuotaService = Depends(get_storage_quota),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    upload_dir = _upload_dir(fs, user.id, body.upload_id)
    metadata = await _in_thread(read_upload_metadata, upload_dir, user.id)
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=metadata.project_id,
        session_id=metadata.session_id,
        write=True,
    )
    # Re-resolve target path at complete time to defend against symlink TOCTOU swaps.
    try:
        rechecked = await run_in_threadpool(fs.safe_resolve, scope, metadata.target_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if rechecked != Path(metadata.target_file):
        raise HTTPException(status_code=409, detail="upload target path changed")
    # Failures keep the session so the client can resend chunks or retry complete.
    ws_root, _ = fs.virtual_root(scope, metadata.target_path)
    size = await _in_thread(finalize_upload, upload_dir, metadata, storage_root=ws_root)
    await quota.mark_dirty(quota_scope(scope, metadata.target_path, user_id=user.id))
    return {"path": metadata.target_path, "size": size, "ok": True}


async def _in_thread(func: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    return await run_in_threadpool(_call, func, *args, **kwargs)


def _call(func: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    try:
        return func(*args, **kwargs)
    except UploadError as exc:
        raise _http_error(exc) from exc


def _http_error(exc: UploadError) -> HTTPException:
    if isinstance(exc, UploadNotFoundError):
        return HTTPException(status_code=404, detail="upload not found")
    if isinstance(exc, UploadTooLargeError):
        return HTTPException(
            status_code=413,
            detail={"code": "upload_too_large", "limit_bytes": exc.limit_bytes},
        )
    if isinstance(exc, UploadChecksumError):
        return HTTPException(status_code=422, detail={"code": "chunk_checksum_mismatch"})
    if isinstance(exc, InsufficientStorageError):
        return HTTPException(status_code=507, detail={"code": "insufficient_storage"})
    if isinstance(exc, UploadDirConflictError):
        return HTTPException(
            status_code=409,
            detail={"code": "upload_dir_conflict", "path": exc.path},
        )
    if isinstance(exc, UploadFilenameTooLongError):
        return HTTPException(
            status_code=400,
            detail={"code": "filename_too_long", "max_bytes": exc.max_bytes},
        )
    if isinstance(exc, UploadTargetIsDirectoryError):
        return HTTPException(status_code=409, detail="target is a directory")
    # Plan errors and UploadIncompleteError ("missing chunks: [...]").
    return HTTPException(status_code=400, detail=str(exc))


def _safe_upload_filename(filename: str) -> str:
    return _call(normalize_upload_filename, filename)


def _join_workspace_path(directory: str, filename: str) -> str:
    base = (directory or "/workspace").replace("\\", "/").rstrip("/") or "/workspace"
    allowed = any(base == root or base.startswith(f"{root}/") for root in ("/workspace", "/data"))
    if ".." in base.split("/") or not allowed:
        raise HTTPException(
            status_code=400, detail="uploads must target the workspace or cloud disk"
        )
    return f"{base}/{filename}".replace("//", "/")


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError as exc:
        if exc.errno == errno.ENAMETOOLONG:
            raise UploadFilenameTooLongError(MAX_UPLOAD_FILENAME_BYTES) from exc
        raise


def _upload_dir(fs: FilesystemService, user_id: str, upload_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{12,64}", upload_id):
        raise HTTPException(status_code=400, detail="invalid upload_id")
    return staging_root(fs.storage_root) / user_id / upload_id
