"""Builtin filesystem tools."""

from __future__ import annotations

import asyncio
import fnmatch
import os
import re
import stat
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from core.config.models import MultimodalConfig
from core.filesystem.access import (
    PathNotWritableError,
    assert_path_writable,
    is_public_virtual_path,
    is_shared_virtual_path,
    is_workspace_virtual_path,
)
from core.filesystem.quota import StorageQuotaExceededError, note_workspace_write
from core.filesystem.sandbox_owner import chown_sandbox, mkdir_sandbox
from core.media.normalize import (
    ImageNormalizeError,
    VisionImageCache,
    default_vision_cache,
    normalize_image_for_vision,
    sha256_hex,
)
from core.media.sniff import is_supported_image
from core.messages.parts import ImagePart
from core.providers.container import SandboxRuntime
from core.providers.workspace import WorkspaceResolver
from core.skills.mounts import (
    is_skill_target_visible,
    is_skills_virtual_path,
    plugin_pack_ids_from_ports,
    sandbox_workspace_from_ctx,
    skill_visibility_scope_from_ports,
)
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.builtin.document_extract import (
    ExtractionError,
    extract_text,
    is_document,
)
from core.tools.mermaid_lint import format_lint_report, lint_file_content
from core.tools.paths import (
    PathEscapeError,
    is_data_virtual_path,
    normalize_workspace_path,
    quota_scope,
    resolve_workspace_path,
    scope_project_id,
    to_display_path,
)
from core.tools.remark import REMARK_PROPERTY, apply_remark

_SANDBOX_WRITE_OPS = frozenset({"write", "edit", "multi_edit"})
# 够所有受支持格式的 magic bytes（WebP 的标记在第 8–12 字节）。
_IMAGE_SNIFF_BYTES = 32
# Platform control-plane directories blocked in host/sandbox filesystem tools.
# ``.jobs`` stays readable so agents can inspect spill files and background logs,
# but is rejected for write/edit operations.
_CONTROL_INTERNAL_DIRS = frozenset(
    {
        ".atlas",
        ".memory",
        ".artifacts",
        ".todos",
        ".plans",
        ".team_reports",
        ".team_kb",
        ".hpc",
        ".locks",
        ".tmp",
        ".skill-upload-staging",
        ".skill-change-staging",
    }
)
_READONLY_INTERNAL_DIRS = frozenset({".jobs"})
_HIDDEN_SYSTEM_FILES = frozenset({".atlas_sandbox_owner"})
# Per-read bounds aligned with the unified 15K-token tool budget (mirroring deploy/sandbox/atlas_fs.py).
MAX_READ_OUTPUT_BYTES = 50 * 1024
MAX_READ_SKIP_BYTES = 200 * 1024 * 1024
MAX_LINE_BYTES = 4 * 1024
MAX_READ_LIMIT = 2_000
MAX_LINE_DRAIN_BYTES = 1024 * 1024
MAX_EDIT_FILE_BYTES = 10 * 1024 * 1024
MAX_WRITE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_READ_BYTES = 50 * 1024 * 1024
MAX_GREP_FILE_BYTES = 20 * 1024 * 1024
MAX_GREP_SCAN_BYTES = 100 * 1024 * 1024
MAX_GREP_FILES = 5_000
MAX_LS_ENTRIES = 1_000
MAX_GLOB_WALK_ENTRIES = 20_000
MAX_GLOB_MATCHES = 200


def _workspace_base_for_segments(
    ctx: ToolExecutionContext, *, resolver: WorkspaceResolver | None = None
) -> str | Path | None:
    res = resolver if resolver is not None else ctx.tool_services.workspace_resolver
    if ctx.workspace_scope.kind == "local_root":
        if res is not None:
            try:
                return res.root_for(ctx.workspace_scope)
            except PathEscapeError:
                pass
        return ctx.storage_root
    if res is not None and hasattr(res, "storage_root"):
        return str(res.storage_root)
    if res is not None:
        try:
            return res.root_for(ctx.workspace_scope)
        except PathEscapeError:
            pass
    return ctx.storage_root


def _relative_segments(
    path: str | Path, *, storage_root: str | Path | None = None
) -> tuple[str, ...]:
    if isinstance(path, Path):
        if storage_root:
            try:
                return path.resolve().relative_to(Path(storage_root).expanduser().resolve()).parts
            except ValueError:
                pass
        return path.parts
    return tuple(p for p in str(path).replace("\\", "/").split("/") if p)


def _has_control_internal_segment(
    path: str | Path, *, storage_root: str | Path | None = None
) -> bool:
    return any(
        part in _CONTROL_INTERNAL_DIRS
        for part in _relative_segments(path, storage_root=storage_root)
    )


def _has_readonly_internal_segment(
    path: str | Path, *, storage_root: str | Path | None = None
) -> bool:
    return any(
        part in _READONLY_INTERNAL_DIRS
        for part in _relative_segments(path, storage_root=storage_root)
    )


