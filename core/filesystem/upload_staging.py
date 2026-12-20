"""Chunked-upload staging area: ``<storage_root>/.uploads/<user_id>/<upload_id>/``.

Each session holds ``metadata.json``, a ``data.part`` preallocated to the final size
that every chunk writes into at ``index * chunk_size``, and one ``<index>.done`` marker
per verified chunk. ``finalize_upload`` renames ``data.part`` onto the target, so a
crash mid-upload leaves bytes only here, where the TTL sweep reclaims them.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import math
import os
import secrets
import shutil
import stat
import time
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from core.config.models import StorageConfig
from core.filesystem.safe_open import open_dir_nofollow
from core.filesystem.sandbox_owner import chown_sandbox, mkdir_sandbox
from pydantic import BaseModel

UPLOAD_STAGING_DIR = ".uploads"
_DATA_FILE = "data.part"
_METADATA_FILE = "metadata.json"
_DONE_SUFFIX = ".done"
_COPY_BUFFER = 1024 * 1024
# Linux ext4 / NFS / NAS NAME_MAX is 255 UTF-8 bytes, whereas macOS APFS and
# Windows NTFS allow 255 UTF-16 code units (up to ~765 UTF-8 bytes for CJK).
MAX_UPLOAD_FILENAME_BYTES = 255
_MAX_PRESERVED_EXT_BYTES = 32
_COMPOUND_UPLOAD_EXTENSIONS = (
    ".tar.gz",
    ".tar.bz2",
    ".tar.xz",
    ".pdb.gz",
    ".sdf.gz",
    ".fastq.gz",
    ".fq.gz",
    ".vcf.gz",
)


class UploadError(Exception):
    """Base for upload failures the transport layer maps to a status code."""


class UploadNotFoundError(UploadError):
    pass


class UploadPlanError(UploadError):
    """Malformed plan or chunk (bad index, wrong length, chunk_size over the cap)."""


class UploadTooLargeError(UploadError):
    def __init__(self, limit_bytes: int) -> None:
        super().__init__("upload too large")
        self.limit_bytes = limit_bytes


class UploadChecksumError(UploadError):
    pass


class UploadIncompleteError(UploadError):
    def __init__(self, missing: list[int]) -> None:
        super().__init__(f"missing chunks: {missing[:5]}")
        self.missing = missing


class UploadTargetIsDirectoryError(UploadError):
    pass


class UploadDirConflictError(UploadError):
    """An ancestor of the upload target already exists as a file or symlink."""

    def __init__(self, path: str) -> None:
        super().__init__(f"upload directory conflicts with existing file: {path}")
        self.path = path


class InsufficientStorageError(UploadError):
    pass


class UploadFilenameTooLongError(UploadError):
    """Filename or path component exceeds the target filesystem byte limit."""

    def __init__(self, max_bytes: int = MAX_UPLOAD_FILENAME_BYTES) -> None:
        super().__init__(f"filename exceeds {max_bytes} UTF-8 bytes")
        self.max_bytes = max_bytes


def _split_upload_name(name: str, max_bytes: int) -> tuple[str, str]:
    lower = name.lower()
    for suffix in _COMPOUND_UPLOAD_EXTENSIONS:
        if lower.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)], name[-len(suffix) :]
    dot = name.rfind(".")
    if dot > 0:
        ext = name[dot:]
        ext_bytes = len(ext.encode("utf-8"))
        if ext_bytes <= _MAX_PRESERVED_EXT_BYTES and ext_bytes < max_bytes - 10:
            return name[:dot], ext
    return name, ""


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    cut = max_bytes
    while cut > 0 and (raw[cut] & 0xC0) == 0x80:
        cut -= 1
    return raw[:cut].decode("utf-8")


def normalize_upload_filename(filename: str, *, max_bytes: int = MAX_UPLOAD_FILENAME_BYTES) -> str:
    """Validate an uploaded leaf name and deterministically clamp it to ``max_bytes`` UTF-8 bytes.

    Names already within ``max_bytes`` are returned unchanged. Overlong names (e.g.
    CJK titles valid on macOS/Windows but exceeding Linux/NAS 255-byte ``NAME_MAX``)
    are truncated on a UTF-8 character boundary while preserving the extension and
    appending an 8-hex SHA-256 suffix of the original name so distinct long files
    sharing a prefix never collide.
    """
    if "\x00" in filename:
        raise UploadPlanError("invalid filename")
    name = Path(filename).name.strip()
    if not name or name in {".", ".."} or "/" in name or "\\" in name or name == ".memory":
        raise UploadPlanError("invalid filename")
    encoded = name.encode("utf-8")
    if len(encoded) <= max_bytes:
        return name
    stem, ext = _split_upload_name(name, max_bytes)
    digest = hashlib.sha256(encoded).hexdigest()[:8]
    tail = f"-{digest}{ext}"
    tail_bytes = len(tail.encode("utf-8"))
    stem_budget = max_bytes - tail_bytes
    if stem_budget <= 0:
        fallback = f"{digest}{ext}"
        if len(fallback.encode("utf-8")) <= max_bytes:
            return fallback
        raise UploadFilenameTooLongError(max_bytes)
    short_stem = _truncate_utf8(stem, stem_budget).rstrip(" .-_")
    if not short_stem or short_stem in {".", ".."}:
        short_stem = "file" if len(b"file") <= stem_budget else _truncate_utf8("f", stem_budget)
    if not short_stem:
        return f"{digest}{ext}"
    return f"{short_stem}{tail}"


class UploadMetadata(BaseModel):
    user_id: str
    target_path: str
    target_file: str
    total_size: int
    chunk_size: int
    total_chunks: int
    project_id: str | None = None
    session_id: str | None = None


def staging_root(storage_root: str | Path) -> Path:
    return Path(storage_root) / UPLOAD_STAGING_DIR


def validate_upload_plan(
    total_size: int, chunk_size: int, total_chunks: int, storage: StorageConfig
) -> None:
    if total_size > storage.upload_max_file_bytes:
        raise UploadTooLargeError(storage.upload_max_file_bytes)
    if chunk_size > storage.upload_max_chunk_bytes:
        raise UploadPlanError("chunk_size exceeds limit")
    if total_chunks != max(1, math.ceil(total_size / chunk_size)):
        raise UploadPlanError("total_chunks does not match total_size")


def expected_chunk_length(metadata: UploadMetadata, index: int) -> int:
    if index < metadata.total_chunks - 1:
        return metadata.chunk_size
    return metadata.total_size - metadata.chunk_size * (metadata.total_chunks - 1)


def _virtual_dir(target_path: str) -> str:
    parent = str(PurePosixPath(target_path).parent)
    return parent if parent.startswith("/") else f"/{parent}"


def _check_parent_dirs(target: Path, storage_root: str | Path, virtual_dir: str) -> None:
    """Reject when any parent between storage_root and target is a non-directory."""
    root = Path(storage_root).resolve()
    current = target.parent
    while current != root and root in current.parents:
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise UploadDirConflictError(virtual_dir)
        current = current.parent


def create_upload_session(storage_root: str, upload_dir: Path, metadata: UploadMetadata) -> None:
    target = Path(metadata.target_file)
    try:
        _check_parent_dirs(target, storage_root, _virtual_dir(metadata.target_path))
        if target.is_dir():
            raise UploadTargetIsDirectoryError("target is a directory")
    except OSError as exc:
        if exc.errno == errno.ENAMETOOLONG:
            raise UploadFilenameTooLongError(MAX_UPLOAD_FILENAME_BYTES) from exc
        raise
    if shutil.disk_usage(storage_root).free < metadata.total_size:
        raise InsufficientStorageError("insufficient storage")
    upload_dir.mkdir(parents=True, exist_ok=False)
    with (upload_dir / _DATA_FILE).open("wb") as data:
        data.truncate(metadata.total_size)
    # Metadata last: a readable session always has its data file.
    (upload_dir / _METADATA_FILE).write_text(metadata.model_dump_json(), encoding="utf-8")


def read_upload_metadata(upload_dir: Path, user_id: str) -> UploadMetadata:
    metadata_path = upload_dir / _METADATA_FILE
    if not metadata_path.is_file() or not (upload_dir / _DATA_FILE).is_file():
        raise UploadNotFoundError("upload not found")
    try:
        metadata = UploadMetadata.model_validate_json(metadata_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise UploadPlanError("invalid upload metadata") from exc
    if metadata.user_id != user_id:
        raise UploadNotFoundError("upload not found")
    return metadata


def write_chunk(
    upload_dir: Path,
    metadata: UploadMetadata,
    index: int,
    src: BinaryIO,
    sha256: str | None = None,
) -> int:
    """Write one chunk at its offset; only a full, verified chunk gets a done marker."""
    if index < 0 or index >= metadata.total_chunks:
        raise UploadPlanError("invalid chunk index")
    expected = expected_chunk_length(metadata, index)
    marker = _done_path(upload_dir, index)
    marker.unlink(missing_ok=True)
    digest = hashlib.sha256()
    written = 0
    with (upload_dir / _DATA_FILE).open("r+b") as data:
        data.seek(index * metadata.chunk_size)
        while buf := src.read(_COPY_BUFFER):
            # Never spill into the neighbouring chunk's byte range.
            if written + len(buf) > expected:
                raise UploadPlanError("chunk length mismatch")
            data.write(buf)
            digest.update(buf)
            written += len(buf)
    if written != expected:
        raise UploadPlanError("chunk length mismatch")
    hexdigest = digest.hexdigest()
    if sha256 and sha256.strip().lower() != hexdigest:
        raise UploadChecksumError("chunk checksum mismatch")
    marker.write_text(hexdigest, encoding="ascii")
    return written


def received_chunks(upload_dir: Path, total_chunks: int) -> list[int]:
    received: set[int] = set()
    for name in os.listdir(upload_dir):
        stem, dot, suffix = name.partition(".")
        if dot and f".{suffix}" == _DONE_SUFFIX and stem.isdigit() and int(stem) < total_chunks:
            received.add(int(stem))
    return sorted(received)


def finalize_upload(
    upload_dir: Path,
    metadata: UploadMetadata,
    *,
    storage_root: str | Path | None = None,
) -> int:
    """Move the assembled data onto the target and drop the session; return its size."""
    received = set(received_chunks(upload_dir, metadata.total_chunks))
    missing = [i for i in range(metadata.total_chunks) if i not in received]
    if missing:
        raise UploadIncompleteError(missing)
    data = upload_dir / _DATA_FILE
    size = data.stat().st_size
    if size != metadata.total_size:
        raise UploadPlanError("uploaded size mismatch")
    target = Path(metadata.target_file)
    conflict_dir = _virtual_dir(metadata.target_path)
    inferred_root = (
        Path(storage_root).resolve()
        if storage_root is not None
        else upload_dir.resolve().parent.parent.parent
    )
    try:
        _check_parent_dirs(target, inferred_root, conflict_dir)
        if target.parent.is_symlink() or (target.parent.exists() and not target.parent.is_dir()):
            raise UploadDirConflictError(conflict_dir)
        if target.is_symlink():
            raise UploadDirConflictError(conflict_dir)
        mkdir_sandbox(target.parent)
    except FileExistsError as exc:
        raise UploadDirConflictError(conflict_dir) from exc
    except OSError as exc:
        if exc.errno == errno.ENAMETOOLONG:
            raise UploadFilenameTooLongError(MAX_UPLOAD_FILENAME_BYTES) from exc
        raise
    resolved_parent = target.parent.resolve()
    if resolved_parent != inferred_root and inferred_root not in resolved_parent.parents:
        raise UploadDirConflictError(conflict_dir)
    try:
        rel_parent_parts = target.parent.relative_to(inferred_root).parts
    except ValueError as exc:
        raise UploadDirConflictError(conflict_dir) from exc
    try:
        parent_fd = open_dir_nofollow(inferred_root, rel_parent_parts)
    except OSError as exc:
        raise UploadDirConflictError(conflict_dir) from exc
    try:
        try:
            st = os.lstat(target.name, dir_fd=parent_fd)
        except FileNotFoundError:
            st = None
        except OSError as exc:
            if exc.errno == errno.ENAMETOOLONG:
                raise UploadFilenameTooLongError(MAX_UPLOAD_FILENAME_BYTES) from exc
            raise
        if st is not None:
            if stat.S_ISLNK(st.st_mode):
                raise UploadDirConflictError(conflict_dir)
            if stat.S_ISDIR(st.st_mode):
                raise UploadTargetIsDirectoryError("target is a directory")
        try:
            os.replace(data, target.name, dst_dir_fd=parent_fd)
        except OSError as exc:
            if exc.errno == errno.ENAMETOOLONG:
                raise UploadFilenameTooLongError(MAX_UPLOAD_FILENAME_BYTES) from exc
            if exc.errno != errno.EXDEV:
                raise
            _copy_across_devices(data, target.name, parent_fd)
    finally:
        os.close(parent_fd)
    chown_sandbox(target)
    remove_upload_dir(upload_dir)
    return size


def _copy_across_devices(data: Path, target_name: str, parent_fd: int) -> None:
    # Only when the target sits on another mount than the staging area.
    # Keep the temp name independent of target_name so a 255-byte target never hits ENAMETOOLONG.
    tmp_name = f".{secrets.token_hex(12)}.atlasupload"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    tmp_fd = os.open(tmp_name, flags, 0o600, dir_fd=parent_fd)
    try:
        with data.open("rb") as src, os.fdopen(tmp_fd, "wb") as out:
            shutil.copyfileobj(src, out, _COPY_BUFFER)
        os.replace(tmp_name, target_name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    except OSError as exc:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name, dir_fd=parent_fd)
        if exc.errno == errno.ENAMETOOLONG:
            raise UploadFilenameTooLongError(MAX_UPLOAD_FILENAME_BYTES) from exc
        raise
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name, dir_fd=parent_fd)
        raise


def cancel_upload_session(upload_dir: Path, user_id: str) -> None:
    """Idempotent: a missing session is already cancelled."""
    if not upload_dir.is_dir():
        return
    if (upload_dir / _METADATA_FILE).is_file():
        read_upload_metadata(upload_dir, user_id)
    remove_upload_dir(upload_dir)


def remove_upload_dir(upload_dir: Path) -> None:
    shutil.rmtree(upload_dir, ignore_errors=True)


def _done_path(upload_dir: Path, index: int) -> Path:
    return upload_dir / f"{index:08d}{_DONE_SUFFIX}"


def _last_activity(upload_dir: Path) -> float:
    """Chunk writes touch ``data.part``; new markers touch the directory itself."""
    latest = upload_dir.stat().st_mtime
    with contextlib.suppress(OSError):
        latest = max(latest, (upload_dir / _DATA_FILE).stat().st_mtime)
    return latest


def sweep_stale_uploads(
    storage_root: str | Path, *, ttl_seconds: int, now: float | None = None
) -> list[Path]:
    """Remove upload sessions idle for longer than ``ttl_seconds``; return removed dirs."""
    root = staging_root(storage_root)
    if not root.is_dir():
        return []
    cutoff = (time.time() if now is None else now) - ttl_seconds
    removed: list[Path] = []
    for user_dir in root.iterdir():
        if not user_dir.is_dir() or user_dir.is_symlink():
            continue
        for upload_dir in user_dir.iterdir():
            if not upload_dir.is_dir() or upload_dir.is_symlink():
                continue
            try:
                if _last_activity(upload_dir) >= cutoff:
                    continue
            except OSError:
                continue
            remove_upload_dir(upload_dir)
            removed.append(upload_dir)
        with contextlib.suppress(OSError):
            user_dir.rmdir()  # only succeeds once the user has no live sessions
    return removed
