"""PostgreSQL database adapter via asyncpg."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from core.providers.dialect import POSTGRES_DIALECT, SqlDialect
from core.storage.sql_bind import prepare_statement

# Per-request transaction binding (adapter is process-wide singleton).
_txn_conn: ContextVar[Any | None] = ContextVar("atlas_pg_txn_conn", default=None)
_txn_depth: ContextVar[int] = ContextVar("atlas_pg_txn_depth", default=0)


class PostgresAdapter:
    def __init__(self, dsn: str, *, min_size: int = 2, max_size: int = 25) -> None:
        self._dsn = _normalize_dsn(dsn)
        self._min_size = max(1, int(min_size))
        self._max_size = max(self._min_size, int(max_size))
        self._pool: Any | None = None

    async def connect(self) -> None:
        if self._pool is not None:
            return
        import asyncpg

        # Concurrent HTTP handlers must not share one asyncpg connection.
        self._pool = await asyncpg.create_pool(
            self._dsn,
            min_size=self._min_size,
            max_size=self._max_size,
        )

    async def disconnect(self) -> None:
        if self._pool is None:
            return
        await self._pool.close()
        self._pool = None

    async def execute(self, sql: str, params: dict[str, Any] | None = None) -> int:
        statement, values = prepare_statement(sql, params, self.dialect())
        async with self._borrow() as conn:
            result = await conn.execute(statement, *values)
        return _parse_rowcount(result)

    async def fetch_all(
        self, sql: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        statement, values = prepare_statement(sql, params, self.dialect())
        async with self._borrow() as conn:
            rows = await conn.fetch(statement, *values)
        return [_record_to_dict(row) for row in rows]

    async def fetch_one(
        self, sql: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        rows = await self.fetch_all(sql, params)
        return rows[0] if rows else None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        depth = _txn_depth.get()
        if depth > 0:
            _txn_depth.set(depth + 1)
            try:
                yield
            finally:
                _txn_depth.set(depth)
            return

        pool = self._require_pool()
        conn = await pool.acquire()
        token_conn = _txn_conn.set(conn)
        token_depth = _txn_depth.set(1)
        try:
            # asyncpg handles BaseException (including request cancellation) too.
            # Keep BEGIN inside finally's scope so cancellation cannot leak the connection.
            async with conn.transaction():
                yield
        finally:
            _txn_conn.reset(token_conn)
            _txn_depth.reset(token_depth)
            await pool.release(conn)

    def dialect(self) -> SqlDialect:
        return POSTGRES_DIALECT

    @asynccontextmanager
    async def _borrow(self) -> AsyncIterator[Any]:
        existing = _txn_conn.get()
        if existing is not None:
            yield existing
            return
        pool = self._require_pool()
        async with pool.acquire() as conn:
            yield conn

    def _require_pool(self) -> Any:
        if self._pool is None:
            raise RuntimeError("DatabaseAdapter not connected")
        return self._pool


def _normalize_dsn(url: str) -> str:
    for prefix in ("postgresql+asyncpg://", "postgres+asyncpg://"):
        if url.startswith(prefix):
            return f"postgresql://{url[len(prefix) :]}"
    return url


def _parse_rowcount(result: str) -> int:
    match = re.search(r"\d+\s*$", result.strip())
    return int(match.group()) if match else 0


def _record_to_dict(row: Any) -> dict[str, Any]:
    return dict(row)
