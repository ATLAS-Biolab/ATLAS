"""Authoritative turn terminal adjudication and post-commit projection.

Separates two distinct responsibilities that previously lived inside
``TurnExecutor._handle_query_body``:

1. **Decision** (:func:`classify_turn_exception`, :func:`adjudicate_turn_outcome`):
   Maps execution outcomes and ``RunLifecycle.finalize()`` CAS results into a
   single immutable :class:`TurnDecision`. After this point, no caller may
   re-derive or overwrite the terminal state.
2. **Post-commit projection** (:class:`TurnOutcomeProjector`):
   Consumes a :class:`TurnDecision` and runs best-effort side effects
   (user-topic run state, Prometheus metrics, activity-seen, dream hook,
   permission queue flush, revoked member disk reap, quota dirty flags,
   occupancy settlement, session-topic terminal event, idle notifier cleanup,
   and session title refresh). Every step is isolated via :func:`_post_commit`
   so a projection error can never alter the committed outcome, and one-shot
   side effects execute only when ``decision.transitioned`` is True.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from core.auth.permissions import TurnAuthRevokedError
from core.filesystem.quota import StorageQuotaService, WorkspaceWriteMarker
from core.llm.errors import (
    LlmApiError,
    ModelInputModalityUnsupportedError,
    NoModelAvailableError,
    VisionAnalysisFailedError,
    VisionModelUnavailableError,
)
from core.llm.personal import ModelAccessError
from core.messages.ownership import ExecutionOwnershipLostError
from core.messages.run_errors import classify_run_error
from core.monitoring import get_logger, observe_query_finished
from core.runtime.active import ActiveQueryRegistry
from core.runtime.activity_seen import publish_activity_seen
from core.runtime.bus import user_topic
from core.runtime.events import StreamPublisher
from core.runtime.permissions import PermissionBroker
from core.runtime.runs import (
    AgentRun,
    AgentRunRepository,
    AgentRunState,
    RunFinalization,
    RunStartError,
)
from core.runtime.stream_sink import resolved_model_payload
from core.session.ids import ChatSessionId
from core.session.repository import SessionRepository
from core.session.seen import finished_run_seen
from core.tools.base import CancelSignal
from core.tools.paths import WorkspaceScope, session_scope, user_scope

logger = get_logger(__name__)


@contextlib.contextmanager
def _post_commit(operation: str, run_id: str) -> Iterator[None]:
    """Projection failures must never become a second execution outcome."""
    try:
        yield
    except Exception:
        logger.exception("runtime.post_commit_failed", operation=operation, run_id=run_id)


@dataclass(frozen=True)
class TurnDecision:
    """Single authoritative terminal adjudication for one turn execution."""

    run_id: str
    run: AgentRun | None
    state: AgentRunState
    outcome_reason: str
    transitioned: bool
    persisted: bool
    terminal_error: dict[str, Any] | None = None


def _multimodal_error_code(exc: Exception) -> str:
    if isinstance(exc, VisionAnalysisFailedError):
        return exc.error_code
    return getattr(exc, "code", "query_failed")


def _has_http_status_response(exc: Exception) -> bool:
    resp = getattr(exc, "response", None)
    return resp is not None and isinstance(getattr(resp, "status_code", None), int)


def _llm_error_payload(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, LlmApiError):
        return {
            "code": "llm_api_error",
            "message": str(exc),
            "details": {"status_code": exc.status_code, "body": exc.body[:2000]},
        }
    if _has_http_status_response(exc):
        resp = getattr(exc, "response", None)
        body = str(getattr(resp, "text", "") or "")
        code = getattr(resp, "status_code", "?")
        return {
            "code": "llm_http_error",
            "message": f"LLM HTTP {code}: {body[:500]}",
        }
    return {"code": "llm_error", "message": str(exc)}


def classify_turn_exception(
    exc: BaseException,
    *,
    cancel_signal: CancelSignal | None,
    persisted_run_error: bool,
) -> tuple[AgentRunState, str, dict[str, Any] | None]:
    """Map an uncaught turn exception to ``(state, outcome_reason, terminal_error)``."""
    if isinstance(exc, ExecutionOwnershipLostError):
        return AgentRunState.INTERRUPTED, exc.reason or "ownership_lost", None
    if isinstance(exc, asyncio.CancelledError):
        if cancel_signal is not None and cancel_signal.reason == "process_restart":
            return AgentRunState.INTERRUPTED, "process_restart", None
        return AgentRunState.CANCELLED, "", None
    if isinstance(exc, TurnAuthRevokedError):
        code = (
            "project_access_revoked"
            if exc.reason == "project_access_revoked"
            else "account_disabled"
        )
        err = (
            None
            if persisted_run_error
            else {"code": code, "message": str(exc), "details": {"reason": exc.reason}}
        )
        return AgentRunState.FAILED, code, err
    if isinstance(exc, RunStartError):
        err = (
            None
            if persisted_run_error
            else {"code": "runtime_unavailable", "message": str(exc) or "failed to start run"}
        )
        return AgentRunState.FAILED, "runtime_unavailable", err
    if isinstance(exc, ModelAccessError):
        err = None if persisted_run_error else {"code": exc.code, "message": str(exc)}
        return AgentRunState.FAILED, exc.code, err
    if isinstance(exc, NoModelAvailableError):
        code = str(exc.code or "no_model_available")
        err = None if persisted_run_error else {"code": code, "message": str(exc)}
        return AgentRunState.FAILED, code, err
    if isinstance(exc, LlmApiError):
        err = None if persisted_run_error else _llm_error_payload(exc)
        return AgentRunState.FAILED, type(exc).__name__, err
    if isinstance(
        exc,
        (
            ModelInputModalityUnsupportedError,
            VisionModelUnavailableError,
            VisionAnalysisFailedError,
        ),
    ):
        err = (
            None
            if persisted_run_error
            else {"code": _multimodal_error_code(exc), "message": str(exc)}
        )
        return AgentRunState.FAILED, type(exc).__name__, err
    assert isinstance(exc, Exception)
    if _has_http_status_response(exc):
        err = None if persisted_run_error else _llm_error_payload(exc)
        return AgentRunState.FAILED, type(exc).__name__, err
    err_info = classify_run_error(exc)
    reason = err_info.code if err_info.code != "query_failed" else type(exc).__name__
    err = None if persisted_run_error else {"code": err_info.code, "message": err_info.summary}
    return AgentRunState.FAILED, reason, err


async def adjudicate_turn_outcome(
    *,
    run: AgentRun | None,
    correlation_id: str,
    provisional_state: AgentRunState,
    outcome_reason: str,
    terminal_error: dict[str, Any] | None,
    cancel_signal: CancelSignal | None,
    finish_run: Callable[[AgentRun, AgentRunState, str], Awaitable[RunFinalization]],
) -> TurnDecision:
    """Commit the turn's terminal state once and return the immutable :class:`TurnDecision`."""
    state = provisional_state
    reason = outcome_reason
    error = terminal_error
    if state is AgentRunState.DONE and cancel_signal is not None and cancel_signal.cancelled:
        if cancel_signal.reason == "process_restart":
            state = AgentRunState.INTERRUPTED
            reason = "process_restart"
        else:
            state = AgentRunState.CANCELLED

    finalization = RunFinalization(run=run, state=state, transitioned=True, persisted=False)
    if run is not None:
        finalization = await finish_run(run, state, reason)
        if not finalization.persisted:
            error = {
                "code": "runtime_unavailable",
                "message": "could not confirm run outcome",
            }
        elif not finalization.transitioned:
            error = None
        state = finalization.state

    return TurnDecision(
        run_id=run.run_id if run is not None else correlation_id,
        run=finalization.run or run,
        state=state,
        outcome_reason=reason,
        transitioned=finalization.transitioned,
        persisted=finalization.persisted,
        terminal_error=error,
    )


