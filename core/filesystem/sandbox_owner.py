"""Hand workspace files to the sandbox user.

The API process is root. A file it creates is not writable or removable by the
sandbox uid unless this process chowns it. Only directories this call creates
are changed; an existing workspace root stays as it is.
"""

from __future__ import annotations

import os
from pathlib import Path


def sandbox_owner() -> tuple[int, int] | None:
    """Uid/gid the sandbox runs as. ``None`` when this process cannot chown."""
    if os.geteuid() != 0:
        return None
    try:
        uid = int(os.environ.get("ATLAS_SANDBOX_UID", "10001"))
        gid = int(os.environ.get("ATLAS_SANDBOX_GID", "10001"))
    except ValueError:
        return None
    if uid < 1 or gid < 1:
        return None
    return uid, gid


def chown_sandbox(path: Path) -> None:
    owner = sandbox_owner()
    if owner is None:
        return
    try:
        if path.is_symlink() or not path.exists():
            return
        os.chown(path, owner[0], owner[1], follow_symlinks=False)
    except OSError:
        return


def mkdir_sandbox(path: Path) -> None:
    """Create missing directories and chown only the ones this call creates."""
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    path.mkdir(parents=True, exist_ok=True)
    for created in reversed(missing):
        chown_sandbox(created)
