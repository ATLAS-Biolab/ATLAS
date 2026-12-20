"""Execution ownership value object and write-fenced MessageStore wrapper.

Separates three distinct runtime concepts:
- ``AgentRun``: persisted record of what happened to a run.
- ``ExecutionOwnership``: who currently holds authority to execute and commit
  mutations to a session transcript (``run_id``, ``occupancy_id``, ``generation``).
- ``ActiveQuery``: the in-process asyncio task and cancellation handle.

``SessionFencedMessageStore`` enforces ownership on every transcript write for
active sessions without introducing global state.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from core.messages.models import UnifiedMessage

OwnershipVerifier = Callable[[], Awaitable[None] | None]


class ExecutionOwnershipLostError(RuntimeError):
    """Raised when an executor attempts to mutate a session after losing ownership."""

    code = "ownership_lost"

    def __init__(
        self,
        message: str = "execution ownership lost",
        *,
        session_id: str = "",
        run_id: str = "",
        reason: str = "ownership_lost",
    ) -> None:
        super().__init__(message)
        self.session_id = session_id
        self.run_id = run_id
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ExecutionOwnership:
    """Authoritative fencing token binding one active run to one session owner."""

    session_id: str
    run_id: str
    occupancy_id: str
    generation: int = 0


async def _run_verifier(verify: OwnershipVerifier | None) -> None:
    if verify is None:
        return
    result = verify()
    if inspect.isawaitable(result):
        await result


class SessionFencedMessageStore:
    """Per-session ownership-fenced proxy over any ``MessageStore``.

    Reads pass straight through to the underlying store. Every mutating call
    (``append``, ``merge_metadata``, ``merge_metadata_many``, ``update_content``)
    verifies in-process ownership and forwards ``expected_ownership`` into
    DB-backed stores so the ``agent_runs`` liveness check executes atomically
    inside the same database transaction as the write.
    """

    def __init__(
        self,
        base: Any,
        active_ownership: dict[str, tuple[ExecutionOwnership, OwnershipVerifier | None]],
    ) -> None:
        _assert_managed_store_supports_ownership(base)
        self._base = base
        self._active = active_ownership

    @property
    def base(self) -> Any:
        return self._base

    def _entry(self, session_id: str) -> tuple[ExecutionOwnership | None, OwnershipVerifier | None]:
        found = self._active.get(str(session_id))
        if found is None:
            return None, None
        return found

    async def assert_active(self, session_id: str) -> None:
        """Fail fast if this executor no longer holds active ownership for *session_id*."""
        ownership, verify = self._entry(session_id)
        if ownership is None:
            return
        await _run_verifier(verify)
        checker = getattr(self._base, "verify_ownership", None)
        if callable(checker):
            await checker(ownership)

    async def append(self, message: UnifiedMessage) -> None:
        ownership, verify = self._entry(message.session_id)
        if ownership is not None:
            await _run_verifier(verify)
            if not _accepts_expected_ownership(self._base.append):
                raise TypeError(
                    f"{type(self._base).__name__}.append must accept expected_ownership "
                    "for fenced execution"
                )
            await self._base.append(message, expected_ownership=ownership)
            return
        await self._base.append(message)

    async def ensure_session(self, session_id: str, *, user_context: dict | None = None) -> None:
        ensure = getattr(self._base, "ensure_session", None)
        if callable(ensure):
            await ensure(session_id, user_context=user_context)

    async def list_for_session(
        self,
        session_id: str,
        *,
        limit: int | None = None,
    ) -> list[UnifiedMessage]:
        return await self._base.list_for_session(session_id, limit=limit)

    async def list_active_for_session(self, session_id: str) -> list[UnifiedMessage]:
        list_active = getattr(self._base, "list_active_for_session", None)
        if callable(list_active):
            return await list_active(session_id)
        return await self._base.list_for_session(session_id)

    async def get_by_id(self, session_id: str, message_id: str) -> UnifiedMessage | None:
        return await self._base.get_by_id(session_id, message_id)

    async def next_index(self, session_id: str) -> int:
        return await self._base.next_index(session_id)

    async def history_revision(self, session_id: str) -> int | None:
        fn = getattr(self._base, "history_revision", None)
        if callable(fn):
            return await fn(session_id)
        return None

    async def merge_metadata(
        self,
        session_id: str,
        message_id: str,
        patch: dict,
    ) -> bool:
        ownership, verify = self._entry(session_id)
        if ownership is not None:
            await _run_verifier(verify)
            if not _accepts_expected_ownership(self._base.merge_metadata):
                raise TypeError(
                    f"{type(self._base).__name__}.merge_metadata must accept expected_ownership "
                    "for fenced execution"
                )
            return await self._base.merge_metadata(
                session_id, message_id, patch, expected_ownership=ownership
            )
        return await self._base.merge_metadata(session_id, message_id, patch)

    async def merge_metadata_many(
        self, session_id: str, message_ids: list[str], patch: dict
    ) -> None:
        ownership, verify = self._entry(session_id)
        if ownership is not None:
            await _run_verifier(verify)
            if not _accepts_expected_ownership(self._base.merge_metadata_many):
                raise TypeError(
                    f"{type(self._base).__name__}.merge_metadata_many must accept "
                    "expected_ownership for fenced execution"
                )
            await self._base.merge_metadata_many(
                session_id, message_ids, patch, expected_ownership=ownership
            )
            return
        await self._base.merge_metadata_many(session_id, message_ids, patch)

    async def update_content(self, session_id: str, message_id: str, content: str) -> bool:
        updater = getattr(self._base, "update_content", None)
        if not callable(updater):
            return False
        ownership, verify = self._entry(session_id)
        if ownership is not None:
            await _run_verifier(verify)
            if not _accepts_expected_ownership(updater):
                raise TypeError(
                    f"{type(self._base).__name__}.update_content must accept expected_ownership "
                    "for fenced execution"
                )
            return await updater(session_id, message_id, content, expected_ownership=ownership)
        return await updater(session_id, message_id, content)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)


def _accepts_expected_ownership(fn: Any) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return "expected_ownership" in sig.parameters


def _assert_managed_store_supports_ownership(store: Any) -> None:
    """Reject managed persistent stores lacking expected_ownership support at assembly time."""
    is_managed_persistent = (
        hasattr(store, "_sessions")
        or hasattr(store, "_db")
        or callable(getattr(store, "verify_ownership", None))
    )
    if not is_managed_persistent:
        return
    for name in ("append", "merge_metadata", "merge_metadata_many", "update_content"):
        fn = getattr(store, name, None)
        if callable(fn) and not _accepts_expected_ownership(fn):
            raise TypeError(
                f"managed store {type(store).__name__}.{name} must accept expected_ownership"
            )


__all__ = [
    "ExecutionOwnership",
    "ExecutionOwnershipLostError",
    "OwnershipVerifier",
    "SessionFencedMessageStore",
]
