"""Transport-agnostic StreamEvent contract.

Every server→client push event across Web SSE/WebSocket, Desktop IPC, and headless
Python subscriptions shares this exact envelope and 11 orthogonal event types.
Main-session and sub-agent streams share the same ``item.*`` and ``run.state``
contract and are strictly isolated by top-level
``(session_id, root_session_id, run_id, parent_tool_call_id)`` coordinates.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from core.messages.models import DisplayMessage

SUPPORTED_LANGUAGES = ("zh-CN", "en-US")


class StreamEventType(StrEnum):
    STREAM_SNAPSHOT = "stream.snapshot"
    ITEM_STARTED = "item.started"
    ITEM_DELTA = "item.delta"
    ITEM_COMPLETED = "item.completed"
    RUN_STATE = "run.state"
    TURN_REPLACED = "turn.replaced"
    SESSION_UPDATED = "session.updated"
    NOTICE = "notice"
    PERMISSION_UPDATED = "permission.updated"
    ACTIVITY_SEEN = "activity.seen"
    AUTH_REVOKED = "auth.revoked"


def new_event_id() -> str:
    return f"evt_{uuid4().hex[:12]}"


def _utc_iso() -> str:
    return datetime.now(UTC).isoformat()


class StreamEvent(BaseModel):
    seq: int = Field(default=0, ge=0)
    event_id: str = Field(default_factory=new_event_id)
    type: StreamEventType
    timestamp: str = Field(default_factory=_utc_iso)
    session_id: str
    root_session_id: str
    run_id: str | None = None
    parent_tool_call_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    model_config = {"extra": "forbid"}


class StreamEventBuilder:
    """Canonical factory for every StreamEvent variant (single source of truth)."""

    def snapshot(
        self,
        *,
        session_id: str,
        snapshot_seq: int,
        messages: list[dict[str, Any]],
        streaming_items: list[dict[str, Any]],
        active_runs: list[dict[str, Any]],
        pending_permissions: list[dict[str, Any]],
        has_more: bool = False,
        oldest_index: int | None = None,
        total: int | None = None,
        querying: bool = False,
        mounted_mcp: list[dict[str, Any]] | None = None,
        preferences: dict[str, Any] | None = None,
        queued_messages: list[dict[str, Any]] | None = None,
    ) -> StreamEvent:
        payload: dict[str, Any] = {
            "snapshot_seq": snapshot_seq,
            "messages": messages,
            "streaming_items": streaming_items,
            "active_runs": active_runs,
            "pending_permissions": pending_permissions,
            "has_more": has_more,
            "oldest_index": oldest_index,
            "querying": querying,
        }
        if total is not None:
            payload["total"] = total
        if mounted_mcp is not None:
            payload["mounted_mcp"] = mounted_mcp
        if preferences is not None:
            payload["preferences"] = preferences
        if queued_messages is not None:
            payload["queued_messages"] = list(queued_messages)
        return StreamEvent(
            type=StreamEventType.STREAM_SNAPSHOT,
            session_id=session_id,
            root_session_id=session_id,
            payload=payload,
        )

    def item_started(
        self,
        *,
        session_id: str,
        root_session_id: str | None = None,
        run_id: str | None = None,
        parent_tool_call_id: str | None = None,
        item_id: str,
        message_type: str,
        display_content: str = "",
        display_style: str | None = None,
        tool_name: str | None = None,
        tool_call_id: str | None = None,
        data: dict[str, Any] | None = None,
        created_at: str | None = None,
    ) -> StreamEvent:
        payload: dict[str, Any] = {
            "item_id": item_id,
            "message_type": message_type,
        }
        if display_content:
            payload["display_content"] = display_content
        if display_style:
            payload["display_style"] = display_style
        if tool_name is not None:
            payload["tool_name"] = tool_name
        if tool_call_id is not None:
            payload["tool_call_id"] = tool_call_id
        if data:
            payload["data"] = data
        if created_at is not None:
            payload["created_at"] = created_at
        return StreamEvent(
            type=StreamEventType.ITEM_STARTED,
            session_id=session_id,
            root_session_id=root_session_id or session_id,
            run_id=run_id,
            parent_tool_call_id=parent_tool_call_id,
            payload=payload,
        )

    def item_delta(
        self,
        *,
        session_id: str,
        root_session_id: str | None = None,
        run_id: str | None = None,
        parent_tool_call_id: str | None = None,
        item_id: str,
        channel: str = "text",
        delta: str,
        done: bool = False,
    ) -> StreamEvent:
        payload: dict[str, Any] = {
            "item_id": item_id,
            "channel": channel,
            "delta": delta,
        }
        if done:
            payload["done"] = True
        return StreamEvent(
            type=StreamEventType.ITEM_DELTA,
            session_id=session_id,
            root_session_id=root_session_id or session_id,
            run_id=run_id,
            parent_tool_call_id=parent_tool_call_id,
            payload=payload,
        )

    def item_completed(
        self,
        *,
        item: DisplayMessage | dict[str, Any],
        session_id: str | None = None,
        root_session_id: str | None = None,
        run_id: str | None = None,
        parent_tool_call_id: str | None = None,
    ) -> StreamEvent:
        item_dict = item.model_dump(mode="json") if isinstance(item, DisplayMessage) else dict(item)
        sid = session_id or str(item_dict.get("session_id") or "")
        return StreamEvent(
            type=StreamEventType.ITEM_COMPLETED,
            session_id=sid,
            root_session_id=root_session_id or sid,
            run_id=run_id,
            parent_tool_call_id=parent_tool_call_id,
            payload={"item": item_dict},
        )

    def run_state(
        self,
        *,
        session_id: str,
        root_session_id: str | None = None,
        run_id: str | None = None,
        parent_tool_call_id: str | None = None,
        state: str,
        phase: str | None = None,
        iteration: int | None = None,
        tool_name: str | None = None,
        agent_id: str | None = None,
        agent_name: str | None = None,
        parent_run_id: str | None = None,
        resumed_from: str | None = None,
        project_id: str | None = None,
        started_at: str | None = None,
        ended_at: str | None = None,
        output: str | None = None,
        resolved_model: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> StreamEvent:
        payload: dict[str, Any] = {"state": state}
        if phase is not None:
            payload["phase"] = phase
        if iteration is not None:
            payload["iteration"] = iteration
        if tool_name is not None:
            payload["tool_name"] = tool_name
        if agent_id is not None:
            payload["agent_id"] = agent_id
        if agent_name is not None:
            payload["agent_name"] = agent_name
        if parent_run_id is not None:
            payload["parent_run_id"] = parent_run_id
        if resumed_from is not None:
            payload["resumed_from"] = resumed_from
        if project_id is not None:
            payload["project_id"] = project_id
        if started_at is not None:
            payload["started_at"] = started_at
        if ended_at is not None:
            payload["ended_at"] = ended_at
        if output is not None:
            payload["output"] = output
        if resolved_model is not None:
            payload["resolved_model"] = resolved_model
        if error is not None:
            payload["error"] = error
        return StreamEvent(
            type=StreamEventType.RUN_STATE,
            session_id=session_id,
            root_session_id=root_session_id or session_id,
            run_id=run_id,
            parent_tool_call_id=parent_tool_call_id,
            payload=payload,
        )

    def turn_replaced(
        self,
        *,
        session_id: str,
        message_id: str,
        replaces_message_id: str,
        user_message: dict[str, Any],
        removed_message_ids: list[str],
        cancelled_jobs: list[dict[str, Any]],
        cancel_failures: list[dict[str, Any]],
    ) -> StreamEvent:
        return StreamEvent(
            type=StreamEventType.TURN_REPLACED,
            session_id=session_id,
            root_session_id=session_id,
            payload={
                "message_id": message_id,
                "replaces_message_id": replaces_message_id,
                "user_message": user_message,
                "removed_message_ids": removed_message_ids,
                "cancelled_jobs": cancelled_jobs,
                "cancel_failures": cancel_failures,
            },
        )

    def session_updated(
        self,
        *,
        session_id: str,
        title: str | None = None,
        selection: str | None = None,
        thinking_payload: dict[str, Any] | None = None,
        route_reason: str | None = None,
        resolved_model: dict[str, Any] | None = None,
        degraded_from: dict[str, Any] | None = None,
        mounted_mcp: list[dict[str, Any]] | None = None,
        job: dict[str, Any] | None = None,
        workspace_paths: list[str] | None = None,
        queued_messages: list[dict[str, Any]] | None = None,
    ) -> StreamEvent:
        payload: dict[str, Any] = {}
        if title is not None:
            payload["title"] = title
        if selection is not None:
            payload["selection"] = selection
        if thinking_payload is not None:
            payload["thinking_payload"] = thinking_payload
        if route_reason is not None:
            payload["route_reason"] = route_reason
        if resolved_model is not None:
            payload["resolved_model"] = resolved_model
        if degraded_from is not None:
            payload["degraded_from"] = degraded_from
        if mounted_mcp is not None:
            payload["mounted_mcp"] = mounted_mcp
        if job is not None:
            payload["job"] = job
        if workspace_paths is not None:
            payload["workspace_paths"] = list(workspace_paths)
        if queued_messages is not None:
            payload["queued_messages"] = list(queued_messages)
        return StreamEvent(
            type=StreamEventType.SESSION_UPDATED,
            session_id=session_id,
            root_session_id=session_id,
            payload=payload,
        )

    def notice(
        self,
        *,
        message: str,
        level: str = "info",
        session_id: str = "",
        code: str | None = None,
        title: str | None = None,
        details: dict[str, Any] | None = None,
        notification_id: str | None = None,
    ) -> StreamEvent:
        payload: dict[str, Any] = {"level": level, "message": message}
        if code is not None:
            payload["code"] = code
        if title is not None:
            payload["title"] = title
        if details is not None:
            payload["details"] = details
        if notification_id is not None:
            payload["notification_id"] = notification_id
        return StreamEvent(
            type=StreamEventType.NOTICE,
            session_id=session_id,
            root_session_id=session_id,
            payload=payload,
        )

    def permission_updated(
        self,
        *,
        session_id: str,
        status: str,
        request_id: str,
        request: dict[str, Any] | None = None,
        decision: bool | None = None,
        default: bool | None = None,
        run_id: str | None = None,
    ) -> StreamEvent:
        payload: dict[str, Any] = {
            "status": status,
            "request_id": request_id,
        }
        if request is not None:
            payload["request"] = request
        if decision is not None:
            payload["decision"] = decision
        if default is not None:
            payload["default"] = default
        return StreamEvent(
            type=StreamEventType.PERMISSION_UPDATED,
            session_id=session_id,
            root_session_id=session_id,
            run_id=run_id,
            payload=payload,
        )

    def activity_seen(self, *, session_id: str, run_id: str) -> StreamEvent:
        return StreamEvent(
            type=StreamEventType.ACTIVITY_SEEN,
            session_id=session_id,
            root_session_id=session_id,
            run_id=run_id,
            payload={"session_id": session_id, "run_id": run_id},
        )

    def auth_revoked(self, *, reason: str, message: str | None = None) -> StreamEvent:
        payload: dict[str, Any] = {"reason": reason}
        if message:
            payload["message"] = message
        return StreamEvent(
            type=StreamEventType.AUTH_REVOKED,
            session_id="",
            root_session_id="",
            payload=payload,
        )


class StreamPublisher:
    """Facade delegating all server→client pushes to StreamEventBuilder."""

    def __init__(self) -> None:
        self._builder = StreamEventBuilder()

    def snapshot(self, **kwargs: Any) -> StreamEvent:
        return self._builder.snapshot(**kwargs)

    def item_started(self, **kwargs: Any) -> StreamEvent:
        return self._builder.item_started(**kwargs)

    def item_delta(self, **kwargs: Any) -> StreamEvent:
        return self._builder.item_delta(**kwargs)

    def full_message(
        self,
        message: DisplayMessage | dict[str, Any],
        *,
        session_id: str | None = None,
        root_session_id: str | None = None,
        run_id: str | None = None,
        parent_tool_call_id: str | None = None,
    ) -> StreamEvent:
        return self._builder.item_completed(
            item=message,
            session_id=session_id,
            root_session_id=root_session_id,
            run_id=run_id,
            parent_tool_call_id=parent_tool_call_id,
        )

    def run_state(self, **kwargs: Any) -> StreamEvent:
        return self._builder.run_state(**kwargs)

    def turn_replaced(self, **kwargs: Any) -> StreamEvent:
        return self._builder.turn_replaced(**kwargs)

    def session_updated(self, **kwargs: Any) -> StreamEvent:
        return self._builder.session_updated(**kwargs)

    def notice(self, **kwargs: Any) -> StreamEvent:
        return self._builder.notice(**kwargs)

    def permission_updated(self, **kwargs: Any) -> StreamEvent:
        return self._builder.permission_updated(**kwargs)

    def activity_seen(self, *, session_id: str, run_id: str) -> StreamEvent:
        return self._builder.activity_seen(session_id=session_id, run_id=run_id)

    def auth_revoked(self, *, reason: str, message: str | None = None) -> StreamEvent:
        return self._builder.auth_revoked(reason=reason, message=message)
