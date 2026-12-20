"""Headless permission broker and tool allowlist (RT-3.1).

Publishes canonical ``permission.updated`` StreamEvents directly onto ``EventStreamBus``
and retains pending request state for atomic ``stream.snapshot`` hydration.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from core.auth.models import PermissionRequest
from core.auth.permissions import (
    ALWAYS_CONFIRM_TOOLS,
    PermissionConfirmPort,
    PermissionTimeoutDecision,
    UserDeclinedDecision,
)
from core.auth.tool_allowlist import SCOPE_GLOBAL, SCOPE_SESSION, ToolAllowlistPort
from core.runtime.events import StreamEvent, StreamEventBuilder

if TYPE_CHECKING:
    from core.auth.service import AuthService

_DEFAULT_CHAT = "_default"


class PermissionBroker(PermissionConfirmPort):
    """Transport-agnostic HITL confirmation broker backed by ``EventStreamBus``."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 60.0,
        bus: Any | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._bus = bus
        self._builder = StreamEventBuilder()
        self._pending: dict[str, asyncio.Future[bool]] = {}
        self._pending_ctx: dict[str, tuple[str | None, str | None, str]] = {}
        self._pending_meta: dict[str, tuple[bool, str | None]] = {}
        self._notifiers: dict[str, Callable[[], Awaitable[None]]] = {}
        self._outbound: dict[str, deque[tuple[str, StreamEvent]]] = {}
        self._active_requests: dict[str, dict[str, tuple[dict[str, Any], float | None]]] = {}
        self._timeouts: dict[str, deque[StreamEvent]] = {}

    def bind_bus(self, bus: Any) -> None:
        """Bind the EventStreamBus so permission events fan out directly."""
        self._bus = bus

    def set_outbound_notify(
        self,
        notify: Callable[[], Awaitable[None]] | None,
        *,
        chat_id: str | None = None,
    ) -> None:
        key = chat_id or _DEFAULT_CHAT
        if notify is None:
            self._notifiers.pop(key, None)
        else:
            self._notifiers[key] = notify

    def configure(
        self,
        *,
        timeout_seconds: float | None = None,
    ) -> None:
        if timeout_seconds is not None:
            self._timeout_seconds = float(timeout_seconds)

    def _chat_key(self, request: PermissionRequest) -> str:
        return request.session_id or _DEFAULT_CHAT

    async def request_confirm(self, request: PermissionRequest) -> bool:
        return bool(await self.request_confirm_outcome(request))

    async def request_confirm_outcome(
        self, request: PermissionRequest
    ) -> bool | UserDeclinedDecision | PermissionTimeoutDecision:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        req_id = request.request_id
        self._pending[req_id] = future
        self._pending_ctx[req_id] = (
            request.user_id,
            request.session_id,
            request.tool_name,
        )
        explicit_choice = request.tool_name in ALWAYS_CONFIRM_TOOLS
        allow_remember = bool(request.allow_remember) and not explicit_choice
        self._pending_meta[req_id] = (allow_remember, request.agent_id)
        timeout_seconds = (
            request.timeout_seconds
            if request.timeout_seconds and request.timeout_seconds > 0
            else self._timeout_seconds
        )
        key = self._chat_key(request)
        req_payload: dict[str, Any] = {
            "request_id": req_id,
            "tool_name": request.tool_name,
            "operation": request.operation,
            "parameters": request.parameters,
            "timeout_seconds": None if explicit_choice else timeout_seconds,
            # 超时固定拒绝（不再支持超时自动批准分支）。
            "default_decision": False,
            "allow_remember": allow_remember,
        }
        if request.agent_id:
            req_payload["agent_id"] = request.agent_id
        if request.agent_name:
            req_payload["agent_name"] = request.agent_name
        if request.run_id:
            req_payload["run_id"] = request.run_id

        event = self._builder.permission_updated(
            session_id=request.session_id or "",
            status="pending",
            request_id=req_id,
            request=req_payload,
            run_id=request.run_id,
        )
        deadline = None if explicit_choice else loop.time() + timeout_seconds
        self._active_requests.setdefault(key, {})[req_id] = (req_payload, deadline)
        try:
            if self._bus is not None and request.session_id:
                await self._bus.publish(request.session_id, event.model_dump(mode="json"))
            else:
                self._outbound.setdefault(key, deque()).append((req_id, event))
                notify = self._notifiers.get(key)
                if notify is not None:
                    await notify()
            if explicit_choice:
                approved = await future
                return True if approved else UserDeclinedDecision()
            try:
                approved = await asyncio.wait_for(future, timeout=timeout_seconds)
                return True if approved else UserDeclinedDecision()
            except TimeoutError:
                timeout_event = self._builder.permission_updated(
                    session_id=request.session_id or "",
                    status="timed_out",
                    request_id=req_id,
                    decision=False,
                    default=True,
                    run_id=request.run_id,
                )
                if self._bus is not None and request.session_id:
                    await self._bus.publish(
                        request.session_id, timeout_event.model_dump(mode="json")
                    )
                else:
                    self._timeouts.setdefault(key, deque()).append(timeout_event)
                    timeout_notify = self._notifiers.get(key)
                    if timeout_notify is not None:
                        await timeout_notify()
                return PermissionTimeoutDecision()
        finally:
            self._pending.pop(req_id, None)
            self._pending_ctx.pop(req_id, None)
            self._pending_meta.pop(req_id, None)
            active = self._active_requests.get(key)
            if active is not None:
                active.pop(req_id, None)
                if not active:
                    self._active_requests.pop(key, None)
            queue = self._outbound.get(key)
            if queue is not None:
                remaining = deque((rid, env) for rid, env in queue if rid != req_id)
                if remaining:
                    self._outbound[key] = remaining
                else:
                    self._outbound.pop(key, None)

    def pending_request_payloads(
        self, chat_id: str, *, drain_outbound: bool = False
    ) -> list[dict[str, Any]]:
        """All still-pending permission request dicts for ``chat_id`` in FIFO order."""
        active = self._active_requests.get(chat_id)
        if not active:
            return []
        now = asyncio.get_running_loop().time()
        out: list[dict[str, Any]] = []
        replayed_ids: set[str] = set()
        for req_id, (req_payload, deadline) in active.items():
            if req_id not in self._pending:
                continue
            if deadline is None:
                out.append(dict(req_payload))
                replayed_ids.add(req_id)
                continue
            remaining = deadline - now
            if remaining <= 0:
                continue
            out.append({**req_payload, "timeout_seconds": max(0.1, round(remaining, 1))})
            replayed_ids.add(req_id)
        if drain_outbound and replayed_ids:
            queue = self._outbound.get(chat_id)
            if queue is not None:
                remaining_queue = deque((rid, env) for rid, env in queue if rid not in replayed_ids)
                if remaining_queue:
                    self._outbound[chat_id] = remaining_queue
                else:
                    self._outbound.pop(chat_id, None)
        return out

    def pending_requests(self, chat_id: str, *, drain_outbound: bool = False) -> list[StreamEvent]:
        """All still-pending permission events for ``chat_id`` in FIFO order."""
        return [
            self._builder.permission_updated(
                session_id=chat_id,
                status="pending",
                request_id=str(item["request_id"]),
                request=item,
                run_id=item.get("run_id"),
            )
            for item in self.pending_request_payloads(chat_id, drain_outbound=drain_outbound)
        ]

    def pending_ids(self, session_id: str) -> list[str]:
        ids: list[str] = []
        for request_id, ctx in list(self._pending_ctx.items()):
            if ctx[1] != session_id:
                continue
            future = self._pending.get(request_id)
            if future is not None and not future.done():
                ids.append(request_id)
        return ids

    def cancel_session_ids(self, session_id: str) -> list[str]:
        cancelled_ids: list[str] = []
        for request_id, ctx in list(self._pending_ctx.items()):
            if ctx[1] != session_id:
                continue
            future = self._pending.get(request_id)
            if future is not None and not future.done():
                future.cancel()
                cancelled_ids.append(request_id)
        return cancelled_ids

    def cancel_session(self, session_id: str) -> int:
        return len(self.cancel_session_ids(session_id))

    def pending_context(self, request_id: str) -> tuple[str | None, str | None, str] | None:
        return self._pending_ctx.get(request_id)

    def pending_metadata(self, request_id: str) -> dict[str, object] | None:
        ctx = self._pending_ctx.get(request_id)
        if ctx is None:
            return None
        allow_remember, agent_id = self._pending_meta.get(request_id, (True, None))
        return {
            "user_id": ctx[0],
            "session_id": ctx[1],
            "tool_name": ctx[2],
            "allow_remember": allow_remember,
            "agent_id": agent_id,
        }

    def has_pending_for_session(self, session_id: str) -> bool:
        return any(ctx[1] == session_id for ctx in self._pending_ctx.values())

    def resolve(self, request_id: str, decision: bool) -> bool:
        future = self._pending.pop(request_id, None)
        self._pending_ctx.pop(request_id, None)
        self._pending_meta.pop(request_id, None)
        if future is None or future.done():
            return False
        future.set_result(decision)
        return True

    def pop_outbound(self, chat_id: str | None = None) -> StreamEvent | None:
        key = chat_id or _DEFAULT_CHAT
        queue = self._outbound.get(key)
        if not queue:
            return None
        active = self._active_requests.get(key, {})
        now = asyncio.get_running_loop().time()
        while queue:
            req_id, event = queue.popleft()
            if not queue:
                self._outbound.pop(key, None)
            if req_id not in self._pending:
                continue
            entry = active.get(req_id)
            if entry is not None and entry[1] is not None:
                remaining = entry[1] - now
                if remaining <= 0:
                    continue
                req_dict = event.payload.get("request") or {}
                orig = req_dict.get("timeout_seconds")
                if isinstance(orig, (int, float)) and orig - remaining >= 0.05:
                    updated_ttl = round(min(float(orig), remaining), 2)
                    if updated_ttl <= 0:
                        continue
                    event = event.model_copy(
                        update={
                            "payload": {
                                **event.payload,
                                "request": {**req_dict, "timeout_seconds": updated_ttl},
                            }
                        }
                    )
            return event
        return None

    def pop_timeout(self, chat_id: str | None = None) -> StreamEvent | None:
        key = chat_id or _DEFAULT_CHAT
        queue = self._timeouts.get(key)
        if not queue:
            return None
        event = queue.popleft()
        if not queue:
            self._timeouts.pop(key, None)
        return event


