"""Private account archive and retirement side effects; implementations injected by BFF."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ExportEntry:
    name: str
    data: bytes


@dataclass(frozen=True)
class ExportScope:
    user_id: str
    project_ids: tuple[str, ...]
    snapshot_ids: tuple[str, ...]


class AccountDataPort(Protocol):
    async def build_archive(
        self, identifier: str, scope: ExportScope, entries: AsyncIterator[ExportEntry]
    ) -> dict: ...
    def stream_archive(self, identifier: str, user_id: str) -> AsyncIterator[bytes]: ...
    async def remove_archive(self, identifier: str, user_id: str) -> None: ...
    async def stop_user(self, user_id: str) -> None: ...
    async def active_work(self, user_id: str) -> int: ...
    async def erase_private(self, user_id: str, avatar_key: str | None) -> None: ...
