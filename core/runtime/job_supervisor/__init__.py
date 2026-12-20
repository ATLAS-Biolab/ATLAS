"""Headless background job supervisor (sandbox, HPC, remote SSH) (RT-3.2)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from core.filesystem.quota import StorageQuotaService
from core.hpc.batch_poller import HpcBatchPoller
from core.hpc.jobs import HpcJobIndexService
from core.messages.db_store import DbMessageStore
from core.providers.hpc import HpcClient
from core.providers.remote_compute import RemoteComputeProvider
from core.resources.repository import ResourceRepository
from core.resources.secrets import ResourceSecretStore
from core.runtime.active import ActiveQueryRegistry
from core.runtime.bus import EventStreamBus
from core.runtime.events import StreamPublisher
from core.runtime.job_supervisor.collector import JobCollectorMixin
from core.runtime.job_supervisor.delivery import JobDeliveryMixin
from core.runtime.job_supervisor.helpers import (
    _DEFAULT_MAX_COALESCE_S,
    _DEFAULT_MAX_CONCURRENT_COLLECTS,
    DEFAULT_BARRIER_MAX_HOLD_SECONDS,
    DEFAULT_BARRIER_STALL_SECONDS,
    DEFAULT_MAX_TOTAL_WAKES,
    DEFAULT_MAX_WAKE_CHAIN_DEPTH,
)
from core.runtime.job_supervisor.watchers import JobWatcherMixin
from core.runtime.runs import AgentRunRepository
from core.runtime.turn_runner import SessionTurnRunner, UserContextFactory
from core.session.repository import SessionRepository
from core.tools.paths import WorkspaceScope

if TYPE_CHECKING:
    from core.orchestration.query_session import QuerySession

logger = logging.getLogger(__name__)


class JobSupervisor(JobWatcherMixin, JobCollectorMixin, JobDeliveryMixin):
    collect_retry_delays = (0.0, 2.0, 5.0)
    collect_backoff_max_s = 300.0
    collect_give_up_s = 900.0
    log_sync_interval_s = 300.0

    def __init__(
        self,
        *,
        sessions: SessionRepository,
        job_index: HpcJobIndexService,
        active_queries: ActiveQueryRegistry,
        fanout: EventStreamBus,
        publisher: StreamPublisher,
        query_handler: Any,
        create_query_session: Callable[..., QuerySession],
        storage_root: str,
        storage_quota: StorageQuotaService | None = None,
        hpc_client: HpcClient | None = None,
        remote_compute: RemoteComputeProvider | None = None,
        resources: ResourceRepository | None = None,
        resource_secrets: ResourceSecretStore | None = None,
        remote_poll_seconds: float = 10.0,
        claim_personal_job: Callable[[str, str], Awaitable[tuple[str, str] | None]] | None = None,
        record_personal_job: Callable[[str, str, str, str], Awaitable[None]] | None = None,
        can_access_project: Callable[[str, str], Awaitable[bool]] | None = None,
        user_context_factory: UserContextFactory | None = None,
        agent_runs: AgentRunRepository | None = None,
        distributed: Any | None = None,
        max_chain_depth: int = DEFAULT_MAX_WAKE_CHAIN_DEPTH,
        max_total_wakes: int = DEFAULT_MAX_TOTAL_WAKES,
        coalesce_seconds: float = 0.0,
        max_coalesce_seconds: float = _DEFAULT_MAX_COALESCE_S,
        barrier_stall_seconds: float = DEFAULT_BARRIER_STALL_SECONDS,
        barrier_max_hold_seconds: float = DEFAULT_BARRIER_MAX_HOLD_SECONDS,
        max_concurrent_collects: int = _DEFAULT_MAX_CONCURRENT_COLLECTS,
    ) -> None:
        self._sessions = sessions
        self._store = DbMessageStore(sessions)
        self._job_index = job_index
        self._active = active_queries
        self._fanout = fanout
        self._publisher = publisher
        self._storage_root = storage_root
        self.turns = SessionTurnRunner(
            active_queries=active_queries,
            fanout=fanout,
            query_handler=query_handler,
            create_query_session=create_query_session,
            storage_root=storage_root,
            after_turn=self.on_query_finished,
            user_context_factory=user_context_factory,
            record_personal_job=record_personal_job,
            sessions=sessions,
        )
        self._quota = storage_quota
        self._hpc_client = hpc_client
        self._remote_compute = remote_compute
        self._resources = resources
        self._resource_secrets = resource_secrets
        self._remote_poll_seconds = max(1.0, float(remote_poll_seconds))
        self._claim_personal_job = claim_personal_job
        self._record_personal_job = record_personal_job
        self._can_access_project = can_access_project
        self._agent_runs = agent_runs
        self._distributed = distributed
        self._max_chain_depth = max(0, int(max_chain_depth))
        self._max_total_wakes = max(0, int(max_total_wakes))
        self._coalesce_seconds = max(0.0, float(coalesce_seconds))
        self._max_coalesce_seconds = max(self._coalesce_seconds, float(max_coalesce_seconds))
        self._barrier_stall_seconds = max(0.0, float(barrier_stall_seconds))
        self._barrier_max_hold_seconds = max(
            self._barrier_stall_seconds, float(barrier_max_hold_seconds)
        )
        self._wakes: dict[str, int] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._watching: set[str] = set()
        # Cached session_id -> conversation_scope for O(1) disk lookup of .hpc/jobs.json.
        self._session_scopes: dict[str, WorkspaceScope] = {}
        # Fallback ONLY for legacy/scope-less callbacks with no disk index.
        self._orphan_pending: dict[str, list[dict[str, Any]]] = {}
        self._coalesce_tasks: dict[str, asyncio.Task[Any]] = {}
        self._coalesce_first_seen: dict[str, float] = {}
        self._stall_tasks: dict[str, asyncio.Task[Any]] = {}
        self._stall_first_seen: dict[str, float] = {}
        self._session_locks: dict[str, tuple[asyncio.Lock, int]] = {}
        self._collect_locks: dict[str, tuple[asyncio.Lock, int]] = {}
        self._collect_sem = asyncio.Semaphore(max(1, int(max_concurrent_collects)))
        self._hpc_snapshots: dict[str, dict[str, Any]] = {}
        self._fail_fast_fired: set[str] = set()
        self._hpc_poller = HpcBatchPoller(
            on_status_batch=self._on_hpc_status_batch,
            on_terminal=self._on_hpc_terminal,
        )
        self._defer_wake: Callable[[str], bool] | None = None
        self._member_reaper: Callable[[WorkspaceScope], Awaitable[bool]] | None = None
        self._closed = False

    def set_defer_wake(self, predicate: Callable[[str], bool] | None) -> None:
        """Bind a predicate returning True while a session is handing off to a queued turn."""
        self._defer_wake = predicate

    def set_member_reaper(self, reaper: Callable[[WorkspaceScope], Awaitable[bool]] | None) -> None:
        """Bind a callback that reaps late writes into a revoked project member workspace."""
        self._member_reaper = reaper

    def set_distributed(self, distributed: Any | None) -> None:
        """Bind the active ``DistributedCoordinator`` once Redis connects at startup."""
        self._distributed = distributed

    def freshly_watched_hpc_ids(self) -> set[str]:
        """HPC job IDs recently polled by the central batch poller (panel skips re-polling)."""
        return self._hpc_poller.freshly_watched_ids()

    def is_watching_hpc(self, job_id: str) -> bool:
        """True while the central poller or terminal collector owns *job_id*."""
        return bool(job_id) and (job_id in self._watching or self._hpc_poller.is_watching(job_id))

    def unwatch_hpc(self, job_id: str) -> None:
        """Drop a manually cancelled HPC job from the central batch poller immediately."""
        self._hpc_poller.unregister(job_id)
        self._hpc_snapshots.pop(job_id, None)
        self._watching.discard(job_id)

    def nudge_session(self, session_id: str) -> None:
        """Schedule a delivery check (e.g. after cancelling the last job in a barrier batch)."""
        if not session_id or self._closed:
            return
        self._schedule_background(self._try_deliver_session(session_id))

    def shutdown(self) -> None:
        """Stop accepting new deliveries and cancel pending coalescing/watch tasks."""
        self._closed = True
        self._hpc_poller.shutdown()
        self._hpc_snapshots.clear()
        self._watching.clear()
        for sid in list(self._coalesce_tasks):
            self._cancel_coalesce_timer(sid)
        for sid in list(self._stall_tasks):
            self._cancel_stall_timer(sid)
        for task in list(self._tasks):
            if not task.done():
                task.cancel()
        self._tasks.clear()

    async def aclose(self, *, timeout: float = 2.0) -> None:
        """Cancel and await pending watch tasks before underlying SSH/HPC clients close."""
        tasks = [task for task in list(self._tasks) if not task.done()]
        self.shutdown()
        await self._hpc_poller.aclose(timeout=timeout)
        if tasks:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=timeout,
                )

    def reset(self, session_id: str) -> None:
        self._wakes.pop(session_id, None)
        self._cancel_coalesce_timer(session_id)
        self._cancel_stall_timer(session_id)


JobWakeService = JobSupervisor

__all__ = [
    "DEFAULT_BARRIER_MAX_HOLD_SECONDS",
    "DEFAULT_BARRIER_STALL_SECONDS",
    "DEFAULT_MAX_TOTAL_WAKES",
    "DEFAULT_MAX_WAKE_CHAIN_DEPTH",
    "JobSupervisor",
    "JobWakeService",
]