def _read_lines_streaming(
    path: Path,
    *,
    offset: int,
    limit: int,
    max_output_bytes: int = MAX_READ_OUTPUT_BYTES,
    max_line_bytes: int = MAX_LINE_BYTES,
) -> tuple[list[str], bool]:
    """Stream text lines with O(1) memory, bounding both line length and total output."""
    if limit <= 0:
        return [], False
    out: list[str] = []
    emitted_bytes = 0
    skipped_bytes = 0
    truncated = False
    line_index = 0
    with path.open("rb") as handle:
        while len(out) < limit:
            raw = handle.readline(max_line_bytes + 1)
            if not raw:
                break
            overlong = len(raw) > max_line_bytes and not raw.endswith(b"\n")
            raw_line = raw[:max_line_bytes] if overlong else raw
            if line_index < offset:
                skipped_bytes += len(raw)
                if skipped_bytes > MAX_READ_SKIP_BYTES:
                    truncated = True
                    break
            else:
                text = (
                    raw_line.rstrip(b"\r\n").decode("utf-8", errors="replace").replace("\x00", "")
                )
                if overlong:
                    text = f"{text} ... [line truncated at {max_line_bytes} bytes]"
                    truncated = True
                formatted = f"{line_index + 1}|{text}"
                encoded_len = len(formatted.encode("utf-8", errors="replace")) + (1 if out else 0)
                if out and emitted_bytes + encoded_len > max_output_bytes:
                    truncated = True
                    break
                if encoded_len > max_output_bytes:
                    budget = max(max_output_bytes - 64, 64)
                    clipped = formatted.encode("utf-8", errors="replace")[:budget].decode(
                        "utf-8", errors="ignore"
                    )
                    out.append(f"{clipped} ... [truncated at {max_output_bytes} bytes]")
                    truncated = True
                    break
                out.append(formatted)
                emitted_bytes += encoded_len
                if len(out) >= limit:
                    break
            if overlong:
                drained = 0
                found_newline = False
                while drained < MAX_LINE_DRAIN_BYTES:
                    chunk = handle.readline(65536)
                    if not chunk:
                        found_newline = True
                        break
                    drained += len(chunk)
                    if chunk.endswith(b"\n"):
                        found_newline = True
                        break
                if not found_newline:
                    truncated = True
                    break
            line_index += 1
    return out, truncated


def _slice_text_bounded(
    text: str, *, offset: int, limit: int, max_output_bytes: int = MAX_READ_OUTPUT_BYTES
) -> tuple[list[str], bool]:
    lines = text.splitlines()
    selected = lines[offset : offset + limit]
    out: list[str] = []
    emitted_bytes = 0
    truncated = False
    for index, line in enumerate(selected):
        formatted = f"{offset + index + 1}|{line}"
        encoded_len = len(formatted.encode("utf-8", errors="replace")) + (1 if out else 0)
        if out and emitted_bytes + encoded_len > max_output_bytes:
            truncated = True
            break
        if encoded_len > max_output_bytes:
            budget = max(max_output_bytes - 64, 64)
            clipped = formatted.encode("utf-8", errors="replace")[:budget].decode(
                "utf-8", errors="ignore"
            )
            out.append(f"{clipped} ... [truncated at {max_output_bytes} bytes]")
            truncated = True
            break
        out.append(formatted)
        emitted_bytes += encoded_len
    return out, truncated


def _mermaid_lint_error(path: str, content: str) -> ToolOutput | None:
    issues = lint_file_content(path, content)
    if not issues:
        return None
    return ToolOutput(
        summary=f"Mermaid lint failed ({len(issues)} issue(s)) in {path}",
        details=format_lint_report(path, issues),
        is_error=True,
    )


def _lint_written_file(
    ctx: ToolExecutionContext,
    path: str,
    content: str | None = None,
    *,
    resolver: Any | None = None,
) -> ToolOutput | None:
    """Lint Markdown/.mmd after a successful write. Prefer explicit content when known."""
    display = _display_path(ctx, path, resolver=resolver)
    if content is not None:
        return _mermaid_lint_error(display, content)
    try:
        target = _resolve_ctx_path(ctx, path, resolver=resolver)
    except PathEscapeError:
        return None
    if not target.is_file():
        return None
    try:
        if target.stat().st_size > MAX_EDIT_FILE_BYTES:
            return None
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _mermaid_lint_error(display, text)


def _normalize_workspace_path(path: str) -> str:
    """Keep a virtual root only when the next character is a boundary.

    ``/database`` is not the cloud disk, and ``/data/database`` must not be
    rewritten under ``/workspace``.
    """
    normalized = str(path or "").replace("\\", "/").strip()
    if (
        is_workspace_virtual_path(normalized)
        or is_public_virtual_path(normalized)
        or is_skills_virtual_path(normalized)
        or is_shared_virtual_path(normalized)
        or is_data_virtual_path(normalized)
    ):
        return normalized
    if normalized.startswith("/"):
        return f"/workspace/{normalized.lstrip('/')}"
    return f"/workspace/{normalized}"


def _normalize_ctx_path(
    ctx: ToolExecutionContext, path: str, *, resolver: WorkspaceResolver | None = None
) -> str:
    res = resolver if resolver is not None else ctx.tool_services.workspace_resolver
    if res is not None:
        return res.normalize_path(ctx.workspace_scope, path, user_id=ctx.user_id)
    return normalize_workspace_path(
        ctx.storage_root, ctx.workspace_scope, path, user_id=ctx.user_id
    )


def _display_path(
    ctx: ToolExecutionContext, path: str, *, resolver: WorkspaceResolver | None = None
) -> str:
    res = resolver if resolver is not None else ctx.tool_services.workspace_resolver
    if res is not None:
        return res.display_path(ctx.workspace_scope, path, user_id=ctx.user_id)
    return to_display_path(ctx.storage_root, ctx.workspace_scope, path, user_id=ctx.user_id)


def _resolve_ctx_path(
    ctx: ToolExecutionContext, path: str, *, resolver: WorkspaceResolver | None = None
) -> Path:
    res = resolver if resolver is not None else ctx.tool_services.workspace_resolver
    if res is not None:
        return res.resolve_path(
            ctx.workspace_scope,
            path,
            user_id=ctx.user_id,
            allowed_plugin_ids=plugin_pack_ids_from_ports(ctx.ports),
            skill_scope=skill_visibility_scope_from_ports(ctx.ports),
        )
    return resolve_workspace_path(
        ctx.storage_root,
        ctx.workspace_scope,
        path,
        user_id=ctx.user_id,
        allowed_plugin_ids=plugin_pack_ids_from_ports(ctx.ports),
        skill_scope=skill_visibility_scope_from_ports(ctx.ports),
    )


def _is_visible_tool_path(ctx: ToolExecutionContext, path: Path) -> bool:
    return is_skill_target_visible(
        ctx.storage_root,
        path,
        user_id=ctx.user_id,
        skill_scope=skill_visibility_scope_from_ports(ctx.ports),
    )


def _workspace_write_extra(path: str) -> dict[str, Any] | None:
    """Return canonical workspace reveal metadata for item.completed UI projection."""
    cleaned = str(path or "").replace("\\", "/").strip()
    if not cleaned or is_skills_virtual_path(cleaned) or is_public_virtual_path(cleaned):
        return None
    normalized = _normalize_workspace_path(cleaned)
    return {"path": normalized, "workspace_paths": [normalized]}


