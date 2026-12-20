"""Client-side follow: poll ``HpcClient`` until the job is terminal.

Compute nodes never call Atlas. The adapter queries Hub ``GET /v1/jobs/{id}``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable

from core.providers.hpc import HpcClient, HpcError, JobHandle, JobState, JobStatus

logger = logging.getLogger(__name__)

StatusHook = Callable[[JobStatus], Awaitable[None] | None]
LogHook = Callable[[str], Awaitable[None] | None]

_MAX_ERROR_BACKOFF_S = 60.0
_MAX_CONSECUTIVE_NOT_FOUND = 3


async def follow_until_terminal(
    client: HpcClient,
    handle: JobHandle,
    *,
    poll_s: float = 10.0,
    initial_state: str = "",
    initial_delay_s: float | None = None,
    on_status: StatusHook | None = None,
    log_interval_s: float = 0.0,
    log_tail_kb: int = 32,
    on_log_tick: LogHook | None = None,
) -> JobStatus:
    """Block until ``poll`` reports a terminal state.

    ``on_status`` runs on state or queue-position change (seeded with
    ``initial_state`` so a fresh submit does not immediately re-emit ``pending``).
    Transient poll failures back off exponentially; non-retryable ``HpcError``
    (or repeated ``not_found``) terminates cleanly instead of spinning forever.
    """
    delay = max(float(poll_s), 0.5)
    log_every = max(float(log_interval_s), 0.0)
    last_state = str(initial_state or "").strip()
    last_queue_pos: int | None = None
    last_log_at = 0.0
    last_log_digest = ""
    consecutive_errors = 0
    consecutive_not_found = 0
    # Optional fast initial ramp (e.g. 2s -> 4s -> delay) skips wasted t=0ms poll
    # right after submit and cuts fast-job completion latency.
    next_wait = delay
    if initial_delay_s is not None and initial_delay_s > 0:
        first_sleep = min(float(initial_delay_s), delay)
        await asyncio.sleep(first_sleep)
        next_wait = min(first_sleep * 2.0, delay)
    while True:
        try:
            status = await client.poll(handle)
        except HpcError as exc:
            if exc.code == "not_found":
                consecutive_not_found += 1
                if consecutive_not_found >= _MAX_CONSECUTIVE_NOT_FOUND:
                    logger.warning(
                        "hpc follow stopping after %d not_found responses job=%s",
                        consecutive_not_found,
                        handle.job_id,
                    )
                    return JobStatus(state=JobState.FAILED, message=str(exc))
            elif not exc.retryable:
                logger.warning(
                    "hpc follow stopping on non-retryable error (%s) job=%s: %s",
                    exc.code,
                    handle.job_id,
                    exc,
                )
                return JobStatus(state=JobState.FAILED, message=str(exc))
            consecutive_errors += 1
            backoff = min(
                max(delay, 1.0) * (2 ** min(consecutive_errors - 1, 4)), _MAX_ERROR_BACKOFF_S
            )
            logger.warning(
                "hpc poll error job=%s (retry in %.1fs): %s", handle.job_id, backoff, exc
            )
            await asyncio.sleep(backoff)
            continue
        except Exception:  # noqa: BLE001 — keep following across transient errors
            consecutive_errors += 1
            backoff = min(
                max(delay, 1.0) * (2 ** min(consecutive_errors - 1, 4)), _MAX_ERROR_BACKOFF_S
            )
            logger.exception("hpc poll failed job=%s (retry in %.1fs)", handle.job_id, backoff)
            await asyncio.sleep(backoff)
            continue
        consecutive_errors = 0
        consecutive_not_found = 0
        token = status.state.value
        queue_pos = status.queue.position if status.queue is not None else None
        if on_status is not None and (token != last_state or queue_pos != last_queue_pos):
            last_state = token
            last_queue_pos = queue_pos
            result = on_status(status)
            if asyncio.iscoroutine(result):
                await result
        if status.state.is_terminal():
            return status
        if status.state is JobState.RUNNING and on_log_tick is not None and log_every > 0:
            now = time.monotonic()
            if last_log_at == 0.0 or (now - last_log_at) >= log_every:
                last_log_at = now
                last_log_digest = await _emit_log_tick(
                    client,
                    handle,
                    tail_kb=log_tail_kb,
                    last_digest=last_log_digest,
                    on_log_tick=on_log_tick,
                )
        await asyncio.sleep(next_wait)
        next_wait = min(next_wait * 2.0, delay)


async def _emit_log_tick(
    client: HpcClient,
    handle: JobHandle,
    *,
    tail_kb: int,
    last_digest: str,
    on_log_tick: LogHook,
) -> str:
    try:
        text = await client.fetch_log(handle, tail_kb=max(1, int(tail_kb)))
    except Exception:  # noqa: BLE001 — log polling is best-effort
        logger.debug("hpc log tick fetch failed job=%s", handle.job_id, exc_info=True)
        return last_digest
    if not text:
        return last_digest
    digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()
    if digest == last_digest:
        return last_digest
    try:
        hook_result = on_log_tick(text)
        if asyncio.iscoroutine(hook_result):
            await hook_result
    except Exception:  # noqa: BLE001 — never abort job follow on UI/disk log sync error
        logger.warning("hpc log tick handler failed job=%s", handle.job_id, exc_info=True)
    return digest
