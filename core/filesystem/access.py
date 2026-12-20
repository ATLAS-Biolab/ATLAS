"""Virtual path write policy for ``/workspace``, ``/shared``, ``/public``, and ``/skills``."""

from __future__ import annotations

from pathlib import Path

from core.tools.paths import PathEscapeError


class PathNotWritableError(ValueError):
    """Caller may read this virtual path but must not write it via filesystem APIs."""


def is_public_virtual_path(path: str) -> bool:
    normalized = str(path or "").replace("\\", "/").strip()
    return normalized == "/public" or normalized.startswith("/public/")


def is_shared_virtual_path(path: str) -> bool:
    normalized = str(path or "").replace("\\", "/").strip()
    return normalized == "/shared" or normalized.startswith("/shared/")


def is_workspace_virtual_path(path: str) -> bool:
    normalized = str(path or "").replace("\\", "/").strip()
    return normalized == "/workspace" or normalized.startswith("/workspace/")


def validate_public_virtual_path(path: str) -> str:
    """Normalize and validate a ``/public/...`` virtual path (no host resolve)."""
    normalized = str(path or "").replace("\\", "/").strip()
    if not is_public_virtual_path(normalized):
        raise PathEscapeError(f"path must be under /public: {path}")
    parts = [part for part in normalized.split("/") if part]
    if ".." in parts or "." in parts:
        raise PathEscapeError(f"path escapes public root: {path}")
    return "/" + "/".join(parts)


def assert_path_writable(path: str) -> None:
    """Reject generic filesystem writes to shared trees.

    ``/public`` is globally read-only (pure public data; runtime platform skills
    live under ``/skills/platform``). ``/skills`` writes go through skill
    install / companion helpers, not ``FilesystemService`` or sandbox write ops.
    """
    normalized = str(path or "").replace("\\", "/").strip()
    if is_public_virtual_path(normalized):
        raise PathNotWritableError(
            "/public is read-only; platform skills use Admin skill APIs, not filesystem write"
        )
    if is_shared_virtual_path(normalized):
        raise PathNotWritableError(
            "/shared is read-only; publish files to the project shared area "
            "through the dedicated publish action"
        )
    if normalized == "/skills" or normalized.startswith("/skills/"):
        raise PathNotWritableError(
            "/skills is strictly read-only; author or edit skills under "
            "/workspace/skills/<slug>/ and publish with skill_publish"
        )


def public_bind_mount(*, storage_root: Path, host_storage_root: Path) -> tuple[Path, str]:
    """Return ``(host_path, /public)`` for a read-only Docker bind."""
    local = storage_root / "public"
    local.mkdir(parents=True, exist_ok=True)
    return host_storage_root / "public", "/public"
