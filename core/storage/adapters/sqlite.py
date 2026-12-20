"""SQLite database adapter via aiosqlite."""

from __future__ import annotations

import asyncio
import threading
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiosqlite

from core.providers.dialect import SQLITE_DIALECT, SqlDialect
from core.storage.sql_bind import prepare_statement


class SqliteAdapter:
    def __init__(self, dsn: str = ":memory:") -> None:
        raw = dsn.strip()
        if raw.startswith("sqlite+aiosqlite:///"):
            raw = raw[len("sqlite+aiosqlite:///") :]
        elif raw.startswith("sqlite:///"):
            raw = raw[len("sqlite:///") :]
        self._dsn = raw
        self._conn: aiosqlite.Connection | None = None
        self._txn_depth: int = 0
        self._lock = threading.Lock()
        self._loop_locks_guard = threading.Lock()
        self._loop_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )
        self._owner: asyncio.Task | None = None

    async def connect(self) -> None:
        if self._conn is not None:
            return
        self._conn = await aiosqlite.connect(self._dsn)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON")
        await self._conn.execute("PRAGMA busy_timeout = 5000")
        if self._dsn != ":memory:" and "mode=memory" not in self._dsn:
            await self._conn.execute("PRAGMA journal_mode = WAL")
            await self._conn.execute("PRAGMA synchronous = NORMAL")

    async def disconnect(self) -> None:
        if self._conn is None:
            return
        await self._conn.close()
        self._conn = None

    async def execute(self, sql: str, params: dict[str, Any] | None = None) -> int:
        statement, values = prepare_statement(sql, params, self.dialect())
        async with self._access():
            conn = self._require_conn()
            cursor = await conn.execute(statement, values)
            if self._txn_depth == 0:
                await conn.commit()
            return cursor.rowcount

    async def fetch_all(
        self, sql: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        statement, values = prepare_statement(sql, params, self.dialect())
        async with self._access():
            conn = self._require_conn()
            cursor = await conn.execute(statement, values)
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]

    async def fetch_one(
        self, sql: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        rows = await self.fetch_all(sql, params)
        return rows[0] if rows else None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        async with self._access():
            conn = self._require_conn()
            outermost = self._txn_depth == 0
            if outermost:
                await conn.execute("BEGIN IMMEDIATE")
                self._owner = asyncio.current_task()
            self._txn_depth += 1
            try:
                yield
                if outermost:
                    await conn.commit()
            except BaseException:
                if outermost:
                    await conn.rollback()
                raise
            finally:
                self._txn_depth -= 1
                if outermost:
                    self._owner = None

    @asynccontextmanager
    async def _access(self) -> AsyncIterator[None]:
        # 同一连接的事务不能被其他 asyncio Task 借用或提前提交。
        if self._owner is asyncio.current_task():
            yield
            return
        # 同事件循环协程走原生 asyncio.Lock 零轮询排队；跨线程/跨 loop 仍用 threading.Lock 互斥。
        loop = asyncio.get_running_loop()
        with self._loop_locks_guard:
            loop_lock = self._loop_locks.get(loop)
            if loop_lock is None:
                loop_lock = asyncio.Lock()
                self._loop_locks[loop] = loop_lock
        async with loop_lock:
            while not self._lock.acquire(blocking=False):
                await asyncio.sleep(0.001)
            try:
                yield
            finally:
                self._lock.release()

    def dialect(self) -> SqlDialect:
        return SQLITE_DIALECT

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("DatabaseAdapter not connected")
        return self._conn
