"""Streaming zip packaging for folder download.

No temp files: entries are walked once for limits, then compressed on the fly
into HTTP chunks. Internal platform dirs and symlinks are skipped.
"""

from __future__ import annotations

import os
import stat
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from core.filesystem.safe_open import open_regular_nofollow, open_regular_path_nofollow
from core.filesystem.service import INTERNAL_WORKSPACE_DIRS


class ZipLimitError(ValueError):
    """Folder exceeds zip_max_files / zip_max_bytes."""


def plan_zip_entries(
    target: Path,
    *,
    max_files: int,
    max_bytes: int,
    is_visible: Callable[[Path], bool] | None = None,
) -> list[tuple[Path, str]]:
    """Walk ``target`` once and return (fs_path, arcname) pairs in stable order.

    Raises ZipLimitError before any byte is sent when the folder is too large,
    so the route can answer 413 instead of breaking mid-stream.
    """
    root_name = target.name or "workspace"
    entries: list[tuple[Path, str]] = []
    total_bytes = 0
    file_count = 0
    for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in INTERNAL_WORKSPACE_DIRS
            and not (current / d).is_symlink()
            and (is_visible is None or is_visible(current / d))
        )
        for dirname in dirnames:
            rel = (current / dirname).relative_to(target)
            entries.append((current / dirname, f"{root_name}/{rel.as_posix()}/"))
        for filename in sorted(filenames):
            file_path = current / filename
            if is_visible is not None and not is_visible(file_path):
                continue
            try:
                st = file_path.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                continue
            file_count += 1
            if file_count > max_files:
                raise ZipLimitError(f"too many files (>{max_files})")
            total_bytes += st.st_size
            if total_bytes > max_bytes:
                raise ZipLimitError(f"folder too large (>{max_bytes} bytes)")
            rel = file_path.relative_to(target)
            entries.append((file_path, f"{root_name}/{rel.as_posix()}"))
    return entries


class _ChunkSink:
    """Writable non-seekable file-like that buffers zip bytes for draining."""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []
        self._pos = 0

    def write(self, data: bytes) -> int:
        chunk = bytes(data)
        self._chunks.append(chunk)
        self._pos += len(chunk)
        return len(chunk)

    def tell(self) -> int:
        return self._pos

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        if not self._chunks:
            return b""
        data = b"".join(self._chunks)
        self._chunks.clear()
        return data


_ZIP_READ_CHUNK = 1024 * 1024


def _zip_info(arcname: str, mtime: float) -> ZipInfo:
    lt = time.localtime(mtime)
    date_time = (
        max(1980, lt.tm_year),
        lt.tm_mon,
        lt.tm_mday,
        lt.tm_hour,
        lt.tm_min,
        lt.tm_sec,
    )
    info = ZipInfo(filename=arcname, date_time=date_time)
    info.compress_type = ZIP_DEFLATED
    return info


def iter_zip_chunks(
    entries: list[tuple[Path, str]],
    *,
    root_dir: Path | None = None,
    max_bytes: int | None = None,
) -> Iterator[bytes]:
    """Compress planned entries and yield zip bytes incrementally.

    Opens each regular file via ``dir_fd`` ``O_DIRECTORY | O_NOFOLLOW`` +
    ``O_NONBLOCK`` (when ``root_dir`` is given) to prevent ancestor symlink
    TOCTOU swaps and FIFO open deadlocks, while capping streamed bytes.
    """
    sink = _ChunkSink()
    resolved_root = root_dir.resolve() if root_dir is not None else None
    bytes_read = 0
    # Non-seekable sink → zipfile writes data descriptors; UTF-8 flag keeps
    # non-ASCII names intact on Windows/macOS extractors.
    with ZipFile(sink, mode="w", compression=ZIP_DEFLATED, allowZip64=True) as zf:
        for fs_path, arcname in entries:
            if arcname.endswith("/"):
                zf.mkdir(arcname)
                chunk = sink.take()
                if chunk:
                    yield chunk
                continue
            try:
                if resolved_root is not None:
                    src, st = open_regular_nofollow(resolved_root, fs_path)
                else:
                    src, st = open_regular_path_nofollow(fs_path)
            except (OSError, ValueError):
                continue
            with src:
                info = _zip_info(arcname, st.st_mtime)
                with zf.open(info, mode="w", force_zip64=True) as dest:
                    while buf := src.read(_ZIP_READ_CHUNK):
                        bytes_read += len(buf)
                        if max_bytes is not None and bytes_read > max_bytes:
                            raise ZipLimitError(f"folder too large (>{max_bytes} bytes)")
                        dest.write(buf)
                        chunk = sink.take()
                        if chunk:
                            yield chunk
            chunk = sink.take()
            if chunk:
                yield chunk
    tail = sink.take()
    if tail:
        yield tail
