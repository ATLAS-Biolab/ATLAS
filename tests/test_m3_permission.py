"""M3 permission hook tests — API-4 foundation."""

from __future__ import annotations

import asyncio
import json

import pytest
from apps.web_api.ws.permission_bridge import PermissionBridge
from core.auth.models import PermissionRequest, PermissionValue, Role
from core.auth.permissions import (
    PermissionManager,
    PermissionTimeoutDecision,
    UserDeclinedDecision,
)
from core.config.models import OrchestrationConfig
from core.messages.context import InMemoryMessageContext
from core.messages.models import MessageType
from core.messages.parsed import ToolCall
from core.messages.store import InMemoryMessageStore
from core.orchestration.permission_hook import RbacPermissionHook
from core.orchestration.query_context import QueryContext
from core.orchestration.query_session import QuerySession
from core.orchestration.tool_executor import ToolExecutor
from core.tools.base import ToolMetadata
from core.tools.builtin.deferred_tools import DEFERRED_POOL_PORT, ToolCallTool
from core.tools.deferred_pool import DeferredToolPool
from core.tools.registry import ToolRegistry
from tests.fakes.ask_tool import AskTool
from tests.fakes.scripted_llm import LlmScriptStep, ScriptedLlmClient


class ImmediateConfirmPort:
    def __init__(self, *, approved: bool = True) -> None:
        self._approved = approved
        self.requests: list[PermissionRequest] = []

    async def request_confirm(self, request: PermissionRequest) -> bool:
        self.requests.append(request)
        return self._approved


def _build_session(manager: PermissionManager) -> tuple[QuerySession, InMemoryMessageStore]:
    llm = ScriptedLlmClient(
        steps=[
            LlmScriptStep(
                content="",
                tool_calls=[
                    {
                        "id": "call_ask_1",
                        "type": "function",
                        "function": {
                            "name": "ask_tool",
                            "arguments": json.dumps({"action": "delete"}),
                        },
                    }
                ],
                finish_reason="tool_calls",
            ),
            LlmScriptStep(content="done", finish_reason="stop"),
        ]
    )
    registry = ToolRegistry()
    registry.register(AskTool())
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    session = QuerySession(
        llm=llm,
        model="test-model",
        tool_registry=registry,
        store=store,
        context=context,
        system_prompt="test",
        config=OrchestrationConfig(max_iterations=4, tool_calling_mode="openai"),
        permission_hook=RbacPermissionHook(manager),
    )
    return session, store


@pytest.mark.asyncio
async def test_rbac_deny_skips_tool() -> None:
    manager = PermissionManager(role_permissions={Role.USER: {"ask_tool": PermissionValue.DENY}})
    session, store = _build_session(manager)
    outputs = [
        message
        async for message in session.process_query(
            session_id="web_perm1",
            user_input="go",
            user_context={"role": Role.USER.value},
        )
    ]
    assert outputs[-1].display_content == "done"
    persisted = await store.list_for_session("web_perm1")
    tool_results = [m for m in persisted if m.message_type == MessageType.TOOL_RESULT]
    assert len(tool_results) == 1
    assert tool_results[0].tool_call_id == "call_ask_1"
    assert tool_results[0].is_error is True


@pytest.mark.parametrize("tool_name", ["ask_user"])
@pytest.mark.parametrize("level", ["auto", "confirm"])
def test_hitl_channel_tools_are_never_denied(tool_name: str, level: str) -> None:
    """Denying the channel that hands control back to the user is self-defeating:
    the agent does not stop, it acts on its own assumptions instead."""
    manager = PermissionManager(level=level)
    assert (
        manager.decide(role=Role.USER, tool_name=tool_name, level=level)
        == PermissionValue.AUTO_APPROVE
    )


@pytest.mark.parametrize("tool_name", ["ask_user"])
def test_hitl_channel_survives_an_explicit_deny_role_map(tool_name: str) -> None:
    manager = PermissionManager(
        role_permissions={Role.USER: {tool_name: PermissionValue.DENY, "*": PermissionValue.DENY}},
    )
    assert manager.decide(role=Role.USER, tool_name=tool_name) == PermissionValue.AUTO_APPROVE


def test_unregistered_tools_ask_under_confirm_mode() -> None:
    """The HITL carve-out is narrow: confirm mode asks on unknown tools (fail-safe)."""
    manager = PermissionManager(level="confirm")
    assert (
        manager.decide(role=Role.USER, tool_name="some_unknown_tool", level="confirm")
        == PermissionValue.ASK
    )


