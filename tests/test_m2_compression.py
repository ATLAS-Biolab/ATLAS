"""Compression & budget invariant tests (CMP-1..6, unified semantic engine)."""

from __future__ import annotations

import pytest
from core.config.models import CompactionConfig, CompressionConfig, OrchestrationConfig
from core.messages.compaction.overflow import (
    collapse_large_tool_results,
    estimate_messages_tokens,
    trim_history_to_fit,
)
from core.messages.compression import ContextBudget, ContextOverBudgetError
from core.messages.compression.tokens import estimate_message_tokens
from core.messages.context import InMemoryMessageContext
from core.messages.models import MessageType, UnifiedMessage
from core.orchestration.context_assembler import ContextAssembler
from core.orchestration.query_context import QueryContext
from tests.fixtures.compression.session import long_user_messages, tool_group_messages


def test_context_budget_measures_whole_request_without_output_reserve() -> None:
    """CMP-1：整包水位 = a_in × ratio；输出预留不占用输入预算。"""
    budget = ContextBudget(
        a_in=10_000,
        b_system_prompt=1_000,
        b_auxiliary_prompt=2_000,
        trigger_ratio=0.8,
        target_ratio=0.6,
    )

    assert budget.fixed_prompt_tokens == 3_000
    assert budget.total_trigger_budget == 8_000
    assert budget.total_target_budget == 6_000
    assert budget.total_input_budget == 10_000
    assert budget.trigger_tokens == 5_000
    assert budget.target_tokens == 3_000
    assert budget.c_available == 7_000
    assert budget.trigger_tokens + budget.fixed_prompt_tokens == budget.total_trigger_budget


def test_context_budget_history_projection_never_negative() -> None:
    """固定提示已吃掉整个水位时，历史侧预算落到 0 而非负数。"""
    budget = ContextBudget(a_in=1_000, b_system_prompt=900, b_auxiliary_prompt=400)

    assert budget.fixed_prompt_tokens == 1_300
    assert budget.trigger_tokens == 0
    assert budget.target_tokens == 0
    assert budget.c_available == 0


def test_message_estimator_ignores_display_only_duplicates() -> None:
    message = UnifiedMessage(
        session_id="wire_tokens",
        message_type=MessageType.TOOL_RESULT,
        content="x" * 400,
        display_content="display-only" * 100,
        tool_params='{"query":"display-only"}',
        tool_result="x" * 400,
    )

    assert estimate_message_tokens(message) == 100


def test_cmp1_output_within_budget() -> None:
    session_id = "s1"
    messages = long_user_messages(session_id, 8, size=300) + tool_group_messages(session_id)
    budget = ContextBudget(a_in=4000, b_system_prompt=20, trigger_ratio=0.5, target_ratio=0.4)
    collapsed, _ = collapse_large_tool_results(
        messages, max_chars=200, preview_chars=50, round_max_chars=400
    )
    outcome = trim_history_to_fit(collapsed, budget.target_tokens)
    assert outcome.remaining_tokens <= budget.target_tokens
    assert estimate_messages_tokens(outcome.messages) == outcome.remaining_tokens


def test_cmp3_tool_pair_atomicity_preserved_under_trim() -> None:
    session_id = "s3"
    messages = long_user_messages(session_id, 6, size=300) + tool_group_messages(session_id)
    outcome = trim_history_to_fit(messages, 250)
    call_ids: set[str] = set()
    for msg in outcome.messages:
        for tc in msg.tool_calls or []:
            if tc.get("id"):
                call_ids.add(str(tc["id"]))
        if msg.message_type == MessageType.TOOL_RESULT and msg.tool_call_id:
            assert msg.tool_call_id in call_ids


@pytest.mark.asyncio
async def test_cmp6_raises_when_impossible() -> None:
    session_id = "s6"
    context = InMemoryMessageContext()
    for msg in long_user_messages(session_id, 6, size=800):
        context.append(msg)
    assembler = ContextAssembler(
        context=context,
        config=OrchestrationConfig(
            compression=CompressionConfig(context_window=200, trigger_ratio=0.8, target_ratio=0.6),
            compaction=CompactionConfig(),
        ),
    )
    ctx = QueryContext(
        session_id=session_id,
        user_input="overflow",
        system_prompt="sys",
        tools=[],
    )
    with pytest.raises(ContextOverBudgetError):
        await assembler.build(ctx)


def test_compaction_config_defaults_are_semantic_and_always_on() -> None:
    cfg = CompactionConfig()
    assert cfg.retain_ratio == 0.16
    assert cfg.max_consecutive_failures == 3
