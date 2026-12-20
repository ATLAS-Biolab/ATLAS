"""Database adapter port protocols."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol, runtime_checkable

from core.providers.dialect import SqlDialect


@runtime_checkable
class DatabaseAdapter(Protocol):
    """Persistence boundary; SQLite/PostgreSQL/MySQL implementations in adapters."""

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    async def execute(self, sql: str, params: dict[str, Any] | None = None) -> Any: ...

    async def fetch_all(self, sql: str, params: dict[str, Any] | None = None) -> list[Any]: ...

    async def fetch_one(self, sql: str, params: dict[str, Any] | None = None) -> Any | None: ...

    def transaction(self) -> AbstractAsyncContextManager[None]: ...

    def dialect(self) -> SqlDialect: ...
