"""Filesystem REST routes."""

from __future__ import annotations

import mimetypes
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO
from urllib.parse import quote, urlencode

from core.auth.file_access import (
    DEFAULT_TTL_SECONDS,
    MAX_TTL_SECONDS,
    FileAccessError,
    file_access_query_params,
    mint_file_access_token,
    verify_file_access_token,
)
from core.auth.service import AuthService
from core.filesystem.access import PathNotWritableError, assert_path_writable
from core.filesystem.quota import StorageQuotaService
from core.filesystem.safe_open import open_regular_nofollow
from core.filesystem.service import FilesystemService, InternalPathError
from core.filesystem.zip_stream import ZipLimitError, iter_zip_chunks, plan_zip_entries
from core.media.attachments import file_sha256_cached, normalize_sha256
from core.projects.models import ProjectAccessPolicy
from core.projects.repository import ProjectRepository
from core.session.ids import as_chat_session_id
from core.session.repository import SessionRepository
from core.tools.paths import (
    WorkspaceScope,
    quota_scope,
    session_scope,
    user_scope,
)
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from apps.web_api.auth_deps import parse_bearer_session_id, resolve_or_401, session_unauthorized
from apps.web_api.routes.sessions import get_auth, require_user
from apps.web_api.routes.storage_quota import get_storage_quota, reserve_or_507

router = APIRouter(prefix="/api/filesystem", tags=["filesystem"])

# 文件可能被 Agent 随时改写：浏览器可存，但每次使用前必须用 ETag 复核（304 不传正文）。
RAW_CACHE_CONTROL = "private, no-cache"
# Sandbox CSP blocks inline script execution if a user opens /raw directly in a tab,
# while still permitting inline styles (e.g. SVG styling in <img>) and fetch/srcdoc preview.
RAW_SANDBOX_CSP = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
_RAW_FORCE_ATTACHMENT_SUFFIXES = frozenset(
    {
        ".html",
        ".htm",
        ".xhtml",
        ".xht",
        ".shtml",
        ".mhtml",
        ".mht",
        ".svg",
        ".svgz",
        ".xml",
        ".js",
        ".mjs",
        ".cjs",
    }
)
_RAW_STREAM_CHUNK = 64 * 1024


class WriteRequest(BaseModel):
    path: str
    content: str = ""
    project_id: str | None = None
    session_id: str | None = None


class MkdirRequest(BaseModel):
    path: str
    project_id: str | None = None
    session_id: str | None = None


class RawUrlRequest(BaseModel):
    path: str = Field(min_length=1)
    project_id: str | None = None
    session_id: str | None = None
    ttl_seconds: int = Field(default=DEFAULT_TTL_SECONDS, ge=60, le=MAX_TTL_SECONDS)
    # attachment download (zip / save-as); inline is default for preview.
    download: bool = False
    # Optional content pin (64-hex SHA-256); 409 file_modified if disk bytes changed.
    expected_sha256: str | None = None


def get_fs(request: Request) -> FilesystemService:
    return request.app.state.container.filesystem


def get_projects(request: Request) -> ProjectRepository:
    return request.app.state.container.projects


def get_sessions(request: Request) -> SessionRepository:
    return request.app.state.container.sessions


async def _scope_for_request(
    *,
    user,
    projects: ProjectRepository,
    sessions: SessionRepository,
    project_id: str | None,
    session_id: str | None,
    write: bool,
) -> WorkspaceScope:
    session = None
    if session_id is not None:
        try:
            chat_id = as_chat_session_id(session_id)
        except TypeError as exc:
            raise HTTPException(status_code=400, detail="invalid session_id") from exc
        session = await sessions.find_by_id(str(chat_id))
        if session is None or session.user_id != user.id:
            raise HTTPException(status_code=404, detail="session not found")
        if project_id is not None and session.project_id != project_id:
            raise HTTPException(status_code=400, detail="session does not belong to project")
        project_id = session.project_id
    if project_id is not None:
        member = await projects.get_member(project_id, user.id)
        allowed = (
            ProjectAccessPolicy.can_write(member) if write else ProjectAccessPolicy.can_read(member)
        )
        if member is None or not allowed:
            raise HTTPException(status_code=403, detail="project access denied")
        return member.workspace_scope()
    if session is None:
        return user_scope(user.id)
    return session_scope(user.id, str(session.id))


