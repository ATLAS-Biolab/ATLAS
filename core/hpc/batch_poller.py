"""Central multiplexed HPC batch poller.

Replaces N per-job ``_follow_hpc`` coroutines with a single background loop per
process that groups due jobs by ``HpcClient`` and queries ``poll_batch`` in O(1)
HTTP calls. Terminal transitions are dispatched to an async callback task so
slow artifact downloads never stall polling for sibling jobs.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from core.providers.hpc import HpcClient, HpcError, JobHandle, JobState, JobStatus

logger = logging.getLogger(__name__)

_MAX_ERROR_BACKOFF_S = 60.0
_MAX_CONSECUTIVE_NOT_FOUND = 3
_FALLBACK_POLL_CONCURRENCY = 8

StatusBatchHook = Callable[[list[tuple[str, JobStatus]]], Awaitable[None]]
TerminalHook = Callable[[str, JobStatus], Awaitable[None]]
LogHook = Callable[[str], Awaitable[None]]


@dataclass
class _WatchedJob:
    job_id: str
    handle: JobHandle
    client: HpcClient
    poll_s: float
    next_wait: float
    next_poll_at: float
    registered_at: float
    last_polled_at: float = 0.0
    last_state: str = ""
    last_queue_pos: int | None = None
    consecutive_errors: int = 0
    consecutive_not_found: int = 0
    log_interval_s: float = 0.0
    log_tail_kb: int = 32
    last_log_at: float = 0.0
    last_log_digest: str = ""
    on_log_tick: LogHook | None = None
    meta: dict[str, Any] = field(default_factory=dict)


class HpcBatchPoller:
    """Single-loop multiplexed poller for open HPC jobs across all sessions."""

    def __init__(
        self,
        *,
        on_status_batch: StatusBatchHook,
        on_terminal: TerminalHook,
    ) -> None:
        self._on_status_batch = on_status_batch
        self._on_terminal = on_terminal
        self._entries: dict[str, _WatchedJob] = {}
        self._terminal_tasks: set[asyncio.Task[Any]] = set()
        self._loop_task: asyncio.Task[Any] | None = None
        self._wake = asyncio.Event()
        self._closed = False

    def is_watching(self, job_id: str) -> bool:
        return job_id in self._entries

    def watched_ids(self) -> set[str]:
        return set(self._entries)

    def freshly_watched_ids(self, *, max_age_s: float = 15.0) -> set[str]:
        """Jobs actively watched and already polled within *max_age_s* by this poller."""
        now = time.monotonic()
        fresh: set[str] = set()
        for job_id, entry in self._entries.items():
            if entry.last_polled_at <= 0:
                continue
            if (now - entry.last_polled_at) <= max(max_age_s, entry.poll_s + 5.0):
                fresh.add(job_id)
        return fresh

    def register(
        self,
        job_id: str,
        *,
        handle: JobHandle,
        client: HpcClient,
        poll_s: float = 10.0,
        initial_state: str = "",
        initial_delay_s: float | None = None,
        log_interval_s: float = 0.0,
        log_tail_kb: int = 32,
        on_log_tick: LogHook | None = None,
        meta: dict[str, Any] | None = None,
    ) -> bool:
        if self._closed or not job_id or job_id in self._entries:
            return False
        delay = max(float(poll_s), 0.5)
        now = time.monotonic()
        if initial_delay_s is not None and initial_delay_s > 0:
            first_sleep = min(float(initial_delay_s), delay)
            next_poll_at = now + first_sleep
            next_wait = min(first_sleep * 2.0, delay)
        else:
            next_poll_at = now
            next_wait = delay
        self._entries[job_id] = _WatchedJob(
            job_id=job_id,
            handle=handle,
            client=client,
            poll_s=delay,
            next_wait=next_wait,
            next_poll_at=next_poll_at,
            registered_at=now,
            last_state=str(initial_state or "").strip(),
            log_interval_s=max(0.0, float(log_interval_s)),
            log_tail_kb=max(1, int(log_tail_kb)),
            on_log_tick=on_log_tick,
            meta=dict(meta or {}),
        )
        try:
            self._ensure_loop()
        except RuntimeError:
            self._entries.pop(job_id, None)
            return False
        self._wake.set()
        return True

    def unregister(self, job_id: str) -> None:
        self._entries.pop(job_id, None)

    def shutdown(self) -> None:
        self._closed = True
        self._entries.clear()
        self._wake.set()
        if self._loop_task is not None and not self._loop_task.done():
            self._loop_task.cancel()
        for task in list(self._terminal_tasks):
            if not task.done():
                task.cancel()
        self._terminal_tasks.clear()

    async def aclose(self, *, timeout: float = 2.0) -> None:
        tasks = [
            t
            for t in ([self._loop_task] if self._loop_task else []) + list(self._terminal_tasks)
            if not t.done()
        ]
        self.shutdown()
        if tasks:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=timeout,
                )

    def _ensure_loop(self) -> None:
        if self._loop_task is not None and not self._loop_task.done():
            return
        self._loop_task = asyncio.create_task(self._run_loop())

    async def _run_loop(self) -> None:
        try:
            while not self._closed and self._entries:
                now = time.monotonic()
                due = [e for e in self._entries.values() if e.next_poll_at <= now]
                if not due:
                    next_at = min(e.next_poll_at for e in self._entries.values())
                    wait_s = max(0.02, next_at - now)
                    self._wake.clear()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._wake.wait(), timeout=wait_s)
                    continue
                # Phase-align nearby siblings on the same client into ONE poll_batch call
                # so staggered batch submissions lock-step into a single request per cycle.
                due_clients = {id(e.client) for e in due}
                due_ids = {e.job_id for e in due}
                for entry in self._entries.values():
                    if entry.job_id in due_ids or id(entry.client) not in due_clients:
                        continue
                    sweep_window = min(entry.next_wait * 0.5, 2.5)
                    if entry.next_poll_at <= now + sweep_window:
                        due.append(entry)
                        due_ids.add(entry.job_id)
                await self._poll_due(due)
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001 — background poller must never die silently
            logger.exception("hpc batch poller loop crashed")

    async def _poll_due(self, due: list[_WatchedJob]) -> None:
        by_client: dict[int, tuple[HpcClient, list[_WatchedJob]]] = {}
        for entry in due:
            bucket = by_client.setdefault(id(entry.client), (entry.client, []))
            bucket[1].append(entry)

        changed_batch: list[tuple[str, JobStatus]] = []
        terminal_batch: list[tuple[_WatchedJob, JobStatus]] = []
        log_candidates: list[_WatchedJob] = []

        for client, group in by_client.values():
            statuses, errors = await self._fetch_group(client, group)
            now = time.monotonic()
            for entry in group:
                if entry.job_id not in self._entries:
                    continue
                entry.last_polled_at = now
                exc = errors.get(entry.job_id)
                if exc is not None:
                    term = self._handle_poll_error(entry, exc, now)
                    if term is not None:
                        terminal_batch.append((entry, term))
                    continue
                status = statuses.get(entry.job_id)
                if status is None:
                    entry.next_poll_at = now + entry.next_wait
                    continue
                if isinstance(status.raw, dict) and status.raw.get("missing"):
                    term = self._handle_poll_error(
                        entry,
                        HpcError("not_found", status.message or "unknown job", retryable=False),
                        now,
                    )
                    if term is not None:
                        terminal_batch.append((entry, term))
                    continue

                entry.consecutive_errors = 0
                entry.consecutive_not_found = 0
                token = status.state.value
                queue_pos = status.queue.position if status.queue is not None else None
                if token != entry.last_state or queue_pos != entry.last_queue_pos:
                    entry.last_state = token
                    entry.last_queue_pos = queue_pos
                    changed_batch.append((entry.job_id, status))
                if status.state.is_terminal():
                    terminal_batch.append((entry, status))
                    continue
                if (
                    status.state is JobState.RUNNING
                    and entry.on_log_tick is not None
                    and entry.log_interval_s > 0
                    and (
                        entry.last_log_at == 0.0
                        or (now - entry.last_log_at) >= entry.log_interval_s
                    )
                ):
                    entry.last_log_at = now
                    log_candidates.append(entry)
                entry.next_poll_at = now + entry.next_wait
                entry.next_wait = min(entry.next_wait * 2.0, entry.poll_s)

        if changed_batch:
            try:
                await self._on_status_batch(changed_batch)
            except Exception:  # noqa: BLE001
                logger.exception("hpc batch status handler failed")

        for entry, status in terminal_batch:
            self._entries.pop(entry.job_id, None)
            self._spawn_terminal(entry.job_id, status)

        for entry in log_candidates:
            if entry.job_id in self._entries:
                self._spawn_log_tick(entry)

    async def _fetch_group(
        self,
        client: HpcClient,
        group: list[_WatchedJob],
    ) -> tuple[dict[str, JobStatus], dict[str, Exception]]:
        batch_fn = getattr(client, "poll_batch", None)
        if callable(batch_fn):
            try:
                statuses = await batch_fn([e.handle for e in group])
                return statuses, {}
            except Exception as exc:  # noqa: BLE001
                return {}, {e.job_id: exc for e in group}

        sem = asyncio.Semaphore(_FALLBACK_POLL_CONCURRENCY)
        statuses: dict[str, JobStatus] = {}
        errors: dict[str, Exception] = {}

        async def _one(entry: _WatchedJob) -> None:
            async with sem:
                try:
                    statuses[entry.job_id] = await client.poll(entry.handle)
                except Exception as exc:  # noqa: BLE001
                    errors[entry.job_id] = exc

        await asyncio.gather(*(_one(e) for e in group))
        return statuses, errors

    def _handle_poll_error(
        self, entry: _WatchedJob, exc: Exception, now: float
    ) -> JobStatus | None:
        if isinstance(exc, HpcError):
            if exc.code == "not_found":
                entry.consecutive_not_found += 1
                if entry.consecutive_not_found >= _MAX_CONSECUTIVE_NOT_FOUND:
                    logger.warning(
                        "hpc batch poller stopping after %d not_found responses job=%s",
                        entry.consecutive_not_found,
                        entry.job_id,
                    )
                    return JobStatus(state=JobState.FAILED, message=str(exc))
            elif not exc.retryable:
                logger.warning(
                    "hpc batch poller stopping on non-retryable error (%s) job=%s: %s",
                    exc.code,
                    entry.job_id,
                    exc,
                )
                return JobStatus(state=JobState.FAILED, message=str(exc))
        entry.consecutive_errors += 1
        backoff = min(
            max(entry.poll_s, 1.0) * (2 ** min(entry.consecutive_errors - 1, 4)),
            _MAX_ERROR_BACKOFF_S,
        )
        logger.warning(
            "hpc batch poll error job=%s (retry in %.1fs): %s",
            entry.job_id,
            backoff,
            exc,
        )
        entry.next_poll_at = now + backoff
        return None

    def _spawn_terminal(self, job_id: str, status: JobStatus) -> None:
        async def _run() -> None:
            try:
                await self._on_terminal(job_id, status)
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001
                logger.exception("hpc terminal handler failed job=%s", job_id)

        task = asyncio.create_task(_run())
        self._terminal_tasks.add(task)
        task.add_done_callback(self._terminal_tasks.discard)

    def _spawn_log_tick(self, entry: _WatchedJob) -> None:
        async def _run() -> None:
            try:
                text = await entry.client.fetch_log(entry.handle, tail_kb=entry.log_tail_kb)
                if not text or entry.on_log_tick is None:
                    return
                digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
                if digest == entry.last_log_digest:
                    return
                entry.last_log_digest = digest
                await entry.on_log_tick(text)
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001
                logger.debug("hpc log tick failed job=%s", entry.job_id, exc_info=True)

        task = asyncio.create_task(_run())
        self._terminal_tasks.add(task)
        task.add_done_callback(self._terminal_tasks.discard)
