"""MemoryPort — account-level personal memory."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from core.memory.models import MemoryDocument, MemoryMutation


@runtime_checkable
class MemoryPort(Protocol):
    async def read(self, user_id: str) -> MemoryDocument: ...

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
        """Apply add / replace / remove; on ``PersonalMemoryError`` the file is unchanged."""
        ...

    async def erase(self, user_id: str) -> None: ...


class ReadOnlyMemoryPort:
    """Per-turn read-only view over a ``MemoryPort`` (allows ``read``, rejects writes)."""

    __slots__ = ("_inner",)

    def __init__(self, inner: MemoryPort) -> None:
        self._inner = inner

    async def read(self, user_id: str) -> MemoryDocument:
        return await self._inner.read(user_id)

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
        del user_id, operation, category, content, old_text, expected_revision
        from core.memory.models import MemoryReadOnlyError

        raise MemoryReadOnlyError("personal memory is read-only for this turn")

    async def erase(self, user_id: str) -> None:
        del user_id
        from core.memory.models import MemoryReadOnlyError

        raise MemoryReadOnlyError("personal memory is read-only for this turn")
