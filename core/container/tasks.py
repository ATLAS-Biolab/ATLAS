"""Detached asyncio tasks that outlive a FastAPI/anyio request cancel scope."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

# In-memory runner slots survive after the container/process exits. A later
# session reusing the same ``background_name`` (e.g. ``msa_fetch``) must be
# allowed to take over a terminal slot; only a live job is a real conflict.
TERMINAL_SANDBOX_JOB_STATES = frozenset({"completed", "failed", "cancelled", "timeout"})


def duplicate_active_job_error(job_id: str, state: str) -> ValueError:
    return ValueError(f"duplicate sandbox job id: {job_id} (state={state})")


async def spawn_detached(
    tasks: set[asyncio.Task[Any]],
    coro: Coroutine[Any, Any, Any],
    *,
    bind: dict[str, Any] | None = None,
) -> asyncio.Task[Any]:
    """Schedule ``coro`` on the running loop, outside the current cancel scope.

    anyio 4 cancels ``asyncio.create_task`` children when a request finishes.
    ``call_soon`` starts the waiter from a loop callback so job completion
    still runs after ``POST /v1/exec/background`` returns.
    """
    loop = asyncio.get_running_loop()
    created: asyncio.Future[asyncio.Task[Any]] = loop.create_future()

    def _start() -> None:
        task = loop.create_task(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        if bind is not None:
            bind["task"] = task
        created.set_result(task)

    loop.call_soon(_start)
    return await created