@pytest.mark.asyncio
async def test_rbac_ask_waits_for_confirm() -> None:
    port = ImmediateConfirmPort(approved=True)
    manager = PermissionManager(
        role_permissions={Role.USER: {"ask_tool": PermissionValue.ASK}},
        confirm_port=port,
    )
    session, store = _build_session(manager)
    outputs = [
        message
        async for message in session.process_query(
            session_id="web_perm2",
            user_input="go",
            user_context={"role": Role.USER.value},
        )
    ]
    assert port.requests
    assert outputs[-1].display_content == "done"
    persisted = await store.list_for_session("web_perm2")
    assert any(m.message_type == MessageType.TOOL_RESULT for m in persisted)


@pytest.mark.asyncio
async def test_user_decline_vs_timeout_vs_policy_deny_results(tmp_path) -> None:
    """Distinguish explicit user decline, confirmation timeout, and platform policy deny,
    including preserving deferred_tool metadata on tool_call outcomes."""

    class _MockMcpQuotaTool:
        name = "mcp__example__get_quota"
        description = "Check ExampleSvc quota"
        metadata = ToolMetadata(
            read_only=False,
            concurrency_safe=False,
            permission_tier="confirm",
        )

        def get_schema(self) -> dict:
            return {"type": "object", "properties": {}}

        async def needs_permission(self, params: dict) -> bool:
            del params
            return True

        async def execute(self, params: dict, ctx) -> str:
            del params, ctx
            return "quota=100"

    pool = DeferredToolPool()
    pool.register_group("example", [_MockMcpQuotaTool()], display_name="ExampleSvc")
    registry = ToolRegistry()
    registry.register(ToolCallTool())

    async def _run_call(
        *,
        manager: PermissionManager,
        user_context: dict,
        language: str = "zh-CN",
        resolver=None,
    ):
        store = InMemoryMessageStore()
        executor = ToolExecutor(
            registry=registry,
            store=store,
            context=InMemoryMessageContext(),
            storage_root=str(tmp_path),
            permission_hook=RbacPermissionHook(manager),
        )
        ctx = QueryContext(
            session_id="web_aaaaaaaaaaaa",
            user_input="check quota",
            system_prompt="sys",
            tools=registry.list(),
            user_context={**user_context, "_ports": {DEFERRED_POOL_PORT: pool}},
            language=language,
        )
        call = ToolCall(
            tool_call_id="call_example_1",
            tool_name="tool_call",
            parameters={"name": "example:get_quota", "arguments": {}, "remark": "quota"},
        )
        task = asyncio.create_task(resolver()) if resolver is not None else None
        emitted = [m async for m in executor.execute(ctx, [call])]
        if task is not None:
            await task
        persisted = await store.list_for_session("web_aaaaaaaaaaaa")
        return emitted, [m for m in persisted if m.message_type == MessageType.TOOL_RESULT][0]

    # 1. User clicks 拒绝 on PermissionBubble -> user_declined (NOT permission policy!)
    bridge_decline = PermissionBridge(timeout_seconds=5.0)
    bridge_decline.set_outbound_notify(None)

    async def _decline_prompt() -> None:
        while True:
            env = bridge_decline.pop_outbound("web_aaaaaaaaaaaa")
            if env is not None:
                bridge_decline.resolve(env.payload["request_id"], False)
                return
            await asyncio.sleep(0.01)

    _, declined_row = await _run_call(
        manager=PermissionManager(confirm_port=bridge_decline, level="confirm"),
        user_context={"role": Role.USER.value, "session_id": "web_aaaaaaaaaaaa"},
        language="zh-CN",
        resolver=_decline_prompt,
    )
    assert declined_row.is_error is True
    assert "declined by the user" in declined_row.content.lower()
    assert "permission policy" not in declined_row.content.lower()
    assert declined_row.display_content == "用户已拒绝"
    assert declined_row.metadata["data"]["code"] == "user_declined"
    assert declined_row.metadata["data"]["deferred_tool"] == "example:get_quota"

    # English locale summary
    _, declined_en = await _run_call(
        manager=PermissionManager(
            confirm_port=ImmediateConfirmPort(approved=False), level="confirm"
        ),
        user_context={"role": Role.USER.value, "session_id": "web_aaaaaaaaaaaa"},
        language="en-US",
    )
    assert declined_en.display_content == "Declined by user"
    assert declined_en.metadata["data"]["code"] == "user_declined"

    # 2. PermissionBridge timeout -> permission_timeout (distinct from user decline & policy deny)
    bridge_timeout = PermissionBridge(timeout_seconds=0.05)
    bridge_timeout.set_outbound_notify(None)
    _, timeout_row = await _run_call(
        manager=PermissionManager(confirm_port=bridge_timeout, level="confirm"),
        user_context={"role": Role.USER.value, "session_id": "web_aaaaaaaaaaaa"},
        language="zh-CN",
    )
    assert timeout_row.is_error is True
    assert "timed out" in timeout_row.content.lower()
    assert "declined by the user" not in timeout_row.content.lower()
    assert timeout_row.display_content == "授权超时"
    assert timeout_row.metadata["data"]["code"] == "permission_timeout"
    assert timeout_row.metadata["data"]["deferred_tool"] == "example:get_quota"

    # 3. Platform policy deny (RBAC DENY / auto_deny) -> permission_denied
    _, denied_row = await _run_call(
        manager=PermissionManager(
            confirm_port=ImmediateConfirmPort(approved=True), level="confirm"
        ),
        user_context={
            "role": Role.USER.value,
            "session_id": "web_aaaaaaaaaaaa",
            "approval_policy": "auto_deny",
        },
        language="zh-CN",
    )
    assert denied_row.is_error is True
    assert denied_row.content == "Tool execution denied by permission policy"
    assert denied_row.display_content == "权限策略已拒绝"
    assert denied_row.metadata["data"]["code"] == "permission_denied"
    assert denied_row.metadata["data"]["deferred_tool"] == "example:get_quota"

    # English locale for permission_denied
    _, denied_en = await _run_call(
        manager=PermissionManager(
            confirm_port=ImmediateConfirmPort(approved=True), level="confirm"
        ),
        user_context={
            "role": Role.USER.value,
            "session_id": "web_aaaaaaaaaaaa",
            "approval_policy": "auto_deny",
        },
        language="en-US",
    )
    assert denied_en.display_content == "Denied by permission policy"

    # 4. Direct falsy contract checks
    assert not UserDeclinedDecision()
    assert not PermissionTimeoutDecision()


