"""Unified per-turn event sink translating orchestration callbacks into StreamEvents (RT-3.1)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from core.messages.models import DisplayMessage, UnifiedMessage, is_user_visible
from core.messages.models import MessageType as CoreMessageType
from core.runtime.active import ActiveQueryRegistry
from core.runtime.events import StreamEvent, StreamPublisher
from core.runtime.snapshot import _normalize_run_state
from core.tools.base import CancelSignal

EmitFn = Callable[[StreamEvent], Awaitable[None]]


def resolved_model_payload(resolved: Any | None) -> dict[str, Any] | None:
    """Serialize a ``ResolvedModel`` into the canonical StreamEvent payload shape."""
    if resolved is None:
        return None
    return {
        "model_id": resolved.model_id,
        "selection_id": resolved.selection_id,
        "credential_source": resolved.credential_source,
        "wire_model": resolved.api_model(),
        "provider_id": resolved.provider_id,
        "route_reason": resolved.route_reason,
        "was_auto": resolved.was_auto,
        "selection_source": resolved.selection_source,
    }


class TurnEventEmitter:
    """Consolidates per-turn orchestration callbacks onto one canonical StreamEvent sink.

    Maintains ``ActiveQueryRegistry`` ephemeral live state (streaming text/reasoning,
    pending tool calls, live sub-agent status) in lockstep with emitted ``StreamEvent``s
    so reconnect ``stream.snapshot`` parity is preserved automatically.
    """

    def __init__(
        self,
        *,
        chat_id: str,
        run_id: str,
        emit: EmitFn,
        publisher: StreamPublisher | None = None,
        active_queries: ActiveQueryRegistry | None = None,
        cancel_signal: CancelSignal | None = None,
        flush_outbound: Callable[[], Awaitable[None]] | None = None,
        on_user_message_persisted: Callable[[], None] | None = None,
    ) -> None:
        self._chat_id = str(chat_id)
        self.run_id = run_id
        self._emit = emit
        self._publisher = publisher or StreamPublisher()
        self._active_queries = active_queries
        self._cancel_signal = cancel_signal
        self._flush_outbound = flush_outbound
        self._on_user_message_persisted = on_user_message_persisted
        self._current_item_id: str | None = None
        self._item_started_sent = False

    def set_run_id(self, run_id: str) -> None:
        self.run_id = run_id

    async def _flush(self) -> None:
        if self._flush_outbound is not None:
            await self._flush_outbound()

    async def on_round_started(self, item_id: str) -> None:
        self._current_item_id = item_id
        self._item_started_sent = False
        if self._active_queries is not None:
            self._active_queries.start_round_stream(self._chat_id, item_id)

    async def _ensure_item_started(self) -> str:
        if not self._current_item_id:
            self._current_item_id = f"msg_{uuid4().hex[:12]}"
        if not self._item_started_sent:
            self._item_started_sent = True
            await self._emit(
                self._publisher.item_started(
                    session_id=self._chat_id,
                    run_id=self.run_id,
                    item_id=self._current_item_id,
                    message_type=CoreMessageType.ASSISTANT_RESPONSE.value,
                )
            )
        return self._current_item_id

    async def on_text_delta(self, chunk: str, complete: bool) -> None:
        if self._cancel_signal is not None and self._cancel_signal.cancelled:
            return
        if not chunk and not self._item_started_sent:
            return
        item_id = await self._ensure_item_started()
        if self._active_queries is not None:
            self._active_queries.append_streaming_text(
                self._chat_id, chunk, complete, item_id=item_id
            )
        await self._flush()
        await self._emit(
            self._publisher.item_delta(
                session_id=self._chat_id,
                run_id=self.run_id,
                item_id=item_id,
                channel="text",
                delta=chunk,
                done=complete,
            )
        )

    async def on_reasoning_delta(self, chunk: str, complete: bool) -> None:
        if self._cancel_signal is not None and self._cancel_signal.cancelled:
            return
        if not chunk and not self._item_started_sent:
            return
        item_id = await self._ensure_item_started()
        if self._active_queries is not None:
            self._active_queries.append_streaming_reasoning(
                self._chat_id, chunk, complete, item_id=item_id
            )
        await self._flush()
        await self._emit(
            self._publisher.item_delta(
                session_id=self._chat_id,
                run_id=self.run_id,
                item_id=item_id,
                channel="reasoning",
                delta=chunk,
                done=complete,
            )
        )

    async def on_route_degraded(self, previous: Any, current: Any, route_reason: str) -> None:
        await self._emit(
            self._publisher.session_updated(
                session_id=self._chat_id,
                selection=previous.model_id,
                resolved_model=resolved_model_payload(current),
                degraded_from=resolved_model_payload(previous),
                route_reason=route_reason,
            )
        )

    async def on_status(
        self,
        *,
        phase: str,
        iteration: int,
        tool_name: str | None = None,
    ) -> None:
        if self._active_queries is not None:
            self._active_queries.set_status(
                self._chat_id,
                phase=phase,
                iteration=iteration,
                tool_name=tool_name,
            )
        state = "waiting_subagents" if phase == "waiting_subagents" else "running"
        await self._emit(
            self._publisher.run_state(
                session_id=self._chat_id,
                run_id=self.run_id,
                state=state,
                phase=phase,
                iteration=iteration,
                tool_name=tool_name,
            )
        )

    async def on_user_message(self, user_message: UnifiedMessage) -> None:
        if self._on_user_message_persisted is not None:
            self._on_user_message_persisted()
        await self._emit(
            self._publisher.full_message(
                DisplayMessage.from_unified(user_message),
                session_id=self._chat_id,
                run_id=self.run_id,
            )
        )

    async def on_display_message(self, message: DisplayMessage) -> None:
        await self._flush()
        if message.message_type == CoreMessageType.ASSISTANT_RESPONSE:
            self._current_item_id = None
            self._item_started_sent = False
            if self._active_queries is not None:
                self._active_queries.reset_round_stream(self._chat_id)
        elif (
            message.message_type == CoreMessageType.TOOL_RESULT and self._active_queries is not None
        ):
            self._active_queries.resolve_pending_tool(self._chat_id, message.tool_call_id)
        if not is_user_visible(message):
            return
        if message.message_type == CoreMessageType.TOOL_CALL:
            if self._active_queries is not None:
                self._active_queries.record_pending_tool(
                    self._chat_id, message.model_dump(mode="json")
                )
            await self._emit(
                self._publisher.item_started(
                    session_id=self._chat_id,
                    run_id=self.run_id,
                    item_id=message.id,
                    message_type=CoreMessageType.TOOL_CALL.value,
                    display_content=message.display_content,
                    display_style=message.display_style,
                    tool_name=message.tool_name,
                    tool_call_id=message.tool_call_id,
                    data=message.data,
                    created_at=message.created_at,
                )
            )
            return
        await self._emit(
            self._publisher.full_message(
                message,
                session_id=self._chat_id,
                run_id=self.run_id,
            )
        )

    async def on_subagent_event(self, event: dict[str, Any]) -> None:
        """Translate sub-agent status/message dicts into isolated StreamEvents."""
        action = str(event.get("action") or "")
        sub_run_id = str(event.get("run_id") or "")
        agent_id = str(event.get("agent_id") or "")
        agent_name = event.get("agent_name")
        parent_run_id = event.get("parent_run_id")
        parent_tool_call_id = event.get("parent_tool_call_id")
        resumed_from = event.get("resumed_from")
        child_sid = str(event.get("session_id") or "") or (
            f"web_sub_{sub_run_id}" if sub_run_id else self._chat_id
        )
        if action in {"start", "end"}:
            status_ev = _normalize_run_state(str(event.get("status") or "running"))
            output_ev = event.get("output")
            if self._active_queries is not None:
                self._active_queries.update_subagent_state(
                    self._chat_id,
                    run_id=sub_run_id,
                    agent_id=agent_id,
                    status=status_ev,
                    agent_name=str(agent_name) if agent_name else None,
                    session_id=child_sid,
                    parent_run_id=str(parent_run_id) if parent_run_id else None,
                    parent_tool_call_id=str(parent_tool_call_id) if parent_tool_call_id else None,
                    resumed_from=str(resumed_from) if resumed_from else None,
                    output=str(output_ev) if isinstance(output_ev, str) else None,
                )
            await self._emit(
                self._publisher.run_state(
                    session_id=child_sid,
                    root_session_id=self._chat_id,
                    run_id=sub_run_id,
                    parent_tool_call_id=str(parent_tool_call_id) if parent_tool_call_id else None,
                    state=status_ev,
                    agent_id=agent_id or None,
                    agent_name=str(agent_name) if agent_name else None,
                    parent_run_id=str(parent_run_id) if parent_run_id else None,
                    resumed_from=str(resumed_from) if resumed_from else None,
                    output=str(output_ev) if isinstance(output_ev, str) else None,
                )
            )
            return
        if action == "message":
            message = event.get("message")
            if not isinstance(message, dict):
                return
            msg_sid = str(message.get("session_id") or "") or child_sid
            if self._active_queries is not None:
                self._active_queries.update_subagent_progress(
                    self._chat_id,
                    run_id=sub_run_id,
                    agent_id=agent_id,
                    message=message,
                )
            msg_payload = {
                **message,
                "session_id": msg_sid,
                "agent_id": agent_id or message.get("agent_id"),
                "run_id": sub_run_id or message.get("run_id"),
            }
            await self._emit(
                self._publisher.full_message(
                    msg_payload,
                    session_id=msg_sid,
                    root_session_id=self._chat_id,
                    run_id=sub_run_id or None,
                    parent_tool_call_id=str(parent_tool_call_id) if parent_tool_call_id else None,
                )
            )
