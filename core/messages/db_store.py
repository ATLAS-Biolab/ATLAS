"""Database-backed message store."""

from __future__ import annotations

from typing import Any

from core.messages.models import UnifiedMessage
from core.messages.ownership import ExecutionOwnership
from core.session.ids import ChatSessionId, as_chat_session_id
from core.session.repository import SessionRepository


class DbMessageStore:
    def __init__(self, sessions: SessionRepository) -> None:
        self._sessions = sessions

    async def verify_ownership(self, ownership: ExecutionOwnership) -> None:
        await self._sessions.assert_run_ownership(ownership)

    async def append(
        self,
        message: UnifiedMessage,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> None:
        session_id = as_chat_session_id(message.session_id)
        await self._sessions.save_message(
            session_id, message, expected_ownership=expected_ownership
        )

    async def ensure_session(self, session_id: str, *, user_context: dict | None = None) -> None:
        context = dict(user_context or {})
        user_id = str(context.get("user_id") or "user")
        project_id = context.get("project_id")
        parent_session_id = context.get("parent_session_id")
        await self._sessions.get_or_create(
            as_chat_session_id(session_id),
            user_id=user_id,
            project_id=str(project_id) if project_id else None,
            parent_session_id=str(parent_session_id) if parent_session_id else None,
        )

    async def list_for_session(
        self,
        session_id: str,
        *,
        limit: int | None = None,
    ) -> list[UnifiedMessage]:
        return await self._sessions.get_messages(ChatSessionId(session_id), limit=limit)

    async def list_active_for_session(self, session_id: str) -> list[UnifiedMessage]:
        return await self._sessions.get_active_messages(ChatSessionId(session_id))

    async def get_by_id(self, session_id: str, message_id: str) -> UnifiedMessage | None:
        return await self._sessions.get_message(ChatSessionId(session_id), message_id)

    async def next_index(self, session_id: str) -> int:
        return await self._sessions.next_message_index(ChatSessionId(session_id))

    async def merge_metadata(
        self,
        session_id: str,
        message_id: str,
        patch: dict,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> bool:
        return await self._sessions.merge_message_metadata(
            ChatSessionId(session_id),
            message_id,
            patch,
            expected_ownership=expected_ownership,
        )

    async def merge_metadata_many(
        self,
        session_id: str,
        message_ids: list[str],
        patch: dict,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> None:
        await self._sessions.merge_message_metadata_many(
            ChatSessionId(session_id),
            message_ids,
            patch,
            expected_ownership=expected_ownership,
        )

    async def history_revision(self, session_id: str) -> int | None:
        return await self._sessions.history_revision(session_id)

    async def update_content(
        self,
        session_id: str,
        message_id: str,
        content: str,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> bool:
        return await self._sessions.update_message_content(
            ChatSessionId(session_id),
            message_id,
            content,
            expected_ownership=expected_ownership,
        )

    async def replace_messages_atomic(
        self,
        session_id: str,
        *,
        expected_revision: int | None,
        retire_message_ids: list[str],
        retire_patch: dict,
        replacement_message: UnifiedMessage,
        expected_target_message_id: str | None = None,
        expected_turn_generation: int | None = None,
        accepted_run: dict[str, Any] | None = None,
    ) -> UnifiedMessage:
        return await self._sessions.replace_messages_atomic(
            ChatSessionId(session_id),
            expected_revision=expected_revision,
            retire_message_ids=retire_message_ids,
            retire_patch=retire_patch,
            replacement_message=replacement_message,
            expected_target_message_id=expected_target_message_id,
            expected_turn_generation=expected_turn_generation,
            accepted_run=accepted_run,
        )
