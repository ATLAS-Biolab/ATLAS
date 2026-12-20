"""Resolve workspace image references into provider payloads.

This is the last hop before the HTTP call, and deliberately so: reference blocks
travel through assembly, compression and token budgeting, and only here do the
bytes get loaded. Everything upstream — persisted messages, logs, replay, WS
history — therefore cannot contain base64 even by accident.

Resolution order for each surviving ``ImagePart(path, sha256)``:
1. Check the in-process LRU cache keyed by ``(sha256, max_dim, max_base64_bytes)``.
   Hits return in 0ms and preserve provider prompt cache even if an agent
   overwrote a workspace chart during iterative refinement.
2. On cache miss, safely resolve ``path`` under the session's ``WorkspaceScope``,
   verify ``sha256`` against disk bytes (degrading modified/missing files to
   explicit text rather than injecting stale/wrong pixels), normalize with Pillow,
   and populate the cache.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from core.config.models import MultimodalConfig
from core.media.normalize import (
    ImageNormalizeError,
    VisionImageCache,
    default_vision_cache,
    normalize_image_for_vision,
    sha256_hex,
)
from core.messages.protocol.images import (
    apply_image_detail,
    collect_image_refs,
    historical_image_text,
    inline_image_refs,
    offload_request_images,
    replace_image_refs,
    wire_has_images,
)
from core.monitoring import get_logger
from core.tools.paths import (
    PathEscapeError,
    WorkspaceScope,
    member_scope,
    resolve_workspace_path,
    session_scope,
    user_scope,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class ResolvedImages:
    messages: list[dict[str, Any]]
    image_count: int
    offloaded: int
    total_bytes: int
    unresolved: int = 0
    workspace_unavailable: int = 0


def workspace_scope_from(user_context: dict[str, Any]) -> WorkspaceScope | None:
    """Resolve the session's workspace scope from ``user_context``."""
    raw_scope = user_context.get("workspace_scope")
    if isinstance(raw_scope, WorkspaceScope):
        return raw_scope
    user_id = str(user_context.get("user_id") or "").strip()
    project_id = str(user_context.get("project_id") or "").strip()
    session_id = str(user_context.get("session_id") or "").strip()
    if project_id and user_id:
        return member_scope(project_id, user_id)
    if session_id and user_id:
        return session_scope(user_id, session_id)
    if user_id:
        return user_scope(user_id)
    return None


def _load_and_normalize_sync(
    *,
    storage_root: str,
    scope: WorkspaceScope,
    user_id: str | None,
    path: str,
    expected_sha256: str,
    config: MultimodalConfig,
    cache: VisionImageCache,
) -> tuple[str, tuple[bytes, str] | None]:
    """Return ``("ok", (data, mime))``, ``("modified", None)``, or ``("missing", None)``."""
    try:
        target = resolve_workspace_path(storage_root, scope, path, user_id=user_id)
    except PathEscapeError:
        return "missing", None
    if target.is_symlink() or not target.is_file():
        return "missing", None
    try:
        raw = target.read_bytes()
    except OSError:
        return "missing", None
    actual_sha = sha256_hex(raw)
    if expected_sha256 and actual_sha != expected_sha256:
        return "modified", None
    try:
        norm = normalize_image_for_vision(
            raw,
            max_dimension_px=config.max_image_dimension_px,
            max_base64_bytes=config.max_image_base64_bytes,
            max_pixels=config.max_image_pixels,
        )
    except ImageNormalizeError:
        return "missing", None
    cache.put(
        actual_sha,
        norm,
        max_dimension_px=config.max_image_dimension_px,
        max_base64_bytes=config.max_image_base64_bytes,
    )
    return "ok", (norm.data, norm.mime_type)


