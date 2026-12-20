"""Pooled MCP sessions keyed by Atlas chat id + ``McpServerSpec.cache_key()``.

Why a task per connection: the SDK transports are anyio async context managers
whose cancel scopes must be entered and exited by the *same* task. Requests may
arrive from any WS handler task, so each connection is owned by a background
task that holds the transport open and waits for a close signal; callers only
touch the (task-safe) ``ClientSession``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from core.providers.mcp import McpClientError, McpServerSpec

log = logging.getLogger(__name__)

# (spec) -> async context manager yielding (read_stream, write_stream)
TransportFactory = Callable[[McpServerSpec], Any]
# Builds a ClientSession from the transport streams.
SessionFactory = Callable[[Any, Any, McpServerSpec], Any]
# Async gate run once per *new* connection before any transport is opened
# (SSRF / policy checks that may do DNS); raises McpClientError to refuse.
PreconnectHook = Callable[[McpServerSpec], Awaitable[None]]

CONNECT_TIMEOUT_SECONDS = 20.0
CLOSE_TIMEOUT_SECONDS = 5.0


def unwrap_error(exc: BaseException) -> BaseException:
    """Return the leaf cause of an anyio ``ExceptionGroup`` chain.

    The SDK transports run inside task groups, so a plain connect error surfaces
    as ``ExceptionGroup: unhandled errors in a TaskGroup (1 sub-exception)`` —
    useless to an operator. Unwrap single-child groups until a real exception.
    """
    seen = 0
    while isinstance(exc, BaseExceptionGroup) and seen < 8:
        subs = exc.exceptions
        if not subs:
            break
        # Prefer a non-cancellation child; cancellation is a symptom, not the cause.
        real = [s for s in subs if not isinstance(s, asyncio.CancelledError)]
        exc = (real or list(subs))[0]
        seen += 1
    return exc


@dataclass
class Connection:
    spec: McpServerSpec
    owner: str | None = None
    session: Any = None
    server_info: Any = None
    last_used: float = field(default_factory=time.monotonic)
    rpc_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _ready: asyncio.Event = field(default_factory=asyncio.Event)
    _close: asyncio.Event = field(default_factory=asyncio.Event)
    _task: asyncio.Task[None] | None = None
    _error: BaseException | None = None
    broken: bool = False

    @property
    def alive(self) -> bool:
        return (
            self.session is not None
            and not self.broken
            and self._task is not None
            and not self._task.done()
        )

    def touch(self) -> None:
        self.last_used = time.monotonic()


class McpSessionManager:
    """Lazy, single-flight, idle-recycled connection pool.

    ``transport_factory`` / ``session_factory`` are injected so the pool logic is
    unit-testable with in-memory fakes; the SDK wiring lives in ``client.py``.
    """

    def __init__(
        self,
        *,
        transport_factory: TransportFactory,
        session_factory: SessionFactory,
        idle_ttl_seconds: float,
        connect_timeout_seconds: float = CONNECT_TIMEOUT_SECONDS,
        preconnect: PreconnectHook | None = None,
    ) -> None:
        self._transport_factory = transport_factory
        self._session_factory = session_factory
        self._preconnect = preconnect
        self._idle_ttl = max(0.0, float(idle_ttl_seconds))
        self._connect_timeout = connect_timeout_seconds
        self._connections: dict[str, Connection] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._closed = False

    # --- public --------------------------------------------------------------

    def _pool_key(self, spec: McpServerSpec, owner: str) -> str:
        return f"{owner}:{spec.cache_key()}"

    async def acquire(self, spec: McpServerSpec, *, owner: str | None = None) -> Connection:
        """Open or reuse a connection.

        ``owner`` is the Atlas chat session id. Different owners never share a
        transport. ``owner=None`` is one-shot: the connection is
        not pooled and the caller must ``discard`` it.
        """
        if self._closed:
            raise McpClientError("client_unavailable", "MCP client is shut down", slug=spec.slug)
        if not owner:
            conn = await self._open(spec)
            conn.owner = None
            return conn
        await self.sweep_idle(owner=owner)
        key = self._pool_key(spec, owner)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:  # single-flight per owner+spec
            conn = self._connections.get(key)
            if conn is not None and conn.alive:
                conn.touch()
                return conn
            if conn is not None:
                await self._teardown(key, conn)
            conn = await self._open(spec)
            conn.owner = owner
            self._connections[key] = conn
            return conn

    async def discard(self, conn: Connection) -> None:
        """Drop a connection after a transport-level failure so the next call reconnects."""
        conn.broken = True
        if conn.owner is None:
            await self._teardown(None, conn)
            return
        key = self._pool_key(conn.spec, conn.owner)
        if self._connections.get(key) is conn:
            await self._teardown(key, conn)

    async def release(self, slug: str) -> None:
        """Drop every pooled connection for ``slug`` (all Atlas sessions)."""
        for key, conn in list(self._connections.items()):
            if conn.spec.slug == slug:
                await self._teardown(key, conn)

    async def release_owner(self, owner: str) -> None:
        """Drop every connection owned by one Atlas chat session."""
        for key, conn in list(self._connections.items()):
            if conn.owner == owner:
                await self._teardown(key, conn)

    async def close_all(self) -> None:
        self._closed = True
        for key, conn in list(self._connections.items()):
            await self._teardown(key, conn)

    async def sweep_idle(self, *, owner: str) -> int:
        """Recycle idle connections for one Atlas session. Never touches other chats."""
        if self._idle_ttl <= 0:
            return 0
        now = time.monotonic()
        stale = [
            (key, conn)
            for key, conn in self._connections.items()
            if conn.owner == owner and now - conn.last_used > self._idle_ttl
        ]
        for key, conn in stale:
            await self._teardown(key, conn)
        return len(stale)

    def stats(self) -> dict[str, Any]:
        return {
            "connections": len(self._connections),
            "alive": sum(1 for c in self._connections.values() if c.alive),
            "slugs": sorted({c.spec.slug for c in self._connections.values()}),
        }

    # --- internals -----------------------------------------------------------

    async def _open(self, spec: McpServerSpec) -> Connection:
        if self._preconnect is not None:
            await self._preconnect(spec)
        conn = Connection(spec=spec)
        conn._task = asyncio.create_task(self._run(conn), name=f"mcp:{spec.slug}")
        try:
            await asyncio.wait_for(conn._ready.wait(), timeout=self._connect_timeout)
        except TimeoutError:
            conn._close.set()
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(conn._task, timeout=CLOSE_TIMEOUT_SECONDS)
            raise McpClientError(
                "timeout",
                f"connecting to MCP server timed out after {self._connect_timeout:.0f}s",
                slug=spec.slug,
            ) from None
        except BaseException:
            conn._close.set()
            if conn._task is not None and not conn._task.done():
                conn._task.cancel()
            with contextlib.suppress(BaseException):
                await asyncio.shield(asyncio.wait_for(conn._task, timeout=CLOSE_TIMEOUT_SECONDS))
            raise
        if conn._error is not None:
            err = conn._error
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(conn._task, timeout=CLOSE_TIMEOUT_SECONDS)
            if isinstance(err, McpClientError):
                raise err
            leaf = unwrap_error(err)
            raise McpClientError(
                "connect_failed", f"{type(leaf).__name__}: {leaf}", slug=spec.slug
            ) from err
        return conn

    async def _run(self, conn: Connection) -> None:
        """Owner task: hold transport + session open until asked to close."""
        spec = conn.spec
        try:
            async with self._transport_factory(spec) as streams:
                read_stream, write_stream = streams[0], streams[1]
                async with self._session_factory(read_stream, write_stream, spec) as session:
                    conn.server_info = await session.initialize()
                    conn.session = session
                    conn._ready.set()
                    await conn._close.wait()
        except BaseException as exc:  # noqa: BLE001 - surfaced to acquire() / marked broken
            conn._error = exc
            conn.broken = True
            conn._ready.set()
            if conn.session is not None:
                # Died after becoming ready: log once, callers see `alive=False`.
                log.warning("mcp connection %s ended: %s: %s", spec.slug, type(exc).__name__, exc)
        finally:
            conn.session = None

    async def _teardown(self, key: str | None, conn: Connection) -> None:
        if key is not None:
            self._connections.pop(key, None)
        conn._close.set()
        task = conn._task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, timeout=CLOSE_TIMEOUT_SECONDS)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
            except BaseException:  # noqa: BLE001 - shutdown must not raise
                pass
