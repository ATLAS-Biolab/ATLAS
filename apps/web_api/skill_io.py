"""Async offload helpers for synchronous skill filesystem / archive IO.

``core/skills/`` stays pure synchronous domain logic (R2). All FastAPI routes
offload real disk/NFS work through a dedicated bounded ``ThreadPoolExecutor``
so NAS stalls or bursts stay isolated inside the skill domain and never starve
the uvicorn event loop or Python's global default thread pool (used by auth,
workspace files, etc.). Heavy package operations additionally share a bounded
per-loop semaphore, and uploads are read in bounded chunks to prevent OOM.
"""

from __future__ import annotations

import asyncio
import functools
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, ParamSpec, TypeVar

P = ParamSpec("P")
T = TypeVar("T")

_SKILL_IO_MAX_WORKERS = 8
_HEAVY_SKILL_IO_CONCURRENCY = 4
_UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024

_SKILL_IO_EXECUTOR = ThreadPoolExecutor(
    max_workers=_SKILL_IO_MAX_WORKERS,
    thread_name_prefix="atlas-skill-io",
)
_HEAVY_SEMAPHORES: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)
_RECONCILE_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


class UploadTooLargeError(ValueError):
    """Raised when a streamed upload exceeds its byte cap before full buffering."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        super().__init__(f"上传文件过大（上限 {max_bytes} 字节）")


def _heavy_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _HEAVY_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(_HEAVY_SKILL_IO_CONCURRENCY)
        _HEAVY_SEMAPHORES[loop] = sem
    return sem


def reconcile_lock() -> asyncio.Lock:
    """Return the per-loop single-flight lock for manual disk-to-DB catalog reconcile."""
    loop = asyncio.get_running_loop()
    lock = _RECONCILE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _RECONCILE_LOCKS[loop] = lock
    return lock


async def run_skill_io(fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run lightweight synchronous skill disk IO on the isolated skill thread pool."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_SKILL_IO_EXECUTOR, functools.partial(fn, *args, **kwargs))


async def run_heavy_skill_io(fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run heavy archive/copy/hash/rmtree/diff skill IO under a bounded semaphore."""
    async with _heavy_semaphore():
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            _SKILL_IO_EXECUTOR, functools.partial(fn, *args, **kwargs)
        )


async def read_upload_bounded(
    upload: Any,
    max_bytes: int,
    *,
    chunk_size: int = _UPLOAD_CHUNK_BYTES,
) -> bytes:
    """Read an ``UploadFile`` in bounded chunks, aborting immediately past *max_bytes*."""
    limit = max(1, int(max_bytes))
    step = max(1, int(chunk_size))
    buf = bytearray()
    while True:
        remaining = limit - len(buf)
        to_read = min(step, remaining + 1)
        chunk = await upload.read(to_read)
        if not chunk:
            break
        if len(buf) + len(chunk) > limit:
            raise UploadTooLargeError(limit)
        buf.extend(chunk)
    return bytes(buf)


__all__ = [
    "UploadTooLargeError",
    "read_upload_bounded",
    "reconcile_lock",
    "run_heavy_skill_io",
    "run_skill_io",
]
