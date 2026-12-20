"""POSIX ``dir_fd`` + ``O_NOFOLLOW`` + ``O_NONBLOCK`` file-opening primitives.

Prevents ancestor-directory symlink TOCTOU swaps and FIFO-open threadpool
deadlocks when the API process reads or atomically replaces files inside
sandbox-writable workspaces.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Sequence
from pathlib import Path
from typing import BinaryIO

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)


def open_dir_nofollow(root: Path, rel_parts: Sequence[str] = ()) -> int:
    """Open ``root / rel_parts`` step-by-step refusing any symlink inside ``root``.

    ``root`` must be an already-resolved trusted directory (e.g. a workspace or
    storage root) so OS-level symlinks above it (such as ``/var -> /private/var``
    on macOS) are handled once, while every component *inside* ``root`` is opened
    with ``O_DIRECTORY | O_NOFOLLOW``.
    """
    base = root.resolve()
    fd = os.open(base, os.O_RDONLY | _O_DIRECTORY)
    try:
        for seg in rel_parts:
            if not seg or seg in {".", ".."} or "/" in seg or "\\" in seg or "\x00" in seg:
                raise OSError(errno.EINVAL, f"invalid path segment: {seg!r}")
            next_fd = os.open(seg, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_regular_nofollow(root: Path, target: Path) -> tuple[BinaryIO, os.stat_result]:
    """Open regular file under ``root`` without following symlinks or blocking on FIFOs."""
    resolved_root = root.resolve()
    rel = target.relative_to(resolved_root)
    if not rel.parts:
        raise IsADirectoryError(errno.EISDIR, "target is a directory", str(target))
    parent_fd = open_dir_nofollow(resolved_root, rel.parts[:-1])
    try:
        leaf = rel.parts[-1]
        if leaf in {".", ".."} or "/" in leaf or "\\" in leaf or "\x00" in leaf:
            raise OSError(errno.EINVAL, f"invalid filename: {leaf!r}")
        fd = os.open(leaf, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK, dir_fd=parent_fd)
    finally:
        os.close(parent_fd)
    return _wrap_regular_fd(fd, target)


def open_regular_path_nofollow(path: Path) -> tuple[BinaryIO, os.stat_result]:
    """Open regular file ``path`` with ``O_NOFOLLOW | O_NONBLOCK`` and verify ``S_ISREG``."""
    fd = os.open(path, os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK)
    return _wrap_regular_fd(fd, path)


def _wrap_regular_fd(fd: int, path: Path) -> tuple[BinaryIO, os.stat_result]:
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.ELOOP, "not a regular file", str(path))
        if hasattr(os, "set_blocking"):
            os.set_blocking(fd, True)
        return os.fdopen(fd, "rb"), st
    except BaseException:
        os.close(fd)
        raise