def _attach_workspace_path(output: ToolOutput, path: str) -> ToolOutput:
    extra = _workspace_write_extra(path)
    if not extra:
        return output
    merged = {**(output.extra_data or {}), **extra}
    return replace(output, extra_data=merged)


def write_workspace_bytes(ctx: ToolExecutionContext, path: str, data: bytes) -> str:
    """Host-side binary write under ``/workspace``; returns the virtual display path."""
    canonical = _normalize_workspace_path(path)
    try:
        assert_path_writable(canonical)
    except PathNotWritableError as exc:
        raise PathEscapeError(str(exc)) from exc
    target = _resolve_ctx_path(ctx, canonical)
    mkdir_sandbox(target.parent)
    target.write_bytes(data)
    chown_sandbox(target)
    note_workspace_write(ctx.ports, personal=is_data_virtual_path(canonical))
    return _display_path(ctx, canonical)


def _sandbox_visible_path(canonical: str) -> bool:
    return (
        is_workspace_virtual_path(canonical)
        or is_data_virtual_path(canonical)
        or is_skills_virtual_path(canonical)
        or is_public_virtual_path(canonical)
        or is_shared_virtual_path(canonical)
    )


def _reject_unwritable(canonical: str) -> ToolOutput | None:
    try:
        assert_path_writable(canonical)
    except PathNotWritableError as exc:
        return ToolOutput(summary="path is read-only", details=str(exc), is_error=True)
    return None


def _guard_host_write(
    parameters: dict[str, Any],
    ctx: ToolExecutionContext,
    *,
    resolver: Any | None = None,
) -> ToolOutput | None:
    """Reject writes to read-only trees (/public, /shared, /skills). None = workspace Path IO."""
    raw = str(parameters.get("path") or "")
    try:
        canonical = _normalize_ctx_path(ctx, raw, resolver=resolver)
    except PathEscapeError as exc:
        return ToolOutput(summary="invalid path", details=str(exc), is_error=True)
    return _reject_unwritable(canonical)


def _incoming_write_bytes(operation: str, parameters: dict[str, Any]) -> int:
    """Quota estimate: full content for write, growth only for edits."""
    if operation == "write":
        return len(str(parameters.get("content", "")).encode("utf-8"))
    new = len(str(parameters.get("new_string", "")).encode("utf-8"))
    old = len(str(parameters.get("old_string", "")).encode("utf-8"))
    return max(0, new - old)


async def _reserve_write_quota(
    operation: str,
    parameters: dict[str, Any],
    ctx: ToolExecutionContext,
    *,
    storage_quota: Any | None = None,
    resolver: Any | None = None,
) -> ToolOutput | None:
    raw = str(parameters.get("path") or "")
    try:
        canonical = _normalize_ctx_path(ctx, raw, resolver=resolver)
    except PathEscapeError:
        canonical = raw
    personal = is_data_virtual_path(canonical)
    note_workspace_write(ctx.ports, personal=personal)
    quota = storage_quota if storage_quota is not None else ctx.tool_services.storage_quota
    if quota is None:
        return None
    try:
        await quota.reserve(
            quota_scope(ctx.workspace_scope, canonical, user_id=ctx.user_id),
            _incoming_write_bytes(operation, parameters),
        )
    except StorageQuotaExceededError as exc:
        return ToolOutput(summary="storage quota exceeded", details=str(exc), is_error=True)
    return None


def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required}


_BINARY_SNIFF_BYTES = 8192


def _looks_binary(path: Path) -> bool:
    """Heuristic: file is binary if the first 8 KiB contain a null byte."""
    try:
        with path.open("rb") as fh:
            chunk = fh.read(_BINARY_SNIFF_BYTES)
    except OSError:
        return True
    return b"\x00" in chunk


