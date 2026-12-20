"""Truncation repair tests (ORC-4)."""

import pytest
from core.messages.parsed import ParsedOutput, RawResponse, ToolCall
from core.messages.protocol.openai import OpenAIParser
from core.messages.protocol.tool_args import argument_parse_failure, parse_function_arguments
from core.orchestration.query_context import QueryContext
from core.orchestration.tool_executor import ToolExecutor
from core.orchestration.truncation_repair import TruncationRepair
from core.tools.base import ToolExecutionContext, ToolOutput
from core.tools.registry import ToolRegistry


def test_truncation_repair_keeps_incomplete_calls() -> None:
    ctx = QueryContext(
        session_id="s1",
        user_input="hi",
        system_prompt="sys",
        repair_attempts_left=2,
    )
    parsed = ParsedOutput(
        tool_calls=[
            ToolCall(
                tool_name="echo",
                parameters={"text": "x"},
                tool_call_id="c1",
                is_incomplete=True,
                raw='{"text": "x',
            ),
            ToolCall(
                tool_name="echo",
                parameters={"text": "y"},
                tool_call_id="c2",
                is_incomplete=False,
            ),
        ],
        finish_reason="length",
    )
    result = TruncationRepair().handle(ctx, parsed)
    assert [c.tool_call_id for c in result.tool_calls] == ["c1", "c2"]
    # Pairing happens in the executor; no extra "dropped" repair prompt.
    assert ctx.repair_prompt is None
    assert ctx.repair_attempts_left == 2


def test_parse_function_arguments_marks_unterminated_string_incomplete() -> None:
    # Matches the live failure: Unterminated string starting at column ~53.
    broken = '{"kind": "table", "payload": {"columns": ["a"], "rows": [{"a": "cut'
    params, incomplete, raw = parse_function_arguments(broken)
    assert incomplete is True
    assert params == {}
    assert raw == broken


def test_parse_function_arguments_keeps_non_json_raw() -> None:
    payload = "not-json <partial"
    params, incomplete, raw = parse_function_arguments(payload)
    assert incomplete is True
    assert params == {}
    assert raw == payload


def test_extra_data_returns_the_decoder_error_only() -> None:
    raw = '{"questions": [], "submit_label": "提交"}}'
    assert argument_parse_failure(raw) == ("Extra data: line 1 column 40 (char 39)")


def test_unterminated_arguments_keep_the_truncation_hint() -> None:
    broken = '{"path": "SKILL.md", "content": "# cut'
    assert argument_parse_failure(broken) is None


def test_parse_function_arguments_empty_is_incomplete() -> None:
    params, incomplete, raw = parse_function_arguments("")
    assert incomplete is True
    assert params == {}
    assert raw == ""


def test_malformed_args_are_persisted_not_stripped() -> None:
    """Broken arguments stay on assistant.tool_calls so a tool_result can pair."""
    broken = '{"kind": "table", "payload": {"title": "肝纤维化排序", "rows": [{"x": "'
    parser = OpenAIParser()
    parsed = parser.parse(
        session_id="s1",
        raw=RawResponse(
            content="",
            tool_calls=[
                {
                    "id": "call_bad",
                    "type": "function",
                    "function": {"name": "chat_ui", "arguments": broken},
                }
            ],
            finish_reason="tool_calls",
        ),
    )
    assert len(parsed.tool_calls) == 1
    assert parsed.tool_calls[0].is_incomplete is True
    assert parsed.persist[0].tool_calls is not None
    persisted = parsed.persist[0].tool_calls[0]
    assert persisted["id"] == "call_bad"
    assert persisted["function"]["arguments"] == broken

    ctx = QueryContext(
        session_id="s1",
        user_input="hi",
        system_prompt="sys",
        repair_attempts_left=2,
    )
    repaired = TruncationRepair().handle(ctx, parsed)
    assert len(repaired.tool_calls) == 1
    assert repaired.tool_calls[0].tool_call_id == "call_bad"
    assert ctx.repair_prompt is None


def test_length_without_tools_queues_continue_prompt() -> None:
    ctx = QueryContext(
        session_id="s1",
        user_input="hi",
        system_prompt="sys",
        repair_attempts_left=2,
    )
    parsed = ParsedOutput(tool_calls=[], finish_reason="length")
    TruncationRepair().handle(ctx, parsed)
    assert ctx.repair_prompt == TruncationRepair.LENGTH_CONTINUE_PROMPT
    assert ctx.repair_attempts_left == 1


def test_incomplete_without_repair_budget_is_still_kept() -> None:
    ctx = QueryContext(
        session_id="s1",
        user_input="hi",
        system_prompt="sys",
        repair_attempts_left=0,
    )
    parsed = ParsedOutput(
        tool_calls=[
            ToolCall(
                tool_name="file_write",
                parameters={},
                tool_call_id="c1",
                is_incomplete=True,
                raw='{"path": "/tmp/a',
            )
        ],
        finish_reason="stop",
    )
    result = TruncationRepair().handle(ctx, parsed)
    assert len(result.tool_calls) == 1
    assert ctx.repair_prompt is None
    assert result.ephemeral == []


class _BoomTool:
    name = "file_write"
    description = "must not run"
    risk_level = "review"
    exec_class = "side_effect"

    def get_schema(self) -> dict:
        return {"type": "object", "properties": {}}

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext):
        del parameters, ctx
        raise AssertionError("incomplete tool call must not be executed")
        yield ToolOutput(summary="nope", details="nope")  # pragma: no cover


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
async def test_executor_pairs_incomplete_call_without_running_it() -> None:
    registry = ToolRegistry()
    registry.register(_BoomTool())
    store = _FakeStore()
    executor = ToolExecutor(registry=registry, store=store, context=_FakeContext())
    ctx = QueryContext(session_id="s1", user_input="x", system_prompt="sys")
    calls = [
        ToolCall(
            tool_name="file_write",
            parameters={},
            tool_call_id="c1",
            is_incomplete=True,
            raw='{"path": "SKILL.md", "content": "# cut',
        )
    ]
    messages = [msg async for msg in executor.execute(ctx, calls)]
    results = [m for m in messages if m.message_type.value == "tool_result"]
    assert len(results) == 1
    assert results[0].tool_call_id == "c1"
    assert results[0].is_error is True
    assert "not executed" in (results[0].data.get("details") or "")
    assert store.messages[0].tool_call_id == "c1"


@pytest.mark.asyncio
async def test_executor_reports_extra_data_without_the_write_hint() -> None:
    registry = ToolRegistry()
    registry.register(_BoomTool())
    store = _FakeStore()
    executor = ToolExecutor(registry=registry, store=store, context=_FakeContext())
    ctx = QueryContext(session_id="s1", user_input="x", system_prompt="sys")
    raw = '{"questions": [], "submit_label": "提交"}}'
    calls = [
        ToolCall(
            tool_name="ask_user",
            parameters={},
            tool_call_id="c1",
            is_incomplete=True,
            raw=raw,
        )
    ]
    messages = [msg async for msg in executor.execute(ctx, calls)]
    results = [m for m in messages if m.message_type.value == "tool_result"]
    details = results[0].data.get("details") or ""
    assert details == f"JSON parse failed: {argument_parse_failure(raw)}"
    assert "file_write" not in details
    assert results[0].data.get("summary") == "工具参数无法解析，未执行"
