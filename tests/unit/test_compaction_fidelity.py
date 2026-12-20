"""First-principles compaction fidelity & reliability invariants.

Guards every root-cause fix from the dual-environment audit and principal review:
1. Unified mid-turn & pre-turn verbatim tail retention + atomic-step select_compactable_range.
2. Single-timeline summarizer input (full active when it fits, prefix fallback on overflow)
   + incremental reconciliation prompt on chained compactions.
3. Fail-closed finish_reason="length" gate + single disable_thinking retry (no wasted
   tool-free thinking call, no thinking replay blocks, preserves shrink_factor).
4. Progressive tool-result shortening (non-inflating, metadata-gated marker strip) +
   context_overflow shrink ladder (1.0 prefix-only before 0.75/0.55) + retain_tokens=0 retry
   on summary_not_smaller.
5. Minimal zero-schema deterministic <workspace-anchors> (successful tool results only,
   mid-turn verbatim user request via display_content, no persisted shadow schema).
6. Structural hygiene: collapsed tail_tokens, trailing personal-memory trim safety,
   job_wake isolation, active/fallback model pinning, and stale/error todo_restore hygiene.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from core.config.models import (
    CompactionConfig,
    CompressionConfig,
    LlmFallbackConfig,
    LlmRetryConfig,
    OrchestrationConfig,
)
from core.llm.catalog import LlmModel, LlmProvider, LlmProviderKind, ModelCatalog
from core.llm.errors import LlmApiError
from core.llm.router import ResolvedModel
from core.memory.models import MemoryDocument
from core.messages.compaction.anchors import (
    ANCHORS_CLOSE_TAG,
    ANCHORS_OPEN_TAG,
    extract_compaction_anchors,
    render_compaction_anchors,
)
from core.messages.compaction.overflow import (
    TOOL_RESULT_PREVIEW_MARKER,
    prepare_summarize_input,
    select_compactable_range,
    trim_history_to_fit,
)
from core.messages.compaction.prompts import SUMMARY_PREFIX, build_summarization_prompt
from core.messages.compression.budget import ContextBudget
from core.messages.context import InMemoryMessageContext
from core.messages.models import (
    PERSONAL_MEMORY_META,
    SKILL_RESTORE_META,
    TODO_RESTORE_META,
    MessageType,
    UnifiedMessage,
)
from core.messages.store import InMemoryMessageStore
from core.orchestration.compactor import SessionCompactor
from core.orchestration.query_context import QueryContext
from core.orchestration.query_session import QuerySession, _compaction_model_override
from core.orchestration.tool_policy import ToolPolicy
from core.todos import TodoService, format_todo_restore
from core.tools.paths import conversation_scope
from core.tools.registry import ToolRegistry


def _msg(
    session_id: str,
    mtype: MessageType,
    content: str,
    *,
    index: int,
    display_content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    tool_name: str | None = None,
    tool_call_id: str | None = None,
    metadata: dict[str, Any] | None = None,
    is_error: bool = False,
    created_at: datetime | None = None,
) -> UnifiedMessage:
    kwargs: dict[str, Any] = {}
    if created_at is not None:
        kwargs["created_at"] = created_at
    return UnifiedMessage(
        session_id=session_id,
        message_type=mtype,
        content=content,
        display_content=content if display_content is None else display_content,
        tool_calls=tool_calls,
        tool_name=tool_name,
        tool_call_id=tool_call_id,
        metadata=dict(metadata or {}),
        is_error=is_error,
        message_index=index,
        **kwargs,
    )


def _tool_call(call_id: str, name: str, args_json: str) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": args_json},
    }


class _CapturingStreamLlm:
    """Scripted streaming LLM capturing every call's messages, tools, and kwargs."""

    def __init__(self, responses: list[dict[str, Any] | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        self.calls.append(
            {
                "model": model,
                "messages": list(messages),
                "tools": tools,
                "kwargs": dict(kwargs),
            }
        )
        nxt = (
            self._responses.pop(0)
            if self._responses
            else {"delta_content": "## Goal & Constraints\n- ok", "finish_reason": "stop"}
        )
        if isinstance(nxt, Exception):
            raise nxt
        yield nxt

    async def complete(self, **kwargs: Any) -> dict[str, Any]:
        chunks = [c async for c in self.stream(**kwargs)]
        return {
            "content": "".join(str(c.get("delta_content") or "") for c in chunks),
            "finish_reason": chunks[-1].get("finish_reason", "stop"),
        }


class _Pool:
    def __init__(self, client: Any, provider_id: str = "p1") -> None:
        self._client = client
        self._provider_id = provider_id

    def credentialed_providers(self) -> frozenset[str]:
        return frozenset({self._provider_id})

    def get(self, provider_id: str) -> Any:
        del provider_id
        return self._client

    def for_model(self, resolved: ResolvedModel) -> Any:
        del resolved
        return self._client


class _Router:
    def __init__(
        self,
        *,
        model_id: str = "m1",
        provider_id: str = "p1",
        context_window: int = 16_000,
        max_output_tokens: int = 8_192,
        thinking: str | None = None,
        thinking_effort: str | None = None,
    ) -> None:
        self._resolved = ResolvedModel(
            model_id=model_id,
            provider_id=provider_id,
            tool_calling_mode="openai",
            context_window=context_window,
            max_output_tokens=max_output_tokens,
            route_reason="default",
            was_auto=False,
            selection_source="default",
            thinking=thinking,
            thinking_effort=thinking_effort,
        )
        self.seen_overrides: list[str | None] = []

    def resolve(self, ctx: Any, built: Any, *, credentialed_providers: frozenset[str]):
        del built, credentialed_providers
        self.seen_overrides.append(ctx.model_override)
        return self._resolved

    async def resolve_for(self, ctx: Any, built: Any, pool: Any, **kwargs: Any):
        del pool, kwargs
        return self.resolve(
            ctx, built, credentialed_providers=frozenset({self._resolved.provider_id})
        )

    def record_success(self, resolved: Any) -> None:
        del resolved

    def record_failure(self, resolved: Any, *, error_class: Any = None) -> None:
        del resolved, error_class


def _make_compactor(
    *,
    llm: _CapturingStreamLlm,
    store: InMemoryMessageStore,
    context: InMemoryMessageContext,
    router: _Router | None = None,
    compaction: CompactionConfig | None = None,
    compression: CompressionConfig | None = None,
) -> SessionCompactor:
    r = router or _Router()
    return SessionCompactor(
        store=store,
        context=context,
        compaction=compaction or CompactionConfig(retain_ratio=0.16),
        compression=compression or CompressionConfig(context_window=16_000),
        llm_pool=_Pool(llm),  # type: ignore[arg-type]
        model_router=r,  # type: ignore[arg-type]
        llm_retry=LlmRetryConfig(max_attempts=1, base_delay_ms=1, max_delay_ms=2),
        llm_fallback=LlmFallbackConfig(enabled=False, max_switches=0),
    )


# ---------------------------------------------------------------------------
# 1. Unified mid-turn verbatim tail retention & atomic-step select_compactable_range
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mid_turn_ensure_active_fits_retains_working_set_tail() -> None:
    """Normal mid-turn compaction must preserve retain_ratio working set (not retain_tokens=0)."""
    sid = "mid_turn_tail"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()

    messages: list[UnifiedMessage] = [
        _msg(sid, MessageType.USER_INPUT, "Refactor scoring.py and run tests.", index=0)
    ]
    idx = 1
    for step in range(10):
        messages.append(
            _msg(
                sid,
                MessageType.ASSISTANT_RESPONSE,
                f"Step {step} planning",
                index=idx,
                tool_calls=[
                    _tool_call(f"c{step}", "file_read", f'{{"path": "/workspace/mod_{step}.py"}}')
                ],
            )
        )
        idx += 1
        messages.append(
            _msg(
                sid,
                MessageType.TOOL_RESULT,
                f"STEP-{step}-CONTENT " + ("x" * 400),
                index=idx,
                tool_name="file_read",
                tool_call_id=f"c{step}",
            )
        )
        idx += 1
    for m in messages:
        await store.append(m)
        context.append(m)

    llm = _CapturingStreamLlm(
        [{"delta_content": "## Goal & Constraints\n- Refactor scoring.py", "finish_reason": "stop"}]
    )
    budget = ContextBudget(a_in=2000, b_system_prompt=50, trigger_ratio=0.60, target_ratio=0.45)
    compactor = _make_compactor(
        llm=llm,
        store=store,
        context=context,
        router=_Router(context_window=4000),
        compaction=CompactionConfig(retain_ratio=0.16),
        compression=CompressionConfig(context_window=2000, trigger_ratio=0.60, target_ratio=0.45),
    )

    recovery = await compactor.ensure_active_fits_budget(
        session_id=sid,
        system_prompt="You are Atlas.",
        budget=budget,
    )
    assert recovery.fitted is True
    assert recovery.summary_message is not None
    comp_meta = recovery.summary_message.metadata["compaction"]
    assert comp_meta["retained_message_count"] >= 4
    active = context.get_for_llm(sid, active_only=True)
    active_blob = "\n".join(m.content for m in active)
    assert "STEP-9-CONTENT" in active_blob
    assert "STEP-8-CONTENT" in active_blob
    assert "STEP-0-CONTENT" not in active_blob


def test_select_compactable_range_prices_tool_groups_atomically() -> None:
    """A small TOOL_RESULT paired with a huge assistant file_write must NOT overshoot retain_tokens."""
    sid = "atomic_step_bound"
    msgs = [
        _msg(sid, MessageType.USER_INPUT, "early goal", index=0),
        _msg(
            sid,
            MessageType.ASSISTANT_RESPONSE,
            "writing huge file",
            index=1,
            tool_calls=[
                _tool_call(
                    "big_write",
                    "file_write",
                    '{"path": "/workspace/huge.py", "content": "'
                    + " ".join(f"tok_{i}" for i in range(600))
                    + '"}',
                )
            ],
        ),
        _msg(
            sid,
            MessageType.TOOL_RESULT,
            "Wrote /workspace/huge.py",
            index=2,
            tool_name="file_write",
            tool_call_id="big_write",
        ),
        _msg(
            sid,
            MessageType.ASSISTANT_RESPONSE,
            "checking",
            index=3,
            tool_calls=[_tool_call("small_bash", "bash", '{"command": "pytest"}')],
        ),
        _msg(
            sid,
            MessageType.TOOL_RESULT,
            "ok",
            index=4,
            tool_name="bash",
            tool_call_id="small_bash",
        ),
    ]
    # Step [3, 4] is ~30 tokens; step [1, 2] is ~1800 tokens. With retain_tokens=400,
    # atomic step pricing stops at 3 instead of including msg[2] and snapping left to 1!
    keep_from = select_compactable_range(msgs, retain_tokens=400)
    assert keep_from == 3


@pytest.mark.asyncio
async def test_ensure_active_retries_zero_retain_on_summary_not_smaller() -> None:
    """When retained tail leaves too small a prefix to shrink, retry retain_tokens=0 cleanly."""
    sid = "retry_zero_retain"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    # trigger_tokens=450, target_tokens=400, retain_tokens=min(300, 200)=200.
    # Make msg[0] (~260 tok) + msg[1] (~110 tok) + msg[2] (~110 tok) > 450;
    # Attempt 1 keeps tail=[msg2] or [msg1, msg2], verbose_summary (>= prefix_tokens, <= target)
    # triggers summary_not_smaller -> retries retain_tokens=0 and succeeds with 0 failures.
    msgs = [
        _msg(sid, MessageType.USER_INPUT, " ".join(f"goal_{i}" for i in range(130)), index=0),
        _msg(sid, MessageType.ASSISTANT_RESPONSE, " ".join(f"mid_{i}" for i in range(55)), index=1),
        _msg(sid, MessageType.USER_INPUT, " ".join(f"tail_{i}" for i in range(55)), index=2),
    ]
    for m in msgs:
        await store.append(m)
        context.append(m)

    verbose_summary = "## Goal & Constraints\n- " + " ".join(f"note_{i}" for i in range(140))
    llm = _CapturingStreamLlm(
        [
            {"delta_content": verbose_summary, "finish_reason": "stop"},
            {
                "delta_content": "## Goal & Constraints\n- Concise summary 2.",
                "finish_reason": "stop",
            },
        ]
    )
    budget = ContextBudget(a_in=1000, b_system_prompt=50, trigger_ratio=0.50, target_ratio=0.45)
    compactor = _make_compactor(
        llm=llm,
        store=store,
        context=context,
        router=_Router(context_window=4000),
        compaction=CompactionConfig(retain_ratio=0.30),
        compression=CompressionConfig(context_window=1000, trigger_ratio=0.50, target_ratio=0.45),
    )
    recovery = await compactor.ensure_active_fits_budget(
        session_id=sid,
        system_prompt="You are Atlas.",
        budget=budget,
    )
    assert recovery.fitted is True
    assert recovery.summary_message is not None
    assert "recompact_retry_zero_retain" in recovery.steps
    assert compactor.export_failures().get(sid, 0) == 0


# ---------------------------------------------------------------------------
# 2. Single-timeline summarizer + prefix fallback + incremental update prompt
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_single_timeline_falls_back_to_prefix_when_full_active_exceeds_window() -> None:
    """Never drop older prefix rounds just to include the verbatim tail in summarizer input."""
    sid = "tail_overflow_fallback"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()

    msgs = [
        _msg(sid, MessageType.USER_INPUT, "EARLY-GOAL " + ("p" * 1600), index=0),
        _msg(sid, MessageType.ASSISTANT_RESPONSE, "EARLY-WORK " + ("q" * 1200), index=1),
        _msg(sid, MessageType.USER_INPUT, "LATE-TAIL-WORK " + ("t" * 2400), index=2),
    ]
    for m in msgs:
        await store.append(m)
        context.append(m)

    llm = _CapturingStreamLlm(
        [{"delta_content": "## Goal & Constraints\n- EARLY-GOAL", "finish_reason": "stop"}]
    )
    compactor = _make_compactor(
        llm=llm,
        store=store,
        context=context,
        router=_Router(context_window=1350),
        compaction=CompactionConfig(retain_ratio=0.16),
        compression=CompressionConfig(context_window=1350),
    )
    result = await compactor.compact_session(
        session_id=sid,
        trigger="manual",
        system_prompt="You are Atlas.",
    )
    assert result.compacted is True
    assert result.summary_message is not None
    comp_meta = result.summary_message.metadata["compaction"]
    assert comp_meta["summarize_tail_included"] is False
    assert comp_meta["summarize_rounds_dropped"] == 0
    sent_blob = "\n".join(str(m.get("content") or "") for m in llm.calls[0]["messages"])
    assert "EARLY-GOAL" in sent_blob
    assert "LATE-TAIL-WORK" not in sent_blob
    assert "not shown above" in sent_blob


@pytest.mark.asyncio
async def test_chained_compaction_uses_incremental_reconciliation_prompt() -> None:
    """2nd+ compaction must instruct incremental reconciliation instead of fresh rewrite."""
    sid = "chained_update"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    msgs = [
        _msg(
            sid,
            MessageType.COMPACTION_SUMMARY,
            f"{SUMMARY_PREFIX}\n\n## Goal & Constraints\n- Prior summary.",
            index=0,
        ),
        _msg(sid, MessageType.USER_INPUT, "Continue step 2 " + ("x" * 200), index=1),
        _msg(sid, MessageType.ASSISTANT_RESPONSE, "Completed step 2.", index=2),
    ]
    for m in msgs:
        await store.append(m)
        context.append(m)

    llm = _CapturingStreamLlm(
        [{"delta_content": "## Goal & Constraints\n- Updated checkpoint.", "finish_reason": "stop"}]
    )
    compactor = _make_compactor(llm=llm, store=store, context=context)
    result = await compactor.compact_session(
        session_id=sid,
        trigger="manual",
        system_prompt="You are Atlas.",
    )
    assert result.compacted is True
    prompt_text = str(llm.calls[0]["messages"][-1]["content"])
    assert "Incremental update rules:" in prompt_text
    assert "Reconcile and merge" in prompt_text


# ---------------------------------------------------------------------------
# 3. Fail-closed finish_reason="length" gate + clean disable_thinking retry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_length_truncated_thinking_summary_retries_without_thinking_or_replay_blocks() -> (
    None
):
    """Empty/partial length stop on thinking model jumps straight to disable_thinking retry,
    omitting anthropic/responses thinking replay blocks and stripping reasoning_content."""
    sid = "length_retry_ok"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    for m in [
        _msg(sid, MessageType.USER_INPUT, "Analyze proteins " + ("a" * 300), index=0),
        _msg(
            sid,
            MessageType.ASSISTANT_RESPONSE,
            "Finished stage 1.",
            index=1,
            metadata={"reasoning_content": "deep chain of thought"},
        ),
    ]:
        await store.append(m)
        context.append(m)

    # Empty visible content + finish_reason="length" + wire_tools present:
    # must NOT burn an intermediate full-thinking tool-free retry; must jump straight to
    # disable_thinking=True on call #2!
    llm = _CapturingStreamLlm(
        [
            {"delta_content": "", "delta_reasoning": "thinking...", "finish_reason": "length"},
            {
                "delta_content": "## Goal & Constraints\n- Complete clean summary.",
                "finish_reason": "stop",
            },
        ]
    )
    compactor = _make_compactor(
        llm=llm,
        store=store,
        context=context,
        router=_Router(thinking="enabled", thinking_effort="high"),
    )
    result = await compactor.compact_session(
        session_id=sid,
        trigger="manual",
        system_prompt="You are Atlas.",
        tools=[{"type": "function", "function": {"name": "bash", "parameters": {}}}],
        anthropic_turn_blocks={"m1": {"msg_1": [{"type": "thinking", "thinking": "x"}]}},
        responses_turn_items={"m1": {"msg_1": [{"type": "reasoning", "encrypted_content": "y"}]}},
    )
    assert result.compacted is True
    assert result.summary_message is not None
    assert "Complete clean summary." in result.summary_message.content
    assert len(llm.calls) == 2
    # Call 1 kept warm thinking + replay blocks.
    assert llm.calls[0]["kwargs"].get("thinking") == "enabled"
    assert "anthropic_turn_blocks" in llm.calls[0]["kwargs"]
    assert "responses_turn_items" in llm.calls[0]["kwargs"]
    # Call 2 disabled thinking, omitted replay blocks, and stripped reasoning_content from wire.
    assert llm.calls[1]["kwargs"].get("thinking") == "disabled"
    assert "reasoning_effort" not in llm.calls[1]["kwargs"]
    assert "anthropic_turn_blocks" not in llm.calls[1]["kwargs"]
    assert "responses_turn_items" not in llm.calls[1]["kwargs"]
    assert all("reasoning_content" not in m for m in llm.calls[1]["messages"])
    assert llm.calls[1]["tools"] is None
    assert result.summary_message.metadata["compaction"]["summarize_prefix_cache_reused"] is False


@pytest.mark.asyncio
async def test_length_truncated_summary_fails_closed_and_never_persists() -> None:
    """Even after thinking-off retry, finish_reason='length' must NEVER persist."""
    sid = "length_fail_closed"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    for idx, text in enumerate(["Task " + ("a" * 300), "Reply"]):
        m = _msg(
            sid,
            MessageType.USER_INPUT if idx == 0 else MessageType.ASSISTANT_RESPONSE,
            text,
            index=idx,
        )
        await store.append(m)
        context.append(m)

    llm = _CapturingStreamLlm(
        [
            {"delta_content": "Truncated mid sentence...", "finish_reason": "length"},
            {"delta_content": "Still truncated...", "finish_reason": "length"},
        ]
    )
    compactor = _make_compactor(
        llm=llm,
        store=store,
        context=context,
        router=_Router(thinking="enabled"),
    )
    result = await compactor.compact_session(
        session_id=sid,
        trigger="auto",
        system_prompt="You are Atlas.",
    )
    assert result.compacted is False
    assert result.reason == "truncated_summary"
    assert all(
        m.message_type != MessageType.COMPACTION_SUMMARY for m in await store.list_for_session(sid)
    )


# ---------------------------------------------------------------------------
# 4. Progressive tool-output shortening & summarize context_overflow ladder
# ---------------------------------------------------------------------------


def test_prepare_summarize_input_shortens_tool_outputs_safely_before_dropping_rounds() -> None:
    """Shorten bulky tool outputs to avoid dropping rounds, without inflating short results
    or corrupting literal collapse marker text inside normal file_read outputs."""
    sid = "shorten_before_drop"
    msgs: list[UnifiedMessage] = []
    idx = 0
    for r in range(6):
        msgs.append(_msg(sid, MessageType.USER_INPUT, f"USER-GOAL-ROUND-{r}", index=idx))
        idx += 1
        msgs.append(
            _msg(
                sid,
                MessageType.ASSISTANT_RESPONSE,
                f"Running round {r}",
                index=idx,
                tool_calls=[_tool_call(f"tc_{r}", "bash", '{"command":"run"}')],
            )
        )
        idx += 1
        msgs.append(
            _msg(
                sid,
                MessageType.TOOL_RESULT,
                f"HEAD-{r}\n" + ("z" * 4000) + f"\nTAIL-{r}",
                index=idx,
                tool_name="bash",
                tool_call_id=f"tc_{r}",
            )
        )
        idx += 1
    # Add a 450-char result (would inflate if collapsed with ~145-char pointer) and a file_read
    # containing the literal marker string without tool_result_preview metadata.
    short_result = _msg(
        sid,
        MessageType.TOOL_RESULT,
        f"SHORT-NO-INFLATE\n{TOOL_RESULT_PREVIEW_MARKER} literal docs\n" + ("q" * 380),
        index=idx,
        tool_name="file_read",
        tool_call_id="tc_short",
    )
    msgs.append(short_result)

    working, drops, projected = prepare_summarize_input(
        msgs,
        system_prompt="sys",
        max_input_tokens=2000,
        max_chars=50_000,
        preview_chars=2_000,
        round_max_chars=200_000,
    )
    assert drops == 0
    assert projected == 6
    # The 450-char file_read was NOT inflated and kept its literal marker text intact.
    assert working[-1].content == short_result.content
    joined = "\n".join(m.content for m in working)
    for r in range(6):
        assert f"USER-GOAL-ROUND-{r}" in joined
        assert f"HEAD-{r}" in joined
        assert f"TAIL-{r}" in joined


@pytest.mark.asyncio
async def test_summarize_overflow_sheds_tail_first_and_preserves_shrink_on_length_retry() -> None:
    """400 context_overflow tries prefix-only 1.0 before shrinking, and preserves active
    shrink_factor if a subsequent length retry fires."""
    sid = "summarize_400_then_length"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    for i in range(6):
        m = _msg(
            sid,
            MessageType.USER_INPUT,
            f"round-{i} " + " ".join(f"tok_{i}_{j}" for j in range(120)),
            index=i,
        )
        await store.append(m)
        context.append(m)

    llm = _CapturingStreamLlm(
        [
            # Call 1 (full active + tools) -> 400 overflow
            LlmApiError("maximum context length exceeded", status_code=400),
            # Call 2 (prefix-only, tool-free, factor=1.0) -> 400 overflow
            LlmApiError("maximum context length exceeded", status_code=400),
            # Call 3 (prefix-only, tool-free, factor=0.75) -> truncated length
            {"delta_content": "Half...", "finish_reason": "length"},
            # Call 4 (disable_thinking, MUST keep factor=0.75!) -> ok
            {
                "delta_content": "## Goal & Constraints\n- Recovered cleanly.",
                "finish_reason": "stop",
            },
        ]
    )
    compactor = _make_compactor(
        llm=llm,
        store=store,
        context=context,
        router=_Router(context_window=2000, thinking="enabled"),
        compression=CompressionConfig(context_window=2000),
    )
    result = await compactor.compact_session(
        session_id=sid,
        trigger="manual",
        system_prompt="You are Atlas.",
        tools=[{"type": "function", "function": {"name": "bash", "parameters": {}}}],
    )
    assert result.compacted is True
    assert len(llm.calls) == 4
    # Call 4 kept the shrunk message count from Call 3 (factor=0.75), NOT re-expanded to Call 2!
    assert len(llm.calls[3]["messages"]) == len(llm.calls[2]["messages"])
    assert llm.calls[3]["kwargs"].get("thinking") == "disabled"
    assert result.summary_message is not None
    assert result.summary_message.metadata["compaction"]["summarize_prefix_cache_reused"] is False


# ---------------------------------------------------------------------------
# 5. Minimal zero-schema deterministic <workspace-anchors>
# ---------------------------------------------------------------------------


def test_extract_compaction_anchors_ignores_failed_calls_and_uses_display_content() -> None:
    """Only verified successful tool results contribute paths; active_user_request is mid-turn
    only and reads display_content so injected <skill> XML is never sliced."""
    sid = "anchors_minimal"
    prefix = [
        _msg(
            sid,
            MessageType.USER_INPUT,
            "Build SAR table.\n\n<skill name='chem'>huge xml...</skill>",
            display_content="Build SAR table without using subagents.",
            index=0,
        ),
        _msg(
            sid,
            MessageType.ASSISTANT_RESPONSE,
            "reading & writing",
            index=1,
            tool_calls=[
                _tool_call("ok_read", "file_read", '{"path": "/workspace/IL_SAR/data.csv"}'),
                _tool_call("ok_write", "file_write", '{"path": "/workspace/IL_SAR/build.py"}'),
                _tool_call("bad_write", "file_write", '{"path": "/workspace/TYPO_FAIL.py"}'),
            ],
        ),
        _msg(
            sid,
            MessageType.TOOL_RESULT,
            "col1,col2",
            index=2,
            tool_name="file_read",
            tool_call_id="ok_read",
            metadata={"data": {"tool_params": {"path": "/workspace/IL_SAR/data.csv"}}},
        ),
        _msg(
            sid,
            MessageType.TOOL_RESULT,
            "Wrote build.py",
            index=3,
            tool_name="file_write",
            tool_call_id="ok_write",
            metadata={"data": {"tool_params": {"path": "/workspace/IL_SAR/build.py"}}},
        ),
        _msg(
            sid,
            MessageType.TOOL_RESULT,
            "Permission denied",
            index=4,
            tool_name="file_write",
            tool_call_id="bad_write",
            is_error=True,
        ),
        _msg(
            sid,
            MessageType.TOOL_RESULT,
            "Output truncated; saved to /workspace/.jobs/exec_aa11/stdout.log",
            index=5,
            tool_name="bash",
            tool_call_id="b1",
        ),
    ]
    tail = [_msg(sid, MessageType.ASSISTANT_RESPONSE, "Processing output", index=6)]

    # Mid-turn: includes verbatim display_content user request, excludes failed bad_write!
    mid = extract_compaction_anchors(prefix, tail, include_active_user_request=True)
    assert mid.modified_files == ("/workspace/IL_SAR/build.py",)
    assert mid.read_files == ("/workspace/IL_SAR/data.csv",)
    assert mid.spill_files == ("/workspace/.jobs/exec_aa11/stdout.log",)
    assert mid.active_user_request == "Build SAR table without using subagents."
    rendered = render_compaction_anchors(mid)
    assert ANCHORS_OPEN_TAG in rendered and ANCHORS_CLOSE_TAG in rendered
    assert "TYPO_FAIL" not in rendered
    assert "<skill" not in rendered

    # Pre-turn / manual (include_active_user_request=False): never stamps finished prior prompt!
    pre = extract_compaction_anchors(prefix, tail, include_active_user_request=False)
    assert pre.active_user_request == ""
    assert pre.modified_files == ("/workspace/IL_SAR/build.py",)


# ---------------------------------------------------------------------------
# 6. Structural hygiene: collapsed tail_tokens, trailing memory sync trim safety,
#    job_wake isolation, model pinning ("auto" & L3 fallback), stale/error todo_restore
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_post_tokens_counts_collapsed_tail_not_raw_megabytes() -> None:
    """post_tokens metadata must measure collapsed tail and never write shadow anchors metadata."""
    sid = "collapsed_tail_metric"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    msgs = [
        _msg(sid, MessageType.USER_INPUT, "run job " + ("a" * 400), index=0),
        _msg(
            sid,
            MessageType.ASSISTANT_RESPONSE,
            "running",
            index=1,
            tool_calls=[_tool_call("c1", "bash", '{"command":"big"}')],
        ),
        _msg(
            sid,
            MessageType.TOOL_RESULT,
            "Z" * 120_000,
            index=2,
            tool_name="bash",
            tool_call_id="c1",
        ),
    ]
    for m in msgs:
        await store.append(m)
        context.append(m)

    llm = _CapturingStreamLlm(
        [{"delta_content": "## Goal & Constraints\n- Ran big job.", "finish_reason": "stop"}]
    )
    compactor = _make_compactor(
        llm=llm,
        store=store,
        context=context,
        compression=CompressionConfig(
            context_window=16_000,
            tool_result_max_chars=50_000,
            tool_result_preview_chars=2_000,
        ),
    )
    result = await compactor.compact_session(session_id=sid, trigger="manual")
    assert result.compacted is True
    assert result.summary_message is not None
    meta = result.summary_message.metadata["compaction"]
    assert meta["post_tokens"] < 2_000
    assert "anchors" not in meta


def test_trim_history_to_fit_pins_restores_and_never_drops_active_turn_behind_memory_sync() -> None:
    """Trailing PERSONAL_MEMORY_META after compaction must NOT form a fake final round that
    causes Stage 1 to drop the real active user turn."""
    sid = "pin_restores_and_memory"
    msgs = [
        _msg(sid, MessageType.COMPACTION_SUMMARY, "summary", index=0),
        _msg(sid, MessageType.USER_INPUT, "ACTIVE-USER-GOAL", index=1),
        _msg(
            sid,
            MessageType.ASSISTANT_RESPONSE,
            "step 1",
            index=2,
            tool_calls=[_tool_call("s1", "bash", "{}")],
        ),
        _msg(
            sid,
            MessageType.TOOL_RESULT,
            "old step output " + ("x" * 1600),
            index=3,
            tool_name="bash",
            tool_call_id="s1",
        ),
        _msg(
            sid,
            MessageType.USER_INPUT,
            "<system-reminder>[Personal Memory] Chinese</system-reminder>",
            index=4,
            metadata={PERSONAL_MEMORY_META: True},
        ),
        _msg(
            sid,
            MessageType.USER_INPUT,
            "<system-reminder>[Invoked skills] bio</system-reminder>",
            index=5,
            metadata={SKILL_RESTORE_META: True},
        ),
        _msg(
            sid,
            MessageType.USER_INPUT,
            "<system-reminder>[Active todos] step 1</system-reminder>",
            index=6,
            metadata={TODO_RESTORE_META: True},
        ),
    ]
    outcome = trim_history_to_fit(msgs, max_tokens=200, preserve_summary=True)
    kept_contents = [m.content for m in outcome.messages]
    assert kept_contents[0] == "summary"
    assert "ACTIVE-USER-GOAL" in kept_contents
    assert any("[Invoked skills]" in c for c in kept_contents)
    assert any("[Active todos]" in c for c in kept_contents)


def test_compaction_model_override_handles_auto_literal_and_l3_fallback() -> None:
    """Prefer live resolved_model over literal 'auto' or failed pre-fallback model_override."""
    fallback_resolved = ResolvedModel(
        model_id="fallback-model",
        provider_id="p1",
        tool_calling_mode="openai",
        context_window=32_000,
        max_output_tokens=4096,
        route_reason="fallback",
        was_auto=False,
        selection_source="fallback",
    )
    ctx_auto = QueryContext(
        session_id="s",
        user_input="hi",
        system_prompt="sys",
        model_override="auto",
        resolved_model=fallback_resolved,
    )
    assert _compaction_model_override(ctx_auto) == "fallback-model"

    ctx_post_fallback = QueryContext(
        session_id="s",
        user_input="hi",
        system_prompt="sys",
        model_override="failed-original-model",
        resolved_model=fallback_resolved,
    )
    assert _compaction_model_override(ctx_post_fallback) == "fallback-model"

    ctx_no_resolved_auto = QueryContext(
        session_id="s",
        user_input="hi",
        system_prompt="sys",
        model_override="auto",
        resolved_model=None,
    )
    assert _compaction_model_override(ctx_no_resolved_auto) is None


class _FakeMemoryPort:
    def __init__(self, doc: MemoryDocument) -> None:
        self._doc = doc

    async def read(self, user_id: str) -> MemoryDocument:
        del user_id
        return self._doc


@pytest.mark.asyncio
async def test_query_session_mid_turn_memory_job_wake_isolation_and_todo_hygiene(
    tmp_path: Path,
) -> None:
    """Verify: (1) normal mid-turn pins model & syncs personal memory, (2) job_wake never gets
    personal memory, (3) failed todo_write in tail does NOT suppress todo_restore, and
    (4) stale checklists predating newer user turns are explicitly labeled stale."""
    sid = "web_aabbccddeeff"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()

    catalog = ModelCatalog(
        providers={
            "p1": LlmProvider(
                id="p1",
                display_name="P1",
                kind=LlmProviderKind.OPENAI_COMPAT,
                base_url="https://p1.invalid/v1",
            )
        },
        models={
            "primary-model": LlmModel(
                id="primary-model",
                provider_id="p1",
                display_name="Primary",
                context_window=2000,
                max_output_tokens=512,
                tool_calling_mode="openai",
            )
        },
    )
    llm = _CapturingStreamLlm(
        [
            {
                "delta_content": "## Goal & Constraints\n- Mid-turn summary 1.",
                "finish_reason": "stop",
            },
            {
                "delta_content": "## Goal & Constraints\n- Mid-turn summary 2.",
                "finish_reason": "stop",
            },
        ]
    )
    router = _Router(model_id="primary-model", provider_id="p1", context_window=2000)
    memory_port = _FakeMemoryPort(
        MemoryDocument(
            profile="- Always write Chinese summaries.",
            notes="",
            revision="rev1",
            tokens=10,
            max_tokens=2000,
        )
    )
    qs = QuerySession(
        llm=llm,  # type: ignore[arg-type]
        model="primary-model",
        tool_registry=ToolRegistry(),
        store=store,
        context=context,
        system_prompt="You are Atlas.",
        config=OrchestrationConfig(
            compaction=CompactionConfig(retain_ratio=0.16),
            compression=CompressionConfig(
                context_window=2000, trigger_ratio=0.50, target_ratio=0.40
            ),
            llm_retry=LlmRetryConfig(max_attempts=1, base_delay_ms=1, max_delay_ms=2),
            llm_fallback=LlmFallbackConfig(enabled=False, max_switches=0),
        ),
        storage_root=str(tmp_path),
        llm_pool=_Pool(llm, provider_id="p1"),  # type: ignore[arg-type]
        model_router=router,  # type: ignore[arg-type]
        model_catalog=catalog,
        memory=memory_port,  # type: ignore[arg-type]
    )

    # Seed an open todo updated now, plus a newer user message timestamped 2 hours later (stale!),
    # and an ERROR todo_write in the retained tail (must NOT suppress todo_restore!).
    todo_svc = TodoService(storage_root=str(tmp_path))
    todo_items = todo_svc.write(
        conversation_scope(user_id="u1", session_id=sid),
        [{"title": "Old docking step", "status": "in_progress"}],
    )
    assert "do NOT resume finished or unrelated items" in format_todo_restore(
        todo_items, stale=True
    )

    future_ts = datetime.now(UTC) + timedelta(hours=2)
    seed = [
        _msg(
            sid,
            MessageType.USER_INPUT,
            "Start new coding turn " + " ".join(f"detail_{i}" for i in range(420)),
            index=0,
            created_at=future_ts,
        ),
        _msg(
            sid,
            MessageType.ASSISTANT_RESPONSE,
            "updating todo",
            index=1,
            tool_calls=[_tool_call("tw_err", "todo_write", '{"todos": "bad"}')],
        ),
        _msg(
            sid,
            MessageType.TOOL_RESULT,
            "invalid todos parameter",
            index=2,
            tool_name="todo_write",
            tool_call_id="tw_err",
            is_error=True,
        ),
    ]
    for m in seed:
        await store.append(m)
        context.append(m)

    qs._context_hydrated.add(sid)  # noqa: SLF001

    # (A) Job wake: MUST NOT inject personal memory!
    wake_ctx = QueryContext(
        session_id=sid,
        user_input="job done",
        system_prompt="You are Atlas.",
        tools=[],
        user_context={"user_id": "u1"},
        model_override="auto",
        tool_policy=ToolPolicy(),
        resolved_model=router._resolved,  # noqa: SLF001
        is_job_wake=True,
    )
    emitted_wake = [m async for m in qs._recover_semantic_overflow(wake_ctx)]  # noqa: SLF001
    assert any(m.message_type == MessageType.COMPACTION_SUMMARY for m in emitted_wake)
    assert router.seen_overrides[-1] == "primary-model"
    active_after_wake = context.get_for_llm(sid, active_only=True)
    assert not any(m.metadata.get(PERSONAL_MEMORY_META) for m in active_after_wake)
    # Failed todo_write did NOT suppress todo_restore, and stale warning was emitted!
    todo_rows = [m for m in active_after_wake if m.metadata.get(TODO_RESTORE_META)]
    assert len(todo_rows) == 1
    assert "not updated during recent turn(s)" in todo_rows[0].content

    # (B) Normal user turn: DOES re-sync personal memory after mid-turn compaction!
    extra = _msg(
        sid,
        MessageType.USER_INPUT,
        "More work " + " ".join(f"more_{i}" for i in range(420)),
        index=await store.next_index(sid),
    )
    await store.append(extra)
    context.append(extra)
    normal_ctx = QueryContext(
        session_id=sid,
        user_input="continue",
        system_prompt="You are Atlas.",
        tools=[],
        user_context={"user_id": "u1"},
        model_override=None,
        tool_policy=ToolPolicy(),
        resolved_model=router._resolved,  # noqa: SLF001
        is_job_wake=False,
    )
    emitted_normal = [m async for m in qs._recover_semantic_overflow(normal_ctx)]  # noqa: SLF001
    assert any(m.message_type == MessageType.COMPACTION_SUMMARY for m in emitted_normal)
    active_after_normal = context.get_for_llm(sid, active_only=True)
    assert any(m.metadata.get(PERSONAL_MEMORY_META) for m in active_after_normal)


def test_build_summarization_prompt_modes() -> None:
    """Verify prompt builder composes fresh/update/tail/omitted clauses cleanly."""
    fresh = build_summarization_prompt(is_update=False, has_verbatim_tail=True, tail_included=True)
    assert "Incremental update rules:" not in fresh
    assert "stay verbatim immediately after this checkpoint" in fresh
    assert "true intent" in fresh
    assert "drop superseded or completed requests" in fresh

    updated = build_summarization_prompt(
        is_update=True, has_verbatim_tail=True, tail_included=False, omitted_count=3
    )
    assert "Incremental update rules:" in updated
    assert "do NOT soften, dilute, or re-paraphrase" in updated
    assert "not shown above" in updated
    assert "3 earliest round(s)/step(s) were omitted" in updated


def _tool_pair(
    session_id: str,
    *,
    call_id: str,
    tool_name: str,
    args: dict[str, Any],
    result: str,
    index: int,
) -> tuple[UnifiedMessage, UnifiedMessage]:
    import json

    asst = _msg(
        session_id,
        MessageType.ASSISTANT_RESPONSE,
        "",
        index=index,
        tool_calls=[
            {
                "id": call_id,
                "type": "function",
                "function": {"name": tool_name, "arguments": json.dumps(args)},
            }
        ],
    )
    res = _msg(
        session_id,
        MessageType.TOOL_RESULT,
        result,
        index=index + 1,
        tool_name=tool_name,
        tool_call_id=call_id,
    )
    return asst, res


def test_chained_mid_turn_compaction_preserves_verbatim_user_request_and_turn_files() -> None:
    """On C#2/C#3 inside the SAME long turn, full_history keeps Turn-1 verbatim user request
    and earlier Turn-1 verified file paths anchored even when prefix only has bash calls."""
    sid = "chained_same_turn"
    u1 = _msg(sid, MessageType.USER_INPUT, "Clean SAR data and never modify raw/.", index=0)
    a1, t1 = _tool_pair(
        sid,
        call_id="c1",
        tool_name="file_write",
        args={"path": "/workspace/sar/pipeline.py", "content": "x"},
        result="Wrote /workspace/sar/pipeline.py",
        index=1,
    )
    c1 = _msg(
        sid,
        MessageType.COMPACTION_SUMMARY,
        "## Goal & Constraints\n- Clean SAR.\n\n<workspace-anchors>\n"
        "Modified files:\n- /workspace/sar/pipeline.py\n"
        "Active user request (verbatim):\nClean SAR data and never modify raw/.\n"
        "</workspace-anchors>",
        index=3,
    )
    a2, t2 = _tool_pair(
        sid,
        call_id="c2",
        tool_name="bash",
        args={"command": "python sar/pipeline.py"},
        result="exit_code=0",
        index=4,
    )
    a3, t3 = _tool_pair(
        sid,
        call_id="c3",
        tool_name="bash",
        args={"command": "echo done"},
        result="done",
        index=6,
    )
    full_history = [u1, a1, t1, c1, a2, t2, a3, t3]
    prefix = [c1, a2, t2]
    tail = [a3, t3]

    anchors = extract_compaction_anchors(
        prefix,
        tail,
        include_active_user_request=True,
        full_history=full_history,
    )
    assert anchors.active_user_request == "Clean SAR data and never modify raw/."
    assert anchors.modified_files == ("/workspace/sar/pipeline.py",)

    # Cross-restart resume (full_history only hydrated from C#1 onward): still carries
    # forward Active user request (verbatim) from C#1 without leaking across turns.
    restarted_anchors = extract_compaction_anchors(
        prefix,
        tail,
        include_active_user_request=True,
        full_history=[c1, a2, t2, a3, t3],
    )
    assert restarted_anchors.active_user_request == "Clean SAR data and never modify raw/."


def test_chained_compaction_does_not_leak_turn1_user_request_into_turn2() -> None:
    """When Turn 2 begins (new USER_INPUT in tail, prefix, or pre-turn), Turn 1's verbatim
    user request must never bleed into Turn 2's checkpoint."""
    sid = "chained_turn_isolation"
    u1 = _msg(sid, MessageType.USER_INPUT, "Turn 1: audit logs.", index=0)
    c1 = _msg(
        sid,
        MessageType.COMPACTION_SUMMARY,
        "## Goal & Constraints\n- Audit.\n\n<workspace-anchors>\n"
        "Active user request (verbatim):\nTurn 1: audit logs.\n"
        "</workspace-anchors>",
        index=1,
    )
    a1 = _msg(sid, MessageType.ASSISTANT_RESPONSE, "Turn 1 complete.", index=2)
    u2 = _msg(sid, MessageType.USER_INPUT, "Turn 2: write ops runbook.", index=3)
    a2, t2 = _tool_pair(
        sid,
        call_id="c2",
        tool_name="bash",
        args={"command": "ls"},
        result="ok",
        index=4,
    )
    full_history = [u1, c1, a1, u2, a2, t2]

    # Case 1: U2 is already in tail -> do NOT duplicate U2 or revive U1.
    anch_u2_in_tail = extract_compaction_anchors(
        [c1, a1],
        [u2, a2, t2],
        include_active_user_request=True,
        full_history=full_history,
    )
    assert anch_u2_in_tail.active_user_request == ""

    # Case 2: U2 rolled into prefix -> extracts U2 verbatim, not U1.
    anch_u2_in_prefix = extract_compaction_anchors(
        [c1, a1, u2],
        [a2, t2],
        include_active_user_request=True,
        full_history=full_history,
    )
    assert anch_u2_in_prefix.active_user_request == "Turn 2: write ops runbook."

    # Case 3: Pre-turn compaction (include_active_user_request=False) -> empty.
    anch_pre_turn = extract_compaction_anchors(
        [c1, a1],
        [],
        include_active_user_request=False,
        full_history=[u1, c1, a1],
    )
    assert anch_pre_turn.active_user_request == ""