class _SandboxFilesystemTool:
    def __init__(
        self,
        runtime: SandboxRuntime | None = None,
        *,
        storage_quota: Any | None = None,
        image_cache: Any | None = None,
        multimodal_config: Any | None = None,
        workspace_resolver: WorkspaceResolver | None = None,
    ) -> None:
        self._runtime = runtime
        self._storage_quota = storage_quota
        self._image_cache = image_cache
        self._multimodal_config = multimodal_config
        self._workspace_resolver = workspace_resolver

    async def _sandbox(
        self,
        operation: str,
        parameters: dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> ToolOutput | None:
        if self._runtime is None:
            return None
        request_parameters = dict(parameters)
        request_parameters.pop("remark", None)
        if "path" in request_parameters:
            try:
                canonical_path = _normalize_ctx_path(
                    ctx,
                    str(request_parameters["path"]),
                    resolver=self._workspace_resolver,
                )
            except PathEscapeError as exc:
                return ToolOutput(summary="invalid path", details=str(exc), is_error=True)
            request_parameters["path"] = canonical_path
            if operation in _SANDBOX_WRITE_OPS and (blocked := _reject_unwritable(canonical_path)):
                return blocked
            if _has_control_internal_segment(canonical_path):
                return ToolOutput(
                    summary="invalid path",
                    details=f"path is internal and not accessible: {canonical_path}",
                    is_error=True,
                )
            if operation in _SANDBOX_WRITE_OPS and _has_readonly_internal_segment(canonical_path):
                return ToolOutput(
                    summary="invalid path",
                    details=f"path is read-only internal metadata: {canonical_path}",
                    is_error=True,
                )
            if not _sandbox_visible_path(canonical_path):
                return ToolOutput(
                    summary="invalid path",
                    details=(
                        "sandbox filesystem paths must stay under /workspace, /data, /shared, "
                        "/public, or /skills"
                    ),
                    is_error=True,
                )
        if operation in _SANDBOX_WRITE_OPS and (
            blocked := await _reserve_write_quota(
                operation,
                parameters,
                ctx,
                storage_quota=self._storage_quota,
                resolver=self._workspace_resolver,
            )
        ):
            return blocked
        # Filesystem RPC always uses the platform default image which embeds
        # /opt/atlas/bin/atlas_fs.py and document extractors.
        try:
            result = await self._runtime.filesystem(
                workspace=sandbox_workspace_from_ctx(ctx),
                operation=operation,
                parameters=request_parameters,
            )
        except Exception as exc:
            message = str(exc)
            summary = (
                "sandbox rejected"
                if message.startswith("sandbox runner rejected")
                else "sandbox unavailable"
            )
            return ToolOutput(summary=summary, details=message, is_error=True)
        if not result.get("ok"):
            error = str(result.get("error") or "sandbox filesystem operation failed")
            return ToolOutput(summary="filesystem operation failed", details=error, is_error=True)
        return apply_remark(
            ToolOutput(
                summary=str(result.get("summary") or operation),
                details=str(result.get("details") or ""),
                details_format="text",
            ),
            parameters,
        )


async def _read_as_image(
    ctx: ToolExecutionContext,
    target: Path,
    *,
    display: str,
    image_cache: Any | None = None,
    multimodal_config: Any | None = None,
) -> ToolOutput | None:
    """Normalize a workspace image in memory and return an ``ImagePart(path, sha256)``.

    Detection is by magic bytes, not extension. For text-only models this
    returns plain text without reading/encoding pixels. Oversized scientific
    images are downscaled and EXIF-stripped in memory (leaving the lossless
    workspace file intact); unreadable or extreme images fall back to a clear
    text message rather than poisoning session history.
    """
    try:
        with target.open("rb") as handle:
            header = handle.read(_IMAGE_SNIFF_BYTES)
    except OSError:
        return None
    if not is_supported_image(header):
        return None
    # 文本主模型不能收像素：直接返回纯文本说明，绝不转 base64 或塞入 ImagePart。
    if not ctx.turn_identity.accepts_images:
        return ToolOutput(
            summary=f"Cannot view image {display}",
            details=(
                f"{display} is an image. The current model cannot view images. "
                "Tell the user to switch to a vision-capable model; do not guess its contents."
            ),
            details_format="text",
        )
    services = ctx.tool_services
    raw_cfg = multimodal_config if multimodal_config is not None else services.multimodal_config
    cfg = raw_cfg if isinstance(raw_cfg, MultimodalConfig) else MultimodalConfig()
    raw_cache = image_cache if image_cache is not None else services.image_cache
    cache = raw_cache if isinstance(raw_cache, VisionImageCache) else default_vision_cache()
    try:
        image_size = target.stat().st_size
    except OSError as exc:
        return ToolOutput(
            summary="cannot read image",
            details=f"{display}: {exc}",
            is_error=True,
        )
    if image_size > MAX_IMAGE_READ_BYTES:
        size_mb = image_size / (1024 * 1024)
        cap_mb = MAX_IMAGE_READ_BYTES / (1024 * 1024)
        return ToolOutput(
            summary="cannot view image",
            details=(
                f"{display} is too large to load for vision ({size_mb:.1f} MiB > {cap_mb:.0f} MiB "
                "limit). Downscale or crop it into a smaller copy using Python, then call file_read."
            ),
            is_error=True,
        )
    try:
        raw = await asyncio.to_thread(target.read_bytes)
    except OSError as exc:
        return ToolOutput(
            summary="cannot read image",
            details=f"{display}: {exc}",
            is_error=True,
        )
    digest = sha256_hex(raw)
    norm = cache.get(
        digest,
        max_dimension_px=cfg.max_image_dimension_px,
        max_base64_bytes=cfg.max_image_base64_bytes,
    )
    if norm is None:
        try:
            norm = await asyncio.to_thread(
                normalize_image_for_vision,
                raw,
                max_dimension_px=cfg.max_image_dimension_px,
                max_base64_bytes=cfg.max_image_base64_bytes,
                max_pixels=cfg.max_image_pixels,
            )
        except ImageNormalizeError as exc:
            # 坏图或极限超限不写进 ImagePart，防止污染整段历史（Session Bricking）。
            return ToolOutput(
                summary="cannot view image",
                details=(
                    f"{display} could not be prepared for vision ({exc}). "
                    "You can inspect its dimensions or crop/downscale it into a smaller "
                    "copy using Python, then call file_read on that copy."
                ),
                is_error=True,
            )
        cache.put(
            digest,
            norm,
            max_dimension_px=cfg.max_image_dimension_px,
            max_base64_bytes=cfg.max_image_base64_bytes,
        )
    part = ImagePart(
        path=display,
        sha256=digest,
        mime_type=norm.mime_type,
        width=norm.width,
        height=norm.height,
        byte_size=norm.byte_size,
        display_name=target.name,
        source="workspace_file",
    )
    if norm.resized:
        details = (
            f"Image {display} ({norm.original_width}x{norm.original_height}, "
            f"resized preview {norm.width}x{norm.height}, {norm.mime_type}; "
            f"full-resolution original is at {display})"
        )
        summary = (
            f"Read image {display} ({norm.original_width}x{norm.original_height} "
            f"-> {norm.width}x{norm.height})"
        )
    else:
        details = f"Image {display} ({norm.width}x{norm.height}, {norm.mime_type})"
        summary = f"Read image {display} ({norm.width}x{norm.height})"
    return ToolOutput(
        summary=summary,
        # details 是 tool 角色消息的字符串内容；图片本体走 content_parts，由渲染层
        # 决定放进相邻的 user 消息。
        details=details,
        details_format="text",
        content_parts=[part],
    )


def _project_id_of(ctx: ToolExecutionContext) -> str | None:
    return scope_project_id(ctx.workspace_scope)


def _bound_sandbox_read_output(output: ToolOutput, *, offset_zero: int) -> ToolOutput:
    """Host-side 50 KiB bound on sandbox ``file_read`` output (protects against older/remote sandboxes)."""
    if (
        output.is_error
        or len(output.details.encode("utf-8", errors="replace")) <= MAX_READ_OUTPUT_BYTES
    ):
        return output
    kept: list[str] = []
    used = 0
    for line in output.details.splitlines():
        raw_line = line.encode("utf-8", errors="replace")
        if len(raw_line) > MAX_LINE_BYTES:
            line = (
                raw_line[:MAX_LINE_BYTES].decode("utf-8", errors="ignore") + " ... [line truncated]"
            )
            raw_line = line.encode("utf-8", errors="replace")
        add = len(raw_line) + (1 if kept else 0)
        if kept and used + add > MAX_READ_OUTPUT_BYTES:
            break
        kept.append(line)
        used += add
    next_offset = offset_zero + len(kept) + 1
    hint = (
        f"output bounded at {MAX_READ_OUTPUT_BYTES // 1024} KiB; "
        f"continue with offset={next_offset} or use grep/python"
    )
    bounded = "\n".join(kept)
    bounded = f"{bounded}\n... [{hint}]" if bounded else f"[{hint}]"
    summary = output.summary if "(truncated)" in output.summary else f"{output.summary} (truncated)"
    return ToolOutput(
        summary=summary,
        details=bounded,
        details_format=output.details_format,
        is_error=output.is_error,
        extra_data=output.extra_data,
        content_parts=output.content_parts,
    )


class FileReadTool(_SandboxFilesystemTool):
    name = "file_read"
    description = (
        "Read a file. Returns 'N|text' lines for text, extracted plain text for "
        "PDF/DOCX/PPTX/XLSX, or PNG/JPEG/WebP/GIF images when vision is supported."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=60.0,
    )

    def get_schema(self) -> dict:
        return _schema(
            {
                "path": {
                    "type": "string",
                    "description": "Virtual file path (e.g. /workspace/file.py)",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 1,
                    "default": 1,
                    "description": "1-based start line",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_READ_LIMIT,
                    "default": 500,
                    "description": f"Max lines (up to {MAX_READ_LIMIT}; output capped at {MAX_READ_OUTPUT_BYTES // 1024} KiB)",
                },
                **REMARK_PROPERTY,
            },
            ["path", "remark"],
        )

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        raw_path = str(parameters["path"])
        try:
            target = _resolve_ctx_path(ctx, raw_path, resolver=self._workspace_resolver)
        except PathEscapeError as exc:
            yield ToolOutput(summary="invalid path", details=str(exc), is_error=True)
            return
        seg_base = _workspace_base_for_segments(ctx, resolver=self._workspace_resolver)
        if _has_control_internal_segment(raw_path) or _has_control_internal_segment(
            target, storage_root=seg_base
        ):
            yield ToolOutput(
                summary="invalid path",
                details=f"path is internal and not accessible: {raw_path}",
                is_error=True,
            )
            return
        # 图片必须在主机登记成 ImagePart。沙箱 atlas_fs 只会报「二进制不能当文本读」，
        # 模型就会改用 Python 猜像素（用户工作区里的 WebP 已经踩过这个坑）。
        if target.is_file():
            display = _display_path(ctx, raw_path, resolver=self._workspace_resolver)
            if image := await _read_as_image(
                ctx,
                target,
                display=display,
                image_cache=self._image_cache,
                multimodal_config=self._multimodal_config,
            ):
                yield apply_remark(image, parameters)
                return
        offset = max(int(parameters.get("offset") or 1), 1) - 1
        bounded_limit = min(max(int(parameters.get("limit") or 500), 1), MAX_READ_LIMIT)
        sandbox_params = {**parameters, "limit": bounded_limit}
        if output := await self._sandbox("read", sandbox_params, ctx):
            yield _bound_sandbox_read_output(output, offset_zero=offset)
            return
        if not target.is_file():
            display = _display_path(ctx, raw_path, resolver=self._workspace_resolver)
            yield ToolOutput(
                summary="not found", details=f"File not found: {display}", is_error=True
            )
            return
        display = _display_path(ctx, raw_path, resolver=self._workspace_resolver)
        limit = bounded_limit
        if is_document(target):
            try:
                text = await asyncio.to_thread(extract_text, target)
            except ExtractionError as exc:
                yield ToolOutput(
                    summary="cannot extract document",
                    details=f"{display}: {exc}",
                    is_error=True,
                )
                return
            chunk, truncated = _slice_text_bounded(
                text, offset=offset, limit=limit, max_output_bytes=MAX_READ_OUTPUT_BYTES
            )
        elif await asyncio.to_thread(_looks_binary, target):
            size_kb = target.stat().st_size / 1024
            yield ToolOutput(
                summary="binary file",
                details=(
                    f"{display} is a binary file ({size_kb:.1f} KiB), cannot be read as text."
                ),
                is_error=True,
            )
            return
        else:
            chunk, truncated = await asyncio.to_thread(
                _read_lines_streaming,
                target,
                offset=offset,
                limit=limit,
                max_output_bytes=MAX_READ_OUTPUT_BYTES,
                max_line_bytes=MAX_LINE_BYTES,
            )
        numbered = "\n".join(chunk)
        if truncated:
            hint = (
                f"offset scan exceeded {MAX_READ_SKIP_BYTES // (1024 * 1024)} MiB; "
                "inspect deep file offsets with a Python/shell command"
                if not numbered and offset > 0
                else (
                    f"output bounded at {MAX_READ_OUTPUT_BYTES // 1024} KiB; "
                    f"continue with offset={offset + len(chunk) + 1} or use grep/python"
                )
            )
            numbered = f"{numbered}\n... [{hint}]" if numbered else f"[{hint}]"
        summary = f"Read {len(chunk)} lines from {display}" + (" (truncated)" if truncated else "")
        yield apply_remark(
            ToolOutput(summary=summary, details=numbered, details_format="text"),
            parameters,
        )


class FileWriteTool(_SandboxFilesystemTool):
    name = "file_write"
    description = (
        "Create or overwrite a text file under /workspace or /data; "
        "creates parent directories automatically."
    )
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="auto",
        timeout_seconds=60.0,
    )

    def get_schema(self) -> dict:
        return _schema(
            {
                "path": {
                    "type": "string",
                    "description": "Virtual file path (e.g. /workspace/file.py)",
                },
                "content": {"type": "string"},
                **REMARK_PROPERTY,
            },
            ["path", "content", "remark"],
        )

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        path = str(parameters.get("path", ""))
        content = str(parameters.get("content", ""))
        if output := await self._sandbox("write", parameters, ctx):
            if not output.is_error:
                display_written = _display_path(ctx, path, resolver=self._workspace_resolver)
                output = _attach_workspace_path(output, display_written)
                if lint_err := _lint_written_file(
                    ctx, path, content, resolver=self._workspace_resolver
                ):
                    yield lint_err
                    return
            yield apply_remark(output, parameters)
            return
        if blocked := _guard_host_write(parameters, ctx, resolver=self._workspace_resolver):
            yield blocked
            return
        if blocked := await _reserve_write_quota(
            "write",
            parameters,
            ctx,
            storage_quota=self._storage_quota,
            resolver=self._workspace_resolver,
        ):
            yield blocked
            return
        try:
            target = _resolve_ctx_path(ctx, path, resolver=self._workspace_resolver)
        except PathEscapeError as exc:
            yield ToolOutput(summary="invalid path", details=str(exc), is_error=True)
            return
        seg_base = _workspace_base_for_segments(ctx, resolver=self._workspace_resolver)
        if _has_control_internal_segment(path) or _has_control_internal_segment(
            target, storage_root=seg_base
        ):
            yield ToolOutput(
                summary="invalid path",
                details=f"path is internal and not accessible: {path}",
                is_error=True,
            )
            return
        if _has_readonly_internal_segment(path) or _has_readonly_internal_segment(
            target, storage_root=seg_base
        ):
            yield ToolOutput(
                summary="invalid path",
                details=f"path is read-only internal metadata: {path}",
                is_error=True,
            )
            return
        encoded = content.encode("utf-8")
        if len(encoded) > MAX_WRITE_BYTES:
            yield ToolOutput(
                summary="payload too large",
                details=(
                    f"write payload exceeds {MAX_WRITE_BYTES // (1024 * 1024)} MiB limit; "
                    "write large files via a Python/shell script instead."
                ),
                is_error=True,
            )
            return
        mkdir_sandbox(target.parent)
        target.write_bytes(encoded)
        chown_sandbox(target)
        written_path = _display_path(ctx, path, resolver=self._workspace_resolver)
        if lint_err := _lint_written_file(ctx, path, content, resolver=self._workspace_resolver):
            yield lint_err
            return
        yield apply_remark(
            _attach_workspace_path(
                ToolOutput(
                    summary=f"Wrote {len(encoded)} bytes to {written_path}",
                    details=f"Wrote {len(encoded)} bytes to {written_path}",
                ),
                written_path,
            ),
            parameters,
        )