async def resolve_request_images(
    messages: list[dict[str, Any]],
    *,
    storage_root: str | None = None,
    workspace_scope: WorkspaceScope | None = None,
    user_id: str | None = None,
    config: MultimodalConfig | None = None,
    cache: VisionImageCache | None = None,
    max_request_image_bytes: int | None = None,
    max_images: int | None = None,
    detail: str = "auto",
    describe: Callable[[dict[str, Any]], str | None] | None = None,
) -> ResolvedImages:
    """Apply the request-level cap, then inline the surviving images."""
    if not wire_has_images(messages):
        return ResolvedImages(messages=messages, image_count=0, offloaded=0, total_bytes=0)
    effective_cfg = config or MultimodalConfig()
    effective_cache = cache if cache is not None else default_vision_cache()
    byte_cap = (
        effective_cfg.max_request_image_bytes
        if max_request_image_bytes is None
        else max_request_image_bytes
    )
    messages = apply_image_detail(messages, detail=detail)
    capped, offloaded = offload_request_images(
        messages,
        max_bytes=byte_cap,
        max_images=max_images,
        describe=describe,
    )
    refs = collect_image_refs(capped)
    blobs: dict[str, tuple[bytes, str]] = {}
    modified: set[str] = set()
    workspace_unavailable = 0
    for ref_key, path, sha256 in refs:
        cached = (
            effective_cache.get(
                sha256,
                max_dimension_px=effective_cfg.max_image_dimension_px,
                max_base64_bytes=effective_cfg.max_image_base64_bytes,
            )
            if sha256
            else None
        )
        if cached is not None:
            blobs[ref_key] = (cached.data, cached.mime_type)
            continue
        if not storage_root or workspace_scope is None or not path:
            if not storage_root or workspace_scope is None:
                workspace_unavailable += 1
            logger.warning("vision.workspace_unavailable", path=path)
            continue
        status, payload = await asyncio.to_thread(
            _load_and_normalize_sync,
            storage_root=storage_root,
            scope=workspace_scope,
            user_id=user_id,
            path=path,
            expected_sha256=sha256,
            config=effective_cfg,
            cache=effective_cache,
        )
        if status == "ok" and payload is not None:
            blobs[ref_key] = payload
        elif status == "modified":
            modified.add(ref_key)
            logger.info("vision.image_modified", path=path)
        else:
            logger.warning("vision.image_missing", path=path)
    return ResolvedImages(
        messages=inline_image_refs(capped, blobs, modified=frozenset(modified)),
        image_count=len(blobs),
        offloaded=offloaded,
        total_bytes=sum(len(data) for data, _ in blobs.values()),
        unresolved=max(0, len(refs) - len(blobs)),
        workspace_unavailable=workspace_unavailable,
    )


async def prepare_outbound_messages(
    messages: list[dict[str, Any]],
    *,
    accepts_images: bool,
    storage_root: str | None = None,
    workspace_scope: WorkspaceScope | None = None,
    user_id: str | None = None,
    config: MultimodalConfig | None = None,
    cache: VisionImageCache | None = None,
    max_request_image_bytes: int | None = None,
    max_images: int | None = None,
    detail: str = "auto",
    describe: Callable[[dict[str, Any]], str | None] | None = None,
    historical_fallback: Callable[[dict[str, Any]], str] | None = historical_image_text,
) -> ResolvedImages:
    """Project image refs for one HTTP call (conversation and summarize share this)."""
    if not wire_has_images(messages):
        return ResolvedImages(messages=messages, image_count=0, offloaded=0, total_bytes=0)
    if not accepts_images:
        degraded, _unresolved = replace_image_refs(
            messages,
            describe=describe or (lambda _block: None),
            historical_fallback=historical_fallback,
        )
        return ResolvedImages(messages=degraded, image_count=0, offloaded=0, total_bytes=0)
    return await resolve_request_images(
        messages,
        storage_root=storage_root,
        workspace_scope=workspace_scope,
        user_id=user_id,
        config=config,
        cache=cache,
        max_request_image_bytes=max_request_image_bytes,
        max_images=max_images,
        detail=detail,
        describe=describe,
    )
