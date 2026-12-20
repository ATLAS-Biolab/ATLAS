"""Tool policy partition & scheduling tests (TOOL-3)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest
from core.messages.parsed import ToolCall
from core.orchestration.query_context import QueryContext
from core.orchestration.tool_executor import ToolExecutor
from core.orchestration.tool_policy import (
    ToolCallBatch,
    ToolExecClass,
    ToolPolicy,
    ToolPolicyState,
    classify_tool,
    evaluate_tool_execution,
    partition_tool_calls,
    record_tool_classification,
)
from core.tools.base import ToolExecutionContext, ToolOutput
from core.tools.registry import ToolRegistry


def test_classify_readonly_vs_side_effect() -> None:
    policy = ToolPolicy(
        readonly_tools=frozenset({"file_read", "grep"}),
        side_effect_tools=frozenset({"file_write", "bash"}),
    )
    assert classify_tool("file_read", policy) is ToolExecClass.READONLY
    assert classify_tool("file_write", policy) is ToolExecClass.SIDE_EFFECT
    # Unknown → fail-closed serial
    assert classify_tool("mystery", policy) is ToolExecClass.SIDE_EFFECT


def test_evaluate_never_rejects() -> None:
    policy = ToolPolicy(
        readonly_tools=frozenset({"echo"}),
        side_effect_tools=frozenset({"write"}),
        max_readonly_per_iteration=1,
    )
    state = ToolPolicyState()
    assert evaluate_tool_execution("write", policy, state) is None
    assert evaluate_tool_execution("write", policy, state) is None
    assert evaluate_tool_execution("echo", policy, state) is None
    assert evaluate_tool_execution("echo", policy, state) is None
    assert state.side_effect_used == 2
    assert state.readonly_used == 2


def test_partition_consecutive_readonly_then_serial() -> None:
    policy = ToolPolicy(readonly_tools=frozenset({"r"}))
    calls = [
        ToolCall("r", {}, "1"),
        ToolCall("r", {}, "2"),
        ToolCall("w", {}, "3"),
        ToolCall("r", {}, "4"),
        ToolCall("w", {}, "5"),
        ToolCall("w", {}, "6"),
    ]
    batches = partition_tool_calls(calls, policy)
    assert len(batches) == 5
    assert batches[0] == ToolCallBatch(mode="concurrent", calls=(calls[0], calls[1]))
    assert batches[1].mode == "serial" and batches[1].calls == (calls[2],)
    assert batches[2] == ToolCallBatch(mode="concurrent", calls=(calls[3],))
    assert batches[3].mode == "serial" and batches[3].calls == (calls[4],)
    assert batches[4].mode == "serial" and batches[4].calls == (calls[5],)


def test_partition_all_readonly_single_batch() -> None:
    policy = ToolPolicy(readonly_tools=frozenset({"a", "b"}))
    calls = [ToolCall("a", {}, "1"), ToolCall("b", {}, "2")]
    batches = partition_tool_calls(calls, policy)
    assert len(batches) == 1
    assert batches[0].concurrent
    assert len(batches[0].calls) == 2


def test_record_classification_counts() -> None:
    policy = ToolPolicy(readonly_tools=frozenset({"r"}))
    state = ToolPolicyState()
    assert record_tool_classification("r", policy, state) is ToolExecClass.READONLY
    assert record_tool_classification("w", policy, state) is ToolExecClass.SIDE_EFFECT
    state.reset_iteration()
    assert state.readonly_used == 0
    assert state.side_effect_used == 0


@dataclass
class _SleepTool:
    name: str
    description: str = "sleep"
    delay: float = 0.05
    side_effect: bool = False

    def get_schema(self) -> dict:
        return {"type": "object", "properties": {}}

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext):
        del parameters, ctx
        await asyncio.sleep(self.delay)
        yield ToolOutput(summary=f"ok:{self.name}", details=f"ok:{self.name}")


class _FakeStore:
    def __init__(self) -> None:
        self.messages: list = []
        self._index = 0

    async def next_index(self, session_id: str) -> int:
        del session_id
        self._index += 1
        return self._index

    async def append(self, message) -> None:
        self.messages.append(message)


class _FakeContext:
    def __init__(self) -> None:
        self.messages: list = []

    def append(self, message) -> None:
        self.messages.append(message)


@pytest.mark.asyncio
async def test_executor_runs_multiple_side_effects_serially() -> None:
    registry = ToolRegistry()
    registry.register(_SleepTool(name="write_a", delay=0.01))
    registry.register(_SleepTool(name="write_b", delay=0.01))
    store = _FakeStore()
    executor = ToolExecutor(registry=registry, store=store, context=_FakeContext())
    ctx = QueryContext(
        session_id="s1",
        user_input="x",
        system_prompt="sys",
        tool_policy=ToolPolicy(side_effect_tools=frozenset({"write_a", "write_b"})),
    )
    calls = [
        ToolCall(tool_call_id="c1", tool_name="write_a", parameters={}),
        ToolCall(tool_call_id="c2", tool_name="write_b", parameters={}),
    ]
    messages = [msg async for msg in executor.execute(ctx, calls)]
    results = [m for m in messages if m.message_type.value == "tool_result"]
    assert [m.message_type.value for m in messages] == [
        "tool_call",
        "tool_result",
        "tool_call",
        "tool_result",
    ]
    assert all(not m.is_error for m in results)
    assert [m.tool_call_id for m in results] == ["c1", "c2"]
    assert ctx.policy_state.side_effect_used == 2


@pytest.mark.asyncio
async def test_executor_readonly_batch_overlaps() -> None:
    registry = ToolRegistry()
    registry.register(_SleepTool(name="read_a", delay=0.12))
    registry.register(_SleepTool(name="read_b", delay=0.12))
    store = _FakeStore()
    executor = ToolExecutor(registry=registry, store=store, context=_FakeContext())
    ctx = QueryContext(
        session_id="s1",
        user_input="x",
        system_prompt="sys",
        tool_policy=ToolPolicy(
            readonly_tools=frozenset({"read_a", "read_b"}),
            max_readonly_per_iteration=8,
        ),
    )
    calls = [
        ToolCall(tool_call_id="c1", tool_name="read_a", parameters={}),
        ToolCall(tool_call_id="c2", tool_name="read_b", parameters={}),
    ]
    started = asyncio.get_running_loop().time()
    messages = [msg async for msg in executor.execute(ctx, calls)]
    elapsed = asyncio.get_running_loop().time() - started
    results = [m for m in messages if m.message_type.value == "tool_result"]
    assert [m.message_type.value for m in messages[:2]] == ["tool_call", "tool_call"]
    assert all(not m.is_error for m in results)
    # Overlapping: well under 2 * 0.12
    assert elapsed < 0.22
    assert [m.tool_call_id for m in results] == ["c1", "c2"]


@pytest.mark.asyncio
async def test_executor_readonly_semaphore_caps_concurrency() -> None:
    """With max_readonly=1, two readonly tools should not fully overlap."""
    registry = ToolRegistry()
    registry.register(_SleepTool(name="read_a", delay=0.08))
    registry.register(_SleepTool(name="read_b", delay=0.08))
    store = _FakeStore()
    executor = ToolExecutor(registry=registry, store=store, context=_FakeContext())
    ctx = QueryContext(
        session_id="s1",
        user_input="x",
        system_prompt="sys",
        tool_policy=ToolPolicy(
            readonly_tools=frozenset({"read_a", "read_b"}),
            max_readonly_per_iteration=1,
        ),
    )
    calls = [
        ToolCall(tool_call_id="c1", tool_name="read_a", parameters={}),
        ToolCall(tool_call_id="c2", tool_name="read_b", parameters={}),
    ]
    started = asyncio.get_running_loop().time()
    messages = [msg async for msg in executor.execute(ctx, calls)]
    elapsed = asyncio.get_running_loop().time() - started
    results = [m for m in messages if m.message_type.value == "tool_result"]
    assert len(results) == 2
    assert all(not m.is_error for m in results)
    # Serialized by semaphore: roughly sum of delays
    assert elapsed >= 0.14