async def _chat_session_scope_for_request(
    *,
    user,
    projects: ProjectRepository,
    sessions: SessionRepository,
    session_id: str | None,
    write: bool,
) -> WorkspaceScope:
    """Resolve the chat-session workspace for Todo/产物/作业索引（含项目内会话）。

    Filesystem uses ``_scope_for_request`` (project sessions → member disk).
    Todo/artifacts/job pointers are always keyed by the chat session itself.
    """
    if not session_id:
        raise HTTPException(status_code=400, detail="session_id required")
    try:
        chat_id = as_chat_session_id(session_id)
    except TypeError as exc:
        raise HTTPException(status_code=400, detail="invalid session_id") from exc
    session = await sessions.find_by_id(str(chat_id))
    if session is None or session.user_id != user.id:
        raise HTTPException(status_code=404, detail="session not found")
    if session.project_id is not None:
        member = await projects.get_member(session.project_id, user.id)
        allowed = (
            ProjectAccessPolicy.can_write(member) if write else ProjectAccessPolicy.can_read(member)
        )
        if not allowed:
            raise HTTPException(status_code=404, detail="session not found")
    return session_scope(session.user_id, str(chat_id))


@router.get("/tree")
async def tree(
    path: str = "/workspace",
    project_id: str | None = None,
    session_id: str | None = None,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=project_id,
        session_id=session_id,
        write=False,
    )
    try:
        items = await run_in_threadpool(fs.tree, scope, path)
    except InternalPathError as exc:
        raise HTTPException(status_code=404, detail="path not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"items": items}


@router.get("/list")
async def list_dir(
    path: str = "/workspace",
    project_id: str | None = None,
    session_id: str | None = None,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=project_id,
        session_id=session_id,
        write=False,
    )
    try:
        entries = await run_in_threadpool(fs.list_dir, scope, path)
    except InternalPathError as exc:
        raise HTTPException(status_code=404, detail="path not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "items": [
            {
                "name": e.name,
                "path": e.path,
                "is_dir": e.is_dir,
                "size": e.size,
                "size_exceeds_limit": e.size_exceeds_limit,
                "file_count_exceeds_limit": e.file_count_exceeds_limit,
                "updated_at": e.updated_at,
            }
            for e in entries
        ]
    }


async def _user_for_raw(
    *,
    request: Request,
    path: str,
    project_id: str | None,
    session_id: str | None,
    access_token: str | None,
    auth: AuthService,
) -> object:
    """Resolve user via Bearer or short-lived access_token (for <video>/<audio> Range)."""
    if access_token:
        secret = request.app.state.container.settings.auth.csrf_secret
        try:
            claims = verify_file_access_token(
                access_token,
                secret=secret,
                path=path,
                project_id=project_id,
                session_id=session_id,
            )
        except FileAccessError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        user = await auth.resolve_session_reference(claims.auth_session_id)
        if user is None:
            raise session_unauthorized("invalid_session")
        return user
    return await resolve_or_401(auth, parse_bearer_session_id(request))


