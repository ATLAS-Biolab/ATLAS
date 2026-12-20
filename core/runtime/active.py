"""Session-scoped in-flight query registry (headless runtime core).

Query tasks outlive any single client stream (Web SSE, Desktop IPC, headless SDK)
so navigating away and reconnecting can resync UI without cancelling the agent run.

Occupancy: ``claim()`` takes an idle session *before* any await and refuses a busy
one — a running turn only stops on an explicit cancel or replace.
``is_running`` is true while ``phase==starting`` even if ``task`` is still None.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from core.messages.ownership import ExecutionOwnership
from core.tools.base import CancelSignal

if TYPE_CHECKING:
    from core.orchestration.query_session import QuerySession


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _new_occupancy_id() -> str:
    return uuid4().hex


class SessionBusyError(RuntimeError):
    code = "session_busy"

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code


@dataclass
class ActiveQuery:
    chat_id: str
    cancel_signal: CancelSignal
    task: asyncio.Task[Any] | None = None
    occupancy_id: str = field(default_factory=_new_occupancy_id)
    generation: int = 0
    ownership_revoked: bool = False
    correlation_id: str | None = None
    phase: str = "running"
    iteration: int = 0
    tool_name: str | None = None
    query_session: QuerySession | None = None
    user_id: str = ""
    project_id: str | None = None
    run_id: str = ""
    turn_message_id: str | None = None
    started_at: datetime = field(default_factory=_utc_now)
    protect_from_task_cancel: bool = False
    started: bool = True
    settling: bool = False
    pending_tool_calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    streaming_item_id: str | None = None
    streaming_text: str = ""
    streaming_text_done: bool = False
    streaming_reasoning: str = ""
    streaming_reasoning_done: bool = False
    subagent_live: dict[str, dict[str, Any]] = field(default_factory=dict)
    released: asyncio.Event = field(default_factory=asyncio.Event)

    def is_running(self) -> bool:
        if self.task is not None:
            return not self.task.done()
        return self.phase in {"starting", "accepted"}

    def ownership(self) -> ExecutionOwnership:
        return ExecutionOwnership(
            session_id=self.chat_id,
            run_id=self.run_id,
            occupancy_id=self.occupancy_id,
            generation=self.generation,
        )

    def elapsed_seconds(self) -> float:
        return max(0.0, (_utc_now() - self.started_at).total_seconds())


@dataclass
class ActiveQueryRegistry:
    _by_chat: dict[str, ActiveQuery] = field(default_factory=dict)
    _sessions: dict[str, list[Any]] = field(default_factory=dict)
    _by_user: dict[str, set[str]] = field(default_factory=dict)
    _review_holds: dict[str, str] = field(default_factory=dict)
    _generations: dict[str, int] = field(default_factory=dict)

    def _next_generation(self, chat_id: str) -> int:
        gen = self._generations.get(chat_id, 0) + 1
        self._generations[chat_id] = gen
        return gen

    def hold_for_review(self, source_id: str, review_id: str) -> bool:
        """Lock the source for a review run; refuse when either side is already busy."""
        holder = self.review_holder(source_id)
        if (holder is not None and holder != review_id) or self.is_running(source_id):
            return False
        self._review_holds[source_id] = review_id
        return True

    def release_review(self, source_id: str, review_id: str) -> None:
        if self._review_holds.get(source_id) == review_id:
            self._review_holds.pop(source_id, None)

    def review_holder(self, source_id: str) -> str | None:
        """Review chat currently running against ``source_id``, if any."""
        review_id = self._review_holds.get(source_id)
        if review_id is None:
            return None
        if not self.is_running(review_id):
            self._review_holds.pop(source_id, None)
            return None
        return review_id

    def attach_session(self, chat_id: str, query_session: QuerySession) -> None:
        attached = self._sessions.setdefault(chat_id, [])
        attached[:] = [item for item in attached if item is not query_session]
        attached.append(query_session)

    def detach_session(self, chat_id: str, query_session: QuerySession | None = None) -> None:
        if query_session is None:
            self._sessions.pop(chat_id, None)
            return
        attached = self._sessions.get(chat_id)
        if not attached:
            return
        remaining = [item for item in attached if item is not query_session]
        if remaining:
            self._sessions[chat_id] = remaining
        else:
            self._sessions.pop(chat_id, None)

    def session(self, chat_id: str) -> QuerySession | None:
        attached = self._sessions.get(chat_id)
        return attached[-1] if attached else None

    def sessions(self, chat_id: str) -> list[QuerySession]:
        return list(self._sessions.get(chat_id, ()))

    def invalidate_sessions(self, chat_id: str, *, exclude: QuerySession | None = None) -> int:
        """Drop hydrated in-memory transcripts on every live session watching ``chat_id``."""
        count = 0
        for qs in self.sessions(chat_id):
            if exclude is not None and qs is exclude:
                continue
            qs.invalidate_context(chat_id)
            count += 1
        return count

    def claim(
        self,
        chat_id: str,
        *,
        cancel_signal: CancelSignal,
        query_session: QuerySession | None = None,
        user_id: str = "",
        project_id: str | None = None,
        turn_message_id: str | None = None,
        protect_from_task_cancel: bool = False,
    ) -> ActiveQuery:
        """Occupy an idle session, or raise :class:`SessionBusyError`."""
        if self.is_running(chat_id) or self.review_holder(chat_id) is not None:
            raise SessionBusyError(chat_id)
        entry, _ = self.occupy(
            chat_id,
            cancel_signal=cancel_signal,
            query_session=query_session,
            user_id=user_id,
            project_id=project_id,
            turn_message_id=turn_message_id,
            protect_from_task_cancel=protect_from_task_cancel,
        )
        return entry

    def occupy(
        self,
        chat_id: str,
        *,
        cancel_signal: CancelSignal,
        query_session: QuerySession | None = None,
        user_id: str = "",
        project_id: str | None = None,
        turn_message_id: str | None = None,
        protect_from_task_cancel: bool = False,
    ) -> tuple[ActiveQuery, asyncio.Task[Any] | None]:
        """Claim the session before any await. Cancels a prior live task (does not wait)."""
        previous = self._by_chat.get(chat_id)
        prev_task: asyncio.Task[Any] | None = None
        if previous is not None:
            previous.cancel_signal.cancel()
            if previous.task is not None and not previous.task.done():
                previous.task.cancel()
                prev_task = previous.task
            self._forget(chat_id)
        entry = ActiveQuery(
            chat_id=chat_id,
            cancel_signal=cancel_signal,
            task=None,
            generation=self._next_generation(chat_id),
            phase="starting",
            query_session=query_session,
            user_id=user_id,
            project_id=project_id,
            turn_message_id=turn_message_id,
            protect_from_task_cancel=protect_from_task_cancel,
        )
        self._by_chat[chat_id] = entry
        if user_id:
            self._by_user.setdefault(user_id, set()).add(chat_id)
        return entry, prev_task

    def holds(self, chat_id: str, occupancy_id: str) -> bool:
        entry = self.get(chat_id)
        return entry is not None and entry.occupancy_id == occupancy_id

    def bind(
        self,
        chat_id: str,
        *,
        task: asyncio.Task[Any],
        cancel_signal: CancelSignal,
        correlation_id: str | None = None,
        query_session: QuerySession | None = None,
        user_id: str = "",
        project_id: str | None = None,
        run_id: str = "",
        occupancy_id: str | None = None,
    ) -> ActiveQuery | None:
        if occupancy_id is not None:
            existing = self._by_chat.get(chat_id)
            if existing is None or existing.occupancy_id != occupancy_id:
                return None
            existing.task = task
            existing.cancel_signal = cancel_signal
            existing.phase = "running"
            if correlation_id is not None:
                existing.correlation_id = correlation_id
            if query_session is not None:
                existing.query_session = query_session
            if user_id:
                existing.user_id = user_id
                self._by_user.setdefault(user_id, set()).add(chat_id)
            if project_id is not None:
                existing.project_id = project_id
            if run_id:
                existing.run_id = run_id
            return existing

        previous = self._by_chat.get(chat_id)
        if (
            previous is not None
            and previous.task is not None
            and not previous.task.done()
            and previous.task is not task
        ):
            previous.cancel_signal.cancel()
            previous.task.cancel()
        self._forget(chat_id)
        entry = ActiveQuery(
            chat_id=chat_id,
            cancel_signal=cancel_signal,
            task=task,
            generation=self._next_generation(chat_id),
            correlation_id=correlation_id,
            query_session=query_session,
            user_id=user_id,
            project_id=project_id,
            run_id=run_id,
            phase="running",
        )
        self._by_chat[chat_id] = entry
        if user_id:
            self._by_user.setdefault(user_id, set()).add(chat_id)
        return entry

    def get(self, chat_id: str) -> ActiveQuery | None:
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return None
        if not entry.is_running():
            self._forget(chat_id)
            return None
        return entry

    def is_running(self, chat_id: str) -> bool:
        return self.get(chat_id) is not None

    def set_correlation(self, chat_id: str, correlation_id: str) -> None:
        entry = self._by_chat.get(chat_id)
        if entry is not None:
            entry.correlation_id = correlation_id

    def set_run_id(
        self,
        chat_id: str,
        run_id: str,
        *,
        occupancy_id: str | None = None,
    ) -> None:
        """Attach the persisted ``agent_runs`` id once the turn really starts."""
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return
        if occupancy_id is not None and entry.occupancy_id != occupancy_id:
            return
        entry.run_id = run_id

    def holds_ownership(
        self,
        chat_id: str,
        *,
        occupancy_id: str,
        generation: int | None = None,
        run_id: str | None = None,
    ) -> bool:
        """True iff *occupancy_id* still holds live, unrevoked execution ownership."""
        entry = self._by_chat.get(chat_id)
        if entry is None or entry.ownership_revoked:
            return False
        if entry.occupancy_id != occupancy_id:
            return False
        if generation is not None and generation > 0 and entry.generation != generation:
            return False
        return not (run_id and entry.run_id and entry.run_id != run_id)

    def revoke_ownership(
        self,
        chat_id: str,
        *,
        run_id: str | None = None,
        occupancy_id: str | None = None,
        reason: str = "ownership_lost",
    ) -> bool:
        """Revoke active execution ownership and cancel the superseded task immediately."""
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return False
        if occupancy_id is not None and entry.occupancy_id != occupancy_id:
            return False
        if run_id is not None and entry.run_id != run_id:
            return False
        entry.ownership_revoked = True
        entry.cancel_signal.cancel(reason=reason)
        if not entry.settling:
            cancelling = getattr(entry.task, "cancelling", None)
            if (
                entry.task is not None
                and not entry.task.done()
                and (cancelling is None or cancelling() == 0)
            ):
                entry.task.cancel()
        return True

    def active_run_ids(self) -> list[str]:
        """Run ids of all live, unrevoked turns currently owned by this process."""
        return list(
            dict.fromkeys(
                entry.run_id
                for entry in self.snapshot()
                if entry.run_id and not entry.ownership_revoked
            )
        )

    def set_status(
        self,
        chat_id: str,
        *,
        phase: str,
        iteration: int,
        tool_name: str | None = None,
    ) -> None:
        entry = self._by_chat.get(chat_id)
        if entry is not None and entry.phase != "starting" and not entry.settling:
            entry.phase = phase
            entry.iteration = iteration
            if phase == "tools":
                if tool_name is not None:
                    entry.tool_name = tool_name
            else:
                entry.tool_name = None
            if phase == "llm":
                entry.pending_tool_calls.clear()

    def record_pending_tool(self, chat_id: str, payload: dict[str, Any]) -> None:
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return
        key = str(payload.get("tool_call_id") or payload.get("id") or "").strip()
        if not key:
            return
        entry.pending_tool_calls[key] = dict(payload)

    def resolve_pending_tool(self, chat_id: str, tool_call_id: str | None) -> None:
        entry = self._by_chat.get(chat_id)
        if entry is None or not tool_call_id:
            return
        entry.pending_tool_calls.pop(str(tool_call_id), None)

    def start_round_stream(self, chat_id: str, item_id: str) -> None:
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return
        entry.streaming_item_id = item_id
        entry.streaming_text = ""
        entry.streaming_text_done = False
        entry.streaming_reasoning = ""
        entry.streaming_reasoning_done = False

    def append_streaming_text(
        self, chat_id: str, chunk: str, complete: bool, *, item_id: str | None = None
    ) -> None:
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return
        if item_id:
            entry.streaming_item_id = item_id
        if chunk:
            entry.streaming_reasoning_done = True
            entry.streaming_text += chunk
            entry.streaming_text_done = False
        if complete:
            entry.streaming_text_done = True

    def append_streaming_reasoning(
        self, chat_id: str, chunk: str, complete: bool, *, item_id: str | None = None
    ) -> None:
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return
        if item_id:
            entry.streaming_item_id = item_id
        if chunk:
            if entry.streaming_reasoning_done:
                entry.streaming_reasoning = chunk
                entry.streaming_reasoning_done = False
            else:
                entry.streaming_reasoning += chunk
        if complete:
            entry.streaming_reasoning_done = True

    def reset_round_stream(self, chat_id: str) -> None:
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return
        entry.streaming_item_id = None
        entry.streaming_text = ""
        entry.streaming_text_done = False
        entry.streaming_reasoning = ""
        entry.streaming_reasoning_done = False

    def update_subagent_state(
        self,
        chat_id: str,
        *,
        run_id: str,
        agent_id: str,
        status: str,
        agent_name: str | None = None,
        session_id: str | None = None,
        parent_run_id: str | None = None,
        parent_tool_call_id: str | None = None,
        resumed_from: str | None = None,
        output: str | None = None,
    ) -> None:
        entry = self._by_chat.get(chat_id)
        rid = (run_id or "").strip()
        if entry is None or not rid:
            return
        cur = dict(entry.subagent_live.get(rid) or {})
        cur["run_id"] = rid
        if agent_id:
            cur["agent_id"] = agent_id
        if agent_name:
            cur["agent_name"] = agent_name
        if session_id:
            cur["session_id"] = session_id
        if parent_run_id:
            cur["parent_run_id"] = parent_run_id
        if parent_tool_call_id:
            cur["parent_tool_call_id"] = parent_tool_call_id
        if resumed_from:
            cur["resumed_from"] = resumed_from
        if output is not None:
            cur["output"] = output
        if status:
            cur["status"] = status
        entry.subagent_live[rid] = cur

    def update_subagent_progress(
        self,
        chat_id: str,
        *,
        run_id: str,
        agent_id: str,
        message: dict[str, Any],
    ) -> None:
        entry = self._by_chat.get(chat_id)
        rid = (run_id or "").strip()
        if entry is None or not rid or not isinstance(message, dict):
            return
        style = str(message.get("display_style") or "")
        mtype = str(message.get("message_type") or "")
        if style == "thinking" or mtype == "thinking":
            return
        is_tool = mtype in {"tool_call", "tool_result"} or style in {"tool_call", "tool_result"}
        if not is_tool and not str(message.get("display_content") or "").strip():
            return
        cur = dict(entry.subagent_live.get(rid) or {})
        cur["run_id"] = rid
        if agent_id:
            cur["agent_id"] = agent_id
        cur.setdefault("status", "running")
        cur["progress"] = dict(message)
        entry.subagent_live[rid] = cur

    def unprotect(self, chat_id: str, *, occupancy_id: str | None = None) -> bool:
        """Allow task cancellation once commit-critical writes (e.g. replace_turn) land."""
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return False
        if occupancy_id is not None and entry.occupancy_id != occupancy_id:
            return False
        entry.protect_from_task_cancel = False
        return True

    def mark_settling(self, chat_id: str, *, occupancy_id: str | None = None) -> None:
        """Mark the turn as draining terminal cleanup so repeat cancels cannot abort DB writes."""
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return
        if occupancy_id is not None and entry.occupancy_id != occupancy_id:
            return
        entry.settling = True
        entry.phase = "settling"

    def cancel(
        self,
        chat_id: str,
        *,
        force: bool = False,
        reason: str = "",
        occupancy_id: str | None = None,
    ) -> bool:
        entry = self.get(chat_id)
        if entry is None:
            return False
        if occupancy_id is not None and entry.occupancy_id != occupancy_id:
            return False
        entry.cancel_signal.cancel(reason=reason)
        if entry.settling:
            return True
        if entry.protect_from_task_cancel and not force:
            return True
        if entry.task is not None and not entry.started:
            # Avoid aborting the coroutine before its first step (where finally wouldn't run);
            # _run() immediately observes cancel_signal on entry and closes DB state cleanly.
            return True
        cancelling = getattr(entry.task, "cancelling", None)
        if (
            entry.task is not None
            and not entry.task.done()
            and (cancelling is None or cancelling() == 0)
        ):
            entry.task.cancel()
        return True

    def cancel_for_user(self, user_id: str, *, force: bool = True) -> list[str]:
        """Cancel every in-flight turn owned by *user_id* (e.g. account ban/disable)."""
        cancelled: list[str] = []
        for entry in self.list_for_user(user_id):
            self.cancel(entry.chat_id, force=force)
            cancelled.append(entry.chat_id)
        return cancelled

    def clear(
        self,
        chat_id: str,
        *,
        task: asyncio.Task[Any] | None = None,
        occupancy_id: str | None = None,
    ) -> None:
        entry = self._by_chat.get(chat_id)
        if entry is None:
            return
        if occupancy_id is not None and entry.occupancy_id != occupancy_id:
            return
        if task is not None and entry.task is not task:
            return
        self._forget(chat_id)

    def snapshot(self) -> list[ActiveQuery]:
        """Every still-running entry, pruning finished tasks on the way."""
        for chat_id in list(self._by_chat):
            self.get(chat_id)
        return list(self._by_chat.values())

    def list_for_user(self, user_id: str) -> list[ActiveQuery]:
        for chat_id in list(self._by_user.get(user_id, set())):
            self.get(chat_id)
        return [
            entry
            for chat_id in self._by_user.get(user_id, set())
            if (entry := self._by_chat.get(chat_id)) is not None
        ]

    def active_count(self) -> int:
        return len(self.snapshot())

    def active_user_count(self) -> int:
        return len({entry.user_id for entry in self.snapshot() if entry.user_id})

    async def wait_released(
        self, chat_id: str, occupancy_id: str, *, timeout: float | None = 5.0
    ) -> bool:
        """Wait until *occupancy_id* is no longer active on *chat_id* (works when task is None)."""
        entry = self.get(chat_id)
        if entry is None or entry.occupancy_id != occupancy_id:
            return True
        try:
            if timeout is None:
                await entry.released.wait()
            else:
                await asyncio.wait_for(entry.released.wait(), timeout=timeout)
        except TimeoutError:
            return False
        current = self.get(chat_id)
        return current is None or current.occupancy_id != occupancy_id

    def _forget(self, chat_id: str) -> None:
        entry = self._by_chat.pop(chat_id, None)
        if entry is None:
            return
        entry.released.set()
        if not entry.user_id:
            return
        chats = self._by_user.get(entry.user_id)
        if chats is None:
            return
        chats.discard(chat_id)
        if not chats:
            self._by_user.pop(entry.user_id, None)
