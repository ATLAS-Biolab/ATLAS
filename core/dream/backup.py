"""Rolling pre-write snapshots for personal memory before Dream mutates it."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from core.memory.models import MemoryDocument
from core.tools.paths import storage_base

_USER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class MemoryBackupStore:
    """Stores up to ``max_backups`` prior memory revisions per user."""

    def __init__(self, storage_root: str, *, max_backups: int = 3) -> None:
        self._storage_root = storage_root
        self._max_backups = max(1, int(max_backups))

    def _user_dir(self, user_id: str) -> Path:
        if not isinstance(user_id, str) or not _USER_ID_RE.match(user_id):
            raise ValueError(f"invalid user_id: {user_id!r}")
        base = (storage_base(self._storage_root) / "memory" / "backups").resolve()
        target = (base / user_id).resolve()
        if not target.is_relative_to(base):
            raise ValueError("backup path escapes memory root")
        return target

    def save_snapshot(self, user_id: str, document: MemoryDocument) -> Path | None:
        """Persist ``document`` before Dream writes; returns backup path or None if empty."""
        if document.is_empty:
            return None
        folder = self._user_dir(user_id)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        dest = folder / f"{stamp}_{document.revision[:8]}.md"
        fd, tmp_name = tempfile.mkstemp(prefix=".backup_", dir=str(folder))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(document.text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, dest)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        self._prune(folder)
        return dest

    def list_snapshots(self, user_id: str) -> list[Path]:
        folder = self._user_dir(user_id)
        if not folder.is_dir():
            return []
        return sorted(folder.glob("*.md"))

    def erase(self, user_id: str) -> None:
        folder = self._user_dir(user_id)
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)

    def _prune(self, folder: Path) -> None:
        files = sorted(folder.glob("*.md"))
        for stale in files[: max(0, len(files) - self._max_backups)]:
            stale.unlink(missing_ok=True)
