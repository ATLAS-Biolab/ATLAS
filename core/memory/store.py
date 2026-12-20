"""File-backed personal memory (default MemoryPort implementation).

One Markdown file per account at ``<storage_root>/memory/users/<user_id>.md`` —
outside every WorkspaceScope root, so file APIs, file tools and sandboxes never
reach it. Writes run read → revision check → capacity check → atomic replace
under a per-user lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING

from core.memory.models import (
    MemoryCapacityExceeded,
    MemoryConflict,
    MemoryDocument,
    MemoryInvalid,
    MemoryLockBusy,
    MemoryMutation,
    MemoryStorageError,
    PersonalMemoryError,
    apply_mutation,
    memory_revision,
    parse_memory,
    render_memory,
)
from core.providers.tokens import TokenCounter, count_text
from core.tools.paths import storage_base

if TYPE_CHECKING:
    from core.distributed import DistributedCoordinator

logger = logging.getLogger(__name__)

_USER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class FileMemoryStore:
    def __init__(
        self,
        storage_root: str,
        *,
        max_tokens: int,
        token_counter: TokenCounter | None = None,
        coordinator: DistributedCoordinator | None = None,
        warn_unlocked_writes: bool = False,
        lock_ttl_seconds: float = 30.0,
        lock_retry_attempts: int = 40,
        lock_retry_interval_seconds: float = 0.05,
    ) -> None:
        self._storage_root = storage_root
        self._max_tokens = max(1, int(max_tokens))
        self._token_counter = token_counter
        self._coordinator = coordinator
        # True when Redis is configured but the coordinator degraded to memory mode.
        self._warn_unlocked_writes = warn_unlocked_writes
        self._lock_ttl = lock_ttl_seconds
        self._lock_attempts = max(1, lock_retry_attempts)
        self._lock_interval = lock_retry_interval_seconds
        self._local_locks: dict[str, asyncio.Lock] = {}

    def configure_coordinator(
        self,
        coordinator: DistributedCoordinator | None,
        *,
        warn_unlocked_writes: bool = False,
    ) -> None:
        """Update the distributed lock coordinator in-place on startup (internal maintenance)."""
        self._coordinator = coordinator
        self._warn_unlocked_writes = warn_unlocked_writes

    async def read(self, user_id: str) -> MemoryDocument:
        return self._load(self._path(user_id))

    async def mutate(
        self,
        user_id: str,
        *,
        operation: str,
        category: str,
        content: str = "",
        old_text: str = "",
        expected_revision: str | None = None,
    ) -> MemoryMutation:
        path = self._path(user_id)
        if operation in {"replace", "remove"} and not expected_revision:
            raise MemoryInvalid(
                f"{operation} requires expected_revision; read memory first",
                document=self._load(path),
            )
        async with self._user_lock(user_id, path):
            current = self._load(path)
            if expected_revision and expected_revision != current.revision:
                raise MemoryConflict(
                    "memory changed since it was read; re-read and apply the edit again",
                    document=current,
                )
            try:
                profile, notes = apply_mutation(
                    current.profile,
                    current.notes,
                    operation=operation,
                    category=category,
                    content=content,
                    old_text=old_text,
                )
            except PersonalMemoryError as exc:
                exc.document = current
                raise
            updated = self._document(profile, notes)
            if updated.revision == current.revision:
                return MemoryMutation(document=current, changed=False)
            if updated.tokens > self._max_tokens and updated.tokens > current.tokens:
                raise MemoryCapacityExceeded(
                    f"memory would use {updated.tokens} tokens (limit {self._max_tokens}); "
                    "merge or remove outdated lines first",
                    document=current,
                )
            if self._warn_unlocked_writes:
                logger.warning("memory.write_without_distributed_lock user_id=%s", user_id)
            self._write(path, updated.text, current)
            return MemoryMutation(document=updated, changed=True)

    async def erase(self, user_id: str) -> None:
        path = self._path(user_id)
        async with self._user_lock(user_id, path):
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
            from core.dream.backup import MemoryBackupStore

            with contextlib.suppress(ValueError, OSError):
                MemoryBackupStore(self._storage_root).erase(user_id)

    # -- 内部 -----------------------------------------------------------------

    def _path(self, user_id: str) -> Path:
        uid = str(user_id or "")
        if not _USER_ID_RE.fullmatch(uid):
            raise MemoryInvalid("invalid user id for personal memory")
        base = storage_base(self._storage_root)
        directory = base / "memory" / "users"
        for part in (base / "memory", directory):
            if part.is_symlink():
                raise MemoryStorageError("personal memory directory must not be a symlink")
        path = directory / f"{uid}.md"
        if path.is_symlink():
            raise MemoryStorageError("personal memory file must not be a symlink")
        return path

    def _load(self, path: Path) -> MemoryDocument:
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raw = ""
        except (OSError, UnicodeDecodeError) as exc:
            raise MemoryStorageError(f"cannot read personal memory: {exc}") from exc
        profile, notes = parse_memory(raw)
        return self._document(profile, notes)

    def _document(self, profile: str, notes: str) -> MemoryDocument:
        text = render_memory(profile, notes)
        counter = self._token_counter
        tokens = counter.count_text(text) if counter is not None else count_text(text)
        return MemoryDocument(
            profile=profile,
            notes=notes,
            revision=memory_revision(text),
            tokens=tokens,
            max_tokens=self._max_tokens,
        )

    def _write(self, path: Path, text: str, current: MemoryDocument) -> None:
        tmp_name: str | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, path)
            tmp_name = None
        except OSError as exc:
            raise MemoryStorageError(
                f"cannot save personal memory: {exc}", document=current
            ) from exc
        finally:
            if tmp_name is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)

    @contextlib.asynccontextmanager
    async def _user_lock(self, user_id: str, path: Path) -> AsyncIterator[None]:
        if self._coordinator is None:
            lock = self._local_locks.setdefault(user_id, asyncio.Lock())
            async with lock:
                yield
            return
        from core.distributed import DistributedLockError

        for attempt in range(self._lock_attempts):
            entered = False
            try:
                async with self._coordinator.lock(f"memory:{user_id}", ttl=self._lock_ttl):
                    entered = True
                    yield
                return
            except DistributedLockError:
                if entered:
                    raise
                if attempt + 1 >= self._lock_attempts:
                    raise MemoryLockBusy(
                        "personal memory is being updated elsewhere; retry shortly",
                        document=self._load(path),
                    ) from None
                await asyncio.sleep(self._lock_interval)