PermissionBridge = PermissionBroker


class RuntimeToolAllowlist(ToolAllowlistPort):
    """Session-scoped (in-memory) + optional global (AuthService-backed) tool allowlist."""

    def __init__(self, auth: AuthService | None = None) -> None:
        self._auth = auth
        self._session: dict[tuple[str, str], set[str]] = {}
        self._global_cache: dict[str, set[str]] = {}
        self._lock = asyncio.Lock()

    async def _load_global(self, user_id: str) -> set[str]:
        cached = self._global_cache.get(user_id)
        if cached is not None:
            return cached
        if self._auth is None:
            tools_set: set[str] = set()
            self._global_cache[user_id] = tools_set
            return tools_set
        tools = await self._auth.get_auto_approved_tools(user_id)
        tools_set = set(tools)
        self._global_cache[user_id] = tools_set
        return tools_set

    async def is_allowed(
        self, *, scope: str, user_id: str, session_id: str | None, tool_name: str
    ) -> bool:
        if scope == SCOPE_SESSION:
            if session_id is None:
                return False
            return tool_name in self._session.get((user_id, session_id), set())
        if scope == SCOPE_GLOBAL:
            async with self._lock:
                return tool_name in await self._load_global(user_id)
        return False

    async def allow(
        self, *, scope: str, user_id: str, session_id: str | None, tool_name: str
    ) -> None:
        if scope == SCOPE_SESSION:
            if session_id is None:
                return
            self._session.setdefault((user_id, session_id), set()).add(tool_name)
            return
        if scope == SCOPE_GLOBAL:
            async with self._lock:
                tools = await self._load_global(user_id)
                if tool_name in tools:
                    return
                tools.add(tool_name)
                if self._auth is not None:
                    await self._auth.set_auto_approved_tools(user_id, sorted(tools))
            return

    async def revoke(
        self, *, scope: str, user_id: str, session_id: str | None, tool_name: str
    ) -> None:
        if scope == SCOPE_SESSION:
            if session_id is None:
                return
            self._session.get((user_id, session_id), set()).discard(tool_name)
            return
        if scope == SCOPE_GLOBAL:
            async with self._lock:
                tools = await self._load_global(user_id)
                if tool_name not in tools:
                    return
                tools.discard(tool_name)
                if self._auth is not None:
                    await self._auth.set_auto_approved_tools(user_id, sorted(tools))
            return

    async def list_allowed(self, *, scope: str, user_id: str, session_id: str | None) -> list[str]:
        if scope == SCOPE_SESSION:
            if session_id is None:
                return []
            return sorted(self._session.get((user_id, session_id), set()))
        if scope == SCOPE_GLOBAL:
            async with self._lock:
                return sorted(await self._load_global(user_id))
        return []

    def clear_session(self, *, session_id: str, user_id: str | None = None) -> int:
        """Evict all in-memory session-scoped entries for ``session_id`` (including subagents)."""
        prefix = f"{session_id}::agent:"
        removed = 0
        for key in list(self._session):
            uid, sid = key
            if user_id is not None and uid != user_id:
                continue
            if sid == session_id or sid.startswith(prefix):
                self._session.pop(key, None)
                removed += 1
        return removed
