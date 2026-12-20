"""Avatar upload & local object serving routes."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from datetime import UTC, datetime

from core.auth.errors import AuthError
from core.config.models import DEFAULT_AVATAR_PREFIX
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from apps.web_api.adapters.avatar import (
    MAX_AVATAR_BYTES,
    AvatarError,
    process_avatar,
    trusted_avatar_key,
)
from apps.web_api.routes.auth_email import _error
from apps.web_api.routes.sessions import require_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["avatar"])

_AVATAR_ERROR_MESSAGES = {
    "too_large": "头像文件不能超过 5MB",
    "invalid_image": "无法识别的图片文件",
}

_AVATAR_CONTENT_TYPES = {
    ".webp": "image/webp",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
}

# URL 带 ?v= 内容指纹，可放心长缓存
_AVATAR_CACHE_CONTROL = "public, max-age=31536000, immutable"
_RESERVED_AVATAR_PREFIXES = frozenset(
    {"users", "projects", "skills", "exports", "_uploads", "public", "snapshots", "notifications"}
)


def safe_avatar_prefix(raw: object) -> str | None:
    cleaned = str(raw or "avatars").strip().strip("/")
    if not cleaned or "\\" in cleaned or "\x00" in cleaned:
        return None
    segments = cleaned.split("/")
    if not segments or segments[0].lower() in _RESERVED_AVATAR_PREFIXES:
        return None
    for seg in segments:
        if not seg or seg in {".", ".."} or seg.startswith(".") or ".." in seg:
            return None
    return "/".join(segments)


async def read_image_bounded(file: UploadFile) -> bytes:
    """Read upload in chunks, aborting once size exceeds MAX_AVATAR_BYTES."""
    chunks: list[bytes] = []
    total = 0
    chunk_size = 256 * 1024
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_AVATAR_BYTES:
            raise AvatarError("too_large")
        chunks.append(chunk)
    return b"".join(chunks)


def serve_local_image(
    object_store, *, prefix: str, object_key: str, not_found_detail: str
) -> FileResponse:
    """安全回源本地对象存储下的指定前缀图片，拒绝越界与符号链接。"""
    if not object_key.startswith(f"{prefix}/") or ".." in object_key.split("/"):
        raise HTTPException(status_code=404, detail=not_found_detail)
    try:
        prefix_root = object_store.local.path(prefix).resolve()
        path = object_store.local.path(object_key)
        is_symlink = path.is_symlink()
    except (ValueError, OSError):
        raise HTTPException(status_code=404, detail=not_found_detail) from None
    if is_symlink:
        raise HTTPException(status_code=404, detail=not_found_detail)
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        raise HTTPException(status_code=404, detail=not_found_detail) from None
    if not resolved.is_relative_to(prefix_root) or not resolved.is_file():
        raise HTTPException(status_code=404, detail=not_found_detail)
    media_type = _AVATAR_CONTENT_TYPES.get(resolved.suffix.lower())
    if media_type is None:
        raise HTTPException(status_code=404, detail=not_found_detail)
    return FileResponse(
        resolved,
        media_type=media_type,
        headers={
            "Cache-Control": _AVATAR_CACHE_CONTROL,
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@router.post("/avatar")
async def upload_avatar(
    request: Request,
    file: UploadFile = File(...),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    container = request.app.state.container
    try:
        data = await read_image_bounded(file)
        webp = await asyncio.to_thread(process_avatar, data)
    except AvatarError as exc:
        detail = {"code": exc.code, "message": _AVATAR_ERROR_MESSAGES.get(exc.code, exc.code)}
        raise HTTPException(status_code=400, detail=detail) from exc
    prefix = DEFAULT_AVATAR_PREFIX
    # 对象键用随机串而非 user.id：公网 URL 不暴露用户 id
    key = f"{prefix}/{secrets.token_hex(8)}.webp"
    url = await container.object_store.put(key=key, data=webp, content_type="image/webp")
    try:
        async with container.users.guard_available_user(user.id):
            current = await container.users.find_by_id(user.id)
            old_key = trusted_avatar_key(current, prefix)
            await container.users.update(
                user.id,
                avatar_url=url,
                settings=json.dumps({**current.settings, "avatar_object_key": key}),
                updated_at=datetime.now(UTC).isoformat(),
            )
    except AuthError as exc:
        await container.object_store.delete(key=key)
        raise _error(exc) from exc
    if isinstance(old_key, str) and old_key and old_key != key:
        try:
            await container.object_store.delete(key=old_key)
        except Exception:  # noqa: BLE001 — 旧对象清理失败仅记日志，不影响上传主流程
            logger.warning("stale avatar object delete failed: %s", old_key, exc_info=True)
    return {"avatar_url": url}


@router.get("/avatars/{object_key:path}")
async def get_avatar(object_key: str, request: Request) -> FileResponse:
    """本地回源：对象存储降级本地时由本端点吐出文件（远程 S3 URL 不经此路由）。"""
    return serve_local_image(
        request.app.state.container.object_store,
        prefix=DEFAULT_AVATAR_PREFIX,
        object_key=object_key,
        not_found_detail="avatar not found",
    )
