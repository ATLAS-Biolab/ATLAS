"""Headless multi-client SessionRuntime kernel (RT-3.3).

Unifies turn submission, atomic turn replacement, cancellation, HITL permission
resolution, persistent session preferences, atomic snapshot hydration, and
EventStreamBus subscriptions behind one transport-agnostic Python facade.

Zero FastAPI / Starlette / HTTP / Cookie / CSRF / AuthSessionId dependencies.
Both the Web BFF (``SessionCommandService``) and future Desktop/local clients
(Tauri/Electron sidecar, headless runners) share this exact runtime kernel.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4
from weakref import WeakValueDictionary

from core.llm.settings import AUTO_SELECTION, LlmSettingsValidationError
from core.media.attachments import WorkspaceAttachment
from core.messages.db_store import DbMessageStore
from core.messages.history import HISTORY_PAGE_SIZE
from core.messages.models import UnifiedMessage, turn_generation
from core.orchestration.turn_replace import (
    DefaultTurnJobController,
    JobRef,
    ReplaceTurnError,
    TurnJobController,
    TurnReplacer,
    resolve_active_turn_jobs,
)
from core.runtime.active import ActiveQuery, ActiveQueryRegistry, SessionBusyError
from core.runtime.activity import session_has_pending_interactive_card
from core.runtime.actor import AccessGuard, ActorContext
from core.runtime.bus import EventStreamBus, EventSubscription, user_topic
from core.runtime.events import SUPPORTED_LANGUAGES, StreamEvent, StreamPublisher
from core.runtime.permissions import PermissionBroker
from core.runtime.preferences import (
    InvalidPreferenceError,
    SessionPreferenceCache,
    apply_thinking_preferences,
    project_session_preferences,
)
from core.runtime.queue import (
    MAX_QUEUED_MESSAGES_PER_SESSION,
    QueuedMessage,
    QueueError,
    SessionQueueRepository,
    validate_queued_composer_context,
)
from core.runtime.recovery import reclaim_interrupted_runs
from core.runtime.runs import AgentRunRepository, AgentRunState, new_agent_run_id
from core.runtime.turn_executor import TurnExecutor
from core.session.ids import as_chat_session_id
from core.session.models import ChatSession
from core.session.repository import SessionRepository
from core.tools.base import CancelSignal
from core.tools.paths import WorkspaceScope, member_scope, session_scope

if TYPE_CHECKING:
    from core.orchestration.query_session import QuerySession

_MAX_CACHED_QUERY_SESSIONS = 256
logger = logging.getLogger(__name__)


def _has_turn_payload(
    content: str,
    attachments: list[Any] | None,
    composer_context: dict[str, Any] | None,
) -> bool:
    if content.strip() or attachments:
        return True
    if not isinstance(composer_context, dict):
        return False
    return bool(composer_context.get("mentions") or composer_context.get("slash_command"))


@dataclass(frozen=True)
class ReplaceTurnPreview:
    """Read-only snapshot binding a replace confirmation to one concrete message & revision."""

    has_active_tasks: bool
    active_query: bool
    active_jobs: tuple[JobRef, ...] = ()
    target_message_id: str = ""
    history_revision: int | None = None
    turn_generation: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_message_id": self.target_message_id,
            "history_revision": self.history_revision,
            "turn_generation": self.turn_generation,
            "has_active_tasks": self.has_active_tasks,
            "active_query": self.active_query,
            "active_jobs": [
                {"job_id": item.job_id, "kind": item.kind} for item in self.active_jobs
            ],
        }


@dataclass(frozen=True)
class TurnHandle:
    """Handle returned by ``SessionRuntime.submit_turn`` / ``replace_turn``."""

    session_id: str
    message_id: str
    occupancy_id: str
    task: asyncio.Task[None]
    _cleanup_waiter: Callable[[], Awaitable[None]] | None = None

    async def wait(self) -> None:
        try:
            await self.task
        finally:
            if self._cleanup_waiter is not None:
                await self._cleanup_waiter()


class SessionRuntime:
    """Single headless runtime entry point shared across Web, Desktop, and background tasks."""

    def __init__(
        self,
        *,
        sessions: SessionRepository,
        turn_executor: TurnExecutor,
        active_queries: ActiveQueryRegistry,
        bus: EventStreamBus,
        permission_broker: PermissionBroker,
        create_query_session: Callable[..., QuerySession],
        storage_root: str,
        create_review_query_session: Callable[..., QuerySession] | None = None,
        agent_runs: AgentRunRepository | None = None,
        publisher: StreamPublisher | None = None,
        job_controller: TurnJobController | None = None,
        hpc_job_index: Any | None = None,
        hpc_client: Any | None = None,
        sandbox_runtime: Any | None = None,
        remote_compute: Any | None = None,
        resources: Any | None = None,
        resource_secrets: Any | None = None,
        job_supervisor: Any | None = None,
        queue_repo: SessionQueueRepository | None = None,
        user_context_factory: Callable[[str, str, str | None], Awaitable[dict[str, Any] | None]]
        | None = None,
        can_access_project: Callable[[str, str], Awaitable[bool]] | None = None,
        attachment_resolver: Callable[
            [list[dict[str, Any]], WorkspaceScope, str], Awaitable[list[WorkspaceAttachment]]
        ]
        | None = None,
        default_workspace_scope: WorkspaceScope | None = None,
    ) -> None:
        self._sessions = sessions
        self._turn_executor = turn_executor
        self._active = active_queries
        self._bus = bus
        self._permissions = permission_broker
        self._create_query_session = create_query_session
        self._create_review_query_session = create_review_query_session
        self._storage_root = str(storage_root)
        self._agent_runs = agent_runs
        self._publisher = publisher or StreamPublisher()
        if job_controller is not None:
            self._job_controller: TurnJobController | None = job_controller
        elif any(
            dep is not None
            for dep in (
                hpc_job_index,
                hpc_client,
                sandbox_runtime,
                remote_compute,
                resources,
                resource_secrets,
            )
        ):
            self._job_controller = DefaultTurnJobController(
                job_index=hpc_job_index,
                hpc_client=hpc_client,
                sandbox=sandbox_runtime,
                remote_compute=remote_compute,
                resources=resources,
                resource_secrets=resource_secrets,
            )
        else:
            self._job_controller = None
        self._job_supervisor = None
        if queue_repo is not None:
            self._queue: SessionQueueRepository | None = queue_repo
        elif isinstance(sessions, SessionRepository):
            self._queue = SessionQueueRepository(sessions._db, guard_session=sessions.guard_history)  # noqa: SLF001
        else:
            self._queue = None
        self._user_context_factory = user_context_factory
        self._can_access_project = can_access_project
        self._attachment_resolver = attachment_resolver
        self._default_workspace_scope = default_workspace_scope
        self._closing = False
        self._queue_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._send_now_active: set[str] = set()
        self._draining_sessions: set[str] = set()
        self._last_clean_done: OrderedDict[str, str] = OrderedDict()
        self._query_sessions: OrderedDict[str, QuerySession] = OrderedDict()
        self._pref_store = SessionPreferenceCache(sessions)
        self._tasks: set[asyncio.Task[Any]] = set()
        self._cleanup_tasks: set[asyncio.Task[Any]] = set()
        self._task_sessions: dict[asyncio.Task[Any], str] = {}
        if job_supervisor is not None:
            self.set_job_supervisor(job_supervisor)
        if hasattr(self._turn_executor, "set_preferences_sync_hook"):
            self._turn_executor.set_preferences_sync_hook(self.sync_cached_preferences)

    @property
    def bus(self) -> EventStreamBus:
        return self._bus

    @property
    def active_queries(self) -> ActiveQueryRegistry:
        return self._active

    @property
    def permission_broker(self) -> PermissionBroker:
        return self._permissions

    @property
    def cached_sessions(self) -> OrderedDict[str, QuerySession]:
        """In-memory QuerySession LRU cache (shared with transport adapters/tests)."""
        return self._query_sessions

    @property
    def cached_preferences_map(self) -> OrderedDict[str, dict[str, Any]]:
        """In-memory session preferences LRU cache (shared with transport adapters/tests)."""
        return self._pref_store.cache

    @property
    def active_tasks(self) -> tuple[asyncio.Task[Any], ...]:
        """Snapshot of currently tracked turn tasks."""
        return tuple(self._tasks)

    def begin_shutdown(self) -> None:
        """Stop auto-draining queued user messages immediately at the start of shutdown."""
        self._closing = True

    def set_job_supervisor(self, supervisor: Any | None) -> None:
        previous = self._job_supervisor
        if previous is not None and previous is not supervisor:
            old_turns = getattr(previous, "turns", None)
            if old_turns is not None and hasattr(old_turns, "set_after_turn_outcome"):
                old_turns.set_after_turn_outcome(None)
            if hasattr(previous, "set_defer_wake"):
                previous.set_defer_wake(None)
        self._job_supervisor = supervisor
        if supervisor is None:
            return
        turns = getattr(supervisor, "turns", None)
        if turns is not None and hasattr(turns, "set_after_turn_outcome"):
            turns.set_after_turn_outcome(
                lambda sid, state, cancelled, occ_id="": self._after_turn_finished(
                    sid, state=state, cancelled=cancelled, occupancy_id=occ_id or None
                )
            )
        if hasattr(supervisor, "set_defer_wake"):
            supervisor.set_defer_wake(
                lambda sid: sid in self._send_now_active or sid in self._draining_sessions
            )

    def subscribe(
        self,
        session_id: str,
        *,
        connection_id: str | None = None,
    ) -> EventSubscription:
        """Subscribe to the canonical session ``StreamEvent`` topic."""
        return self._bus.subscribe([str(session_id)], connection_id=connection_id)

    def subscribe_user(
        self,
        user_id: str,
        *,
        connection_id: str | None = None,
    ) -> EventSubscription:
        """Subscribe to cross-session user-level ``StreamEvent`` notifications."""
        return self._bus.subscribe([user_topic(user_id)], connection_id=connection_id)

    def sync_cached_preferences(self, session_id: str, prefs: dict[str, Any]) -> None:
        """Synchronize in-memory cache after an in-turn DB preference write (e.g. ``/model``)."""
        self._pref_store.sync(session_id, prefs)

    def pending_preferences(self, session_id: str) -> dict[str, Any] | None:
        """Return unpersisted pre-creation preferences to flush after ``get_or_create``."""
        return self._pref_store.pending(session_id)

    async def load_preferences(self, session_id: str, *, refresh: bool = False) -> dict[str, Any]:
        """Return cached session preferences, hydrating from DB on cache miss or refresh."""
        return await self._pref_store.load(session_id, refresh=refresh)

    def cached_preferences(self, session_id: str) -> dict[str, Any]:
        return self._pref_store.cached(session_id)

    async def set_language_preference(self, session_id: str, language: str) -> dict[str, Any]:
        return await self._pref_store.set_language(session_id, language)

    def get_or_attach_query_session(
        self,
        session_id: str,
        *,
        user_id: str,
        session_kind: str = "chat",
        review_mode: bool = False,
        storage_root: str | None = None,
    ) -> QuerySession:
        """Return the cached ``QuerySession`` for *session_id* or create & attach a fresh one."""
        key = str(session_id)
        existing = self._query_sessions.get(key)
        if existing is not None:
            self._query_sessions.move_to_end(key)
            return existing
        root = storage_root or self._storage_root
        if review_mode and self._create_review_query_session is not None:
            qs = self._create_review_query_session(storage_root=root, user_id=user_id)
        else:
            qs = self._create_query_session(
                storage_root=root,
                user_id=user_id,
                session_kind=session_kind,
            )
        cached_override = self._pref_store.cached(key).get("model_override")
        if isinstance(cached_override, str) and cached_override:
            qs.set_model_override(cached_override)
        self._query_sessions[key] = qs
        self._active.attach_session(key, qs)
        while len(self._query_sessions) > _MAX_CACHED_QUERY_SESSIONS:
            old_key, old_qs = self._query_sessions.popitem(last=False)
            if not self._active.is_running(old_key):
                self._active.detach_session(old_key, old_qs)
                self._pref_store.evict_if_clean(old_key)
        return qs

    async def _publish(self, topic: str, event: Any) -> None:
        payload = event.model_dump(mode="json") if hasattr(event, "model_dump") else event
        await self._bus.publish(topic, payload)

    @staticmethod
    async def _validate_model_choice(
        qs: QuerySession,
        *,
        selection: str,
        user_id: str,
        thinking_effort: str | None = None,
    ) -> None:
        try:
            await qs.validate_model_selection(selection, user_id, thinking_effort=thinking_effort)
        except LlmSettingsValidationError as exc:
            raise InvalidPreferenceError(str(exc), code="invalid_request") from exc

    async def update_preferences(
        self,
        *,
        actor: ActorContext,
        session_id: str,
        language: str | None = None,
        selection: str | None = None,
        thinking_enabled: bool | None = None,
        thinking_effort: str | None = None,
        session_kind: str = "chat",
        review_mode: bool = False,
    ) -> dict[str, Any]:
        """Update and durably persist session-scoped preferences."""
        key = str(session_id)
        prefs = await self.load_preferences(key, refresh=True)
        patch: dict[str, Any] = {}
        if language is not None:
            if language not in SUPPORTED_LANGUAGES:
                raise InvalidPreferenceError(
                    "invalid language",
                    code="invalid_language",
                    details={"supported": list(SUPPORTED_LANGUAGES)},
                )
            prefs["language"] = language
            patch["language"] = language
        normalized_selection: str | None = None
        if selection is not None:
            normalized_selection = selection.strip()
            if not normalized_selection:
                raise InvalidPreferenceError(
                    "model selection must not be empty", code="invalid_request"
                )
        normalized_effort: str | None = None
        if thinking_effort is not None:
            normalized_effort = thinking_effort.strip().lower()
            if not normalized_effort:
                raise InvalidPreferenceError(
                    "thinking_effort must not be empty", code="invalid_request"
                )
        target_selection = normalized_selection or str(prefs.get("model_override") or "").strip()
        qs_for_selection: QuerySession | None = None
        if normalized_selection is not None or (normalized_effort is not None and target_selection):
            qs_for_selection = self.get_or_attach_query_session(
                key, user_id=actor.user_id, session_kind=session_kind, review_mode=review_mode
            )
            await self._validate_model_choice(
                qs_for_selection,
                selection=target_selection or AUTO_SELECTION,
                user_id=actor.user_id,
                thinking_effort=normalized_effort,
            )
        if normalized_selection is not None:
            prefs["model_override"] = normalized_selection
            patch["model_override"] = normalized_selection
            if normalized_selection == AUTO_SELECTION or (
                thinking_enabled is None and normalized_effort is None
            ):
                existing_thinking = prefs.get("thinking_payload")
                if normalized_selection == AUTO_SELECTION or (
                    isinstance(existing_thinking, dict)
                    and existing_thinking.get("selection") != normalized_selection
                ):
                    prefs.pop("thinking_payload", None)
                    patch["thinking_payload"] = None
        if (
            thinking_enabled is not None or normalized_effort is not None
        ) and target_selection != AUTO_SELECTION:
            existing_thinking = prefs.get("thinking_payload")
            if target_selection:
                thinking_payload = (
                    dict(existing_thinking)
                    if isinstance(existing_thinking, dict)
                    and existing_thinking.get("selection") == target_selection
                    else {"selection": target_selection}
                )
            else:
                thinking_payload = (
                    dict(existing_thinking) if isinstance(existing_thinking, dict) else {}
                )
            if thinking_enabled is not None:
                thinking_payload["thinking_enabled"] = thinking_enabled
            if normalized_effort is not None:
                thinking_payload["thinking_effort"] = normalized_effort
            prefs["thinking_payload"] = thinking_payload
            patch["thinking_payload"] = thinking_payload
        if patch:
            final_prefs = await self._pref_store.persist_patch(key, prefs, patch)
        else:
            self._pref_store.put(key, prefs)
            final_prefs = dict(prefs)
        projected = project_session_preferences(final_prefs)
        if normalized_selection is not None and qs_for_selection is not None:
            qs_for_selection.set_model_override(normalized_selection)
        if (
            normalized_selection is not None
            or thinking_enabled is not None
            or normalized_effort is not None
        ):
            await self._publish(
                key,
                self._publisher.session_updated(
                    session_id=key,
                    selection=projected["selection"],
                    thinking_payload=projected["thinking_payload"],
                    route_reason="session_selection",
                ),
            )
        return projected

    async def cancel_pending_permissions(self, session_id: str) -> list[str]:
        """Synchronously cancel all pending permissions for *session_id* and broadcast resolved."""
        key = str(session_id)
        cancelled_ids = self._permissions.cancel_session_ids(key)
        await self._publish_permission_cancellations(key, cancelled_ids)
        return cancelled_ids

    async def _publish_permission_cancellations(self, key: str, cancelled_ids: list[str]) -> None:
        for req_id in cancelled_ids:
            await self._publish(
                key,
                self._publisher.permission_updated(
                    session_id=key,
                    status="resolved",
                    request_id=req_id,
                    decision=False,
                ),
            )

    async def cancel_turn(
        self,
        session_id: str,
        *,
        force: bool = False,
        reason: str = "",
        occupancy_id: str | None = None,
    ) -> bool:
        """Cancel any in-flight turn and pending permissions for *session_id*."""
        key = str(session_id)
        if occupancy_id is not None and not self._active.holds(key, occupancy_id):
            return False
        # task.cancel() 会同步取消其等待的审批 Future。先取出请求 ID，两个取消操作之间不让出执行权。
        cancelled_ids = self._permissions.cancel_session_ids(key)
        cancelled = self._active.cancel(key, force=force, reason=reason, occupancy_id=occupancy_id)
        await self._publish_permission_cancellations(key, cancelled_ids)
        return cancelled

    def _require_queue(self) -> SessionQueueRepository:
        if self._queue is None:
            raise QueueError("session queue is unavailable", code="queue_unavailable")
        return self._queue

    async def list_queued_messages(self, session_id: str) -> list[QueuedMessage]:
        if self._queue is None:
            return []
        return await self._queue.list_for_session(str(as_chat_session_id(session_id)))

    def _queue_lock(self, session_id: str) -> asyncio.Lock:
        lock = self._queue_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._queue_locks[session_id] = lock
        return lock

    @asynccontextmanager
    async def session_queue_guard(self, session_id: str):
        """Serialize queue mutations/drains against destructive session lifecycle ops."""
        key = str(as_chat_session_id(session_id))
        async with self._queue_lock(key):
            yield

    def _record_clean_done(self, session_id: str, occupancy_id: str | None) -> None:
        if not occupancy_id:
            return
        self._last_clean_done[session_id] = occupancy_id
        self._last_clean_done.move_to_end(session_id)
        while len(self._last_clean_done) > _MAX_CACHED_QUERY_SESSIONS:
            self._last_clean_done.popitem(last=False)

    async def _publish_queue_locked(self, session_id: str) -> list[dict[str, Any]]:
        items = [item.to_payload() for item in await self.list_queued_messages(session_id)]
        with suppress(Exception):
            await self._publish(
                session_id,
                self._publisher.session_updated(session_id=session_id, queued_messages=items),
            )
        return items

    async def _publish_queue(self, session_id: str) -> list[dict[str, Any]]:
        async with self._queue_lock(session_id):
            return await self._publish_queue_locked(session_id)

    async def _safe_requeue_front(self, item: QueuedMessage, *, preserve_seq: bool = False) -> None:
        if self._queue is None:
            return
        try:
            await self._queue.requeue_front(item, preserve_seq=preserve_seq)
        except Exception:  # noqa: BLE001 — e.g. session deleted mid-handoff
            logger.warning(
                "runtime.queue.requeue_failed session=%s item_id=%s",
                item.session_id,
                item.id,
                exc_info=True,
            )

    def _check_active_owner(
        self, active: ActiveQuery | None, *, user_id: str, project_id: str | None
    ) -> None:
        if active is None:
            return
        if (active.user_id and active.user_id != user_id) or (
            project_id is not None
            and active.project_id is not None
            and active.project_id != project_id
        ):
            raise QueueError("session not found", code="session_not_found")

    async def _ensure_owned_session(
        self, session_id: str, *, user_id: str, project_id: str | None
    ) -> None:
        existing = await self._sessions.find_by_id(session_id)
        if existing is None:
            if hasattr(self._sessions, "create_if_absent"):
                now = datetime.now(UTC)
                await self._sessions.create_if_absent(
                    ChatSession(
                        id=as_chat_session_id(session_id),
                        user_id=user_id,
                        project_id=project_id,
                        title="",
                        created_at=now,
                        updated_at=now,
                    )
                )
                existing = await self._sessions.find_by_id(session_id)
            else:
                existing = await self._sessions.get_or_create(
                    as_chat_session_id(session_id), user_id=user_id, project_id=project_id
                )
        if (
            existing is None
            or str(existing.user_id) != user_id
            or (project_id is not None and existing.project_id != project_id)
        ):
            raise QueueError("session not found", code="session_not_found")

    async def _resolve_queued_attachments(
        self,
        raw: tuple[dict[str, Any], ...],
        *,
        user_id: str,
        session_id: str,
        project_id: str | None,
    ) -> list[WorkspaceAttachment]:
        if not raw:
            return []
        if self._attachment_resolver is not None:
            scope = (
                member_scope(project_id, user_id)
                if project_id is not None
                else session_scope(user_id, session_id)
            )
            return await self._attachment_resolver([dict(item) for item in raw], scope, user_id)
        return [WorkspaceAttachment.model_validate(item) for item in raw]

    async def _after_turn_finished(
        self,
        session_id: str,
        *,
        state: AgentRunState,
        cancelled: bool,
        occupancy_id: str | None = None,
        review_source_session_id: str | None = None,
    ) -> None:
        clean_done = (
            not self._closing
            and state is AgentRunState.DONE
            and not cancelled
            and review_source_session_id is None
        )
        if clean_done:
            self._record_clean_done(session_id, occupancy_id)
        else:
            self._last_clean_done.pop(session_id, None)
        if session_id in self._send_now_active:
            # send_queued_message_now owns the handoff; do not drain or wake a job beneath it.
            return
        # 唯一铁律：只有正常完成、未被取消、非关机中、且无待答交互卡片，才自动出队下一条。
        if clean_done:
            self._draining_sessions.add(session_id)
            try:
                if await self._try_drain_next_queued(session_id):
                    return
            except Exception:  # noqa: BLE001 — never block job wake fallback
                logger.exception("runtime.queue.drain_failed session=%s", session_id)
            finally:
                self._draining_sessions.discard(session_id)
        if (
            self._job_supervisor is not None
            and not self._closing
            and session_id not in self._send_now_active
        ):
            await self._job_supervisor.on_query_finished(session_id)
            if review_source_session_id is not None:
                await self._job_supervisor.on_query_finished(review_source_session_id)

    async def _emit_queue_notice(
        self, session_id: str, *, code: str, message: str, level: str = "warning"
    ) -> None:
        with suppress(Exception):
            await self._publish(
                session_id,
                self._publisher.notice(
                    session_id=session_id, level=level, code=code, message=message
                ),
            )

    async def _try_drain_next_queued(self, session_id: str) -> bool:
        queue = self._queue
        if queue is None or self._closing or session_id in self._send_now_active:
            return False
        async with self._queue_lock(session_id):
            for _ in range(MAX_QUEUED_MESSAGES_PER_SESSION + 2):
                if (
                    self._closing
                    or session_id in self._send_now_active
                    or self._active.is_running(session_id)
                    or self._active.review_holder(session_id) is not None
                ):
                    return False
                head = await queue.peek_head(session_id)
                if head is None:
                    return False
                if await session_has_pending_interactive_card(self._sessions, session_id):
                    return False
                session = await self._sessions.find_by_id(session_id)
                if session is None or str(session.user_id) != head.user_id:
                    return False
                user_context: dict[str, Any] | None = None
                if self._user_context_factory is not None:
                    user_context = await self._user_context_factory(
                        head.user_id, session_id, session.project_id
                    )
                    if user_context is None:
                        await self._emit_queue_notice(
                            session_id,
                            code="queue_dispatch_blocked",
                            message="Queued message paused because the user is unavailable.",
                        )
                        return False
                if (
                    session.project_id is not None
                    and self._can_access_project is not None
                    and not await self._can_access_project(session.project_id, head.user_id)
                ):
                    await self._emit_queue_notice(
                        session_id,
                        code="forbidden",
                        message="Queued message paused because project write access was revoked.",
                    )
                    return False
                try:
                    attachments = await self._resolve_queued_attachments(
                        head.attachments,
                        user_id=head.user_id,
                        session_id=session_id,
                        project_id=session.project_id,
                    )
                except Exception as exc:  # noqa: BLE001 — keep item so user can inspect/delete it
                    await self._emit_queue_notice(
                        session_id,
                        code=str(getattr(exc, "code", "") or "attachment_not_found"),
                        message=str(exc) or "Queued attachment is no longer available.",
                        level="error",
                    )
                    return False
                if (
                    self._closing
                    or session_id in self._send_now_active
                    or self._active.is_running(session_id)
                    or self._active.review_holder(session_id) is not None
                    or await self._sessions.find_by_id(session_id) is None
                ):
                    return False
                popped = await queue.pop(session_id, head.id)
                if popped is None:
                    # Head was removed concurrently while validating; inspect the next item.
                    continue
                actor = ActorContext(
                    user_id=popped.user_id,
                    username=str((user_context or {}).get("username") or popped.user_id),
                    role=str((user_context or {}).get("role") or "user"),
                )
                try:
                    await self.submit_turn(
                        actor=actor,
                        session_id=session_id,
                        content=popped.content,
                        project_id=session.project_id,
                        workspace_scope=(
                            self._default_workspace_scope if session.project_id is None else None
                        ),
                        message_id=popped.id,
                        composer_context=popped.composer_context,
                        attachments=attachments,
                        input_origin=popped.input_origin or "composer",
                        language=popped.language,
                        session_kind=session.kind,
                        storage_root=self._storage_root,
                        user_context_override=user_context,
                    )
                except SessionBusyError:
                    await self._safe_requeue_front(popped, preserve_seq=True)
                    await self._publish_queue_locked(session_id)
                    return False
                except Exception as exc:  # noqa: BLE001 — restore item so user input is never dropped
                    await self._safe_requeue_front(popped, preserve_seq=True)
                    await self._publish_queue_locked(session_id)
                    await self._emit_queue_notice(
                        session_id,
                        code=str(getattr(exc, "code", "") or "query_failed"),
                        message=str(exc) or "Failed to send queued message.",
                        level="error",
                    )
                    return False
                self._last_clean_done.pop(session_id, None)
                await self._publish_queue_locked(session_id)
                return True
        return False

    async def enqueue_or_dispatch(
        self,
        *,
        actor: ActorContext,
        session_id: str,
        content: str,
        project_id: str | None = None,
        message_id: str | None = None,
        composer_context: dict[str, Any] | None = None,
        attachments: list[WorkspaceAttachment] | None = None,
        input_origin: str | None = None,
        language: str | None = None,
        selection: str | None = None,
        thinking_enabled: bool | None = None,
        thinking_effort: str | None = None,
        session_kind: str = "chat",
        storage_root: str | None = None,
        user_context_override: dict[str, Any] | None = None,
        before_run: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
        max_items: int = MAX_QUEUED_MESSAGES_PER_SESSION,
    ) -> tuple[str, TurnHandle | QueuedMessage]:
        """Enqueue a follow-up while busy, or dispatch straight away if idle and queue is empty."""
        queue = self._require_queue()
        key = str(as_chat_session_id(session_id))
        if self._active.review_holder(key) is not None:
            raise SessionBusyError("review in progress", code="review_in_progress")
        normalized_ctx = validate_queued_composer_context(composer_context)
        if not _has_turn_payload(content, attachments, normalized_ctx):
            raise QueueError("message content cannot be empty", code="invalid_request")
        active_before = self._active.get(key)
        self._check_active_owner(active_before, user_id=actor.user_id, project_id=project_id)
        resolved = list(attachments or [])
        if (
            active_before is None
            and key not in self._send_now_active
            and key not in self._draining_sessions
            and await queue.count_for_session(key) == 0
            and not await session_has_pending_interactive_card(self._sessions, key)
        ):
            try:
                handle = await self.submit_turn(
                    actor=actor,
                    session_id=key,
                    content=content,
                    project_id=project_id,
                    workspace_scope=(self._default_workspace_scope if project_id is None else None),
                    message_id=message_id,
                    composer_context=normalized_ctx,
                    attachments=resolved,
                    input_origin=input_origin,
                    language=language,
                    selection=selection,
                    thinking_enabled=thinking_enabled,
                    thinking_effort=thinking_effort,
                    session_kind=session_kind,
                    storage_root=storage_root,
                    user_context_override=user_context_override,
                    before_run=before_run,
                )
                return "dispatched", handle
            except SessionBusyError as exc:
                if exc.code == "review_in_progress":
                    raise
                active_before = self._active.get(key)
        async with self._queue_lock(key):
            if self._active.review_holder(key) is not None:
                raise SessionBusyError("review in progress", code="review_in_progress")
            active_now = self._active.get(key)
            self._check_active_owner(active_now, user_id=actor.user_id, project_id=project_id)
            if active_before is None and active_now is not None:
                active_before = active_now
            await self._ensure_owned_session(key, user_id=actor.user_id, project_id=project_id)
            item = await queue.enqueue(
                session_id=key,
                user_id=actor.user_id,
                content=content,
                attachments=[att.to_payload() for att in resolved],
                composer_context=normalized_ctx,
                language=language if language in SUPPORTED_LANGUAGES else None,
                input_origin=input_origin,
                item_id=message_id,
                max_items=max_items,
            )
            await self._publish_queue_locked(key)
        # Close lost-wakeup window if Turn 1 finished DONE between our busy check and INSERT.
        if (
            active_before is not None
            and not self._closing
            and not self._active.is_running(key)
            and self._last_clean_done.get(key) == active_before.occupancy_id
        ):
            self._draining_sessions.add(key)
            try:
                await self._try_drain_next_queued(key)
            finally:
                self._draining_sessions.discard(key)
        return "queued", item

    async def update_queued_message(
        self, session_id: str, item_id: str, *, content: str
    ) -> QueuedMessage:
        queue = self._require_queue()
        key = str(as_chat_session_id(session_id))
        trimmed = content.strip()
        if not trimmed:
            raise QueueError("message content cannot be empty", code="invalid_request")
        async with self._queue_lock(key):
            updated = await queue.update_content(key, item_id, content=trimmed)
            if updated is None:
                raise QueueError("queued message not found", code="queue_item_not_found")
            await self._publish_queue_locked(key)
        return updated

    async def delete_queued_message(self, session_id: str, item_id: str) -> None:
        queue = self._require_queue()
        key = str(as_chat_session_id(session_id))
        async with self._queue_lock(key):
            deleted = await queue.delete(key, item_id)
            if not deleted:
                raise QueueError("queued message not found", code="queue_item_not_found")
            await self._publish_queue_locked(key)

    async def send_queued_message_now(
        self,
        *,
        actor: ActorContext,
        session_id: str,
        item_id: str,
        project_id: str | None = None,
        session_kind: str = "chat",
        storage_root: str | None = None,
        user_context_override: dict[str, Any] | None = None,
        before_run: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> TurnHandle:
        """Pop one queued item, cancel any active turn, and launch it immediately."""
        queue = self._require_queue()
        key = str(as_chat_session_id(session_id))
        if self._active.review_holder(key) is not None:
            raise SessionBusyError("review in progress", code="review_in_progress")
        if key in self._send_now_active:
            raise SessionBusyError("queued send already in progress", code="session_busy")
        self._send_now_active.add(key)
        cancelled_prev = False
        launched = False
        try:
            # Resolve attachments before popping or cancelling so a missing file never
            # kills the active turn or reorders a non-head queued item.
            peeked = await queue.get(key, item_id)
            if peeked is None:
                raise QueueError("queued message not found", code="queue_item_not_found")
            attachments = await self._resolve_queued_attachments(
                peeked.attachments,
                user_id=actor.user_id,
                session_id=key,
                project_id=project_id,
            )
            async with self._queue_lock(key):
                if self._active.review_holder(key) is not None:
                    raise SessionBusyError("review in progress", code="review_in_progress")
                running_check = self._active.get(key)
                if running_check is not None and running_check.protect_from_task_cancel:
                    raise SessionBusyError("replace in progress", code="replace_in_progress")
                item = await queue.pop(key, item_id)
                if item is None:
                    raise QueueError("queued message not found", code="queue_item_not_found")
            try:
                if item.attachments != peeked.attachments:
                    attachments = await self._resolve_queued_attachments(
                        item.attachments,
                        user_id=actor.user_id,
                        session_id=key,
                        project_id=project_id,
                    )
                running = self._active.get(key)
                if running is not None:
                    if running.protect_from_task_cancel:
                        raise SessionBusyError("replace in progress", code="replace_in_progress")
                    cancelled_prev = True
                    await self.cancel_turn(
                        key, force=True, reason="queue_send_now", occupancy_id=running.occupancy_id
                    )
                    await self._active.wait_released(key, running.occupancy_id, timeout=5.0)
                if self._active.review_holder(key) is not None:
                    raise SessionBusyError("review in progress", code="review_in_progress")
                if await self._sessions.find_by_id(key) is None:
                    raise QueueError("session not found", code="session_not_found")

                async def _release_handoff(_claim: Any) -> None:
                    # Release handoff suppression strictly after the promoted turn holds occupancy
                    # and strictly before its task is spawned, so a fast promoted turn still drains.
                    self._send_now_active.discard(key)

                handle = await self.submit_turn(
                    actor=actor,
                    session_id=key,
                    content=item.content,
                    project_id=project_id,
                    workspace_scope=(self._default_workspace_scope if project_id is None else None),
                    message_id=item.id,
                    composer_context=item.composer_context,
                    attachments=attachments,
                    input_origin=item.input_origin or "composer",
                    language=item.language,
                    session_kind=session_kind,
                    storage_root=storage_root,
                    user_context_override=user_context_override,
                    before_launch=_release_handoff,
                    before_run=before_run,
                )
                launched = True
            except Exception:
                await self._safe_requeue_front(item, preserve_seq=True)
                await self._publish_queue(key)
                raise
            self._last_clean_done.pop(key, None)
            await self._publish_queue(key)
            return handle
        finally:
            self._send_now_active.discard(key)
            if (
                cancelled_prev
                and not launched
                and not self._closing
                and not self._active.is_running(key)
                and self._job_supervisor is not None
            ):
                with suppress(Exception):
                    await self._job_supervisor.on_query_finished(key)

    async def respond_permission(
        self,
        *,
        actor: ActorContext,
        session_id: str,
        request_id: str,
        decision: bool,
        remember: str | None = None,
    ) -> bool:
        return await self._turn_executor.handle_permission_response(
            {"request_id": request_id, "decision": decision, "remember": remember},
            user_id=actor.user_id,
            session_id=str(session_id),
        )

    async def build_snapshot(
        self,
        session_id: str,
        *,
        actor: ActorContext | None = None,
        limit: int = HISTORY_PAGE_SIZE,
        session_kind: str = "chat",
        review_mode: bool = False,
    ) -> tuple[StreamEvent, str | None]:
        """Build an atomic ``(stream.snapshot, topic_epoch)`` pair for hydration/reconnect."""
        key = str(session_id)
        chat_id = as_chat_session_id(key)
        epoch_before_db, seq_before_db = self._bus.topic_cursor(key)
        prefs = await self.load_preferences(key, refresh=True)
        if actor is not None:
            qs = self.get_or_attach_query_session(
                key, user_id=actor.user_id, session_kind=session_kind, review_mode=review_mode
            )
            override = prefs.get("model_override")
            if isinstance(override, str) and override:
                qs.set_model_override(override)
        history_page = await self._sessions.get_history_page(
            chat_id,
            limit=limit,
            for_display=True,
        )
        queued_payload = (
            [item.to_payload() for item in await self.list_queued_messages(key)]
            if self._queue is not None
            else None
        )
        return await self._turn_executor.build_snapshot_with_epoch(
            chat_id,
            messages=history_page.messages,
            page=history_page,
            seq_before_db=seq_before_db,
            epoch_before_db=epoch_before_db,
            preferences=prefs,
            queued_messages=queued_payload,
        )

    def _release_claim(
        self,
        session_id: str,
        claim: ActiveQuery,
        *,
        review_source_session_id: str | None = None,
    ) -> None:
        if review_source_session_id is not None and self._active.holds(
            session_id, claim.occupancy_id
        ):
            self._active.release_review(review_source_session_id, session_id)
        self._active.clear(session_id, occupancy_id=claim.occupancy_id)

    def _apply_session_preferences_to_context(
        self,
        ctx: dict[str, Any],
        *,
        session_id: str,
        prefs: dict[str, Any],
    ) -> dict[str, Any]:
        return self._pref_store.apply_to_context(ctx, session_id=session_id, prefs=prefs)

    def _build_turn_user_context(
        self,
        *,
        actor: ActorContext,
        session_id: str,
        project_id: str | None,
        workspace_scope: WorkspaceScope | None,
        prefs: dict[str, Any],
        ports: dict[str, Any] | None,
        review_mode: bool,
        user_context_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if user_context_override is not None:
            ctx = dict(user_context_override)
            return self._apply_session_preferences_to_context(
                ctx, session_id=session_id, prefs=prefs
            )
        scope = workspace_scope or (
            member_scope(project_id, actor.user_id)
            if project_id is not None
            else session_scope(actor.user_id, session_id)
        )
        ctx = actor.to_user_context(
            session_id=session_id,
            project_id=project_id,
            workspace_scope=scope,
            ports=ports,
            review_mode=review_mode,
            session_preferences=prefs,
        )
        return self._apply_session_preferences_to_context(ctx, session_id=session_id, prefs=prefs)

    async def _launch_claimed_turn(
        self,
        *,
        actor: ActorContext,
        session_id: str,
        project_id: str | None,
        workspace_scope: WorkspaceScope | None,
        query_session: QuerySession,
        claim: ActiveQuery,
        cancel_signal: CancelSignal,
        content: str,
        prefs: dict[str, Any],
        message_id: str,
        composer_context: dict[str, Any] | None = None,
        attachments: list[Any] | None = None,
        replace_metadata: dict[str, Any] | None = None,
        input_origin: str | None = None,
        committed_user_message: UnifiedMessage | None = None,
        accepted_run_id: str | None = None,
        ports: dict[str, Any] | None = None,
        review_mode: bool = False,
        review_source_session_id: str | None = None,
        user_context_override: dict[str, Any] | None = None,
        before_run: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> TurnHandle:
        chat_id = as_chat_session_id(session_id)
        user_context = self._build_turn_user_context(
            actor=actor,
            session_id=session_id,
            project_id=project_id,
            workspace_scope=workspace_scope,
            prefs=prefs,
            ports=ports,
            review_mode=review_mode,
            user_context_override=user_context_override,
        )

        async def send(event: Any) -> None:
            await self._publish(session_id, event)

        def _release() -> None:
            self._release_claim(
                session_id, claim, review_source_session_id=review_source_session_id
            )

        def _unprotect() -> None:
            self._active.unprotect(session_id, occupancy_id=claim.occupancy_id)

        def _mark_settling() -> None:
            self._active.mark_settling(session_id, occupancy_id=claim.occupancy_id)

        async def _close_unactivated(
            *,
            state: AgentRunState,
            reason: str,
            error_payload: dict[str, Any] | None = None,
            persist_error_code: str | None = None,
        ) -> None:
            _mark_settling()
            if accepted_run_id:
                await asyncio.shield(
                    self._turn_executor.finalize_accepted_run(
                        accepted_run_id,
                        chat_id=session_id,
                        occupancy_id=claim.occupancy_id,
                        generation=claim.generation,
                        state=state,
                        outcome_reason=reason,
                        send=send,
                        error_payload=error_payload,
                        persist_error_code=persist_error_code,
                    )
                )
            else:
                with suppress(Exception):
                    await send(
                        self._publisher.run_state(
                            session_id=session_id,
                            run_id=claim.run_id or f"q_{state.value}_{session_id[-12:]}",
                            state=state.value,
                            error=error_payload if state is AgentRunState.FAILED else None,
                        )
                    )

        async def _run() -> None:
            claim.started = True
            post_turn_ran = False
            terminal_state = AgentRunState.FAILED

            async def _on_turn_finished(state: AgentRunState) -> None:
                nonlocal post_turn_ran, terminal_state
                terminal_state = state
                if post_turn_ran:
                    return
                post_turn_ran = True
                await self._after_turn_finished(
                    session_id,
                    state=state,
                    cancelled=cancel_signal.cancelled,
                    occupancy_id=claim.occupancy_id,
                    review_source_session_id=review_source_session_id,
                )

            try:
                if cancel_signal.cancelled:
                    cancel_state = (
                        AgentRunState.INTERRUPTED
                        if cancel_signal.reason == "process_restart"
                        else AgentRunState.CANCELLED
                    )
                    await _close_unactivated(
                        state=cancel_state,
                        reason=cancel_signal.reason or cancel_state.value,
                    )
                    return
                if before_run is not None:
                    proceed = await before_run(user_context)
                    if not proceed:
                        if cancel_signal.cancelled:
                            cancel_state = (
                                AgentRunState.INTERRUPTED
                                if cancel_signal.reason == "process_restart"
                                else AgentRunState.CANCELLED
                            )
                            await _close_unactivated(
                                state=cancel_state,
                                reason=cancel_signal.reason or cancel_state.value,
                            )
                        else:
                            await _close_unactivated(
                                state=AgentRunState.FAILED,
                                reason="before_run_rejected",
                                error_payload={
                                    "code": "before_run_rejected",
                                    "message": "turn rejected before execution",
                                },
                                persist_error_code="query_failed",
                            )
                        return
                await self._turn_executor.handle_query(
                    query_session=query_session,
                    chat_id=chat_id,
                    user_id=actor.user_id,
                    username=actor.username,
                    content=content,
                    user_context=user_context,
                    send=send,
                    reply=send,
                    cancel_signal=cancel_signal,
                    composer_context=composer_context,
                    attachments=attachments or [],
                    client_message_id=message_id,
                    replace_metadata=replace_metadata,
                    input_origin=input_origin,
                    committed_user_message=committed_user_message,
                    accepted_run_id=accepted_run_id,
                    occupancy_id=claim.occupancy_id,
                    ownership_generation=claim.generation,
                    on_turn_settled=_release,
                    on_turn_settling=_mark_settling,
                    on_user_message_persisted=_unprotect,
                    on_turn_finished=_on_turn_finished,
                )
            except asyncio.CancelledError:
                cancel_state = (
                    AgentRunState.INTERRUPTED
                    if cancel_signal.reason == "process_restart"
                    else AgentRunState.CANCELLED
                )
                await _close_unactivated(
                    state=cancel_state,
                    reason=cancel_signal.reason or cancel_state.value,
                )
            except Exception as exc:  # noqa: BLE001 — never leave stream subscribers hung
                logger.warning("runtime.turn_task_failed session=%s", session_id, exc_info=True)
                code = str(getattr(exc, "code", "") or "query_failed")
                await _close_unactivated(
                    state=AgentRunState.FAILED,
                    reason=code,
                    error_payload={"code": code, "message": str(exc) or code},
                    persist_error_code=code,
                )
            finally:
                _release()
                if not post_turn_ran:
                    await self._after_turn_finished(
                        session_id,
                        state=terminal_state,
                        cancelled=cancel_signal.cancelled,
                        occupancy_id=claim.occupancy_id,
                        review_source_session_id=review_source_session_id,
                    )

        cleanup_box: dict[str, asyncio.Task[None] | None] = {"task": None}

        async def _unstarted_cancel_cleanup() -> None:
            try:
                cancel_state = (
                    AgentRunState.INTERRUPTED
                    if cancel_signal.reason == "process_restart"
                    else AgentRunState.CANCELLED
                )
                await _close_unactivated(
                    state=cancel_state,
                    reason=cancel_signal.reason or cancel_state.value,
                )
            finally:
                _release()
                if self._job_supervisor is not None:
                    with suppress(Exception):
                        await self._job_supervisor.on_query_finished(session_id)
                        if review_source_session_id is not None:
                            await self._job_supervisor.on_query_finished(review_source_session_id)

        task: asyncio.Task[None] = asyncio.create_task(_run())
        self._tasks.add(task)
        self._task_sessions[task] = session_id

        def _cleanup_task(done: asyncio.Task[Any]) -> None:
            self._tasks.discard(done)
            self._task_sessions.pop(done, None)
            if done.cancelled() and not claim.started:
                with suppress(RuntimeError):
                    ct = asyncio.get_running_loop().create_task(_unstarted_cancel_cleanup())
                    cleanup_box["task"] = ct
                    self._cleanup_tasks.add(ct)
                    ct.add_done_callback(self._cleanup_tasks.discard)

        claim.started = False
        task.add_done_callback(_cleanup_task)
        bound = self._active.bind(
            session_id,
            task=task,
            cancel_signal=cancel_signal,
            occupancy_id=claim.occupancy_id,
            query_session=query_session,
            user_id=actor.user_id,
            project_id=project_id,
        )
        if bound is not None and accepted_run_id:
            bound.phase = "accepted"
        if bound is None:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
            if cleanup_box["task"] is not None:
                await cleanup_box["task"]
            _release()
            raise SessionBusyError(f"session {session_id} lost occupancy before launch")

        async def _wait_cleanup() -> None:
            ct = cleanup_box["task"]
            if ct is not None:
                await ct

        return TurnHandle(
            session_id=session_id,
            message_id=message_id,
            occupancy_id=claim.occupancy_id,
            task=task,
            _cleanup_waiter=_wait_cleanup,
        )

    async def submit_turn(
        self,
        *,
        actor: ActorContext,
        session_id: str,
        content: str,
        project_id: str | None = None,
        workspace_scope: WorkspaceScope | None = None,
        message_id: str | None = None,
        composer_context: dict[str, Any] | None = None,
        attachments: list[Any] | None = None,
        input_origin: str | None = None,
        language: str | None = None,
        selection: str | None = None,
        thinking_enabled: bool | None = None,
        thinking_effort: str | None = None,
        session_kind: str = "chat",
        ports: dict[str, Any] | None = None,
        review_mode: bool = False,
        review_source_session_id: str | None = None,
        storage_root: str | None = None,
        user_context_override: dict[str, Any] | None = None,
        access_guard: AccessGuard | None = None,
        before_launch: Callable[[ActiveQuery], Awaitable[list[Any] | None]] | None = None,
        before_run: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
    ) -> TurnHandle:
        """Start an agent turn through the single shared runtime lifecycle."""
        if access_guard is not None:
            await access_guard()
        key = str(as_chat_session_id(session_id))
        if not review_mode and self._active.review_holder(key) is not None:
            raise SessionBusyError("review in progress", code="review_in_progress")
        effective_msg_id = message_id or f"msg_{uuid4().hex[:12]}"
        cancel_signal = CancelSignal()
        claim = self._active.claim(
            key,
            cancel_signal=cancel_signal,
            user_id=actor.user_id,
            project_id=project_id,
            turn_message_id=effective_msg_id,
        )
        launched = False
        try:
            if review_source_session_id is not None and not self._active.hold_for_review(
                review_source_session_id, key
            ):
                raise SessionBusyError("source busy", code="source_busy")
            if language in SUPPORTED_LANGUAGES:
                prefs = await self.set_language_preference(key, language)
            else:
                prefs = await self.load_preferences(key, refresh=True)
            qs = self.get_or_attach_query_session(
                key,
                user_id=actor.user_id,
                session_kind=session_kind,
                review_mode=review_mode,
                storage_root=storage_root,
            )
            slash_cmd = (
                composer_context.get("slash_command")
                if isinstance(composer_context, dict)
                else None
            )
            is_model_slash = isinstance(slash_cmd, dict) and slash_cmd.get("name") == "model"
            seeded_model = False
            if not prefs.get("model_override") and not is_model_slash:
                if selection is not None:
                    seed_sel = selection.strip()
                    if not seed_sel:
                        raise InvalidPreferenceError(
                            "model selection must not be empty", code="invalid_request"
                        )
                elif user_context_override is not None:
                    seed_sel = str(user_context_override.get("llm_selection") or "").strip()
                else:
                    seed_sel = str(actor.llm_selection or "").strip()
                seed_sel = seed_sel or AUTO_SELECTION
                seed_effort: str | None = None
                if thinking_effort is not None:
                    seed_effort = thinking_effort.strip().lower()
                    if not seed_effort:
                        raise InvalidPreferenceError(
                            "thinking_effort must not be empty", code="invalid_request"
                        )
                await self._validate_model_choice(
                    qs,
                    selection=seed_sel,
                    user_id=actor.user_id,
                    thinking_effort=seed_effort,
                )
                seed_patch: dict[str, Any] = {"model_override": seed_sel}
                if seed_sel != AUTO_SELECTION and (
                    thinking_enabled is not None or seed_effort is not None
                ):
                    tp: dict[str, Any] = {"selection": seed_sel}
                    if thinking_enabled is not None:
                        tp["thinking_enabled"] = thinking_enabled
                    if seed_effort is not None:
                        tp["thinking_effort"] = seed_effort
                    seed_patch["thinking_payload"] = tp
                prefs = await self._pref_store.persist_patch(
                    key,
                    prefs,
                    seed_patch,
                    seed_keys=frozenset({"model_override", "thinking_payload"}),
                )
                seeded_model = True
            override = prefs.get("model_override")
            if isinstance(override, str) and override:
                qs.set_model_override(override)
            claim.query_session = qs
            resolved_attachments = attachments
            if before_launch is not None:
                override_attachments = await before_launch(claim)
                if override_attachments is not None:
                    resolved_attachments = override_attachments
            handle = await self._launch_claimed_turn(
                actor=actor,
                session_id=key,
                project_id=project_id,
                workspace_scope=workspace_scope,
                query_session=qs,
                claim=claim,
                cancel_signal=cancel_signal,
                content=content,
                prefs=prefs,
                message_id=effective_msg_id,
                composer_context=composer_context,
                attachments=resolved_attachments,
                input_origin=input_origin,
                ports=ports,
                review_mode=review_mode,
                review_source_session_id=review_source_session_id,
                user_context_override=user_context_override,
                before_run=before_run,
            )
            launched = True
            if seeded_model:
                projected = project_session_preferences(prefs)
                with suppress(Exception):
                    await self._publish(
                        key,
                        self._publisher.session_updated(
                            session_id=key,
                            selection=projected["selection"],
                            thinking_payload=projected["thinking_payload"],
                            route_reason="session_selection",
                        ),
                    )
            return handle
        finally:
            if not launched:
                self._release_claim(key, claim, review_source_session_id=review_source_session_id)
                if self._job_supervisor is not None:
                    with suppress(Exception):
                        await self._job_supervisor.on_query_finished(key)
                        if review_source_session_id is not None:
                            await self._job_supervisor.on_query_finished(review_source_session_id)

    async def preview_replace_turn(
        self,
        *,
        actor: ActorContext,
        session_id: str,
        message_id: str,
        access_guard: AccessGuard | None = None,
    ) -> ReplaceTurnPreview:
        """Read-only inspection returning the resolved target message, revision, and active work."""
        if access_guard is not None:
            await access_guard()
        key = str(as_chat_session_id(session_id))
        if self._active.review_holder(key) is not None:
            raise SessionBusyError("review in progress", code="review_in_progress")
        store = DbMessageStore(self._sessions)
        revision = await store.history_revision(key)
        target, jobs = await resolve_active_turn_jobs(
            store=store,
            job_controller=self._job_controller,
            session_id=key,
            message_id=message_id,
            user_id=actor.user_id,
            allow_latest_fallback=True,
        )
        allowed_turn_ids = {message_id, target.id}
        running = self._active.get(key)
        if (
            running is not None
            and running.turn_message_id is not None
            and running.turn_message_id not in allowed_turn_ids
        ):
            raise ReplaceTurnError("not_latest_user_message")
        active_query = running is not None
        return ReplaceTurnPreview(
            has_active_tasks=bool(active_query or jobs),
            active_query=active_query,
            active_jobs=tuple(jobs),
            target_message_id=target.id,
            history_revision=revision,
            turn_generation=turn_generation(target),
        )

    async def replace_turn(
        self,
        *,
        actor: ActorContext,
        session_id: str,
        message_id: str,
        content: str,
        project_id: str | None = None,
        workspace_scope: WorkspaceScope | None = None,
        session_kind: str = "chat",
        ports: dict[str, Any] | None = None,
        storage_root: str | None = None,
        user_context_override: dict[str, Any] | None = None,
        access_guard: AccessGuard | None = None,
        before_run: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
        expected_history_revision: int | None = None,
        expected_turn_generation: int | None = None,
    ) -> TurnHandle:
        """Atomically supersede an earlier turn, register an accepted run, and launch re-run."""
        if access_guard is not None:
            await access_guard()
        key = str(as_chat_session_id(session_id))
        chat_id = as_chat_session_id(key)
        if self._active.review_holder(key) is not None:
            raise SessionBusyError("review in progress", code="review_in_progress")
        qs = self.get_or_attach_query_session(
            key,
            user_id=actor.user_id,
            session_kind=session_kind,
            storage_root=storage_root,
        )
        store = DbMessageStore(self._sessions)
        replacer = TurnReplacer(
            store=store,
            query_session=qs,
            job_controller=self._job_controller,
        )
        version_pinned = (
            expected_history_revision is not None or expected_turn_generation is not None
        )
        running = self._active.get(key)
        same_turn_running = running is not None and running.turn_message_id == message_id
        # 严格按明确 message_id 绑定目标（不再静默回退到最新用户消息）；
        # 若该轮自身仍在流式执行中，取消本轮前允许本轮推进 revision，但目标 id 与代次必须精确匹配。
        target = await replacer.preview(
            session_id=key,
            message_id=message_id,
            content=content,
            allow_latest_fallback=False,
            expected_history_revision=(None if same_turn_running else expected_history_revision),
            expected_turn_generation=expected_turn_generation,
        )
        allowed_turn_ids = {target.target_message_id}
        commit_expected_revision = (
            expected_history_revision
            if (not same_turn_running and expected_history_revision is not None)
            else target.history_revision
        )
        if running is not None:
            if running.protect_from_task_cancel:
                raise SessionBusyError("replace in progress", code="replace_in_progress")
            if (
                running.turn_message_id is not None
                and running.turn_message_id not in allowed_turn_ids
            ):
                # 预览到确认之间已有新一轮占坑（甚至尚未落库）：拒绝过期替换，绝不误杀新轮。
                conflict_code = "source_changed" if version_pinned else "not_latest_user_message"
                raise ReplaceTurnError(conflict_code)
            await self.cancel_turn(key, force=True, occupancy_id=running.occupancy_id)
            if running.task is not None and not running.task.done():
                with suppress(asyncio.CancelledError, Exception):
                    await running.task
            commit_expected_revision = await store.history_revision(key)
        if self._active.review_holder(key) is not None:
            raise SessionBusyError("review in progress", code="review_in_progress")
        contender = self._active.get(key)
        if contender is not None:
            if (
                contender.turn_message_id is not None
                and contender.turn_message_id not in allowed_turn_ids
            ):
                conflict_code = "source_changed" if version_pinned else "not_latest_user_message"
                raise ReplaceTurnError(conflict_code)
            raise SessionBusyError("replace in progress", code="replace_in_progress")

        cancel_signal = CancelSignal()
        claim = self._active.claim(
            key,
            cancel_signal=cancel_signal,
            query_session=qs,
            user_id=actor.user_id,
            project_id=project_id,
            turn_message_id=target.target_message_id,
            protect_from_task_cancel=True,
        )

        async def send(event: Any) -> None:
            await self._publish(key, event)

        launched = False
        planned_run_id: str | None = None
        committed_run_id: str | None = None
        cancelled_before_launch = False
        try:
            prefs = await self.load_preferences(key, refresh=True)
            override = prefs.get("model_override")
            if isinstance(override, str) and override:
                qs.set_model_override(override)
            effective_instance = (
                getattr(self._bus, "instance_id", "")
                or getattr(self._turn_executor, "_instance_id", "")
                or "runtime"
            )
            planned_run_id = new_agent_run_id() if self._agent_runs is not None else None
            if planned_run_id:
                claim.run_id = planned_run_id
                claim.phase = "accepted"
            plan = await replacer.apply(
                session_id=key,
                message_id=target.target_message_id,
                content=target.content,
                user_id=actor.user_id,
                project_id=project_id,
                expected_history_revision=commit_expected_revision,
                expected_turn_generation=target.turn_generation,
                accepted_run_id=planned_run_id,
                instance_id=effective_instance,
                occupancy_id=claim.occupancy_id,
                ownership_generation=claim.generation,
            )
            committed_run_id = plan.run_id
            if committed_run_id and self._agent_runs is not None:
                updated_pending_ops = (
                    {
                        "kind": "replace_turn",
                        "replaces_message_id": plan.replaces_message_id,
                        "cancel_failures": [
                            {
                                "job_id": item.job_id,
                                "kind": item.kind,
                                "message": item.message,
                            }
                            for item in plan.cancel_failures
                        ],
                    }
                    if plan.cancel_failures
                    else None
                )
                with suppress(Exception):
                    await self._agent_runs.update_pending_ops(
                        committed_run_id,
                        pending_ops=updated_pending_ops,
                    )

            claim.turn_message_id = plan.new_message_id
            self._active.unprotect(key, occupancy_id=claim.occupancy_id)
            self._active.invalidate_sessions(key, exclude=qs)
            if self._job_supervisor is not None:
                job_ids = {item.job_id for item in (*plan.cancelled_jobs, *plan.cancel_failures)}
                with suppress(Exception):
                    await self._job_supervisor.drop_deferred_jobs(key, job_ids)
            if plan.replaced_was_only_user:
                try:
                    await self._turn_executor.refresh_early_title_after_replace(
                        chat_id=chat_id,
                        previous_display=plan.previous_display,
                        new_text=plan.content,
                        send=send,
                    )
                except Exception:  # noqa: BLE001 — post-commit side effect must not roll back turn
                    logger.warning(
                        "runtime.replace_turn.early_title_refresh_failed session=%s",
                        key,
                        exc_info=True,
                    )
            try:
                await self._turn_executor.publish_turn_replaced(plan, send=send, chat_id=chat_id)
            except Exception:  # noqa: BLE001 — DB already committed
                logger.warning("runtime.replace_turn.publish_failed session=%s", key, exc_info=True)

            mentions = {"mentions": target.mentions} if target.mentions else None
            handle = await self._launch_claimed_turn(
                actor=actor,
                session_id=key,
                project_id=project_id,
                workspace_scope=workspace_scope,
                query_session=qs,
                claim=claim,
                cancel_signal=cancel_signal,
                content=target.content,
                prefs=prefs,
                message_id=plan.new_message_id,
                composer_context=mentions,
                attachments=target.attachments,
                replace_metadata=plan.replace_metadata,
                committed_user_message=plan.committed_message,
                accepted_run_id=committed_run_id,
                ports=ports,
                user_context_override=user_context_override,
                before_run=before_run,
            )
            launched = True
            return handle
        except asyncio.CancelledError:
            cancelled_before_launch = True
            raise
        finally:
            if not launched:
                candidate_run_id = committed_run_id or planned_run_id
                if candidate_run_id and self._agent_runs is not None:
                    was_cancelled = cancelled_before_launch or cancel_signal.cancelled
                    close_state = (
                        AgentRunState.INTERRUPTED
                        if was_cancelled and cancel_signal.reason == "process_restart"
                        else (AgentRunState.CANCELLED if was_cancelled else AgentRunState.FAILED)
                    )
                    close_reason = (
                        (cancel_signal.reason or close_state.value)
                        if was_cancelled
                        else "replace_launch_failed"
                    )
                    with suppress(Exception):
                        await asyncio.shield(
                            self._turn_executor.finalize_accepted_run(
                                candidate_run_id,
                                chat_id=key,
                                occupancy_id=claim.occupancy_id,
                                generation=claim.generation,
                                state=close_state,
                                outcome_reason=close_reason,
                                send=send,
                                error_payload=(
                                    {
                                        "code": "query_failed",
                                        "message": "failed to launch replacement turn",
                                    }
                                    if close_state is AgentRunState.FAILED
                                    else None
                                ),
                                persist_error_code=(
                                    "query_failed" if close_state is AgentRunState.FAILED else None
                                ),
                            )
                        )
                self._release_claim(key, claim)
                if self._job_supervisor is not None:
                    with suppress(Exception):
                        await self._job_supervisor.on_query_finished(key)

    def active_run_ids(self) -> list[str]:
        """All live in-process run ids (main turns + subagents) owned by this runtime."""
        ids = list(self._active.active_run_ids())
        agent_mgr = getattr(self._turn_executor, "_agent_manager", None)
        if agent_mgr is not None and hasattr(agent_mgr, "active_run_ids"):
            for rid in agent_mgr.active_run_ids():
                if rid and rid not in ids:
                    ids.append(rid)
        return ids

    async def recover_interrupted_runs(
        self,
        *,
        instance_id: str | None = None,
        stale_after_seconds: int = 60,
        reclaim_all: bool | None = None,
        reason: str = "process_restart",
        exclude_run_ids: tuple[str, ...] | list[str] = (),
        heartbeat_only: bool = False,
        include_live: bool = False,
    ) -> int:
        """Reclaim stale in-flight runs using unified ownership rules (shared by Web & Headless).

        In-process active runs (main turns + subagents) are automatically excluded
        unless *include_live* is explicitly True. Any reclaimed run immediately has
        its local execution ownership revoked and cached session context invalidated.
        """
        if self._agent_runs is None:
            return 0
        effective_instance = (
            instance_id
            or getattr(self._bus, "instance_id", "")
            or getattr(self._turn_executor, "_instance_id", "")
            or "runtime"
        )
        effective_reclaim_all = (
            bool(getattr(self._turn_executor, "_is_single_instance", True))
            if reclaim_all is None
            else bool(reclaim_all)
        )
        effective_exclude: list[str] = [
            str(rid).strip() for rid in exclude_run_ids if str(rid or "").strip()
        ]
        if not include_live:
            for live_rid in self.active_run_ids():
                if live_rid not in effective_exclude:
                    effective_exclude.append(live_rid)
        claimed = await self._agent_runs.claim_stale_interrupted(
            instance_id=effective_instance,
            stale_after_seconds=stale_after_seconds,
            reason=reason,
            reclaim_all=effective_reclaim_all,
            exclude_run_ids=effective_exclude,
            heartbeat_only=heartbeat_only,
        )
        if not claimed:
            return 0

        agent_mgr = getattr(self._turn_executor, "_agent_manager", None)
        for run in claimed:
            sid = str(run.session_id or "").strip()
            if sid:
                self._active.revoke_ownership(
                    sid,
                    run_id=run.run_id,
                    occupancy_id=run.occupancy_id or None,
                    reason=reason,
                )
            if run.kind == "subagent" and agent_mgr is not None:
                if hasattr(agent_mgr, "revoke_ownership"):
                    with suppress(Exception):
                        agent_mgr.revoke_ownership(run.run_id, reason=reason)
                if hasattr(agent_mgr, "interrupt"):
                    with suppress(Exception):
                        await agent_mgr.interrupt(run_id=run.run_id, reason=reason)

        async def _exists(sid: str) -> bool:
            return await self._sessions.find_by_id(sid) is not None

        await reclaim_interrupted_runs(
            self._agent_runs,
            DbMessageStore(self._sessions),
            runs=claimed,
            reason=reason,
            session_exists=_exists,
        )
        for run in claimed:
            sid = str(run.session_id or "").strip()
            if sid:
                self._active.invalidate_sessions(sid)
                cached = self._query_sessions.get(sid)
                if cached is not None:
                    cached.invalidate_context(sid)
        return len(claimed)

    async def aclose(self) -> None:
        """Cancel and await any tracked turn tasks cleanly on process shutdown."""
        self.begin_shutdown()
        for sid in list(dict.fromkeys(self._task_sessions.values())):
            self._active.cancel(sid, force=True, reason="process_restart")
            self._permissions.cancel_session(sid)
        tasks = list(self._tasks)
        for task in tasks:
            # ActiveQueryRegistry owns in-flight cancellation and protects finalization.
            active = self._active.get(self._task_sessions[task])
            if not task.done() and (active is None or active.task is not task):
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        while self._cleanup_tasks:
            pending = list(self._cleanup_tasks)
            await asyncio.gather(*pending, return_exceptions=True)


__all__ = [
    "InvalidPreferenceError",
    "MAX_QUEUED_MESSAGES_PER_SESSION",
    "QueueError",
    "QueuedMessage",
    "ReplaceTurnError",
    "ReplaceTurnPreview",
    "SessionBusyError",
    "SessionRuntime",
    "TurnHandle",
    "apply_thinking_preferences",
]
