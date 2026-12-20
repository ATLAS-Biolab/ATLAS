"""Unified AgentManager implementing both AgentOrchestratorPort & RuntimePort."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from core.agents.catalog import AgentCatalogService
from core.agents.models import DelegateResult, InvocationOverlay, SpawnRequest
from core.agents.registry import RoleProfileRegistry
from core.auth.errors import AuthError
from core.config.models import MAX_SUBAGENT_DEPTH
from core.messages.ownership import (
    ExecutionOwnership,
    ExecutionOwnershipLostError,
    OwnershipVerifier,
)
from core.runtime import (
    AgentOrchestratorPort,
    AgentRunRepository,
    AgentRunResult,
    AgentRunState,
    InMemoryRunInbox,
    Run,
    RunHandle,
    RunSpec,
    RuntimePort,
)
from core.runtime.runs import AgentRun, RunLifecycle, RunStartError
from core.tools.base import CancelSignal
from core.tools.paths import WorkspaceScope

AgentRunner = Callable[[RunSpec, dict], Awaitable[str]]
logger = logging.getLogger(__name__)


class _DynamicConcurrencyGate:
    """Per-root-tree FIFO async concurrency gate honoring updated limits & wakeups."""

    def __init__(self) -> None:
        self._active: dict[str, int] = {}
        self._waiters: dict[str, deque[object]] = {}
        self._cond = asyncio.Condition()

    @property
    def active_roots(self) -> int:
        return len(self._active)

    async def notify_limit_changed(self) -> None:
        """Wake queued waiters when the concurrency limit is raised."""
        async with self._cond:
            self._cond.notify_all()

    async def acquire(self, root_key: str, limit_fn: Callable[[], int]) -> None:
        token = object()
        async with self._cond:
            queue = self._waiters.setdefault(root_key, deque())
            queue.append(token)
            try:
                while queue[0] is not token or self._active.get(root_key, 0) >= max(1, limit_fn()):
                    await self._cond.wait()
            except BaseException:
                with contextlib.suppress(ValueError):
                    queue.remove(token)
                if not queue:
                    self._waiters.pop(root_key, None)
                self._cond.notify_all()
                raise
            queue.popleft()
            if not queue:
                self._waiters.pop(root_key, None)
            self._active[root_key] = self._active.get(root_key, 0) + 1
            # Wake next waiter in case limit > active + 1 after a burst wakeup.
            self._cond.notify_all()

    async def release(self, root_key: str) -> None:
        async with self._cond:
            remaining = self._active.get(root_key, 1) - 1
            if remaining <= 0:
                self._active.pop(root_key, None)
            else:
                self._active[root_key] = remaining
            self._cond.notify_all()


class _LocalRunHandle:
    """In-process RunHandle backed by an asyncio.Task + RunInbox + CancelSignal."""

    def __init__(
        self,
        *,
        run_id: str,
        session_id: str,
        agent_id: str,
        agent_name: str = "",
        parent_run_id: str | None,
        parent_session_id: str | None,
        root_session_id: str,
        inbox: InMemoryRunInbox,
        cancel_signal: CancelSignal,
        task: asyncio.Task[DelegateResult],
        runner_context: dict[str, Any] | None = None,
        lifecycle: dict[str, bool] | None = None,
    ) -> None:
        self.run_id = run_id
        self.session_id = session_id
        self.agent_id = agent_id
        self.agent_name = agent_name or agent_id
        self.parent_run_id = parent_run_id
        self.parent_session_id = parent_session_id
        self.root_session_id = root_session_id
        self.inbox = inbox
        self._cancel_signal = cancel_signal
        self._task = task
        self._runner_context = runner_context or {}
        self._lifecycle = lifecycle

    @property
    def partial_output(self) -> str:
        return str(self._runner_context.get("_cancelled_partial") or "")

    async def await_result(self) -> DelegateResult:
        return await self._task

    def interrupt(self, reason: str = "cancelled by parent") -> None:
        self._cancel_signal.cancel(reason=reason)
        if self._lifecycle is not None and (
            not self._lifecycle["started"] or self._lifecycle["finalizing"]
        ):
            # Avoid aborting the coroutine before its first step or mid-finalization;
            # once started it observes cancel_signal immediately and runs cleanup.
            return
        if not self._task.done():
            self._task.cancel()


_DELEGATE_STATUS_TO_RUN_STATE: dict[str, AgentRunState] = {
    "succeeded": AgentRunState.DONE,
    "completed": AgentRunState.DONE,
    "done": AgentRunState.DONE,
    "cancelled": AgentRunState.CANCELLED,
    "failed": AgentRunState.FAILED,
    "timed_out": AgentRunState.FAILED,
    "interrupted": AgentRunState.INTERRUPTED,
}


@dataclass(frozen=True)
class _PreparedDelegation:
    """Shared validated execution envelope consumed by both ``spawn`` and ``run_subagent``."""

    run_id: str
    session_id: str
    agent_id: str
    agent_name: str
    parent_session_id: str
    root_session_id: str
    root_key: str
    spec: RunSpec
    request: SpawnRequest
    runner_context: dict[str, Any]
    inbox: InMemoryRunInbox
    local_signal: CancelSignal


class AgentManager(AgentOrchestratorPort, RuntimePort):
    """Narrow-waist orchestrator enforcing tenant isolation, depth, concurrency & run tree."""

    def __init__(
        self,
        *,
        registry: RoleProfileRegistry,
        storage_root: str,
        runner: AgentRunner | None = None,
        max_concurrency: int = 4,
        catalog: AgentCatalogService | None = None,
        agent_runs: AgentRunRepository | None = None,
        session_ensurer: Callable[[str, SpawnRequest], Awaitable[None]] | None = None,
        instance_id: str = "",
        concurrency_provider: Callable[[], int] | None = None,
    ) -> None:
        self._registry = registry
        self._catalog = catalog
        self._storage_root = storage_root
        self._runner = runner or self._default_runner
        self._max_concurrency = max(1, int(max_concurrency))
        self._agent_runs = agent_runs
        self._lifecycle = RunLifecycle(agent_runs) if agent_runs is not None else None
        self._session_ensurer = session_ensurer
        self._instance_id = instance_id
        self._concurrency_provider = concurrency_provider
        self._active_handles: dict[str, _LocalRunHandle] = {}
        # Tracks synchronous `run_subagent` calls so heartbeats, live projection,
        # and graceful shutdown cover BOTH async `spawn` and sync `run_subagent`.
        self._active_sync_runs: dict[str, dict[str, Any]] = {}
        # Per-child-session isolated ownership & monotonic generation (single writer per child).
        self._session_generations: dict[str, int] = {}
        self._session_owners: dict[str, ExecutionOwnership] = {}
        self._gate = _DynamicConcurrencyGate()

    @property
    def registry(self) -> RoleProfileRegistry:
        return self._registry

    @property
    def catalog(self) -> AgentCatalogService | None:
        return self._catalog

    def set_registry(self, registry: RoleProfileRegistry) -> None:
        self._registry = registry
        if hasattr(self._runner, "registry"):
            self._runner.registry = registry

    def set_instance_id(self, instance_id: str) -> None:
        """Keep ``agent_runs.instance_id`` aligned after startup env resolution."""
        if instance_id:
            self._instance_id = instance_id

    def active_run_ids(self) -> list[str]:
        """Run ids of all subagent runs (async + sync) currently alive in this process."""
        ids = [rid for rid, handle in self._active_handles.items() if not handle._task.done()]
        for rid in self._active_sync_runs:
            if rid not in ids:
                ids.append(rid)
        return ids

    def active_tasks(self) -> list[asyncio.Future[Any]]:
        """In-flight asyncio tasks owned by async subagents (for graceful shutdown wait)."""
        return [
            handle._task
            for handle in self._active_handles.values()
            if asyncio.isfuture(handle._task) and not handle._task.done()
        ]

    def active_runs_for_parent(self, parent_session_id: str) -> list[dict[str, Any]]:
        """Live in-process subagent runs (async + sync) belonging to *parent_session_id*."""
        out: list[dict[str, Any]] = [
            {
                "run_id": h.run_id,
                "session_id": h.session_id,
                "agent_id": h.agent_id,
                "agent_name": h.agent_name,
                "parent_run_id": h.parent_run_id,
                "root_session_id": h.root_session_id,
                "state": "running",
            }
            for h in self._active_handles.values()
            if not h._task.done()
            and (
                not parent_session_id
                or h.parent_session_id == parent_session_id
                or h.root_session_id == parent_session_id
            )
        ]
        seen = {item["run_id"] for item in out}
        for rid, info in self._active_sync_runs.items():
            if rid in seen:
                continue
            if (
                not parent_session_id
                or info.get("parent_session_id") == parent_session_id
                or info.get("root_session_id") == parent_session_id
            ):
                out.append(
                    {
                        "run_id": rid,
                        "session_id": info["session_id"],
                        "agent_id": info["agent_id"],
                        "agent_name": info["agent_name"],
                        "parent_run_id": info.get("parent_run_id"),
                        "root_session_id": info.get("root_session_id", ""),
                        "state": "running",
                    }
                )
        return out

    def resolve_agent_name(self, agent_id: str) -> str:
        """Best-effort synchronous display name lookup for history/card projection."""
        aid = (agent_id or "").strip()
        if not aid:
            return ""
        for handle in self._active_handles.values():
            if handle.agent_id == aid and handle.agent_name:
                return handle.agent_name
        for info in self._active_sync_runs.values():
            if info.get("agent_id") == aid and info.get("agent_name"):
                return str(info["agent_name"])
        profile = self._registry.get_agent(aid)
        if profile is not None and getattr(profile, "name", None):
            return str(profile.name)
        return ""

    def _concurrency_limit(self, request: SpawnRequest | None = None) -> int:
        if request is not None and request.orchestration_config is not None:
            snap = getattr(request.orchestration_config, "subagent_max_concurrency", None)
            if isinstance(snap, int) and snap >= 1:
                return snap
        if self._concurrency_provider is not None:
            return max(1, int(self._concurrency_provider()))
        return self._max_concurrency

    async def notify_concurrency_limit_changed(self) -> None:
        """Notify queued subagents after a dynamic concurrency limit update."""
        await self._gate.notify_limit_changed()

    async def _resolve_resume_session(
        self,
        *,
        resume_run_id: str,
        agent_id: str,
        user_id: str,
        parent_session_id: str | None,
    ) -> str:
        """Validate resume_run_id ownership & agent_id match and return target session_id."""
        rid = resume_run_id.strip()
        if not rid:
            raise ValueError("resume_run_id is required when context_mode='resume'")
        if self._agent_runs is not None:
            run_row = await self._agent_runs.find_by_id(rid)
            if run_row is None:
                raise ValueError(f"resumable subagent run not found: {rid}")
            if user_id and run_row.user_id != user_id:
                raise ValueError(f"subagent run '{rid}' does not belong to current user")
            if parent_session_id and run_row.parent_session_id != parent_session_id:
                raise ValueError(f"subagent run '{rid}' does not belong to current session")
            if run_row.agent_id and run_row.agent_id != agent_id:
                raise ValueError(
                    f"subagent run '{rid}' belongs to agent '{run_row.agent_id}', not '{agent_id}'"
                )
            if run_row.session_id:
                return run_row.session_id
        return f"web_sub_{rid}"

    async def _prepare_delegation(
        self,
        request: SpawnRequest,
        *,
        ctx_ports: dict[str, Any] | None = None,
        base_context: dict[str, Any] | None = None,
    ) -> _PreparedDelegation:
        """Validate limits/profile and assemble the canonical delegation envelope."""
        if request.context_mode == "fork_prefix":
            raise ValueError("context_mode='fork_prefix' is reserved for v1.5/v2")
        if request.delivery == "parent_inbox":
            raise ValueError("delivery='parent_inbox' is reserved for v1.5/v2")

        # Unconditional single-level delegation guard (before any DB row, lock, or LLM call).
        if request.depth != MAX_SUBAGENT_DEPTH:
            raise ValueError(
                f"subagent delegation is fixed to single level (depth={MAX_SUBAGENT_DEPTH}); "
                f"got depth={request.depth}"
            )
        if request.caller_role_kind is not None and request.caller_role_kind != "primary":
            raise ValueError(
                f"subagents cannot delegate further (caller role={request.caller_role_kind!r})"
            )
        raw_base = base_context or {}
        ports = dict(ctx_ports or {})
        if raw_base.get("subagent_run_id") or ports.get("subagent_run_id"):
            raise ValueError("subagents cannot delegate further")
        if request.parent_session_id and (
            request.parent_session_id.startswith("web_sub_")
            or any(h.session_id == request.parent_session_id for h in self._active_handles.values())
            or any(
                info.get("session_id") == request.parent_session_id
                for info in self._active_sync_runs.values()
            )
        ):
            raise ValueError("subagents cannot delegate further from a subagent session")
        if request.parent_run_id:
            if (
                request.parent_run_id in self._active_handles
                or request.parent_run_id in self._active_sync_runs
            ):
                raise ValueError("subagents cannot delegate further")
            if self._agent_runs is not None:
                parent_row = await self._agent_runs.find_by_id(request.parent_run_id)
                if parent_row is not None and (
                    getattr(parent_row, "parent_run_id", None)
                    or getattr(parent_row, "kind", "") == "subagent"
                ):
                    raise ValueError("subagents cannot delegate further")

        agent = await self._resolve_profile(request.agent_id, user_id=request.user_id or None)
        if agent is None:
            raise ValueError(f"unknown agent: {request.agent_id}")
        if not agent.is_active:
            raise ValueError(f"agent {request.agent_id} is deactivated")
        if agent.runtime_kind == "remote_a2a":
            raise ValueError("runtime_kind='remote_a2a' is reserved for v1.5/v2")

        run_id = f"run_{uuid4().hex[:12]}"
        if request.persistent_session_id:
            session_id = request.persistent_session_id
        elif request.context_mode == "resume" or request.resume_run_id:
            session_id = await self._resolve_resume_session(
                resume_run_id=request.resume_run_id or "",
                agent_id=agent.agent_id,
                user_id=request.user_id,
                parent_session_id=request.parent_session_id,
            )
        else:
            session_id = f"web_sub_{run_id}"

        inbox = InMemoryRunInbox()
        parent_signal = raw_base.get("cancel_signal") or ports.get("cancel_signal")
        # Child signal observes parent cancel one-way; child timeout/interrupt never cancels parent.
        local_signal = (
            parent_signal.child() if isinstance(parent_signal, CancelSignal) else CancelSignal()
        )

        spec = RunSpec(
            kind="subagent",
            agent_id=agent.agent_id,
            input=request.task,
            parent_run_id=request.parent_run_id,
            metadata={
                "depth": request.depth,
                "tools": agent.tools,
                "run_id": run_id,
                "persistent_session_id": session_id,
            },
        )
        parent_session_id = request.parent_session_id or ""
        root_session_id = str(
            raw_base.get("root_session_id")
            or ports.get("root_session_id")
            or parent_session_id
            or ""
        )
        root_key = root_session_id or parent_session_id or request.user_id or "global"

        if base_context is not None:
            runner_context: dict[str, Any] = dict(base_context)
            runner_context.setdefault("storage_root", self._storage_root)
            runner_context.setdefault("workspace_scope", request.workspace_scope)
        else:
            runner_context = {
                "user_id": request.user_id,
                "username": request.username,
                "session_id": parent_session_id,
                "parent_session_id": parent_session_id,
                "connection_id": ports.get("connection_id"),
                "workspace_scope": request.workspace_scope,
                "storage_root": self._storage_root,
                "language": request.language,
                "project_id": request.project_id,
                "resume_run_id": request.resume_run_id,
                "on_agent_message": ports.get("on_agent_message"),
                "parent_can_read_workspace": bool(ports.get("parent_can_read_workspace", True)),
                "_ports": ports,
            }
        runner_context.update(
            {
                "subagent_run_id": run_id,
                "parent_run_id": request.parent_run_id,
                "root_session_id": root_session_id or parent_session_id,
                "agent_depth": request.depth,
                "agent_id": agent.agent_id,
                "agent_name": agent.name,
                "cancel_signal": local_signal,
                "persistent_session_id": session_id,
            }
        )
        normalized_request = SpawnRequest(
            agent_id=agent.agent_id,
            task=request.task,
            user_id=request.user_id,
            username=request.username,
            parent_session_id=request.parent_session_id,
            workspace_scope=request.workspace_scope,
            language=request.language,
            project_id=request.project_id,
            parent_run_id=request.parent_run_id,
            depth=request.depth,
            context_mode=request.context_mode,
            resume_run_id=request.resume_run_id,
            persistent_session_id=session_id,
            delivery=request.delivery,
            overlay=request.overlay,
            orchestration_config=request.orchestration_config,
            caller_role_kind=request.caller_role_kind,
        )
        return _PreparedDelegation(
            run_id=run_id,
            session_id=session_id,
            agent_id=agent.agent_id,
            agent_name=agent.name,
            parent_session_id=parent_session_id,
            root_session_id=root_session_id or parent_session_id,
            root_key=root_key,
            spec=spec,
            request=normalized_request,
            runner_context=runner_context,
            inbox=inbox,
            local_signal=local_signal,
        )

    async def _finalize_early_cancel(
        self,
        prep: _PreparedDelegation,
        lifecycle: dict[str, bool],
    ) -> None:
        if lifecycle["finalized"]:
            return
        lifecycle["finalized"] = True
        lifecycle["finalizing"] = True
        try:
            await self._finalize_cancelled_before_start(
                run_id=prep.run_id,
                session_id=prep.session_id,
                agent_id=prep.agent_id,
                agent_name=prep.agent_name,
                parent_run_id=prep.request.parent_run_id,
                callback=prep.runner_context.get("on_agent_message"),
            )
        finally:
            lifecycle["finalizing"] = False

    async def _claim_child_ownership(
        self, prep: _PreparedDelegation
    ) -> tuple[ExecutionOwnership, ExecutionOwnership | None, OwnershipVerifier | None]:
        """Acquire exclusive per-child-session ownership and persist the subagent run row."""
        if prep.session_id in self._session_owners:
            raise RunStartError(f"subagent session {prep.session_id} already has an active writer")
        db_latest_gen = 0
        if self._agent_runs is not None:
            latest = await self._agent_runs.latest_for_session(prep.session_id)
            if latest is not None:
                db_latest_gen = int(latest.generation or 0)
        # Re-check after await in case another concurrent caller raced to resume the same session.
        if prep.session_id in self._session_owners:
            raise RunStartError(f"subagent session {prep.session_id} already has an active writer")
        occ = f"subocc_{uuid4().hex[:12]}"
        gen = max(self._session_generations.get(prep.session_id, 0), db_latest_gen) + 1
        self._session_generations[prep.session_id] = gen
        local_owner = ExecutionOwnership(
            session_id=prep.session_id,
            run_id=prep.run_id,
            occupancy_id=occ,
            generation=gen,
        )
        self._session_owners[prep.session_id] = local_owner
        try:
            db_run = await self._record_db_run_start(
                run_id=prep.run_id,
                session_id=prep.session_id,
                request=prep.request,
                occupancy_id=occ,
                generation=gen,
            )
        except BaseException:
            self._release_child_ownership(local_owner)
            raise

        if db_run is not None:
            bound_owner = ExecutionOwnership(
                session_id=db_run.session_id,
                run_id=db_run.run_id,
                occupancy_id=db_run.occupancy_id or occ,
                generation=db_run.generation if db_run.generation > 0 else gen,
            )
            self._session_owners[prep.session_id] = bound_owner
            db_ownership: ExecutionOwnership | None = bound_owner
        else:
            bound_owner = local_owner
            db_ownership = None

        bound_sid = prep.session_id

        def _verify_child_ownership() -> None:
            if self._session_owners.get(bound_sid) != bound_owner:
                raise ExecutionOwnershipLostError(
                    f"subagent session {bound_sid} execution ownership revoked",
                    session_id=bound_sid,
                    run_id=bound_owner.run_id,
                    reason="ownership_revoked",
                )

        verifier: OwnershipVerifier | None = _verify_child_ownership if db_ownership else None
        return bound_owner, db_ownership, verifier

    def _release_child_ownership(self, owner: ExecutionOwnership) -> None:
        if self._session_owners.get(owner.session_id) == owner:
            self._session_owners.pop(owner.session_id, None)

    def revoke_ownership(self, run_id: str, *, reason: str = "ownership_revoked") -> bool:
        """Revoke local execution ownership for *run_id* so stale child tasks cannot write."""
        revoked = False
        for sid, owner in list(self._session_owners.items()):
            if owner.run_id == run_id:
                self._session_owners.pop(sid, None)
                revoked = True
        handle = self._active_handles.get(run_id)
        if handle is not None:
            handle._cancel_signal.cancel(reason=reason)
            revoked = True
        sync_info = self._active_sync_runs.get(run_id)
        if sync_info is not None:
            sig = sync_info.get("cancel_signal")
            if isinstance(sig, CancelSignal):
                sig.cancel(reason=reason)
            revoked = True
        return revoked

    async def _run_prepared_delegation(
        self,
        prep: _PreparedDelegation,
        *,
        lifecycle: dict[str, bool],
        local_owner: ExecutionOwnership,
        execution_ownership: ExecutionOwnership | None = None,
        ownership_verifier: OwnershipVerifier | None = None,
        caller_context: dict[str, Any] | None = None,
    ) -> DelegateResult:
        """Shared execution lifecycle (early-cancel, concurrency gate, run, finalize)."""
        lifecycle["started"] = True
        try:
            if prep.local_signal.cancelled:
                await self._finalize_early_cancel(prep, lifecycle)
                raise asyncio.CancelledError()
            try:
                await self._gate.acquire(
                    prep.root_key, lambda: self._concurrency_limit(prep.request)
                )
            except asyncio.CancelledError:
                await self._finalize_early_cancel(prep, lifecycle)
                raise
            try:
                if prep.local_signal.cancelled:
                    await self._finalize_early_cancel(prep, lifecycle)
                    raise asyncio.CancelledError()
                return await self._execute_run(
                    run_id=prep.run_id,
                    session_id=prep.session_id,
                    agent_name=prep.agent_name,
                    spec=prep.spec,
                    request=prep.request,
                    runner_context=prep.runner_context,
                    inbox=prep.inbox,
                    execution_ownership=execution_ownership,
                    ownership_verifier=ownership_verifier,
                    caller_context=caller_context,
                    lifecycle=lifecycle,
                )
            finally:
                await self._gate.release(prep.root_key)
        finally:
            self._release_child_ownership(local_owner)

    async def spawn(
        self,
        request: SpawnRequest,
        *,
        ctx_ports: dict[str, Any] | None = None,
    ) -> RunHandle:
        prep = await self._prepare_delegation(request, ctx_ports=ctx_ports)
        local_owner, db_ownership, ownership_verifier = await self._claim_child_ownership(prep)
        lifecycle: dict[str, bool] = {
            "started": False,
            "finalizing": False,
            "finalized": False,
        }
        task = asyncio.create_task(
            self._run_prepared_delegation(
                prep,
                lifecycle=lifecycle,
                local_owner=local_owner,
                execution_ownership=db_ownership,
                ownership_verifier=ownership_verifier,
            )
        )
        handle = _LocalRunHandle(
            run_id=prep.run_id,
            session_id=prep.session_id,
            agent_id=prep.agent_id,
            agent_name=prep.agent_name,
            parent_run_id=prep.request.parent_run_id,
            parent_session_id=prep.request.parent_session_id,
            root_session_id=prep.root_session_id,
            inbox=prep.inbox,
            cancel_signal=prep.local_signal,
            task=task,
            runner_context=prep.runner_context,
            lifecycle=lifecycle,
        )
        self._active_handles[prep.run_id] = handle

        def _on_task_done(
            done_task: asyncio.Task[DelegateResult],
            rid: str = prep.run_id,
            owner: ExecutionOwnership = local_owner,
        ) -> None:
            self._active_handles.pop(rid, None)
            self._release_child_ownership(owner)
            # Defense-in-depth if external task.cancel() aborted before _execute() stepped.
            if done_task.cancelled() and not lifecycle["started"] and not lifecycle["finalized"]:
                with contextlib.suppress(RuntimeError):
                    asyncio.get_running_loop().create_task(
                        self._finalize_early_cancel(prep, lifecycle)
                    )

        task.add_done_callback(_on_task_done)
        return handle

    async def list_active_tree(self, root_session_id: str) -> list[dict[str, Any]]:
        return [
            {
                "run_id": h.run_id,
                "session_id": h.session_id,
                "agent_id": h.agent_id,
                "parent_run_id": h.parent_run_id,
                "root_session_id": h.root_session_id,
                "state": "running",
            }
            for h in self._active_handles.values()
            if not root_session_id
            or h.root_session_id == root_session_id
            or h.parent_session_id == root_session_id
        ]

    async def send_message(
        self,
        *,
        run_id: str,
        message: str,
        sender: str = "parent",
        mode: Literal["steer", "followup"] = "steer",
    ) -> bool:
        handle = self._active_handles.get(run_id)
        if handle is None:
            return False
        if mode == "followup":
            handle.inbox.post_followup(message, sender=sender)
        else:
            handle.inbox.post_steer(message, sender=sender)
        return True

    async def interrupt(self, *, run_id: str, reason: str = "") -> bool:
        effective_reason = reason or "cancelled"
        if effective_reason in {
            "heartbeat_expired",
            "process_restart",
            "manual_reclaim",
            "ownership_revoked",
        }:
            self.revoke_ownership(run_id, reason=effective_reason)
        handle = self._active_handles.get(run_id)
        if handle is None:
            sync_info = self._active_sync_runs.get(run_id)
            if sync_info is not None:
                sig = sync_info.get("cancel_signal")
                if isinstance(sig, CancelSignal):
                    sig.cancel(reason=effective_reason)
                    return True
            return False
        handle.interrupt(effective_reason)
        return True

    async def run_subagent(
        self,
        *,
        agent_id: str,
        task: str,
        scope: WorkspaceScope,
        parent_run_id: str | None = None,
        depth: int = 1,
        context: dict | None = None,
    ) -> AgentRunResult:
        """RuntimePort entrypoint (sync-await facade sharing the exact spawn lifecycle)."""
        ctx = context if context is not None else {}
        session_id = str(ctx.get("session_id") or "")
        resume_rid = str(ctx.get("resume_run_id") or "").strip()
        overlay = ctx.get("overlay")
        if not isinstance(overlay, InvocationOverlay):
            overlay = InvocationOverlay(
                extra_skills=tuple(ctx.get("extra_skills") or ()),
                extra_mcp_slugs=tuple(ctx.get("extra_mcp_slugs") or ()),
                approval_policy_override=ctx.get("approval_policy_override"),
                max_iterations_override=ctx.get("max_iterations_override"),
                timeout_seconds_override=ctx.get("timeout_seconds_override"),
                extra_rules=tuple(ctx.get("extra_rules") or ()),
                extra_ports=dict(ctx.get("extra_ports") or {}),
            )
        req = SpawnRequest(
            agent_id=agent_id,
            task=task,
            user_id=str(ctx.get("user_id") or ""),
            username=str(ctx.get("username") or ""),
            parent_session_id=session_id or None,
            workspace_scope=scope,
            language=str(ctx.get("language") or "zh-CN"),
            project_id=str(ctx["project_id"]) if ctx.get("project_id") else None,
            parent_run_id=parent_run_id,
            depth=depth,
            context_mode="resume" if resume_rid else "fresh",
            resume_run_id=resume_rid or None,
            persistent_session_id=(
                str(ctx["persistent_session_id"]) if ctx.get("persistent_session_id") else None
            ),
            overlay=overlay,
            orchestration_config=ctx.get("orchestration_config"),
            caller_role_kind=(
                str(ctx["caller_role_kind"]) if ctx.get("caller_role_kind") else None
            ),
        )
        prep = await self._prepare_delegation(
            req,
            ctx_ports=dict(ctx.get("_ports") or {}),
            base_context=ctx,
        )
        if context is not None:
            context["subagent_run_id"] = prep.run_id

        local_owner, db_ownership, ownership_verifier = await self._claim_child_ownership(prep)
        lifecycle: dict[str, bool] = {
            "started": False,
            "finalizing": False,
            "finalized": False,
        }
        self._active_sync_runs[prep.run_id] = {
            "run_id": prep.run_id,
            "session_id": prep.session_id,
            "agent_id": prep.agent_id,
            "agent_name": prep.agent_name or prep.agent_id,
            "parent_run_id": parent_run_id,
            "parent_session_id": session_id or None,
            "root_session_id": prep.root_session_id,
            "cancel_signal": prep.local_signal,
        }
        try:
            delegate_result = await self._run_prepared_delegation(
                prep,
                lifecycle=lifecycle,
                local_owner=local_owner,
                execution_ownership=db_ownership,
                ownership_verifier=ownership_verifier,
                caller_context=context,
            )
        finally:
            self._active_sync_runs.pop(prep.run_id, None)
            self._release_child_ownership(local_owner)

        run_state = _DELEGATE_STATUS_TO_RUN_STATE[delegate_result.status]
        run = Run(
            run_id=prep.run_id,
            spec=prep.spec,
            state=run_state,
            output=delegate_result.summary,
            error=delegate_result.error or "",
        )
        if context is not None:
            context["_delegate_result"] = delegate_result
        return AgentRunResult(run=run, output=delegate_result.summary)

    async def _execute_run(
        self,
        *,
        run_id: str,
        session_id: str,
        agent_name: str,
        spec: RunSpec,
        request: SpawnRequest,
        runner_context: dict[str, Any],
        inbox: InMemoryRunInbox,
        execution_ownership: ExecutionOwnership | None = None,
        ownership_verifier: OwnershipVerifier | None = None,
        caller_context: dict[str, Any] | None = None,
        lifecycle: dict[str, bool] | None = None,
    ) -> DelegateResult:
        callback = runner_context.get("on_agent_message")
        end_event: dict[str, Any] = {
            "action": "end",
            "run_id": run_id,
            "session_id": session_id,
            "agent_id": request.agent_id,
            "agent_name": agent_name,
            "parent_run_id": request.parent_run_id,
        }
        if self._lifecycle is not None and callable(callback):

            async def forward(event: dict[str, Any]) -> None:
                # Runner 也可独立使用。受托运行时仅暂存本轮结束事件，子树消息照常透传。
                if event.get("action") == "end" and event.get("run_id") == run_id:
                    end_event.update(event)
                    return
                await callback(event)

            runner_context["on_agent_message"] = forward

        async def commit(result: DelegateResult) -> DelegateResult:
            if lifecycle is not None:
                lifecycle["finalizing"] = True
            if self._lifecycle is None:
                return result
            return await self._finish_delegate(result, callback, end_event)

        try:
            if hasattr(self._runner, "run_execution"):
                run_exec = self._runner.run_execution
                run_kwargs: dict[str, Any] = {
                    "spec": spec,
                    "context": runner_context,
                    "spawn_request": request,
                    "inbox": inbox,
                }
                sig = inspect.signature(run_exec)
                if "execution_ownership" in sig.parameters:
                    run_kwargs["execution_ownership"] = execution_ownership
                if "ownership_verifier" in sig.parameters:
                    run_kwargs["ownership_verifier"] = ownership_verifier
                result = await run_exec(**run_kwargs)
            else:
                output = await self._runner(spec, runner_context)
                result = DelegateResult(
                    run_id=run_id,
                    session_id=session_id,
                    agent_id=request.agent_id,
                    agent_name=agent_name,
                    status="succeeded",
                    summary=output,
                )
        except ExecutionOwnershipLostError as exc:
            if caller_context is not None:
                caller_context["subagent_run_id"] = run_id
            return await commit(
                DelegateResult(
                    run_id=run_id,
                    session_id=session_id,
                    agent_id=request.agent_id,
                    agent_name=agent_name,
                    status="interrupted",
                    summary="",
                    error=exc.reason or "ownership_lost",
                )
            )
        except asyncio.CancelledError:
            partial = str(runner_context.get("_cancelled_partial") or "").strip()
            cancel_reason = str(runner_context.get("_cancel_reason") or "").strip()
            if not cancel_reason:
                sig = runner_context.get("cancel_signal")
                if isinstance(sig, CancelSignal):
                    cancel_reason = sig.reason
            if caller_context is not None:
                caller_context["_cancelled_partial"] = partial
                caller_context["subagent_run_id"] = run_id
            is_restart = cancel_reason == "process_restart"
            terminal_state = AgentRunState.INTERRUPTED if is_restart else AgentRunState.CANCELLED
            result = await asyncio.shield(
                commit(
                    DelegateResult(
                        run_id=run_id,
                        session_id=session_id,
                        agent_id=request.agent_id,
                        agent_name=agent_name,
                        status="interrupted" if is_restart else "cancelled",
                        summary=partial,
                        error="process_restart" if is_restart else "cancelled",
                    )
                )
            )
            if result.status != terminal_state.value:
                return result
            raise
        except Exception as exc:
            if caller_context is not None:
                caller_context["subagent_run_id"] = run_id
                caller_context["_failed_error"] = str(exc)
            result = await commit(
                DelegateResult(
                    run_id=run_id,
                    session_id=session_id,
                    agent_id=request.agent_id,
                    agent_name=agent_name,
                    status="timed_out" if isinstance(exc, TimeoutError) else "failed",
                    summary="",
                    error=str(exc)[:240],
                )
            )
            if (
                result.status not in {"failed", "timed_out"}
                or result.error == "runtime_unavailable"
            ):
                return result
            raise
        return await commit(result)

    async def _finish_delegate(
        self, result: DelegateResult, callback: Any, event: dict[str, Any]
    ) -> DelegateResult:
        assert self._lifecycle is not None
        state = _DELEGATE_STATUS_TO_RUN_STATE[result.status]
        reason = result.error or ("" if state is AgentRunState.DONE else result.status)
        final = await self._lifecycle.finalize(
            event["run_id"],
            state=state,
            outcome_reason=reason[:240],
        )
        if not final.transitioned:
            # 迟到的执行结果（包括摘要、文件和指标）不能成为已回收任务的输出。
            reason = final.run.outcome_reason if final.run is not None else "runtime_unavailable"
            result = DelegateResult(
                run_id=event["run_id"],
                session_id=event["session_id"],
                agent_id=event["agent_id"],
                agent_name=event["agent_name"],
                status="succeeded" if final.state is AgentRunState.DONE else final.state.value,
                summary="",
                error=reason or None,
            )
            event.pop("output", None)
        if callable(callback):
            try:
                await callback({**event, "status": result.status})
            except Exception:
                logger.exception("agent_manager.end_event_failed run_id=%s", result.run_id)
        return result

    async def _resolve_profile(self, agent_id: str, *, user_id: str | None) -> Any:
        if self._catalog is not None:
            found = await self._catalog.resolve(agent_id, user_id=user_id, allow_inactive=True)
            if found is not None:
                return found
        return await self._registry.resolve_agent_async(
            agent_id, user_id=user_id, allow_inactive=True
        )

    async def _record_db_run_start(
        self,
        *,
        run_id: str,
        session_id: str,
        request: SpawnRequest,
        occupancy_id: str = "",
        generation: int = 0,
    ) -> AgentRun | None:
        if self._lifecycle is None:
            return None
        if not request.user_id:
            raise RunStartError("a persisted delegation requires a user")
        if self._session_ensurer is not None:
            try:
                await self._session_ensurer(session_id, request)
            except AuthError:
                raise
            except Exception as exc:
                raise RunStartError(str(exc)) from exc
        return await self._lifecycle.start(
            run_id=run_id,
            session_id=session_id,
            user_id=request.user_id,
            project_id=request.project_id,
            instance_id=self._instance_id,
            trigger_source="delegate",
            kind="subagent",
            agent_id=request.agent_id,
            parent_run_id=request.parent_run_id,
            parent_session_id=request.parent_session_id,
            occupancy_id=occupancy_id,
            generation=generation,
        )

    async def _finalize_cancelled_before_start(
        self,
        *,
        run_id: str,
        session_id: str,
        agent_id: str,
        agent_name: str,
        parent_run_id: str | None,
        callback: Any,
    ) -> None:
        """Close DB state and notify UI when a queued sub-agent is cancelled before starting."""
        event = {
            "action": "end",
            "run_id": run_id,
            "agent_id": agent_id,
            "agent_name": agent_name,
            "session_id": session_id,
            "parent_run_id": parent_run_id,
            "status": "cancelled",
        }
        if self._lifecycle is not None:
            result = DelegateResult(
                run_id=run_id,
                session_id=session_id,
                agent_id=agent_id,
                agent_name=agent_name,
                status="cancelled",
                summary="",
                error="cancelled_before_start",
            )
            await asyncio.shield(self._finish_delegate(result, callback, event))
        elif callable(callback):
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.shield(callback(event))

    async def _default_runner(self, spec: RunSpec, context: dict) -> str:
        del context
        return f"[{spec.agent_id}] {spec.input}"
