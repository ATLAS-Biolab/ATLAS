"""Message persistence port and in-memory implementation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, runtime_checkable

from core.messages.active_history import active_load_start
from core.messages.models import (
    MessageType,
    UnifiedMessage,
    is_user_visible,
    turn_generation,
    without_superseded,
)
from core.messages.ownership import ExecutionOwnership, ExecutionOwnershipLostError


class HistoryRevisionConflictError(RuntimeError):
    """Raised when an atomic history mutation observes a stale history_revision."""


@runtime_checkable
class MessageStore(Protocol):
    async def append(self, message: UnifiedMessage) -> None: ...

    async def list_for_session(
        self,
        session_id: str,
        *,
        limit: int | None = None,
    ) -> list[UnifiedMessage]: ...

    async def get_by_id(self, session_id: str, message_id: str) -> UnifiedMessage | None: ...

    async def next_index(self, session_id: str) -> int: ...

    async def merge_metadata(
        self,
        session_id: str,
        message_id: str,
        patch: dict,
    ) -> bool: ...

    async def merge_metadata_many(
        self, session_id: str, message_ids: list[str], patch: dict
    ) -> None: ...


class InMemoryMessageStore:
    def __init__(
        self,
        *,
        ownership_validator: Callable[[ExecutionOwnership], Awaitable[None] | None] | None = None,
    ) -> None:
        self._messages: dict[str, list[UnifiedMessage]] = {}
        self._revisions: dict[str, int] = {}
        self._ownership_validator = ownership_validator

    async def verify_ownership(self, ownership: ExecutionOwnership) -> None:
        if not ownership.run_id or not ownership.session_id:
            raise ExecutionOwnershipLostError(
                "incomplete execution ownership token",
                session_id=ownership.session_id,
                run_id=ownership.run_id,
                reason="invalid_token",
            )
        if not ownership.occupancy_id or ownership.generation <= 0:
            raise ExecutionOwnershipLostError(
                "incomplete execution ownership token",
                session_id=ownership.session_id,
                run_id=ownership.run_id,
                reason="invalid_token",
            )
        if self._ownership_validator is not None:
            res = self._ownership_validator(ownership)
            if res is not None:
                await res

    async def _check_ownership(
        self, session_id: str, expected_ownership: ExecutionOwnership | None
    ) -> None:
        if expected_ownership is None:
            return
        if expected_ownership.session_id != str(session_id):
            raise ExecutionOwnershipLostError(
                f"ownership token session mismatch for {session_id}",
                session_id=str(session_id),
                run_id=expected_ownership.run_id,
                reason="session_mismatch",
            )
        await self.verify_ownership(expected_ownership)

    async def history_revision(self, session_id: str) -> int | None:
        if session_id not in self._messages and session_id not in self._revisions:
            return None
        return self._revisions.get(session_id, 0)

    async def append(
        self,
        message: UnifiedMessage,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> None:
        await self._check_ownership(message.session_id, expected_ownership)
        self._messages.setdefault(message.session_id, []).append(message)
        self._revisions[message.session_id] = self._revisions.get(message.session_id, 0) + 1

    async def list_for_session(
        self,
        session_id: str,
        *,
        limit: int | None = None,
    ) -> list[UnifiedMessage]:
        items = list(self._messages.get(session_id, []))
        if limit is not None:
            return items[-limit:]
        return items

    async def list_active_for_session(self, session_id: str) -> list[UnifiedMessage]:
        items = list(self._messages.get(session_id, []))
        summaries = [
            item
            for item in without_superseded(items)
            if item.message_type == MessageType.COMPACTION_SUMMARY
        ]
        if not summaries:
            return items
        start = active_load_start(max(summaries, key=lambda item: item.message_index))
        return [item for item in items if item.message_index >= start]

    async def get_by_id(self, session_id: str, message_id: str) -> UnifiedMessage | None:
        for message in self._messages.get(session_id, []):
            if message.id == message_id:
                return message
        return None

    async def next_index(self, session_id: str) -> int:
        items = self._messages.get(session_id, [])
        if not items:
            return 0
        return max(m.message_index for m in items) + 1

    async def merge_metadata(
        self,
        session_id: str,
        message_id: str,
        patch: dict,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> bool:
        await self._check_ownership(session_id, expected_ownership)
        for message in self._messages.get(session_id, []):
            if message.id != message_id:
                continue
            message.metadata = {**message.metadata, **patch}
            self._revisions[session_id] = self._revisions.get(session_id, 0) + 1
            return True
        return False

    async def update_content(
        self,
        session_id: str,
        message_id: str,
        content: str,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> bool:
        await self._check_ownership(session_id, expected_ownership)
        for message in self._messages.get(session_id, []):
            if message.id != message_id:
                continue
            message.content = content
            self._revisions[session_id] = self._revisions.get(session_id, 0) + 1
            return True
        return False

    async def merge_metadata_many(
        self,
        session_id: str,
        message_ids: list[str],
        patch: dict,
        *,
        expected_ownership: ExecutionOwnership | None = None,
    ) -> None:
        await self._check_ownership(session_id, expected_ownership)
        selected = set(message_ids)
        changed = False
        for message in self._messages.get(session_id, []):
            if message.id in selected:
                message.metadata = {**message.metadata, **patch}
                changed = True
        if changed:
            self._revisions[session_id] = self._revisions.get(session_id, 0) + 1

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
        del accepted_run
        current_rev = self._revisions.get(session_id, 0) if session_id in self._messages else None
        if expected_revision is not None and current_rev != expected_revision:
            raise HistoryRevisionConflictError("source_changed")
        items = self._messages.setdefault(session_id, [])
        if expected_target_message_id is not None:
            latest_user = next(
                (
                    item
                    for item in reversed(items)
                    if item.message_type == MessageType.USER_INPUT and is_user_visible(item)
                ),
                None,
            )
            if latest_user is None or latest_user.id != expected_target_message_id:
                raise HistoryRevisionConflictError("source_changed")
            if (
                expected_turn_generation is not None
                and turn_generation(latest_user) != expected_turn_generation
            ):
                raise HistoryRevisionConflictError("source_changed")
        selected = set(retire_message_ids)
        for message in items:
            if message.id in selected:
                message.metadata = {**message.metadata, **retire_patch}
        next_idx = (max(m.message_index for m in items) + 1) if items else 0
        replacement_message.message_index = next_idx
        items.append(replacement_message)
        self._revisions[session_id] = self._revisions.get(session_id, 0) + 1
        return replacement_message
