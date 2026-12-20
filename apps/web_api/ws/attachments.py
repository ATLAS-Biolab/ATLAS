"""WS ``query.attachments`` → validated ``WorkspaceAttachment`` list.

The whole batch is verified before the turn starts. Every attachment (image or
non-image) is a real file already uploaded into the session's ``/workspace/``
(typically ``/workspace/attachments/...``). No bytes are transferred over WS, no
base64 is created, and no second media store is written.
"""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
from pathlib import Path, PurePosixPath
from typing import Any

from core.filesystem.service import INTERNAL_WORKSPACE_DIRS
from core.media.attachments import WorkspaceAttachment
from core.media.sniff import sniff_image_mime
from core.tools.paths import (
    PathEscapeError,
    WorkspaceScope,
    normalize_workspace_path,
    resolve_workspace_path,
)

_IMAGE_SNIFF_BYTES = 32
# Images up to 64 MiB and general attachments up to 16 MiB get content-pinned so
# historical chat bubbles never silently show a replaced same-name file.
_MAX_IMAGE_SHA256_BYTES = 64 * 1024 * 1024
_MAX_FILE_SHA256_BYTES = 16 * 1024 * 1024


class AttachmentResolutionError(Exception):
    """Batch rejected; ``code`` is the stable wire code."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


async def resolve_attachments(
    raw: Any,
    *,
    storage_root: str,
    scope: WorkspaceScope,
    user_id: str | None = None,
    max_attachments: int = 20,
) -> list[WorkspaceAttachment]:
    """Validate uploaded workspace file references, or refuse the whole batch."""
    if not raw:
        return []
    if not isinstance(raw, list):
        raise AttachmentResolutionError("attachments must be a list", code="invalid_attachment")
    if len(raw) > max_attachments:
        raise AttachmentResolutionError(
            f"{len(raw)} attachments exceeds the limit of {max_attachments}",
            code="invalid_attachment",
        )
    return await asyncio.to_thread(
        _resolve_sync,
        raw,
        storage_root=storage_root,
        scope=scope,
        user_id=user_id,
    )


def _resolve_sync(
    raw: list[Any],
    *,
    storage_root: str,
    scope: WorkspaceScope,
    user_id: str | None,
) -> list[WorkspaceAttachment]:
    resolved: list[WorkspaceAttachment] = []
    seen_paths: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise AttachmentResolutionError(
                "attachment must be an object", code="invalid_attachment"
            )
        raw_path = str(item.get("path") or "").strip().replace("\\", "/")
        if not raw_path or not raw_path.startswith("/workspace/"):
            raise AttachmentResolutionError(
                "attachment path must start with /workspace/", code="invalid_attachment"
            )
        try:
            normalized = normalize_workspace_path(storage_root, scope, raw_path, user_id=user_id)
        except PathEscapeError as exc:
            raise AttachmentResolutionError(str(exc), code="attachment_access_denied") from exc
        if not normalized.startswith("/workspace/"):
            raise AttachmentResolutionError(
                "attachment path must remain under /workspace/", code="attachment_access_denied"
            )
        rel_parts = PurePosixPath(normalized.removeprefix("/workspace/")).parts
        if not rel_parts or any(
            part in {".", ".."} or part in INTERNAL_WORKSPACE_DIRS for part in rel_parts
        ):
            raise AttachmentResolutionError(
                f"attachment path not allowed: {normalized}", code="attachment_access_denied"
            )
        if normalized in seen_paths:
            continue
        seen_paths.add(normalized)
        try:
            target = resolve_workspace_path(storage_root, scope, normalized, user_id=user_id)
        except PathEscapeError as exc:
            raise AttachmentResolutionError(str(exc), code="attachment_access_denied") from exc
        if target.is_symlink() or not target.is_file():
            raise AttachmentResolutionError(
                f"attachment not found: {normalized}", code="attachment_not_found"
            )
        resolved.append(_inspect_file(target, normalized, item.get("mime_type")))
    return resolved


def _inspect_file(
    target: Path,
    virtual_path: str,
    client_mime: Any,
) -> WorkspaceAttachment:
    digest: str | None = None
    try:
        size = target.stat().st_size
        with target.open("rb") as handle:
            header = handle.read(_IMAGE_SNIFF_BYTES)
            sniffed = sniff_image_mime(header)
            hash_cap = _MAX_IMAGE_SHA256_BYTES if sniffed is not None else _MAX_FILE_SHA256_BYTES
            if size <= hash_cap:
                handle.seek(0)
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError as exc:
        raise AttachmentResolutionError(
            f"attachment unreadable: {virtual_path}", code="attachment_not_found"
        ) from exc
    if sniffed is not None:
        return WorkspaceAttachment(
            path=virtual_path,
            name=target.name,
            mime_type=sniffed,
            size=size,
            kind="image",
            sha256=digest,
        )
    guessed, _ = mimetypes.guess_type(target.name)
    hint = str(client_mime or "").strip() if isinstance(client_mime, str) else ""
    mime = (
        guessed
        or (hint if "/" in hint and not hint.startswith("image/") else "")
        or "application/octet-stream"
    )
    return WorkspaceAttachment(
        path=virtual_path,
        name=target.name,
        mime_type=mime,
        size=size,
        kind="file",
        sha256=digest,
    )
