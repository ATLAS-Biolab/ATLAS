"""Run one turn of a session with no originating client stream (headless runtime core, RT-3.2).

Job wakes and assistant dispatches share this path: the caller occupies the
session, then the runner restores context, runs ``TurnExecutor.handle_query`` in
the background, and fans every StreamEvent out to the session's subscribers.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from core.llm.personal import PERSONAL_PREFIX
from core.llm.settings import AUTO_SELECTION
from core.runtime.active import ActiveQueryRegistry
from core.runtime.bus import EventStreamBus
from core.runtime.models import AgentRunState
from core.runtime.preferences import apply_thinking_preferences
from core.session.ids import as_chat_session_id
from core.tools.base import CancelSignal

if TYPE_CHECKING:
    from core.orchestration.query_session import QuerySession

logger = logging.getLogger(__name__)

# (user_id, session_id, project_id) → user_context dict, None if the actor is unavailable.
UserContextFactory = Callable[[str, str, str | None], Awaitable[dict[str, Any] | None]]


class SessionTurnRunner:
    def __init__(
        self,
        *,
        active_queries: ActiveQueryRegistry,
        fanout: EventStreamBus,
        query_handler: Any,
        create_query_session: Callable[..., QuerySession],
        storage_root: str,
        after_turn: Callable[[str], Awaitable[None]] | None = None,
        user_context_factory: UserContextFactory | None = None,
        record_personal_job: Callable[[str, str, str, str], Awaitable[None]] | None = None,
        sessions: Any | None = None,
    ) -> None:
        self._active = active_queries
        self._fanout = fanout
        self._query_handler = query_handler
        self._create_query_session = create_query_session
        self._storage_root = storage_root
        self._after_turn = after_turn
        self._after_turn_outcome: (
            Callable[[str, AgentRunState, bool, str], Awaitable[None]] | None
        ) = None
        self._user_context_factory = user_context_factory
        self._record_personal_job = record_personal_job
        self._sessions = sessions
        self._tasks: set[asyncio.Task[Any]] = set()

    def set_after_turn_outcome(
        self, hook: Callable[[str, AgentRunState, bool, str], Awaitable[None]] | None
    ) -> None:
        """Bind a unified outcome-aware post-turn hook (replaces bare ``after_turn`` when set)."""
        self._after_turn_outcome = hook

    def live_query_session(self, session_id: str) -> QuerySession | None:
        running = self._active.get(session_id)
        if running is not None and running.query_session is not None:
            return running.query_session
        return self._active.session(session_id)

    async def load_query_session(
        self,
        session_id: str,
        *,
        session_kind: str,
        occupancy_id: str,
        user_id: str | None = None,
        use_live: bool = True,
    ) -> QuerySession:
        """Live session of an open tab, else a fresh one restored from the database."""
        live = self.live_query_session(session_id) if use_live else None
        try:
            query_session = live or self._create_query_session(
                storage_root=self._storage_root,
                session_kind=session_kind,
                user_id=user_id,
            )
            if live is None:
                await query_session.restore_context_from_db(session_id)
        except Exception:
            self._active.clear(session_id, occupancy_id=occupancy_id)
            raise
        return query_session

    def start(
        self,
        *,
        session_id: str,
        user_id: str,
        project_id: str | None,
        query_session: QuerySession,
        occupancy_id: str,
        content: str,
        persist_user_message: bool,
        client_message_id: str | None = None,
        message_metadata: dict[str, Any] | None = None,
        persisted: asyncio.Future[bool] | None = None,
        extra_ports: dict[str, Any] | None = None,
        strip_personal_defaults: bool = False,
        query_model_override: str | None = None,
    ) -> bool:
        """Start the turn on an occupancy the caller holds; False if it was lost."""
        entry = self._active.get(session_id)
        cancel_signal = (
            entry.cancel_signal
            if entry is not None and entry.occupancy_id == occupancy_id
            else CancelSignal()
        )
        task = asyncio.create_task(
            self._run(
                session_id=session_id,
                user_id=user_id,
                project_id=project_id,
                query_session=query_session,
                cancel_signal=cancel_signal,
                occupancy_id=occupancy_id,
                content=content,
                persist_user_message=persist_user_message,
                client_message_id=client_message_id,
                message_metadata=message_metadata,
                persisted=persisted,
                extra_ports=dict(extra_ports) if extra_ports else None,
                strip_personal_defaults=strip_personal_defaults,
                query_model_override=query_model_override,
            )
        )
        self._tasks.add(task)

        def finished(done: asyncio.Task[Any]) -> None:
            self._tasks.discard(done)
            self._active.clear(session_id, occupancy_id=occupancy_id)
            if persisted is not None and not persisted.done():
                persisted.set_result(False)

        task.add_done_callback(finished)
        bound = self._active.bind(
            session_id,
            task=task,
            cancel_signal=cancel_signal,
            query_session=query_session,
            user_id=user_id,
            project_id=project_id,
            occupancy_id=occupancy_id,
        )
        if bound is None:
            task.cancel()
            return False
        return True

    async def _run(
        self,
        *,
        session_id: str,
        user_id: str,
        project_id: str | None,
        query_session: QuerySession,
        cancel_signal: CancelSignal,
        occupancy_id: str,
        content: str,
        persist_user_message: bool,
        client_message_id: str | None,
        message_metadata: dict[str, Any] | None,
        persisted: asyncio.Future[bool] | None,
        extra_ports: dict[str, Any] | None = None,
        strip_personal_defaults: bool = False,
        query_model_override: str | None = None,
    ) -> None:
        async def send(envelope: Any) -> None:
            payload = (
                envelope.model_dump(mode="json") if hasattr(envelope, "model_dump") else envelope
            )
            await self._fanout.publish(session_id, payload)

        def acknowledge_persistence() -> None:
            if persisted is not None and not persisted.done():
                persisted.set_result(True)

        applied_query_override = False
        post_turn_ran = False
        terminal_state = AgentRunState.FAILED
        try:
            user_context = await self._user_context(session_id, user_id, project_id)
            if user_context is None:
                logger.info("background turn skipped, user unavailable session=%s", session_id)
                return
            user_context = dict(user_context)
            prefs = (
                await self._sessions.get_preferences(session_id)
                if self._sessions is not None and hasattr(self._sessions, "get_preferences")
                else {}
            )
            entry = self._active.get(session_id)
            if entry is None or entry.occupancy_id != occupancy_id or entry.ownership_revoked:
                logger.info("background turn skipped, ownership lost session=%s", session_id)
                return
            own_gen = entry.generation
            if strip_personal_defaults:
                if str(user_context.get("llm_selection") or "").startswith(PERSONAL_PREFIX):
                    user_context.pop("llm_selection", None)
                llm_settings = user_context.get("llm_settings")
                if isinstance(llm_settings, dict) and str(
                    llm_settings.get("default_selection") or ""
                ).startswith(PERSONAL_PREFIX):
                    user_context["llm_settings"] = {
                        k: v for k, v in llm_settings.items() if k != "default_selection"
                    }
            if isinstance(prefs, dict):
                if prefs.get("language"):
                    user_context["language"] = prefs["language"]
                pinned = str(prefs.get("model_override") or "").strip()
                if pinned and not (strip_personal_defaults and pinned.startswith(PERSONAL_PREFIX)):
                    user_context["llm_selection"] = pinned
                    if not strip_personal_defaults and hasattr(query_session, "set_model_override"):
                        query_session.set_model_override(pinned)
                raw_thinking = prefs.get("thinking_payload")
                if not (
                    strip_personal_defaults
                    and isinstance(raw_thinking, dict)
                    and str(raw_thinking.get("selection") or "").startswith(PERSONAL_PREFIX)
                ):
                    apply_thinking_preferences(user_context, prefs)
                if (
                    persist_user_message
                    and not pinned
                    and self._sessions is not None
                    and hasattr(self._sessions, "update_preferences_with_status")
                ):
                    seed_sel = (
                        str(user_context.get("llm_selection") or "").strip() or AUTO_SELECTION
                    )
                    if seed_sel != AUTO_SELECTION and hasattr(
                        query_session, "validate_model_selection"
                    ):
                        await query_session.validate_model_selection(seed_sel, user_id)
                    merged, _ = await self._sessions.update_preferences_with_status(
                        session_id,
                        {"model_override": seed_sel},
                        seed_keys=frozenset({"model_override"}),
                    )
                    winning_sel = str(merged.get("model_override") or seed_sel).strip()
                    user_context["llm_selection"] = winning_sel
                    if hasattr(query_session, "set_model_override"):
                        query_session.set_model_override(winning_sel)
            if extra_ports:
                user_context = {
                    **user_context,
                    "_ports": {**(user_context.get("_ports") or {}), **extra_ports},
                }
            if query_model_override is not None:
                query_session.set_query_model_override(query_model_override)
                applied_query_override = True

            async def _on_turn_finished(state: AgentRunState) -> None:
                nonlocal applied_query_override, post_turn_ran, terminal_state
                terminal_state = state
                if post_turn_ran:
                    return
                post_turn_ran = True
                # Clear per-turn override before launching any drained follow-up on the same
                # shared QuerySession (e.g. before on_title_refresh finishes).
                if applied_query_override and hasattr(query_session, "set_query_model_override"):
                    query_session.set_query_model_override(None)
                    applied_query_override = False
                if self._after_turn_outcome is not None:
                    await self._after_turn_outcome(
                        session_id, state, cancel_signal.cancelled, occupancy_id
                    )
                elif self._after_turn is not None:
                    await self._after_turn(session_id)

            await self._query_handler.handle_query(
                query_session=query_session,
                chat_id=as_chat_session_id(session_id),
                user_id=user_id,
                username=str(user_context.get("username") or user_id),
                content=content,
                user_context=user_context,
                send=send,
                cancel_signal=cancel_signal,
                persist_user_message=persist_user_message,
                client_message_id=client_message_id,
                replace_metadata=message_metadata,
                occupancy_id=occupancy_id,
                ownership_generation=own_gen,
                on_turn_settled=lambda: self._active.clear(session_id, occupancy_id=occupancy_id),
                on_turn_settling=lambda: self._active.mark_settling(
                    session_id, occupancy_id=occupancy_id
                ),
                on_user_message_persisted=acknowledge_persistence,
                on_turn_finished=_on_turn_finished,
            )
        except Exception:  # noqa: BLE001 — a background turn must not crash its caller
            logger.exception("background turn failed session=%s", session_id)
        finally:
            if applied_query_override and hasattr(query_session, "set_query_model_override"):
                query_session.set_query_model_override(None)
            self._active.clear(session_id, occupancy_id=occupancy_id)
            if not post_turn_ran:
                if self._after_turn_outcome is not None:
                    await self._after_turn_outcome(
                        session_id, terminal_state, cancel_signal.cancelled, occupancy_id
                    )
                elif self._after_turn is not None:
                    await self._after_turn(session_id)

    async def _user_context(
        self, session_id: str, user_id: str, project_id: str | None
    ) -> dict[str, Any] | None:
        if self._user_context_factory is not None:
            return await self._user_context_factory(user_id, session_id, project_id)
        ports: dict[str, Any] = {}
        if self._record_personal_job is not None:
            ports["record_personal_job"] = self._record_personal_job
        context: dict[str, Any] = {
            "user_id": user_id,
            "username": user_id,
            "_ports": ports,
        }
        if project_id:
            context["project_id"] = project_id
        return context