class FileEditTool(_SandboxFilesystemTool):
    name = "file_edit"
    description = (
        "Replace the first exact occurrence of old_string with new_string in an existing "
        "file under /workspace or /data. Preserve indentation; omit 'N|' line prefixes."
    )
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="auto",
        timeout_seconds=60.0,
    )

    def get_schema(self) -> dict:
        return _schema(
            {
                "path": {
                    "type": "string",
                    "description": "Virtual file path (e.g. /workspace/file.py)",
                },
                "old_string": {
                    "type": "string",
                    "description": "Include surrounding context if repeated",
                },
                "new_string": {"type": "string"},
                **REMARK_PROPERTY,
            },
            ["path", "old_string", "new_string", "remark"],
        )

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        path = str(parameters.get("path", ""))
        if output := await self._sandbox("edit", parameters, ctx):
            if not output.is_error:
                display_edited = _display_path(ctx, path, resolver=self._workspace_resolver)
                output = _attach_workspace_path(output, display_edited)
                if lint_err := _lint_written_file(ctx, path, resolver=self._workspace_resolver):
                    yield lint_err
                    return
            yield apply_remark(output, parameters)
            return
        if blocked := _guard_host_write(parameters, ctx, resolver=self._workspace_resolver):
            yield blocked
            return
        if blocked := await _reserve_write_quota(
            "edit",
            parameters,
            ctx,
            storage_quota=self._storage_quota,
            resolver=self._workspace_resolver,
        ):
            yield blocked
            return
        try:
            target = _resolve_ctx_path(ctx, path, resolver=self._workspace_resolver)
        except PathEscapeError as exc:
            yield ToolOutput(summary="invalid path", details=str(exc), is_error=True)
            return
        seg_base = _workspace_base_for_segments(ctx, resolver=self._workspace_resolver)
        if _has_control_internal_segment(path) or _has_control_internal_segment(
            target, storage_root=seg_base
        ):
            yield ToolOutput(
                summary="invalid path",
                details=f"path is internal and not accessible: {path}",
                is_error=True,
            )
            return
        if _has_readonly_internal_segment(path) or _has_readonly_internal_segment(
            target, storage_root=seg_base
        ):
            yield ToolOutput(
                summary="invalid path",
                details=f"path is read-only internal metadata: {path}",
                is_error=True,
            )
            return
        if not target.is_file():
            yield ToolOutput(summary="not found", details="File not found", is_error=True)
            return
        size = target.stat().st_size
        if size > MAX_EDIT_FILE_BYTES:
            size_mb = size / (1024 * 1024)
            cap_mb = MAX_EDIT_FILE_BYTES / (1024 * 1024)
            yield ToolOutput(
                summary="file too large to edit",
                details=(
                    f"{_display_path(ctx, path, resolver=self._workspace_resolver)} is too large for in-memory edit "
                    f"({size_mb:.1f} MiB > {cap_mb:.0f} MiB limit); edit it with a streaming "
                    "Python/shell script instead."
                ),
                is_error=True,
            )
            return
        old = str(parameters["old_string"])
        new = str(parameters.get("new_string", ""))
        text = target.read_text(encoding="utf-8", errors="replace")
        if not old or old not in text:
            yield ToolOutput(
                summary="pattern missing", details="old_string not found", is_error=True
            )
            return
        updated = text.replace(old, new, 1)
        if len(updated.encode("utf-8")) > MAX_WRITE_BYTES:
            yield ToolOutput(
                summary="payload too large",
                details=f"edited file exceeds {MAX_WRITE_BYTES // (1024 * 1024)} MiB limit",
                is_error=True,
            )
            return
        target.write_text(updated, encoding="utf-8")
        edited_path = _display_path(ctx, path, resolver=self._workspace_resolver)
        if lint_err := _lint_written_file(ctx, path, updated, resolver=self._workspace_resolver):
            yield lint_err
            return
        yield apply_remark(
            _attach_workspace_path(
                ToolOutput(
                    summary=f"Edited {edited_path}",
                    details=f"Replacement applied in {edited_path}",
                ),
                edited_path,
            ),
            parameters,
        )