def _parse_expected_sha256(raw: str | None) -> str | None:
    try:
        return normalize_sha256(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid expected_sha256") from exc


def _verify_expected_sha256(target: Path, stat_result: os.stat_result, expected: str) -> None:
    try:
        actual = file_sha256_cached(target, stat_result)
    except OSError as exc:
        raise HTTPException(status_code=404, detail="file not found") from exc
    if actual != expected:
        raise HTTPException(
            status_code=409,
            detail={"code": "file_modified", "message": "file content has changed"},
        )


async def _mint_raw_url_payload(
    *,
    request: Request,
    path: str,
    project_id: str | None,
    session_id: str | None,
    ttl_seconds: int,
    download: bool,
    auth_ctx,
    projects: ProjectRepository,
    sessions: SessionRepository,
    fs: FilesystemService | None = None,
    expected_sha256: str | None = None,
    endpoint: str = "/api/filesystem/raw",
) -> dict:
    auth_session_id, user = auth_ctx
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=project_id,
        session_id=session_id,
        write=False,
    )
    pinned_sha = _parse_expected_sha256(expected_sha256)
    if pinned_sha is not None and fs is not None:
        try:
            target = fs.safe_resolve(scope, path)
        except InternalPathError as exc:
            raise HTTPException(status_code=404, detail="file not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        stat_result = await run_in_threadpool(_regular_file_stat, target)
        if stat_result is None:
            raise HTTPException(status_code=404, detail="file not found")
        await run_in_threadpool(_verify_expected_sha256, target, stat_result, pinned_sha)
    secret = request.app.state.container.settings.auth.csrf_secret
    token, exp = mint_file_access_token(
        auth_session_id=str(auth_session_id),
        path=path,
        project_id=project_id,
        session_id=session_id,
        secret=secret,
        ttl_seconds=ttl_seconds,
    )
    extra: dict[str, str] = {"path": path}
    if download:
        extra["download"] = "1"
    if pinned_sha is not None:
        extra["expected_sha256"] = pinned_sha
    params = file_access_query_params(
        token=token,
        project_id=project_id,
        session_id=session_id,
        extra=extra,
    )
    return {"url": f"{endpoint}?{urlencode(params)}", "expires_at": exp}


@router.get("/zip-url")
async def mint_zip_url_get(
    request: Request,
    path: str,
    project_id: str | None = None,
    session_id: str | None = None,
    ttl_seconds: int = Query(default=DEFAULT_TTL_SECONDS, ge=60, le=MAX_TTL_SECONDS),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """GET mint for folder zip download (Bearer only, no CSRF)."""
    return await _mint_raw_url_payload(
        request=request,
        path=path,
        project_id=project_id,
        session_id=session_id,
        ttl_seconds=ttl_seconds,
        download=True,
        auth_ctx=auth_ctx,
        projects=projects,
        sessions=sessions,
        endpoint="/api/filesystem/zip",
    )


@router.post("/zip-url")
async def mint_zip_url(
    body: RawUrlRequest,
    request: Request,
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """Mint a short-lived URL for folder zip download."""
    return await _mint_raw_url_payload(
        request=request,
        path=body.path,
        project_id=body.project_id,
        session_id=body.session_id,
        ttl_seconds=body.ttl_seconds,
        download=True,
        auth_ctx=auth_ctx,
        projects=projects,
        sessions=sessions,
        endpoint="/api/filesystem/zip",
    )


@router.get("/zip")
async def zip_folder(
    request: Request,
    path: str,
    project_id: str | None = None,
    session_id: str | None = None,
    access_token: str | None = None,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth: AuthService = Depends(get_auth),
) -> StreamingResponse:
    user = await _user_for_raw(
        request=request,
        path=path,
        project_id=project_id,
        session_id=session_id,
        access_token=access_token,
        auth=auth,
    )
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=project_id,
        session_id=session_id,
        write=False,
    )

    def _resolve_zip_target() -> tuple[Path, bool, bool]:
        resolved = fs.safe_resolve(scope, path)
        return resolved, resolved.is_dir(), resolved.is_file()

    try:
        target, is_dir, is_file = await run_in_threadpool(_resolve_zip_target)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not is_dir:
        if is_file:
            raise HTTPException(status_code=400, detail="path is a file; use /raw")
        raise HTTPException(status_code=404, detail="folder not found")
    storage = request.app.state.container.settings.storage
    try:
        entries = await run_in_threadpool(
            plan_zip_entries,
            target,
            max_files=storage.zip_max_files,
            max_bytes=storage.zip_max_bytes,
            is_visible=fs.is_visible,
        )
    except ZipLimitError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    headers = {"Content-Disposition": _zip_content_disposition(f"{target.name or 'workspace'}.zip")}
    return StreamingResponse(
        iter_zip_chunks(entries, root_dir=target, max_bytes=storage.zip_max_bytes),
        media_type="application/zip",
        headers=headers,
    )


@router.get("/raw-url")
async def mint_raw_url_get(
    request: Request,
    path: str,
    project_id: str | None = None,
    session_id: str | None = None,
    ttl_seconds: int = Query(default=DEFAULT_TTL_SECONDS, ge=60, le=MAX_TTL_SECONDS),
    download: bool = False,
    expected_sha256: str | None = None,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """GET mint (Bearer only, no CSRF) — used by markdown image hydration."""
    return await _mint_raw_url_payload(
        request=request,
        path=path,
        project_id=project_id,
        session_id=session_id,
        ttl_seconds=ttl_seconds,
        download=download,
        auth_ctx=auth_ctx,
        projects=projects,
        sessions=sessions,
        fs=fs,
        expected_sha256=expected_sha256,
    )


@router.post("/raw-url")
async def mint_raw_url(
    body: RawUrlRequest,
    request: Request,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """Mint a short-lived URL for Range / browser-native media & downloads."""
    return await _mint_raw_url_payload(
        request=request,
        path=body.path,
        project_id=body.project_id,
        session_id=body.session_id,
        ttl_seconds=body.ttl_seconds,
        download=body.download,
        auth_ctx=auth_ctx,
        projects=projects,
        sessions=sessions,
        fs=fs,
        expected_sha256=body.expected_sha256,
    )


@router.get("/raw")
async def raw_file(
    request: Request,
    path: str,
    project_id: str | None = None,
    session_id: str | None = None,
    access_token: str | None = None,
    download: bool = False,
    expected_sha256: str | None = None,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth: AuthService = Depends(get_auth),
) -> Response:
    user = await _user_for_raw(
        request=request,
        path=path,
        project_id=project_id,
        session_id=session_id,
        access_token=access_token,
        auth=auth,
    )
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=project_id,
        session_id=session_id,
        write=False,
    )
    pinned_sha = _parse_expected_sha256(expected_sha256)
    try:
        target = await run_in_threadpool(fs.safe_resolve, scope, path)
    except InternalPathError as exc:
        raise HTTPException(status_code=404, detail="file not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    anchor = _raw_anchor_root(fs, scope, path, target)
    opened = await run_in_threadpool(_open_pinned_raw, anchor, target)
    if opened is None:
        raise HTTPException(status_code=404, detail="file not found")
    fh, stat_result = opened
    try:
        if pinned_sha is not None:
            await run_in_threadpool(_verify_expected_sha256, target, stat_result, pinned_sha)
        etag = f'"{stat_result.st_mtime_ns:x}-{stat_result.st_size:x}"'
        headers = {
            "ETag": etag,
            "Cache-Control": RAW_CACHE_CONTROL,
            "Content-Security-Policy": RAW_SANDBOX_CSP,
        }
        if _etag_matches(request.headers.get("if-none-match"), etag):
            fh.close()
            return Response(status_code=304, headers=headers)
        force_attachment = download or target.suffix.lower() in _RAW_FORCE_ATTACHMENT_SUFFIXES
        disposition = "attachment" if force_attachment else "inline"
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return _pinned_file_response(
            fh,
            stat_result=stat_result,
            filename=target.name,
            media_type=media_type,
            headers=headers,
            disposition_type=disposition,
            range_header=request.headers.get("range"),
        )
    except BaseException:
        fh.close()
        raise


def _raw_anchor_root(fs: FilesystemService, scope: WorkspaceScope, path: str, target: Path) -> Path:
    try:
        base, _ = fs.virtual_root(scope, path)
        resolved_base = base.resolve()
        if target.is_relative_to(resolved_base):
            return resolved_base
    except ValueError:
        pass
    return Path(fs.storage_root).resolve()


def _open_pinned_raw(anchor: Path, target: Path) -> tuple[BinaryIO, os.stat_result] | None:
    try:
        return open_regular_nofollow(anchor, target)
    except (OSError, ValueError):
        return None


def _content_disposition_header(disposition_type: str, filename: str) -> str:
    encoded = quote(filename, safe="")
    try:
        filename.encode("latin-1")
    except UnicodeEncodeError:
        return f"{disposition_type}; filename*=UTF-8''{encoded}"
    escaped = filename.replace("\\", "\\\\").replace('"', '\\"')
    return f"{disposition_type}; filename=\"{escaped}\"; filename*=UTF-8''{encoded}"


def _parse_single_range(range_header: str, file_size: int) -> tuple[int, int] | None:
    """Parse ``Range: bytes=start-end``; returns ``None`` if unsatisfied/malformed."""
    text = range_header.strip()
    if not text.lower().startswith("bytes="):
        return None
    spec = text[6:].split(",", 1)[0].strip()
    if "-" not in spec or file_size <= 0:
        return None
    start_s, end_s = spec.split("-", 1)
    try:
        if not start_s:
            suffix = int(end_s)
            if suffix <= 0:
                return None
            start = max(0, file_size - suffix)
            end = file_size - 1
        else:
            start = int(start_s)
            end = file_size - 1 if not end_s else min(int(end_s), file_size - 1)
    except ValueError:
        return None
    if start < 0 or start >= file_size or end < start:
        return None
    return start, end


def _iter_pinned_range(fh: BinaryIO, start: int, length: int) -> Iterator[bytes]:
    try:
        if start:
            fh.seek(start)
        remaining = length
        while remaining > 0:
            chunk = fh.read(min(_RAW_STREAM_CHUNK, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        fh.close()


def _pinned_file_response(
    fh: BinaryIO,
    *,
    stat_result: os.stat_result,
    filename: str,
    media_type: str,
    headers: dict[str, str],
    disposition_type: str,
    range_header: str | None,
) -> Response:
    size = stat_result.st_size
    out_headers = {
        **headers,
        "Accept-Ranges": "bytes",
        "Content-Disposition": _content_disposition_header(disposition_type, filename),
    }
    if range_header:
        parsed = _parse_single_range(range_header, size)
        if parsed is None:
            fh.close()
            return Response(
                status_code=416,
                headers={**out_headers, "Content-Range": f"bytes */{size}"},
            )
        start, end = parsed
        length = end - start + 1
        out_headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        out_headers["Content-Length"] = str(length)
        return StreamingResponse(
            _iter_pinned_range(fh, start, length),
            status_code=206,
            media_type=media_type,
            headers=out_headers,
        )
    out_headers["Content-Length"] = str(size)
    return StreamingResponse(
        _iter_pinned_range(fh, 0, size),
        status_code=200,
        media_type=media_type,
        headers=out_headers,
    )


def _zip_content_disposition(zip_name: str) -> str:
    """Attachment header that stays latin-1.

    HTTP header values are encoded as latin-1. A raw Chinese ``filename`` raises
    UnicodeEncodeError and the download 500s. Non-ASCII names are sent only via
    RFC 5987 ``filename*``.
    """
    encoded = quote(zip_name, safe="")
    try:
        zip_name.encode("latin-1")
    except UnicodeEncodeError:
        return f"attachment; filename*=UTF-8''{encoded}"
    escaped = zip_name.replace("\\", "\\\\").replace('"', '\\"')
    return f"attachment; filename=\"{escaped}\"; filename*=UTF-8''{encoded}"


def _regular_file_stat(target: Path) -> os.stat_result | None:
    try:
        stat_result = target.stat()
    except OSError:
        return None
    return stat_result if stat.S_ISREG(stat_result.st_mode) else None


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    """RFC 9110 weak comparison; reverse-proxy gzip rewrites strong tags to ``W/``."""
    if not if_none_match:
        return False
    for candidate in if_none_match.split(","):
        tag = candidate.strip()
        if tag == "*" or tag.removeprefix("W/") == etag:
            return True
    return False


@router.post("/write")
async def write_file(
    body: WriteRequest,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    quota: StorageQuotaService = Depends(get_storage_quota),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=body.project_id,
        session_id=body.session_id,
        write=True,
    )
    try:
        existing = await run_in_threadpool(_existing_file_size, fs, scope, body.path)
        delta = len(body.content.encode("utf-8")) - existing
        charged = quota_scope(scope, body.path, user_id=user.id)
        await reserve_or_507(quota, charged, delta)
        await run_in_threadpool(fs.write_file, scope, body.path, body.content)
    except PathNotWritableError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if delta < 0:
        await quota.record(charged, delta)
    return {"path": body.path, "ok": True}


def _existing_file_size(fs: FilesystemService, scope: WorkspaceScope, path: str) -> int:
    """Validates the target like ``write_file`` so a rejected write reserves nothing."""
    assert_path_writable(path)
    target = fs.safe_resolve(scope, path)
    return target.stat().st_size if target.is_file() else 0


@router.post("/mkdir")
async def mkdir_dir(
    body: MkdirRequest,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=body.project_id,
        session_id=body.session_id,
        write=True,
    )
    try:
        await run_in_threadpool(fs.mkdir, scope, body.path)
    except PathNotWritableError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"path": body.path, "ok": True}


class MoveRequest(BaseModel):
    path: str = Field(min_length=1)
    destination: str = Field(min_length=1)
    project_id: str | None = None
    session_id: str | None = None


@router.post("/move")
async def move_path(
    body: MoveRequest,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    """Move a file or directory into another directory on the same writable root."""
    _, user = auth_ctx
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=body.project_id,
        session_id=body.session_id,
        write=True,
    )
    try:
        moved = await run_in_threadpool(fs.move, scope, body.path, body.destination)
    except PathNotWritableError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"path": moved, "ok": True}


class DeleteRequest(BaseModel):
    path: str = Field(min_length=1)
    project_id: str | None = None
    session_id: str | None = None


@router.post("/delete")
async def delete_path(
    body: DeleteRequest,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    quota: StorageQuotaService = Depends(get_storage_quota),
    auth_ctx=Depends(require_user),
) -> dict:
    """Delete a workspace file or directory off the event loop. Quota is released, not checked."""
    _, user = auth_ctx
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=body.project_id,
        session_id=body.session_id,
        write=True,
    )
    try:
        removed = await run_in_threadpool(fs.remove, scope, body.path)
    except PathNotWritableError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if removed:
        await quota.record(quota_scope(scope, body.path, user_id=user.id), -removed)
    await quota.mark_dirty(quota_scope(scope, body.path, user_id=user.id))
    return {"path": body.path, "removed_bytes": removed, "ok": True}
