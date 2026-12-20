"""Bounded subprocess output collection with workspace spill files.

Foreground `bash` / `python` executions must never buffer unbounded stdout/stderr
into API memory or persist multi-megabyte tool results into PostgreSQL. When a
stream exceeds ``max_output_bytes`` (default 256 KiB), we keep head + tail in
memory and stream the full output (up to ``max_spill_bytes``) to a workspace
file under ``/workspace/.jobs/tool-outputs/`` that the agent can inspect with
``file_read``, ``grep``, or ``bash``.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from core.config.models import DEFAULT_EXEC_MAX_OUTPUT_BYTES, DEFAULT_EXEC_MAX_SPILL_BYTES
from core.filesystem.sandbox_owner import chown_sandbox, mkdir_sandbox

_READ_CHUNK_BYTES = 65_536

# Returns (host_path, virtual_path, on_closed_callback_or_none)
SpillFactory = Callable[[str], tuple[Path, str, Callable[[Path], None] | None]]


@dataclass(frozen=True)
class BoundedStreamResult:
    text: str
    truncated: bool = False
    total_bytes: int = 0
    spill_path: str | None = None
    spill_host_path: str | None = None
    spill_capped: bool = False


class _SpillWriter:
    """Best-effort bounded disk spill writer; never raises on I/O errors."""

    def __init__(self, *, max_spill_bytes: int, spill_factory: SpillFactory | None) -> None:
        self._max_spill_bytes = max_spill_bytes
        self._spill_factory = spill_factory
        self._handle: BinaryIO | None = None
        self.host_path: Path | None = None
        self.virtual_path: str | None = None
        self._on_close: Callable[[Path], None] | None = None
        self._written = 0
        self.capped = False

    def open_and_seed(self, stream_name: str, initial_chunks: list[bytes]) -> None:
        if self._spill_factory is None:
            return
        try:
            host_path, virtual_path, on_close = self._spill_factory(stream_name)
            host_path.parent.mkdir(parents=True, exist_ok=True)
            self._handle = host_path.open("wb")
            self.host_path = host_path
            self.virtual_path = virtual_path
            self._on_close = on_close
            for chunk in initial_chunks:
                self.write(chunk)
        except OSError:
            self.close()
            self.host_path = None
            self.virtual_path = None

    def write(self, chunk: bytes) -> None:
        if self._handle is None or self.capped:
            return
        try:
            if self._max_spill_bytes > 0 and self._written >= self._max_spill_bytes:
                self.capped = True
                return
            allowed = (
                chunk[: self._max_spill_bytes - self._written]
                if self._max_spill_bytes > 0
                else chunk
            )
            if len(allowed) < len(chunk):
                self.capped = True
            if allowed:
                self._handle.write(allowed)
                self._written += len(allowed)
        except OSError:
            self.capped = True

    def close(self) -> None:
        if self._handle is None:
            return
        with contextlib.suppress(OSError):
            self._handle.close()
        self._handle = None
        if self._on_close is not None and self.host_path is not None:
            with contextlib.suppress(OSError):
                self._on_close(self.host_path)


def _format_inspect_tools(tools: tuple[str, ...]) -> str:
    if not tools:
        return "file_read, grep, or bash"
    if len(tools) == 1:
        return tools[0]
    if len(tools) == 2:
        return f"{tools[0]} or {tools[1]}"
    return ", ".join(tools[:-1]) + f", or {tools[-1]}"


def format_truncation_notice(
    stream_name: str,
    *,
    total_bytes: int,
    spill_path: str | None = None,
    spill_capped: bool = False,
    inspect_tools: tuple[str, ...] = ("file_read", "grep", "bash"),
) -> str:
    """Actionable notice prepended when a tool stream was truncated."""
    if spill_path:
        cap_note = " (spill file capped at limit)" if spill_capped else ""
        how = _format_inspect_tools(inspect_tools)
        return (
            f"[{stream_name} truncated: {total_bytes:,} bytes total; showing head + tail. "
            f"Full output saved at {spill_path}{cap_note} — inspect with {how}.]"
        )
    return (
        f"[{stream_name} truncated: {total_bytes:,} bytes total; showing head + tail "
        "(spill file unavailable).]"
    )


def _decode_head_utf8(raw: bytes) -> str:
    """Decode a byte prefix without emitting a trailing U+FFFD for a split multi-byte char."""
    for cut in range(min(4, len(raw))):
        candidate = raw[: len(raw) - cut] if cut else raw
        try:
            return candidate.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.end == len(candidate):
                continue
            return raw.decode("utf-8", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _decode_tail_utf8(raw: bytes) -> str:
    """Decode a byte suffix without leading UTF-8 continuation garbage."""
    start = 0
    while start < len(raw) and (raw[start] & 0xC0) == 0x80:
        start += 1
    return raw[start:].decode("utf-8", errors="replace")


def _assemble_truncated_text(head_raw: bytes, tail_raw: bytes, *, omitted_bytes: int) -> str:
    head = _decode_head_utf8(head_raw)
    tail = _decode_tail_utf8(tail_raw)
    return f"{head}\n\n... [{omitted_bytes:,} bytes omitted] ...\n\n{tail}"


async def _drain_stream(
    stream: asyncio.StreamReader | None,
    *,
    stream_name: str,
    max_output_bytes: int,
    max_spill_bytes: int,
    spill_factory: SpillFactory | None,
) -> BoundedStreamResult:
    if stream is None:
        return BoundedStreamResult(text="")
    if max_output_bytes <= 0:
        raw = await stream.read()
        return BoundedStreamResult(text=raw.decode("utf-8", errors="replace"), total_bytes=len(raw))

    head_limit = max(1, max_output_bytes // 2)
    tail_limit = max(1, max_output_bytes - head_limit)
    small_chunks: list[bytes] = []
    head_buf = bytearray()
    tail_chunks: deque[bytes] = deque()
    tail_bytes = 0
    total_bytes = 0
    truncated = False
    spill = _SpillWriter(max_spill_bytes=max_spill_bytes, spill_factory=spill_factory)

    try:
        while chunk := await stream.read(_READ_CHUNK_BYTES):
            total_bytes += len(chunk)
            if not truncated:
                small_chunks.append(chunk)
                if total_bytes <= max_output_bytes:
                    continue
                truncated = True
                combined = b"".join(small_chunks)
                head_buf.extend(combined[:head_limit])
                tail_slice = combined[-tail_limit:]
                tail_chunks.append(tail_slice)
                tail_bytes = len(tail_slice)
                await asyncio.to_thread(spill.open_and_seed, stream_name, small_chunks)
                small_chunks.clear()
                continue
            if len(head_buf) < head_limit:
                head_buf.extend(chunk[: head_limit - len(head_buf)])
            tail_chunks.append(chunk)
            tail_bytes += len(chunk)
            while len(tail_chunks) > 1 and tail_bytes - len(tail_chunks[0]) >= tail_limit:
                tail_bytes -= len(tail_chunks.popleft())
            if not spill.capped and spill.host_path is not None:
                await asyncio.to_thread(spill.write, chunk)
    finally:
        spill.close()

    if not truncated:
        raw = b"".join(small_chunks)
        return BoundedStreamResult(
            text=raw.decode("utf-8", errors="replace"), total_bytes=total_bytes
        )

    tail_raw = b"".join(tail_chunks)[-tail_limit:]
    omitted = max(0, total_bytes - len(head_buf) - len(tail_raw))
    return BoundedStreamResult(
        text=_assemble_truncated_text(bytes(head_buf), tail_raw, omitted_bytes=omitted),
        truncated=True,
        total_bytes=total_bytes,
        spill_path=spill.virtual_path,
        spill_host_path=str(spill.host_path) if spill.host_path is not None else None,
        spill_capped=spill.capped,
    )


async def _write_stdin(
    stdin_stream: asyncio.StreamWriter | None,
    stdin_bytes: bytes | None,
) -> None:
    if stdin_stream is None:
        return
    try:
        if stdin_bytes:
            stdin_stream.write(stdin_bytes)
            await stdin_stream.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
            stdin_stream.close()
            await stdin_stream.wait_closed()


def _cap_bytes(
    raw: bytes,
    *,
    stream_name: str,
    max_output_bytes: int,
    max_spill_bytes: int,
    spill_factory: SpillFactory | None,
) -> BoundedStreamResult:
    total_bytes = len(raw)
    if max_output_bytes <= 0 or total_bytes <= max_output_bytes:
        return BoundedStreamResult(
            text=raw.decode("utf-8", errors="replace"),
            truncated=False,
            total_bytes=total_bytes,
        )
    head_limit = max(1, max_output_bytes // 2)
    tail_limit = max(1, max_output_bytes - head_limit)
    head_raw = raw[:head_limit]
    tail_raw = raw[-tail_limit:]
    omitted = max(0, total_bytes - len(head_raw) - len(tail_raw))
    spill = _SpillWriter(max_spill_bytes=max_spill_bytes, spill_factory=spill_factory)
    try:
        spill.open_and_seed(stream_name, [raw])
    finally:
        spill.close()
    return BoundedStreamResult(
        text=_assemble_truncated_text(head_raw, tail_raw, omitted_bytes=omitted),
        truncated=True,
        total_bytes=total_bytes,
        spill_path=spill.virtual_path,
        spill_host_path=str(spill.host_path) if spill.host_path is not None else None,
        spill_capped=spill.capped,
    )


async def communicate_bounded(
    proc: asyncio.subprocess.Process,
    *,
    stdin_bytes: bytes | None,
    timeout: float,
    max_output_bytes: int = DEFAULT_EXEC_MAX_OUTPUT_BYTES,
    max_spill_bytes: int = DEFAULT_EXEC_MAX_SPILL_BYTES,
    spill_factory: SpillFactory | None = None,
) -> tuple[BoundedStreamResult, BoundedStreamResult]:
    """Drain stdin/stdout/stderr concurrently with bounded RAM and optional disk spill."""
    # Support minimal subprocess test doubles that only implement communicate().
    if not hasattr(proc, "stdout") and not hasattr(proc, "stderr"):
        stdout_bytes, stderr_bytes = await asyncio.wait_for(
            proc.communicate(stdin_bytes), timeout=timeout
        )
        return (
            _cap_bytes(
                stdout_bytes or b"",
                stream_name="stdout",
                max_output_bytes=max_output_bytes,
                max_spill_bytes=max_spill_bytes,
                spill_factory=spill_factory,
            ),
            _cap_bytes(
                stderr_bytes or b"",
                stream_name="stderr",
                max_output_bytes=max_output_bytes,
                max_spill_bytes=max_spill_bytes,
                spill_factory=spill_factory,
            ),
        )

    async def _run() -> tuple[BoundedStreamResult, BoundedStreamResult]:
        _, stdout_res, stderr_res = await asyncio.gather(
            _write_stdin(getattr(proc, "stdin", None), stdin_bytes),
            _drain_stream(
                getattr(proc, "stdout", None),
                stream_name="stdout",
                max_output_bytes=max_output_bytes,
                max_spill_bytes=max_spill_bytes,
                spill_factory=spill_factory,
            ),
            _drain_stream(
                getattr(proc, "stderr", None),
                stream_name="stderr",
                max_output_bytes=max_output_bytes,
                max_spill_bytes=max_spill_bytes,
                spill_factory=spill_factory,
            ),
        )
        await proc.wait()
        return stdout_res, stderr_res

    return await asyncio.wait_for(_run(), timeout=timeout)


def cap_and_spill_text(
    text: str,
    *,
    stream_name: str,
    max_bytes: int = DEFAULT_EXEC_MAX_OUTPUT_BYTES,
    max_spill_bytes: int = DEFAULT_EXEC_MAX_SPILL_BYTES,
    spill_dir: Path | None = None,
    virtual_spill_dir: str | None = None,
    filename: str | None = None,
) -> BoundedStreamResult:
    """Fallback cap + workspace spill for runtimes or tools that returned an uncapped string."""
    raw = text.encode("utf-8", errors="replace")
    total_bytes = len(raw)
    if max_bytes <= 0 or total_bytes <= max_bytes:
        return BoundedStreamResult(text=text, truncated=False, total_bytes=total_bytes)

    head_limit = max(1, max_bytes // 2)
    tail_limit = max(1, max_bytes - head_limit)
    head_raw = raw[:head_limit]
    tail_raw = raw[-tail_limit:]
    omitted = max(0, total_bytes - len(head_raw) - len(tail_raw))

    spill_virtual: str | None = None
    spill_host: str | None = None
    spill_capped = False
    if spill_dir is not None and virtual_spill_dir is not None:
        try:
            mkdir_sandbox(spill_dir)
            target_name = filename or f"{stream_name}.log"
            host_path = spill_dir / target_name
            payload = raw[:max_spill_bytes] if max_spill_bytes > 0 else raw
            spill_capped = len(payload) < len(raw)
            host_path.write_bytes(payload)
            chown_sandbox(host_path)
            spill_host = str(host_path)
            spill_virtual = f"{virtual_spill_dir.rstrip('/')}/{target_name}"
        except OSError:
            spill_virtual = None
            spill_host = None

    return BoundedStreamResult(
        text=_assemble_truncated_text(head_raw, tail_raw, omitted_bytes=omitted),
        truncated=True,
        total_bytes=total_bytes,
        spill_path=spill_virtual,
        spill_host_path=spill_host,
        spill_capped=spill_capped,
    )