def _ls_line(path: Path) -> str:
    """``name/`` for directories, ``name  <size>  <mtime>`` for files (never follows symlinks)."""
    try:
        st = path.lstat()
    except OSError:
        return path.name
    if stat.S_ISLNK(st.st_mode):
        return f"{path.name}@"
    if stat.S_ISDIR(st.st_mode):
        return f"{path.name}/"
    size = float(st.st_size)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            break
        size /= 1024
    shown = f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
    mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
    return f"{path.name}  {shown}  {mtime}"


def _list_dir_local(ctx: ToolExecutionContext, target: Path) -> tuple[list[str], bool]:
    items: list[tuple[bool, str, Path]] = []
    truncated = False
    for path in target.iterdir():
        if path.name in _CONTROL_INTERNAL_DIRS or path.name in _HIDDEN_SYSTEM_FILES:
            continue
        if not _is_visible_tool_path(ctx, path):
            continue
        if len(items) >= MAX_LS_ENTRIES:
            truncated = True
            break
        try:
            is_dir = stat.S_ISDIR(path.lstat().st_mode)
        except OSError:
            is_dir = False
        items.append((not is_dir, path.name.lower(), path))
    items.sort(key=lambda row: (row[0], row[1]))
    lines = [_ls_line(row[2]) for row in items]
    if truncated:
        lines.append(f"... [directory listing bounded at {MAX_LS_ENTRIES} entries]")
    return lines, truncated


