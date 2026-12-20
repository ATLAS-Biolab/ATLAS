"""Unified workspace file attachments for chat turns."""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections import OrderedDict
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

AttachmentKind = Literal["image", "file"]

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SHA256_CACHE_MAX = 512
_SHA256_CACHE: OrderedDict[tuple[str, int, int, int], str] = OrderedDict()
_SHA256_LOCK = threading.Lock()


def normalize_sha256(value: str | None) -> str | None:
    """Return lowercase 64-char hex digest or ``None``; raise ``ValueError`` if malformed."""
    if value is None:
        return None
    cleaned = str(value).strip().lower()
    if not cleaned:
        return None
    if not _SHA256_RE.fullmatch(cleaned):
        raise ValueError(f"invalid sha256 digest: {value!r}")
    return cleaned


def file_sha256_cached(target: Path, stat_result: os.stat_result | None = None) -> str:
    """Compute file SHA-256 with an in-process LRU keyed by ``(path, ino, mtime_ns, size)``."""
    st = stat_result if stat_result is not None else target.stat()
    key = (str(target), st.st_ino, st.st_mtime_ns, st.st_size)
    with _SHA256_LOCK:
        hit = _SHA256_CACHE.get(key)
        if hit is not None:
            _SHA256_CACHE.move_to_end(key)
            return hit
    with target.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    with _SHA256_LOCK:
        _SHA256_CACHE[key] = digest
        _SHA256_CACHE.move_to_end(key)
        while len(_SHA256_CACHE) > _SHA256_CACHE_MAX:
            _SHA256_CACHE.popitem(last=False)
    return digest


class WorkspaceAttachment(BaseModel):
    """Validated workspace file attached to a user turn.

    Both images and non-image files use this exact model. Images are never
    base64-encoded on ``USER_INPUT``; vision models inspect them via ``file_read``.
    ``sha256`` pins the file content at send time so historical chat bubbles never
    silently render a newly overwritten or recreated same-name file.
    """

    path: str
    name: str
    mime_type: str = "application/octet-stream"
    size: int = Field(default=0, ge=0)
    kind: AttachmentKind = "file"
    sha256: str | None = None

    model_config = {"extra": "ignore"}

    @field_validator("path")
    @classmethod
    def _validate_workspace_path(cls, value: str) -> str:
        cleaned = str(value or "").strip().replace("\\", "/")
        if not cleaned.startswith("/workspace/"):
            raise ValueError(f"attachment path must start with /workspace/: {value!r}")
        parts = PurePosixPath(cleaned.removeprefix("/workspace/")).parts
        if not parts or any(part in {"", ".", ".."} for part in parts):
            raise ValueError(f"invalid attachment workspace path: {value!r}")
        return "/workspace/" + "/".join(parts)

    @field_validator("sha256")
    @classmethod
    def _validate_sha256(cls, value: str | None) -> str | None:
        return normalize_sha256(value)

    def to_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


def format_byte_size(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def format_attachments_block(attachments: list[WorkspaceAttachment]) -> str:
    """Clean text listing appended to the LLM-facing user turn."""
    if not attachments:
        return ""
    lines = [
        f"- {item.path} ({item.mime_type}, {format_byte_size(item.size)})" for item in attachments
    ]
    return "Attached files:\n" + "\n".join(lines)