class TurnOutcomeProjector:
    """Post-commit projection collaborator consuming :class:`TurnDecision` read-only."""

    def __init__(
        self,
        *,
        sessions: SessionRepository,
        publisher: StreamPublisher,
        permission_bridge: PermissionBroker,
        active_queries: ActiveQueryRegistry | None = None,
        agent_runs: AgentRunRepository | None = None,
        fanout: Any | None = None,
        storage_quota: StorageQuotaService | None = None,
        member_reaper: Callable[[WorkspaceScope], Awaitable[bool]] | None = None,
        dream_activity_hook: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._sessions = sessions
        self._publisher = publisher
        self._permission_bridge = permission_bridge
        self._active_queries = active_queries
        self._agent_runs = agent_runs
        self._fanout = fanout
        self._storage_quota = storage_quota
        self._member_reaper = member_reaper
        self._dream_activity_hook = dream_activity_hook

    def set_member_reaper(self, reaper: Callable[[WorkspaceScope], Awaitable[bool]] | None) -> None:
        self._member_reaper = reaper

    def set_dream_activity_hook(self, hook: Callable[[str], Awaitable[None]] | None) -> None:
        self._dream_activity_hook = hook

    async def publish_runtime_state(
        self,
        run: AgentRun | None,
        *,
        state: AgentRunState,
        phase: str | None = None,
    ) -> None:
        """Broadcast user-scoped ``run.state`` across all sessions open for ``run.user_id``."""
        if run is None or self._fanout is None or not run.user_id:
            return
        envelope = self._publisher.run_state(
            session_id=run.session_id,
            run_id=run.run_id,
            state=state.value,
            project_id=run.project_id,
            phase=phase,
            started_at=run.started_at.isoformat(),
            ended_at=None
            if state is AgentRunState.RUNNING
            else (run.ended_at or datetime.now(UTC)).isoformat(),
        )
        with contextlib.suppress(Exception):
            await self._fanout.publish(user_topic(run.user_id), envelope.model_dump(mode="json"))

    async def publish_turn_replaced(
        self,
        plan: Any,
        *,
        send: Any,
        chat_id: ChatSessionId,
    ) -> None:
        """Emit the canonical ``turn.replaced`` event after an atomic replacement commits."""
        from core.orchestration.turn_replace import user_message_payload

        await send(
            self._publisher.turn_replaced(
                session_id=str(chat_id),
                message_id=plan.new_message_id,
                replaces_message_id=plan.replaces_message_id,
                user_message=user_message_payload(plan, str(chat_id)),
                removed_message_ids=plan.removed_message_ids,
                cancelled_jobs=[
                    {"job_id": item.job_id, "kind": item.kind} for item in plan.cancelled_jobs
                ],
                cancel_failures=[
                    {"job_id": item.job_id, "kind": item.kind, "message": item.message}
                    for item in plan.cancel_failures
                ],
            )
        )

    async def note_seen_if_open(self, run: AgentRun) -> None:
        """Mark a finished run as seen immediately when the session has a live subscriber."""
        if (
            self._agent_runs is None
            or self._fanout is None
            or not run.user_id
            or not self._fanout.has_local(run.session_id)
        ):
            return
        run_id, changed = await finished_run_seen(self._sessions, self._agent_runs, run.session_id)
        if not changed or not run_id:
            return
        await publish_activity_seen(
            self._fanout,
            user_id=run.user_id,
            session_id=run.session_id,
            run_id=run_id,
            publisher=self._publisher,
        )

    async def reap_revoked_member_disk(self, user_context: dict[str, Any]) -> bool:
        scope = user_context.get("workspace_scope")
        if self._member_reaper is None or not isinstance(scope, WorkspaceScope):
            return False
        try:
            return await self._member_reaper(scope)
        except Exception as exc:  # noqa: BLE001
            logger.warning("query.member_disk_reap_failed", scope=scope.id, error=str(exc))
            return False

    async def flush_outbound(self, send: Any, *, chat_id: str | None = None) -> None:
        while True:
            outbound = self._permission_bridge.pop_outbound(chat_id)
            if outbound is None:
                break
            await send(outbound)
        while True:
            timeout = self._permission_bridge.pop_timeout(chat_id)
            if timeout is None:
                break
            await send(timeout)

    def cleanup_idle_notifiers(self, chat_key: str) -> None:
        """Drop bridge notifiers once a detached background turn finishes with no open socket."""
        if self._fanout is None or self._fanout.has_local(chat_key):
            return
        if self._active_queries is not None and self._active_queries.is_running(chat_key):
            return
        if self._permission_bridge is not None:
            self._permission_bridge.set_outbound_notify(None, chat_id=chat_key)

    async def project(
        self,
        decision: TurnDecision,
        *,
        chat_id: ChatSessionId,
        user_id: str,
        user_context: dict[str, Any],
        workspace_writes: WorkspaceWriteMarker,
        query_session: Any,
        send: Any,
        settle: Callable[[], Awaitable[None]],
        initial_resolved_payload: dict[str, Any] | None = None,
        on_turn_published: Callable[[TurnDecision], Awaitable[None]] | None = None,
        on_title_refresh: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        """Project an already-adjudicated :class:`TurnDecision` without mutating it."""
        terminal_id = decision.run_id
        outcome = decision.state
        if decision.run is not None:
            with _post_commit("user_state", terminal_id):
                await self.publish_runtime_state(decision.run, state=outcome)
            if decision.transitioned:
                with _post_commit("metrics", terminal_id):
                    observe_query_finished(
                        outcome=outcome.value,
                        duration=decision.run.elapsed_seconds(),
                    )
                with _post_commit("seen", terminal_id):
                    await self.note_seen_if_open(decision.run)
        if (
            outcome is AgentRunState.DONE
            and decision.transitioned
            and self._dream_activity_hook is not None
        ):
            with _post_commit("dream", terminal_id):
                await self._dream_activity_hook(user_id)
        if decision.transitioned:
            with _post_commit("flush", terminal_id):
                await self.flush_outbound(send, chat_id=str(chat_id))
        with _post_commit("member_disk", terminal_id):
            await self.reap_revoked_member_disk(user_context)
        if self._storage_quota is not None and workspace_writes.written:
            with _post_commit("workspace_quota", terminal_id):
                await self._storage_quota.mark_dirty(
                    user_context.get("workspace_scope") or session_scope(user_id, str(chat_id))
                )
        if self._storage_quota is not None and workspace_writes.personal:
            with _post_commit("personal_quota", terminal_id):
                await self._storage_quota.mark_dirty(user_scope(user_id))
        resolved_payload = initial_resolved_payload
        with _post_commit("model", terminal_id):
            resolved_payload = resolved_model_payload(query_session.last_resolved_model)
        with _post_commit("settle", terminal_id):
            await settle()
        with _post_commit("session_state", terminal_id):
            await send(
                self._publisher.run_state(
                    session_id=str(chat_id),
                    run_id=terminal_id,
                    state=outcome.value,
                    resolved_model=resolved_payload,
                    error=decision.terminal_error,
                )
            )
        with _post_commit("notifiers", terminal_id):
            self.cleanup_idle_notifiers(str(chat_id))
        if on_turn_published is not None:
            with _post_commit("turn_published", terminal_id):
                await on_turn_published(decision)
        if (
            on_title_refresh is not None
            and decision.transitioned
            and decision.outcome_reason
            not in {"account_disabled", "project_access_revoked", "runtime_unavailable"}
        ):
            try:
                await on_title_refresh()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "query.session_title_update_failed",
                    chat_id=str(chat_id),
                    error=str(exc),
                )


__all__ = [
    "TurnDecision",
    "TurnOutcomeProjector",
    "adjudicate_turn_outcome",
    "classify_turn_exception",
]