class LsTool(_SandboxFilesystemTool):
    name = "ls"
    description = "List visible directory entries (dirs end with '/'; files show size and mtime)."
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=30.0,
    )

    def get_schema(self) -> dict:
        return _schema(
            {
                "path": {
                    "type": "string",
                    "default": "/workspace",
                    "description": "Virtual directory path (e.g. /workspace)",
                }
            },
            [],
        )

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        if output := await self._sandbox("ls", parameters, ctx):
            yield output
            return
        try:
            target = _resolve_ctx_path(
                ctx, str(parameters.get("path") or "/workspace"), resolver=self._workspace_resolver
            )
        except PathEscapeError as exc:
            yield ToolOutput(summary="invalid path", details=str(exc), is_error=True)
            return
        if not target.is_dir():
            display = _display_path(
                ctx, str(parameters.get("path") or "/workspace"), resolver=self._workspace_resolver
            )
            yield ToolOutput(summary="not a directory", details=display, is_error=True)
            return
        seg_base = _workspace_base_for_segments(ctx, resolver=self._workspace_resolver)
        if _has_control_internal_segment(target, storage_root=seg_base):
            yield ToolOutput(
                summary="invalid path",
                details="path is internal and not accessible",
                is_error=True,
            )
            return
        lines, truncated = await asyncio.to_thread(_list_dir_local, ctx, target)
        count = len(lines) - (1 if truncated else 0)
        summary = f"{count} entries" + (" (truncated)" if truncated else "")
        yield ToolOutput(summary=summary, details="\n".join(lines) or "(empty)")


def _iter_grep_files(root: Path):
    if root.is_file():
        yield root
        return
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(
            d
            for d in dirs
            if d not in _CONTROL_INTERNAL_DIRS and not (Path(current) / d).is_symlink()
        )
        for name in sorted(files):
            candidate = Path(current) / name
            if not candidate.is_symlink():
                yield candidate


def _grep_local(
    ctx: ToolExecutionContext,
    root: Path,
    pattern: re.Pattern[str],
    glob_pattern: str,
    *,
    resolver: Any | None = None,
) -> tuple[list[str], int, bool]:
    matches: list[str] = []
    scanned_files = 0
    scanned_bytes = 0
    skipped_large = 0
    budget_hit = False
    for file_path in _iter_grep_files(root):
        if not _is_visible_tool_path(ctx, file_path):
            continue
        if not fnmatch.fnmatch(file_path.name, glob_pattern):
            continue
        scanned_files += 1
        if scanned_files > MAX_GREP_FILES:
            budget_hit = True
            break
        try:
            st = file_path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if st.st_size > MAX_GREP_FILE_BYTES:
            skipped_large += 1
            continue
        if _looks_binary(file_path):
            continue
        try:
            with file_path.open("rb") as handle:
                line_no = 0
                while True:
                    raw = handle.readline(MAX_LINE_BYTES + 1)
                    if not raw:
                        break
                    line_no += 1
                    scanned_bytes += len(raw)
                    overlong = len(raw) > MAX_LINE_BYTES and not raw.endswith(b"\n")
                    line = raw[:MAX_LINE_BYTES].rstrip(b"\r\n").decode("utf-8", errors="replace")
                    if pattern.search(line):
                        display = _display_path(ctx, str(file_path), resolver=resolver)
                        matches.append(f"{display}:{line_no}:{line[:200]}")
                        if len(matches) >= 100:
                            return matches, skipped_large, False
                    if overlong:
                        drained = 0
                        while drained < MAX_LINE_DRAIN_BYTES:
                            chunk = handle.readline(65536)
                            if not chunk or chunk.endswith(b"\n"):
                                break
                            drained += len(chunk)
                            scanned_bytes += len(chunk)
                        else:
                            break
                    if scanned_bytes >= MAX_GREP_SCAN_BYTES:
                        budget_hit = True
                        break
        except OSError:
            continue
        if budget_hit:
            break
    return matches, skipped_large, budget_hit


