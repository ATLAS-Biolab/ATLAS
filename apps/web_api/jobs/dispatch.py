"""``SessionDispatchPort`` for the assistant's project_dispatch."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from uuid import uuid4

from core.assistant.dispatch import DispatchRequest, DispatchResult
from core.runtime.active import ActiveQueryRegistry, SessionBusyError
from core.runtime.turn_runner import SessionTurnRunner
from core.session.ids import as_chat_session_id
from core.session.repository import SessionRepository, new_chat_session_id
from core.tools.base import CancelSignal


def _new_message_id() -> str:
    return f"msg_{uuid4().hex[:12]}"


class AssistantSessionDispatcher:
    def __init__(
        self,
        *,
        sessions: SessionRepository,
        active_queries: ActiveQueryRegistry,
        turns: SessionTurnRunner,
    ) -> None:
        self._sessions = sessions
        self._active = active_queries
        self._turns = turns

    async def dispatch(self, request: DispatchRequest) -> DispatchResult:
        """Target ownership and project write access are checked by the caller."""
        session_id = request.session_id or str(new_chat_session_id())
        message_id = _new_message_id()
        try:
            occupied = self._active.claim(
                session_id,
                cancel_signal=CancelSignal(),
                query_session=self._turns.live_query_session(session_id),
                user_id=request.user_id,
                project_id=request.project_id,
                turn_message_id=message_id,
            )
        except SessionBusyError:
            return DispatchResult(status="busy", session_id=session_id)
        occupancy_id = occupied.occupancy_id
        created_session = False
        started = False
        try:
            if request.session_id is None:
                await self._sessions.get_or_create(
                    as_chat_session_id(session_id),
                    user_id=request.user_id,
                    title=request.new_title or "",
                    project_id=request.project_id,
                )
                created_session = True
            query_session = await self._turns.load_query_session(
                session_id,
                session_kind="chat",
                occupancy_id=occupancy_id,
                user_id=request.user_id,
            )
            persisted = asyncio.get_running_loop().create_future()
            started = self._turns.start(
                session_id=session_id,
                user_id=request.user_id,
                project_id=request.project_id,
                query_session=query_session,
                occupancy_id=occupancy_id,
                content=request.instruction,
                persist_user_message=True,
                client_message_id=message_id,
                message_metadata={
                    "origin": "assistant",
                    "origin_session_id": request.origin_session_id,
                    "origin_message_id": request.origin_message_id,
                    "data": {"origin": "assistant"},
                },
                persisted=persisted,
            )
        except BaseException:
            if created_session and not started:
                await self._drop_empty_session(session_id)
            raise
        finally:
            if not started:
                self._active.clear(session_id, occupancy_id=occupancy_id)
        if not started:
            if created_session:
                await self._drop_empty_session(session_id)
            return DispatchResult(status="failed", session_id=session_id)
        if not await asyncio.shield(persisted):
            if created_session:
                await self._drop_empty_session(session_id)
            return DispatchResult(status="failed", session_id=session_id)
        return DispatchResult(status="started", session_id=session_id, message_id=message_id)

    async def _drop_empty_session(self, session_id: str) -> None:
        with suppress(Exception):
            if await self._sessions.count_messages(session_id) == 0:
                await self._sessions.delete(as_chat_session_id(session_id))