@pytest.mark.asyncio
async def test_force_ask_and_always_confirm_disable_allow_remember() -> None:
    port = ImmediateConfirmPort(approved=True)
    manager = PermissionManager(confirm_port=port, level="confirm")

    # Regular confirm tool allows remembering.
    await manager.request_user_confirm(
        role=Role.USER,
        tool_name="hpc_submit",
        params={"script": "run.sh"},
        metadata=ToolMetadata(read_only=False, concurrency_safe=False, permission_tier="confirm"),
    )
    assert port.requests[-1].allow_remember is True

    # force_confirm (from PermissionRule(effect="ask")) disables remembering.
    await manager.request_user_confirm(
        role=Role.USER,
        tool_name="bash",
        params={"command": "echo force"},
        force_confirm=True,
        metadata=ToolMetadata(read_only=False, concurrency_safe=False, permission_tier="auto"),
    )
    assert port.requests[-1].allow_remember is False

    # always_confirm tier or ALWAYS_CONFIRM_TOOLS disables remembering.
    await manager.request_user_confirm(
        role=Role.USER,
        tool_name="custom_danger",
        params={},
        metadata=ToolMetadata(
            read_only=False, concurrency_safe=False, permission_tier="always_confirm"
        ),
    )
    assert port.requests[-1].allow_remember is False

    await manager.request_user_confirm(
        role=Role.USER,
        tool_name="project_create",
        params={"name": "Demo"},
    )
    assert port.requests[-1].allow_remember is False


@pytest.mark.asyncio
async def test_permission_manager_tracks_active_confirm_by_run_and_session() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class _BlockingConfirmPort:
        async def request_confirm(self, request: PermissionRequest) -> bool:
            del request
            started.set()
            await release.wait()
            return True

    manager = PermissionManager(confirm_port=_BlockingConfirmPort(), level="confirm")
    assert manager.has_pending_confirm(run_id="run_track_1") is False
    assert manager.has_pending_confirm(session_id="web_track_1") is False

    task = asyncio.create_task(
        manager.request_user_confirm(
            role=Role.USER,
            tool_name="hpc_submit",
            params={},
            session_id="web_track_1",
            run_id="run_track_1",
        )
    )
    await started.wait()
    assert manager.has_pending_confirm(run_id="run_track_1") is True
    assert manager.has_pending_confirm(session_id="web_track_1") is True
    assert manager.has_pending_confirm(run_id="run_other") is False

    release.set()
    assert await task is True
    assert manager.has_pending_confirm(run_id="run_track_1") is False
    assert manager.has_pending_confirm(session_id="web_track_1") is False