class GrepTool(_SandboxFilesystemTool):
    name = "grep"
    description = (
        "Search text files for pattern matches (skips binaries; returns up to 100 "
        "file:line:text matches)."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=60.0,
    )

    def get_schema(self) -> dict:
        return _schema(
            {
                "pattern": {"type": "string", "description": "Python regex"},
                "path": {
                    "type": "string",
                    "default": "/workspace",
                    "description": "Virtual file or directory path (e.g. /workspace)",
                },
                "glob": {
                    "type": "string",
                    "default": "*",
                    "description": "Basename glob only (e.g. *.py, not path globs)",
                },
            },
            ["pattern"],
        )

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        if output := await self._sandbox("grep", parameters, ctx):
            yield output
            return
        try:
            pattern = re.compile(str(parameters["pattern"]))
        except re.error as exc:
            yield ToolOutput(summary="invalid regex", details=str(exc), is_error=True)
            return
        glob_pattern = str(parameters.get("glob") or "*")
        try:
            root = _resolve_ctx_path(
                ctx, str(parameters.get("path") or "/workspace"), resolver=self._workspace_resolver
            )
        except PathEscapeError as exc:
            yield ToolOutput(summary="invalid path", details=str(exc), is_error=True)
            return
        seg_base = _workspace_base_for_segments(ctx, resolver=self._workspace_resolver)
        if _has_control_internal_segment(root, storage_root=seg_base):
            yield ToolOutput(
                summary="invalid path",
                details="path is internal and not accessible",
                is_error=True,
            )
            return
        # Walks and reads the tree (often NFS): keep it off the event loop.
        matches, skipped_large, budget_hit = await asyncio.to_thread(
            _grep_local, ctx, root, pattern, glob_pattern, resolver=self._workspace_resolver
        )
        notes: list[str] = []
        if skipped_large:
            notes.append(
                f"skipped {skipped_large} file(s) > {MAX_GREP_FILE_BYTES // (1024 * 1024)} MiB"
            )
        if budget_hit:
            notes.append("scan budget reached")
        summary = f"{len(matches)} matches" + (f" ({'; '.join(notes)})" if notes else "")
        yield ToolOutput(
            summary=summary,
            details="\n".join(matches) or "No matches",
            details_format="text",
        )


class GlobTool(_SandboxFilesystemTool):
    name = "glob"
    description = "Find files and directories matching pattern (returns up to 200 sorted paths)."
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=60.0,
    )

    def get_schema(self) -> dict:
        return _schema(
            {
                "pattern": {"type": "string", "description": "Path glob (e.g. **/*.py)"},
                "path": {
                    "type": "string",
                    "default": "/workspace",
                    "description": "Virtual root directory (e.g. /workspace)",
                },
            },
            ["pattern"],
        )

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        if output := await self._sandbox("glob", parameters, ctx):
            yield output
            return
        try:
            root = _resolve_ctx_path(
                ctx, str(parameters.get("path") or "/workspace"), resolver=self._workspace_resolver
            )
        except PathEscapeError as exc:
            yield ToolOutput(summary="invalid path", details=str(exc), is_error=True)
            return
        seg_base = _workspace_base_for_segments(ctx, resolver=self._workspace_resolver)
        if _has_control_internal_segment(root, storage_root=seg_base):
            yield ToolOutput(
                summary="invalid path",
                details="path is internal and not accessible",
                is_error=True,
            )
            return
        pattern = str(parameters["pattern"]).replace("\\", "/").strip()
        if not pattern or pattern.startswith("/") or ".." in pattern.split("/"):
            yield ToolOutput(
                summary="invalid pattern",
                details=f"glob pattern cannot traverse outside target directory: {pattern}",
                is_error=True,
            )
            return
        found = await asyncio.to_thread(_glob_local, ctx, root, pattern)
        lines = [_display_path(ctx, str(path), resolver=self._workspace_resolver) for path in found]
        yield ToolOutput(summary=f"{len(lines)} files", details="\n".join(lines) or "No files")


def _glob_matches_rel(rel_posix: str, pattern: str) -> bool:
    pat_parts = [part for part in pattern.split("/") if part and part != "."]
    rel_parts = [part for part in rel_posix.split("/") if part and part != "."]

    def _match(pi: int, ri: int) -> bool:
        while pi < len(pat_parts):
            pat = pat_parts[pi]
            if pat == "**":
                while pi + 1 < len(pat_parts) and pat_parts[pi + 1] == "**":
                    pi += 1
                if pi == len(pat_parts) - 1:
                    return True
                return any(_match(pi + 1, next_ri) for next_ri in range(ri, len(rel_parts) + 1))
            if ri >= len(rel_parts) or not fnmatch.fnmatchcase(rel_parts[ri], pat):
                return False
            pi += 1
            ri += 1
        return ri == len(rel_parts)

    return _match(0, 0)


def _glob_local(ctx: ToolExecutionContext, root: Path, pattern: str) -> list[Path]:
    resolved_root = root.resolve()
    matches: list[Path] = []
    visited = 0
    for current, dirs, files in os.walk(resolved_root, followlinks=False):
        dirs[:] = sorted(
            d
            for d in dirs
            if d not in _CONTROL_INTERNAL_DIRS and not (Path(current) / d).is_symlink()
        )
        cur_path = Path(current)
        for name in sorted((*dirs, *files)):
            visited += 1
            if visited > MAX_GLOB_WALK_ENTRIES:
                break
            if name in _CONTROL_INTERNAL_DIRS or name in _HIDDEN_SYSTEM_FILES:
                continue
            candidate = cur_path / name
            if candidate.is_symlink():
                continue
            if not _is_visible_tool_path(ctx, candidate):
                continue
            try:
                rel = candidate.relative_to(resolved_root).as_posix()
            except ValueError:
                continue
            if _glob_matches_rel(rel, pattern):
                matches.append(candidate)
                if len(matches) >= MAX_GLOB_MATCHES:
                    break
        if visited > MAX_GLOB_WALK_ENTRIES or len(matches) >= MAX_GLOB_MATCHES:
            break
    return sorted(matches)
