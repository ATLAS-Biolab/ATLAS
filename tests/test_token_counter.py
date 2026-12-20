"""TokenCounter and stateless usage-anchored context accounting invariants."""

from __future__ import annotations

import json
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
from core.llm.router import ModelRouter, ResolvedModel
from core.messages.compression.budget import ContextBudget
from core.messages.compression.tokens import estimate_message_tokens, wire_image_parts
from core.messages.compression.usage_anchor import (
    USAGE_ANCHOR_META,
    build_usage_anchor,
    estimate_context_tokens,
    fixed_prompt_fingerprint,
    has_ephemeral_thinking_replay,
    is_plausible_prompt_tokens,
)
from core.messages.context import InMemoryMessageContext
from core.messages.models import DisplayMessage, MessageType, UnifiedMessage
from core.messages.parts import ImagePart, TextPart
from core.messages.store import InMemoryMessageStore
from core.orchestration.compactor import CompactionResult, SessionCompactor
from core.orchestration.context_assembler import BuiltContext, ContextAssembler
from core.orchestration.llm_caller import LlmCaller, StreamRoundComplete
from core.orchestration.query_context import QueryContext
from core.orchestration.query_session import QuerySession
from core.orchestration.request_images import resolve_request_images
from core.providers.llm_clients.google import _normalize_usage as normalize_google_usage
from core.providers.llm_clients.openai_compat_stream import (
    normalize_usage as normalize_openai_usage,
)
from core.providers.scripted_llm import LlmScriptStep, ScriptedLlmClient
from core.providers.tokens import (
    HeuristicTokenCounter,
    count_text,
    count_tool_call_tokens,
    get_token_counter,
    image_token_estimate,
    set_token_counter,
)
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.paths import user_scope
from core.tools.registry import ToolRegistry

_SHA = "a" * 64


def _img(width: int = 1024, height: int = 768) -> ImagePart:
    return ImagePart(
        path="/workspace/attachments/pic.png",
        sha256=_SHA,
        mime_type="image/png",
        width=width,
        height=height,
        byte_size=12_345,
    )


def test_heuristic_empty_and_ascii_ceiling() -> None:
    counter = HeuristicTokenCounter()
    assert counter.count_text("") == 0
    assert counter.count_text("a") == 1
    assert counter.count_text("abcd") == 1
    assert counter.count_text("abcde") == 2
    assert counter.count_text("x" * 400) == 100


def test_heuristic_cjk_and_multilingual_utf8() -> None:
    counter = HeuristicTokenCounter()
    cjk = "上下文压缩重设计" * 4  # 32 CJK chars
    assert counter.count_text(cjk) == 32
    assert counter.count_text(cjk) > len(cjk) // 4

    # Non-CJK multi-byte scripts (Cyrillic/Arabic) count via UTF-8 bytes/4 rather than chars/4.
    cyrillic = "приветмир" * 10  # 90 chars, 180 UTF-8 bytes
    assert counter.count_text(cyrillic) == (len(cyrillic.encode("utf-8")) + 3) // 4
    assert counter.count_text(cyrillic) > len(cyrillic) // 4


def test_module_counter_is_swappable() -> None:
    original = get_token_counter()
    try:
        set_token_counter(HeuristicTokenCounter())
        assert count_text("x" * 40) == 10
    finally:
        set_token_counter(original)


def test_tool_call_tokens_avoid_repr_inflation_and_ignore_extra_content() -> None:
    args = json.dumps({"path": "/a/b.py", "content": "line1\nline2\n" * 40})
    plain = {
        "id": "call_1234567890",
        "type": "function",
        "function": {"name": "file_write", "arguments": args},
    }
    signed = {
        **plain,
        "extra_content": {"google": {"thought_signature": "S" * 8_000}},
    }
    plain_tokens = count_tool_call_tokens(plain)
    assert plain_tokens == count_tool_call_tokens(signed)
    # Must be strictly smaller than counting Python str(dict) with escaped backslashes + wrapper keys.
    assert plain_tokens < count_text(str(plain))


def test_image_token_estimate_caps_high_res_under_anthropic_resize_rule() -> None:
    assert image_token_estimate(width=0, height=0) == 85
    assert image_token_estimate(width=4000, height=3000, detail="low") == 85
    # 4000x3000 must be resized before dividing by 750 (~1534), never raw 16,000 tokens.
    high_res = image_token_estimate(width=4000, height=3000, detail="auto")
    assert 1_000 <= high_res <= 1_700
    hd = image_token_estimate(width=1920, height=1080, detail="auto")
    assert 1_000 <= hd <= 1_700


def test_usage_anchor_hit_and_fail_closed_invalidation() -> None:
    sys_prompt = "You are Atlas."
    tools = [{"type": "function", "function": {"name": "echo", "parameters": {}}}]
    u0 = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.USER_INPUT,
        content="中文长文本" * 500,  # 2500 CJK chars (~2500 local tokens)
        message_index=0,
    )
    # Step 1: cold start builds a snapshot.
    acc0, snap0 = estimate_context_tokens(
        [u0],
        fixed_tokens=50,
        system_prompt=sys_prompt,
        tools=tools,
        model_id="deepseek-v4",
        build_snapshot=True,
    )
    assert acc0.source == "heuristic"
    assert snap0 is not None
    assert snap0.prefix_count == 1

    # Provider billed much lower real prompt_tokens (e.g. 1400) + 120 completion.
    anchor = build_usage_anchor(
        model_id="deepseek-v4",
        prompt_tokens=1_400,
        completion_tokens=120,
        snapshot=snap0,
    )
    assert anchor is not None
    a1 = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="回复内容" * 40,
        metadata={USAGE_ANCHOR_META: anchor},
        message_index=1,
    )
    t2 = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.TOOL_RESULT,
        content="x" * 400,  # 100 tokens delta
        message_index=2,
    )

    # Anchor hit: 1400 + 120 + 100 = 1620 (a1 not double-counted).
    acc1, snap1 = estimate_context_tokens(
        [u0, a1, t2],
        fixed_tokens=50,
        system_prompt=sys_prompt,
        tools=tools,
        model_id="deepseek-v4",
        build_snapshot=True,
    )
    assert acc1.source == "usage_anchor"
    assert acc1.total_tokens == 1_620
    assert snap1 is not None
    assert snap1.prefix_count == 3
    assert snap1.local_text_total == 50 + 2_500 + 160 + 100

    # Fail-closed on model switch.
    switched, _ = estimate_context_tokens(
        [u0, a1, t2],
        fixed_tokens=50,
        system_prompt=sys_prompt,
        tools=tools,
        model_id="claude-sonnet",
    )
    assert switched.source == "heuristic"

    # Fail-closed on system/tools change.
    changed_sys, _ = estimate_context_tokens(
        [u0, a1, t2],
        fixed_tokens=50,
        system_prompt="Different system prompt",
        tools=tools,
        model_id="deepseek-v4",
    )
    assert changed_sys.source == "heuristic"

    # Fail-closed on prefix mutation (e.g., rewrite or compaction summary prepended).
    u0_mutated = u0.model_copy(update={"content": "rewritten prefix"})
    mutated, _ = estimate_context_tokens(
        [u0_mutated, a1, t2],
        fixed_tokens=50,
        system_prompt=sys_prompt,
        tools=tools,
        model_id="deepseek-v4",
    )
    assert mutated.source == "heuristic"

    # Fail-closed when allow_usage_anchor=False (reactive overflow shrink).
    reactive, _ = estimate_context_tokens(
        [u0, a1, t2],
        fixed_tokens=50,
        system_prompt=sys_prompt,
        tools=tools,
        model_id="deepseek-v4",
        allow_usage_anchor=False,
    )
    assert reactive.source == "heuristic"


def test_usage_anchor_zero_completion_and_multi_message_span() -> None:
    u0 = UnifiedMessage(
        session_id="s2", message_type=MessageType.USER_INPUT, content="hello", message_index=0
    )
    _, snap0 = estimate_context_tokens(
        [u0], fixed_tokens=10, system_prompt="sys", model_id="m1", build_snapshot=True
    )
    assert snap0 is not None
    # completion_tokens == 0 → assistant reply is estimated locally instead of skipped.
    anchor_zero = build_usage_anchor(
        model_id="m1",
        prompt_tokens=500,
        completion_tokens=0,
        snapshot=snap0,
        assistant_span=2,
    )
    assert anchor_zero is not None
    a1 = UnifiedMessage(
        session_id="s2",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="x" * 40,  # 10 tokens
        message_index=1,
    )
    tc1 = UnifiedMessage(
        session_id="s2",
        message_type=MessageType.TOOL_CALL,
        content="y" * 40,  # 10 tokens
        metadata={USAGE_ANCHOR_META: anchor_zero},
        message_index=2,
    )
    acc, _ = estimate_context_tokens(
        [u0, a1, tc1], fixed_tokens=10, system_prompt="sys", model_id="m1"
    )
    assert acc.source == "usage_anchor"
    assert acc.total_tokens == 520


@pytest.mark.asyncio
async def test_query_session_persists_usage_anchor_across_turns_and_avoids_premature_compaction() -> (
    None
):
    """End-to-end: real provider usage prevents false compaction & survives reload."""
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    # Local heuristic estimates ~2000 CJK chars as ~2000 tokens (> 1700 trigger on 2000 window),
    # while provider reports only 600 real prompt_tokens + 40 completion_tokens.
    llm = ScriptedLlmClient(
        steps=[
            LlmScriptStep(
                content="第一轮回复",
                usage={"prompt_tokens": 600, "completion_tokens": 40, "total_tokens": 640},
            ),
            LlmScriptStep(
                content="第二轮回复",
                usage={"prompt_tokens": 920, "completion_tokens": 30, "total_tokens": 950},
            ),
        ]
    )
    config = OrchestrationConfig(
        compression=CompressionConfig(context_window=2_000, trigger_ratio=0.85, target_ratio=0.70),
        compaction=CompactionConfig(),
    )
    session = QuerySession(
        llm=llm,
        model="deepseek-v4",
        tool_registry=ToolRegistry(),
        store=store,
        context=context,
        system_prompt="sys",
        config=config,
    )

    displays1 = [
        d
        async for d in session.process_query(
            session_id="anchor_e2e",
            user_input="文" * 1_400,
            user_context={"user_id": "u1"},
        )
    ]
    assistant_displays = [d for d in displays1 if d.message_type == MessageType.ASSISTANT_RESPONSE]
    assert assistant_displays
    # DisplayMessage must never leak internal usage_anchor metadata to the UI.
    assert USAGE_ANCHOR_META not in assistant_displays[-1].data

    persisted = await store.list_for_session("anchor_e2e")
    assistant_rows = [m for m in persisted if m.message_type == MessageType.ASSISTANT_RESPONSE]
    assert len(assistant_rows) == 1
    anchor = assistant_rows[0].metadata.get(USAGE_ANCHOR_META)
    assert isinstance(anchor, dict)
    assert anchor["prompt_tokens"] == 600
    assert anchor["completion_tokens"] == 40
    assert anchor["model_id"] == "deepseek-v4"

    # Turn 2 in a brand-new QuerySession reloading from the same store (simulates process restart).
    # Adding 400 CJK chars makes local total ~1800+ (> 1700 trigger), but anchored total is
    # 600 + 40 + 400 = 1040 <= 1700, so NO compaction fires and the second anchor persists.
    reloaded = QuerySession(
        llm=llm,
        model="deepseek-v4",
        tool_registry=ToolRegistry(),
        store=store,
        context=InMemoryMessageContext(),
        system_prompt="sys",
        config=config,
    )
    displays2 = [
        d
        async for d in reloaded.process_query(
            session_id="anchor_e2e",
            user_input="字" * 400,
            user_context={"user_id": "u1"},
        )
    ]
    assert not any(d.message_type == MessageType.COMPACTION_SUMMARY for d in displays2)
    assert any("第二轮回复" in d.display_content for d in displays2)
    persisted2 = await store.list_for_session("anchor_e2e")
    assistant_rows2 = [m for m in persisted2 if m.message_type == MessageType.ASSISTANT_RESPONSE]
    assert len(assistant_rows2) == 2
    assert assistant_rows2[1].metadata[USAGE_ANCHOR_META]["prompt_tokens"] == 920


@pytest.mark.asyncio
async def test_compactor_degrade_scales_trim_when_anchored_usage_denser_than_local() -> None:
    """When real provider tokens exceed local heuristic, degrade still trims enough rounds."""
    session_id = "dense_anchor"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    sys_prompt = "sys"
    u0 = UnifiedMessage(
        session_id=session_id,
        message_type=MessageType.USER_INPUT,
        content="a" * 400,  # 100 local
        message_index=0,
    )
    _, snap0 = estimate_context_tokens(
        [u0], fixed_tokens=1, system_prompt=sys_prompt, model_id="claude-dense", build_snapshot=True
    )
    assert snap0 is not None
    # Provider reports 800 prompt + 100 completion = 900 real tokens (vs ~200 local!).
    anchor = build_usage_anchor(
        model_id="claude-dense",
        prompt_tokens=800,
        completion_tokens=100,
        snapshot=snap0,
        fixed_fingerprint_override=fixed_prompt_fingerprint(sys_prompt, "", None),
    )
    a1 = UnifiedMessage(
        session_id=session_id,
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="b" * 400,  # 100 local
        metadata={USAGE_ANCHOR_META: anchor},
        message_index=1,
    )
    u2 = UnifiedMessage(
        session_id=session_id,
        message_type=MessageType.USER_INPUT,
        content="c" * 400,  # 100 local -> anchored total = 1000 > trigger 850 (local total = 301!)
        message_index=2,
    )
    for m in (u0, a1, u2):
        await store.append(m)
        context.append(m)
    assert (
        estimate_message_tokens(u0) + estimate_message_tokens(a1) + estimate_message_tokens(u2)
        == 300
    )

    compactor = SessionCompactor(
        store=store,
        context=context,
        llm_pool=None,  # type: ignore[arg-type]
        model_router=None,  # type: ignore[arg-type]
        compaction=CompactionConfig(),
        compression=CompressionConfig(context_window=1_000, trigger_ratio=0.85, target_ratio=0.70),
    )
    budget = ContextBudget(a_in=1_000, b_system_prompt=1, trigger_ratio=0.85, target_ratio=0.70)
    recovery = await compactor.ensure_active_fits_budget(
        session_id=session_id,
        system_prompt=sys_prompt,
        model_id="claude-dense",
        budget=budget,
        skip_summarize=True,
    )
    assert recovery.fitted is True
    assert any(step.startswith("degrade_drop_rounds:") for step in recovery.steps)
    assert recovery.active_override is not None
    assert len(recovery.active_override) < 3
    # Ensure DisplayMessage projection stays clean for anchored assistant message.
    assert USAGE_ANCHOR_META not in DisplayMessage.from_unified(a1).data


def test_anchor_rejects_version_mismatch_and_implausible_prompt_tokens() -> None:
    u0 = UnifiedMessage(
        session_id="vcheck",
        message_type=MessageType.USER_INPUT,
        content="中" * 2_000,
        message_index=0,
    )
    _, snap0 = estimate_context_tokens(
        [u0], fixed_tokens=100, system_prompt="sys", model_id="m1", build_snapshot=True
    )
    assert snap0 is not None
    assert snap0.local_text_total == 2_100

    # Sanity floor: 400 / 2100 = 0.19 < 0.25 -> rejected fail-closed!
    assert not is_plausible_prompt_tokens(400, snap0.local_text_total)
    assert (
        build_usage_anchor(model_id="m1", prompt_tokens=400, completion_tokens=50, snapshot=snap0)
        is None
    )
    # Legitimate dense CJK ratio (900 / 2100 = 0.43 >= 0.25) -> accepted!
    valid_anchor = build_usage_anchor(
        model_id="m1", prompt_tokens=900, completion_tokens=50, snapshot=snap0
    )
    assert valid_anchor is not None

    # Mismatched anchor version must fail closed.
    bad_ver_anchor = {**valid_anchor, "v": 99}
    a1 = UnifiedMessage(
        session_id="vcheck",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="ok",
        metadata={USAGE_ANCHOR_META: bad_ver_anchor},
        message_index=1,
    )
    acc, _ = estimate_context_tokens([u0, a1], fixed_tokens=100, system_prompt="sys", model_id="m1")
    assert acc.source == "heuristic"


def test_reasoning_anchor_skips_completion_and_replay_blocks_fail_closed() -> None:
    u0 = UnifiedMessage(
        session_id="r1",
        message_type=MessageType.USER_INPUT,
        content="x" * 2_000,
        message_index=0,
    )
    _, snap0 = estimate_context_tokens(
        [u0], fixed_tokens=100, system_prompt="sys", model_id="gemini-2.5", build_snapshot=True
    )
    assert snap0 is not None
    # Reasoning turn: completion_tokens=1700 includes 1500 non-replayed thinking tokens.
    anchor = build_usage_anchor(
        model_id="gemini-2.5",
        prompt_tokens=500,
        completion_tokens=1_700,
        snapshot=snap0,
        has_reasoning=True,
    )
    assert anchor is not None
    assert anchor["completion_tokens"] == 0
    assert anchor["has_reasoning"] is True

    # Assistant message with encrypted reasoning (no plaintext reasoning_content) + next user turn.
    a1 = UnifiedMessage(
        session_id="r1",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="y" * 800,  # 200 visible tokens
        metadata={USAGE_ANCHOR_META: anchor},
        message_index=1,
    )
    u2 = UnifiedMessage(
        session_id="r1",
        message_type=MessageType.USER_INPUT,
        content="z" * 4_000,  # 1000 tokens
        message_index=2,
    )
    acc, snap1 = estimate_context_tokens(
        [u0, a1, u2],
        fixed_tokens=100,
        system_prompt="sys",
        model_id="gemini-2.5",
        build_snapshot=True,
    )
    assert acc.source == "usage_anchor"
    # Anchor base is 500 (not 500 + 1700), plus local visible delta (200 + 1000) = 1700.
    assert acc.total_tokens == 1_700
    assert snap1 is not None
    assert snap1.prefix_count == 3

    # Ephemeral thinking replay blocks change fixed_fingerprint so Turn 2 fails closed.
    plain_blocks = {"claude": {"tc1": [{"type": "text", "text": "hi"}, {"type": "tool_use"}]}}
    thinking_blocks = {"claude": {"tc1": [{"type": "thinking", "thinking": "..."}]}}
    encrypted_resp = {"gpt-5": {"tc1": [{"type": "reasoning", "encrypted_content": "abc"}]}}
    assert has_ephemeral_thinking_replay("claude", plain_blocks, None) is False
    assert has_ephemeral_thinking_replay("claude", thinking_blocks, None) is True
    assert has_ephemeral_thinking_replay("gpt-5", None, encrypted_resp) is True

    _, snap_in_turn = estimate_context_tokens(
        [u0],
        fixed_tokens=100,
        system_prompt="sys",
        model_id="claude",
        replay_blocks_active=True,
        build_snapshot=True,
    )
    assert snap_in_turn is not None
    replay_anchor = build_usage_anchor(
        model_id="claude",
        prompt_tokens=20_000,
        completion_tokens=200,
        snapshot=snap_in_turn,
    )
    a_replay = UnifiedMessage(
        session_id="r1",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="done",
        metadata={USAGE_ANCHOR_META: replay_anchor},
        message_index=1,
    )
    # Next turn has replay_blocks_active=False -> fails closed (no 20k phantom carry-over!).
    acc_turn2, _ = estimate_context_tokens(
        [u0, a_replay, u2],
        fixed_tokens=100,
        system_prompt="sys",
        model_id="claude",
        replay_blocks_active=False,
    )
    assert acc_turn2.source == "heuristic"
    assert acc_turn2.total_tokens < 5_000


@pytest.mark.asyncio
async def test_reactive_shrink_ignores_low_anchor_and_forces_trim() -> None:
    """When reactive overflow shrink runs, low usage_anchor is bypassed so rounds drop."""
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    sys_prompt = "sys"
    r0_u = UnifiedMessage(
        session_id="rx_sess",
        message_type=MessageType.USER_INPUT,
        content="a" * 1_600,  # 400
        message_index=0,
    )
    _, snap0 = estimate_context_tokens(
        [r0_u], fixed_tokens=10, system_prompt=sys_prompt, model_id="m_low", build_snapshot=True
    )
    assert snap0 is not None
    # Low provider anchor makes anchored total = 200 + 20 + 250 = 470 <= 800,
    # whereas local heuristic is 10 + 400 + 300 + 250 = 960 > 800.
    low_anchor = build_usage_anchor(
        model_id="m_low",
        prompt_tokens=200,
        completion_tokens=20,
        snapshot=snap0,
        fixed_fingerprint_override=fixed_prompt_fingerprint(sys_prompt, "", None),
    )
    assert low_anchor is not None
    r0_a = UnifiedMessage(
        session_id="rx_sess",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="b" * 1_200,  # 300
        metadata={USAGE_ANCHOR_META: low_anchor},
        message_index=1,
    )
    r1_u = UnifiedMessage(
        session_id="rx_sess",
        message_type=MessageType.USER_INPUT,
        content="c" * 1_000,  # 250
        message_index=2,
    )
    for m in (r0_u, r0_a, r1_u):
        await store.append(m)
        context.append(m)
    compactor = SessionCompactor(
        store=store,
        context=context,
        llm_pool=None,  # type: ignore[arg-type]
        model_router=None,  # type: ignore[arg-type]
        compaction=CompactionConfig(),
        compression=CompressionConfig(context_window=1_000, trigger_ratio=0.80, target_ratio=0.70),
    )
    budget = ContextBudget(a_in=1_000, b_system_prompt=10, trigger_ratio=0.80, target_ratio=0.70)
    recovery = await compactor.ensure_active_fits_budget(
        session_id="rx_sess",
        system_prompt=sys_prompt,
        model_id="m_low",
        allow_usage_anchor=False,
        budget=budget,
        skip_summarize=True,
    )
    assert recovery.fitted is True
    assert recovery.active_override is not None
    assert len(recovery.active_override) == 1


@pytest.mark.asyncio
async def test_compactor_and_context_assembler_consistent_under_dense_anchor_and_drop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invariants: undroppable dense anchor reports fitted=False, anchor drop recovers, recompact trims."""
    # Case A: Single undroppable round with a dense usage_anchor (anchored total 12,000 > 10,000
    # while local heuristic is only 5,000). Compactor cannot drop the only round and MUST report
    # fitted=False rather than falsely succeeding.
    store_a = InMemoryMessageStore()
    ctx_a = InMemoryMessageContext()
    sys_a = "s" * 8_000  # 2000 local
    u_a = UnifiedMessage(
        session_id="s_alg",
        message_type=MessageType.USER_INPUT,
        content="x" * 8_000,  # 2000 local
        message_index=0,
    )
    _, snap_a = estimate_context_tokens(
        [u_a], fixed_tokens=2_000, system_prompt=sys_a, model_id="m_dense", build_snapshot=True
    )
    assert snap_a is not None
    dense_anchor_a = build_usage_anchor(
        model_id="m_dense",
        prompt_tokens=9_500,
        completion_tokens=1_500,
        snapshot=snap_a,
    )
    tc_a = UnifiedMessage(
        session_id="s_alg",
        message_type=MessageType.TOOL_CALL,
        content="call",
        tool_calls=[
            {"id": "tc1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
        ],
        metadata={USAGE_ANCHOR_META: dense_anchor_a},
        message_index=1,
    )
    tr_a = UnifiedMessage(
        session_id="s_alg",
        message_type=MessageType.TOOL_RESULT,
        content="y" * 4_000,  # 1000 local -> anchored total = 12,000 > 10,000
        tool_call_id="tc1",
        message_index=2,
    )
    for m in (u_a, tc_a, tr_a):
        await store_a.append(m)
        ctx_a.append(m)
    comp_a = SessionCompactor(
        store=store_a,
        context=ctx_a,
        llm_pool=None,  # type: ignore[arg-type]
        model_router=None,  # type: ignore[arg-type]
        compaction=CompactionConfig(),
        compression=CompressionConfig(context_window=10_000, trigger_ratio=0.85, target_ratio=0.70),
    )
    budget_a = ContextBudget(
        a_in=10_000, b_system_prompt=2_000, trigger_ratio=0.85, target_ratio=0.70
    )
    rec_a = await comp_a.ensure_active_fits_budget(
        session_id="s_alg",
        system_prompt=sys_a,
        model_id="m_dense",
        budget=budget_a,
        skip_summarize=True,
    )
    assert rec_a.fitted is False

    # Case B: Dropping a dense anchored Round 0 leaves plain ASCII Round 1 (4000 local tokens).
    # Anchor invalidates -> 1000 + 4000 = 5000 <= 10000 -> compactor MUST report fitted=True
    # (no spurious ContextOverBudgetError!).
    store_b = InMemoryMessageStore()
    ctx_b = InMemoryMessageContext()
    sys_b = "s" * 4_000  # 1000 local tokens
    r0_u = UnifiedMessage(
        session_id="s_drop",
        message_type=MessageType.USER_INPUT,
        content="a" * 4_000,  # 1000 local
        message_index=0,
    )
    _, snap_b = estimate_context_tokens(
        [r0_u], fixed_tokens=1_000, system_prompt=sys_b, model_id="m_plain", build_snapshot=True
    )
    assert snap_b is not None
    dense_anchor = build_usage_anchor(
        model_id="m_plain",
        prompt_tokens=10_000,
        completion_tokens=2_000,
        snapshot=snap_b,
    )
    r0_a = UnifiedMessage(
        session_id="s_drop",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="b" * 4_000,  # 1000 local
        metadata={USAGE_ANCHOR_META: dense_anchor},
        message_index=1,
    )
    r1_u = UnifiedMessage(
        session_id="s_drop",
        message_type=MessageType.USER_INPUT,
        content="c" * 16_000,  # 4000 local -> anchored total = 16,000, local total = 7,000
        message_index=2,
    )
    for m in (r0_u, r0_a, r1_u):
        await store_b.append(m)
        ctx_b.append(m)
    comp_b = SessionCompactor(
        store=store_b,
        context=ctx_b,
        llm_pool=None,  # type: ignore[arg-type]
        model_router=None,  # type: ignore[arg-type]
        compaction=CompactionConfig(),
        compression=CompressionConfig(context_window=10_000, trigger_ratio=0.85, target_ratio=0.70),
    )
    budget_b = ContextBudget(
        a_in=10_000, b_system_prompt=1_000, trigger_ratio=0.85, target_ratio=0.70
    )
    rec_b = await comp_b.ensure_active_fits_budget(
        session_id="s_drop",
        system_prompt=sys_b,
        model_id="m_plain",
        budget=budget_b,
        skip_summarize=True,
    )
    assert rec_b.fitted is True
    assert rec_b.active_override is not None
    assert len(rec_b.active_override) == 1

    # Verify ContextAssembler agrees (no ContextOverBudgetError).
    assembler = ContextAssembler(
        context=ctx_b,
        config=OrchestrationConfig(
            compression=CompressionConfig(context_window=10_000, trigger_ratio=0.85),
            compaction=CompactionConfig(),
        ),
    )
    qctx = QueryContext(
        session_id="s_drop",
        user_input="",
        system_prompt=sys_b,
        resolved_model=ResolvedModel(
            model_id="m_plain",
            provider_id="p",
            tool_calling_mode="openai",
            context_window=10_000,
            max_output_tokens=512,
            route_reason="default",
            selection_source="default",
            was_auto=False,
        ),
        semantic_active_override=list(rec_b.active_override),
    )
    built = await assembler.build(qctx)
    assert built.diagnostics is not None
    assert built.diagnostics["packet_tokens"] <= 10_000

    # Case C: Post-recompact trim (a_in=10_000, fixed=1_000, target=7_000).
    # Summary (500) + retained round (6_500) + current turn (3_000) = 11_000 > 10_000.
    # Post-recompact trim MUST drop the retained round so ContextAssembler succeeds!
    store_c = InMemoryMessageStore()
    ctx_c = InMemoryMessageContext()
    for i, text in enumerate(("u" * 20_000, "a" * 16_000, "q" * 12_000)):
        m = UnifiedMessage(
            session_id="s_rec",
            message_type=MessageType.USER_INPUT if i != 1 else MessageType.ASSISTANT_RESPONSE,
            content=text,
            message_index=i,
        )
        await store_c.append(m)
        ctx_c.append(m)
    comp_c = SessionCompactor(
        store=store_c,
        context=ctx_c,
        llm_pool=None,  # type: ignore[arg-type]
        model_router=None,  # type: ignore[arg-type]
        compaction=CompactionConfig(),
        compression=CompressionConfig(context_window=10_000, trigger_ratio=0.85, target_ratio=0.70),
    )

    async def _fake_compact(**_kwargs: Any) -> CompactionResult:
        summary = UnifiedMessage(
            session_id="s_rec",
            message_type=MessageType.COMPACTION_SUMMARY,
            content="s" * 2_000,  # 500 local
            message_index=3,
        )
        ret_u = UnifiedMessage(
            session_id="s_rec",
            message_type=MessageType.USER_INPUT,
            content="r" * 26_000,  # 6500 local (droppable round after summary)
            message_index=4,
        )
        cur_u = UnifiedMessage(
            session_id="s_rec",
            message_type=MessageType.USER_INPUT,
            content="c" * 12_000,  # 3000 local (1000 + 500 + 3000 = 4500 <= 7000!)
            message_index=5,
        )
        for item in (summary, ret_u, cur_u):
            ctx_c.append(item)
        return CompactionResult(compacted=True, summary_message=summary, reason="ok")

    monkeypatch.setattr(comp_c, "compact_session", _fake_compact)
    budget_c = ContextBudget(
        a_in=10_000, b_system_prompt=1_000, trigger_ratio=0.85, target_ratio=0.70
    )
    rec_c = await comp_c.ensure_active_fits_budget(
        session_id="s_rec",
        system_prompt="s" * 4_000,
        model_id="m_dense",
        budget=budget_c,
        skip_summarize=False,
    )
    assert rec_c.fitted is True
    assert rec_c.active_override is not None
    assert any(step.startswith("drop_rounds:") for step in rec_c.steps)
    post_acc_c, _ = estimate_context_tokens(
        list(rec_c.active_override),
        fixed_tokens=1_000,
        system_prompt="s" * 4_000,
        model_id="m_dense",
        allow_usage_anchor=False,
    )
    assert post_acc_c.total_tokens <= budget_c.total_input_budget


@pytest.mark.asyncio
async def test_generate_image_tool_result_and_unresolved_workspace_images(tmp_path: Path) -> None:
    gen_msg = UnifiedMessage.with_parts(
        session_id="s_img",
        message_type=MessageType.TOOL_RESULT,
        parts=[TextPart(text="generated"), _img(1920, 1080)],
        tool_call_id="tc1",
        tool_name="generate_image",
        message_index=0,
    )
    assert wire_image_parts(gen_msg) == ()
    assert estimate_message_tokens(gen_msg) == count_text("generated")

    acc, snap = estimate_context_tokens(
        [gen_msg], fixed_tokens=10, system_prompt="sys", model_id="m1", build_snapshot=True
    )
    assert acc.total_tokens == 10 + count_text("generated")
    assert snap is not None
    assert snap.local_text_total == 10 + count_text("generated")

    # Missing file on disk -> resolve_request_images reports unresolved=1.
    wire = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image_ref",
                    "path": "/workspace/attachments/missing.png",
                    "sha256": _SHA,
                    "mime_type": "image/png",
                    "width": 1024,
                    "height": 768,
                    "byte_size": 1000,
                }
            ],
        }
    ]
    resolved = await resolve_request_images(
        wire,
        storage_root=str(tmp_path),
        workspace_scope=user_scope("u1"),
        user_id="u1",
    )
    assert resolved.image_count == 0
    assert resolved.unresolved == 1


@pytest.mark.asyncio
async def test_byok_isolation_reasoning_turn_and_tool_loop_in_query_session() -> None:
    # BYOK selection_id does not collide with platform anchor.
    u0 = UnifiedMessage(
        session_id="byok",
        message_type=MessageType.USER_INPUT,
        content="中" * 1_000,
        message_index=0,
    )
    _, snap_plat = estimate_context_tokens(
        [u0], fixed_tokens=100, system_prompt="sys", model_id="deepseek-v4", build_snapshot=True
    )
    assert snap_plat is not None
    plat_anchor = build_usage_anchor(
        model_id="deepseek-v4", prompt_tokens=600, completion_tokens=20, snapshot=snap_plat
    )
    a1_plat = UnifiedMessage(
        session_id="byok",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="ok",
        metadata={USAGE_ANCHOR_META: plat_anchor},
        message_index=1,
    )
    acc_byok, _ = estimate_context_tokens(
        [u0, a1_plat],
        fixed_tokens=100,
        system_prompt="sys",
        model_id="personal:deepseek-v4",
    )
    assert acc_byok.source == "heuristic"
    assert acc_byok.total_tokens == 1_100 + count_text("ok")

    # End-to-end QuerySession: reasoning turn persists has_reasoning=True & completion_tokens=0.
    class _ReasoningLlm:
        def __init__(self) -> None:
            self.calls = 0

        async def stream(self, **_kwargs: Any):
            self.calls += 1
            if self.calls == 1:
                yield {"delta_reasoning": "think " * 400, "finish_reason": None}
                yield {"delta_content": "短回复", "finish_reason": None}
                yield {
                    "delta_content": "",
                    "finish_reason": "stop",
                    "usage": {
                        "prompt_tokens": 500,
                        "completion_tokens": 1_700,
                        "reasoning_tokens": 1_500,
                        "total_tokens": 2_200,
                    },
                }
                return
            yield {"delta_content": "第二轮", "finish_reason": None}
            yield {
                "delta_content": "",
                "finish_reason": "stop",
                "usage": {
                    "prompt_tokens": 1_200,
                    "completion_tokens": 20,
                    "total_tokens": 1_220,
                },
            }

        async def complete(self, **_kwargs: Any) -> dict[str, Any]:
            return {"content": "Title", "finish_reason": "stop"}

    store = InMemoryMessageStore()
    session = QuerySession(
        llm=_ReasoningLlm(),  # type: ignore[arg-type]
        model="reasoner-x",
        tool_registry=ToolRegistry(),
        store=store,
        context=InMemoryMessageContext(),
        system_prompt="sys",
        config=OrchestrationConfig(
            compression=CompressionConfig(context_window=8_000),
            compaction=CompactionConfig(),
        ),
    )
    _ = [d async for d in session.process_query(session_id="rs1", user_input="x" * 2_000)]
    _ = [d async for d in session.process_query(session_id="rs1", user_input="y" * 2_000)]
    rs_rows = [
        m
        for m in await store.list_for_session("rs1")
        if m.message_type == MessageType.ASSISTANT_RESPONSE
    ]
    assert len(rs_rows) == 2
    assert rs_rows[0].metadata[USAGE_ANCHOR_META]["has_reasoning"] is True
    assert rs_rows[0].metadata[USAGE_ANCHOR_META]["completion_tokens"] == 0
    assert rs_rows[1].metadata[USAGE_ANCHOR_META]["has_reasoning"] is False
    assert rs_rows[1].metadata[USAGE_ANCHOR_META]["prompt_tokens"] == 1_200

    # End-to-end multi-iteration tool loop with collapsed large tool result maintains anchor.
    class _EchoBigTool:
        name = "echo_big"
        description = "Returns a big output."
        metadata = ToolMetadata(read_only=True, concurrency_safe=True, permission_tier="auto")

        def get_schema(self) -> dict[str, Any]:
            return {"type": "object", "properties": {}}

        async def needs_permission(self, parameters: dict[str, Any]) -> bool:
            del parameters
            return False

        async def call(self, parameters: dict[str, Any], ctx: ToolExecutionContext):
            del parameters, ctx
            yield ToolOutput(summary="ok", details="k" * 2_000)

    reg = ToolRegistry()
    reg.register(_EchoBigTool())
    tc = {"id": "tc1", "type": "function", "function": {"name": "echo_big", "arguments": "{}"}}
    tool_llm = ScriptedLlmClient(
        steps=[
            LlmScriptStep(
                content="calling",
                tool_calls=[tc],
                finish_reason="tool_calls",
                usage={"prompt_tokens": 300, "completion_tokens": 30, "total_tokens": 330},
            ),
            LlmScriptStep(
                content="all done",
                finish_reason="stop",
                usage={"prompt_tokens": 730, "completion_tokens": 20, "total_tokens": 750},
            ),
        ]
    )
    tool_store = InMemoryMessageStore()
    tool_session = QuerySession(
        llm=tool_llm,
        model="tool-m",
        tool_registry=reg,
        store=tool_store,
        context=InMemoryMessageContext(),
        system_prompt="sys",
        config=OrchestrationConfig(
            compression=CompressionConfig(
                context_window=8_000,
                tool_result_max_chars=400,
                tool_result_preview_chars=200,
            ),
            compaction=CompactionConfig(),
        ),
    )
    _ = [d async for d in tool_session.process_query(session_id="ts1", user_input="q" * 1_000)]
    persisted = await tool_store.list_for_session("ts1")
    anchored_rows = [m for m in persisted if USAGE_ANCHOR_META in m.metadata]
    assert len(anchored_rows) == 2
    assert anchored_rows[0].message_type == MessageType.TOOL_CALL
    assert anchored_rows[0].metadata[USAGE_ANCHOR_META]["prompt_tokens"] == 300
    assert anchored_rows[0].metadata[USAGE_ANCHOR_META]["assistant_span"] == 2
    assert anchored_rows[1].message_type == MessageType.ASSISTANT_RESPONSE
    assert anchored_rows[1].metadata[USAGE_ANCHOR_META]["prompt_tokens"] == 730


@pytest.mark.asyncio
async def test_provider_reasoning_tokens_and_llm_caller_fallback_anchor() -> None:
    g_no_think = normalize_google_usage(
        {"promptTokenCount": 100, "candidatesTokenCount": 40, "totalTokenCount": 140}
    )
    assert g_no_think == {
        "prompt_tokens": 100,
        "completion_tokens": 40,
        "total_tokens": 140,
    }
    g_think = normalize_google_usage(
        {
            "promptTokenCount": 100,
            "candidatesTokenCount": 40,
            "thoughtsTokenCount": 300,
            "totalTokenCount": 440,
        }
    )
    assert g_think is not None
    assert g_think["reasoning_tokens"] == 300
    assert g_think["completion_tokens"] == 340

    oai_think = normalize_openai_usage(
        {
            "prompt_tokens": 200,
            "completion_tokens": 500,
            "completion_tokens_details": {"reasoning_tokens": 450},
        }
    )
    assert oai_think is not None
    assert oai_think["reasoning_tokens"] == 450

    # LlmCaller L3 fallback: primary fails with 503 -> fallback succeeds -> anchor uses fallback id.
    catalog = ModelCatalog(
        providers={
            "p1": LlmProvider(id="p1", display_name="P1", kind=LlmProviderKind.OPENAI_COMPAT),
            "p2": LlmProvider(id="p2", display_name="P2", kind=LlmProviderKind.OPENAI_COMPAT),
        },
        models={
            "primary-m": LlmModel(
                id="primary-m",
                provider_id="p1",
                display_name="Primary",
                context_window=8_000,
                max_output_tokens=512,
                tool_calling_mode="openai",
            ),
            "fallback-m": LlmModel(
                id="fallback-m",
                provider_id="p2",
                display_name="Fallback",
                context_window=8_000,
                max_output_tokens=512,
                tool_calling_mode="openai",
            ),
        },
    )

    class _FailClient:
        async def stream(self, **_kwargs: Any):
            if False:
                yield {}
            raise LlmApiError("down", status_code=503)

    ok_client = ScriptedLlmClient(
        steps=[
            LlmScriptStep(
                content="fallback ok",
                usage={"prompt_tokens": 600, "completion_tokens": 25, "total_tokens": 625},
            )
        ]
    )

    class _FakePool:
        personal = None

        def credentialed_providers(self) -> frozenset[str]:
            return frozenset({"p1", "p2"})

        def for_model(self, resolved: ResolvedModel) -> Any:
            return _FailClient() if resolved.model_id == "primary-m" else ok_client

    cfg = OrchestrationConfig(
        llm_retry=LlmRetryConfig(max_attempts=1, base_delay_ms=0, max_delay_ms=0),
        llm_fallback=LlmFallbackConfig(enabled=True, max_switches=1),
    )
    router = ModelRouter(
        catalog,
        default_model="primary-m",
        fallback_config=cfg.llm_fallback,
    )
    caller = LlmCaller(
        pool=_FakePool(),  # type: ignore[arg-type]
        router=router,
        catalog=catalog,
        default_model="primary-m",
        config=cfg,
    )
    u0 = UnifiedMessage(
        session_id="fb1",
        message_type=MessageType.USER_INPUT,
        content="a" * 2_000,
        message_index=0,
    )
    _, snap = estimate_context_tokens(
        [u0], fixed_tokens=10, system_prompt="sys", model_id="primary-m", build_snapshot=True
    )
    assert snap is not None
    built = BuiltContext(
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": u0.content}],
        tools=[],
        prompt_snapshot=snap,
    )
    qctx = QueryContext(
        session_id="fb1",
        user_input="a" * 2_000,
        system_prompt="sys",
        model_override="primary-m",
    )
    events = [ev async for ev in caller.call_streaming(qctx, built)]
    complete_events = [ev for ev in events if isinstance(ev, StreamRoundComplete)]
    assert len(complete_events) == 1
    anchor = complete_events[0].response.usage_anchor
    assert anchor is not None
    assert anchor["model_id"] == "fallback-m"
    assert anchor["prompt_tokens"] == 600


def test_reasoning_history_excluded_from_sanity_floor_and_anthropic_has_thinking() -> None:
    """P1-2 & P2-2: non-replayed reasoning_content never trips 0.25 floor; redacted thinking flagged."""
    from core.providers.llm_clients.anthropic import _stream_result

    u0 = UnifiedMessage(
        session_id="s_reason_floor",
        message_type=MessageType.USER_INPUT,
        content="a" * 12_000,  # 3,000 wire tokens
        message_index=0,
    )
    # 15,000 tokens of historical reasoning_content (NOT replayed across turns on Claude/Gemini).
    a1 = UnifiedMessage(
        session_id="s_reason_floor",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="b" * 2_000,  # 500 wire tokens
        metadata={"reasoning_content": "t" * 60_000},
        message_index=1,
    )
    u2 = UnifiedMessage(
        session_id="s_reason_floor",
        message_type=MessageType.USER_INPUT,
        content="c" * 80,  # 20 wire tokens
        message_index=2,
    )
    _, snap = estimate_context_tokens(
        [u0, a1, u2],
        fixed_tokens=100,
        system_prompt="sys",
        model_id="claude-opus",
        build_snapshot=True,
    )
    assert snap is not None
    # Physical floor must only count guaranteed wire-sent text (100 + 3000 + 500 + 20 = 3620),
    # NOT 18,620 (which would cause 0.25 * 18620 = 4655 to reject real prompt_tokens=3520).
    assert snap.local_text_total == 3_620
    anchor = build_usage_anchor(
        model_id="claude-opus",
        prompt_tokens=3_520,
        completion_tokens=100,
        snapshot=snap,
    )
    assert anchor is not None
    assert anchor["prompt_tokens"] == 3_520

    # Anthropic redacted/omitted thinking on a final (non-tool-call) turn sets has_thinking=True.
    res_think = _stream_result(
        blocks={
            0: {"type": "redacted_thinking", "data": "opaque"},
            1: {"type": "text", "text": "answer"},
        },
        partial_input={},
        finish="stop",
        usage={"input_tokens": 100, "output_tokens": 400},
    )
    assert res_think.get("has_thinking") is True
    assert "anthropic_content" not in res_think

    res_plain = _stream_result(
        blocks={0: {"type": "text", "text": "plain"}},
        partial_input={},
        finish="stop",
        usage={"input_tokens": 100, "output_tokens": 20},
    )
    assert "has_thinking" not in res_plain


def _write_png(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (64, 64)) -> str:
    import hashlib
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", size, color=color).save(buf, format="PNG")
    raw = buf.getvalue()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


@pytest.mark.asyncio
async def test_usage_anchor_survives_overwritten_and_deleted_png_after_restart_and_triggers_compaction(
    tmp_path: Path,
) -> None:
    """Repro web_1097acf57a0d & web_e9fc36471c8c: overwritten/deleted PNGs after restart must stay anchored."""
    from core.media.normalize import VisionImageCache
    from core.messages.compaction.overflow import ImageBudgetPolicy
    from core.tools.paths import resolve_workspace_path

    scope = user_scope("u_repro")
    fig_path = resolve_workspace_path(str(tmp_path), scope, "/workspace/fig3_resource.png")
    crop_path = resolve_workspace_path(str(tmp_path), scope, "/workspace/.check/s09_all.png")
    sha_v1 = _write_png(fig_path, (255, 0, 0))
    sha_crop = _write_png(crop_path, (0, 255, 0))

    catalog = ModelCatalog(
        providers={
            "p1": LlmProvider(id="p1", display_name="P1", kind=LlmProviderKind.OPENAI_COMPAT)
        },
        models={
            "vision-m": LlmModel(
                id="vision-m",
                provider_id="p1",
                display_name="Vision",
                context_window=10_000,
                max_output_tokens=512,
                tool_calling_mode="openai",
                input_modalities=("text", "image"),
                max_images_per_request=10,
            )
        },
    )
    cfg = OrchestrationConfig(
        compaction=CompactionConfig(),
        compression=CompressionConfig(context_window=10_000, trigger_ratio=0.85, target_ratio=0.60),
    )

    # Seed Turn 1 history containing two workspace images (one will be overwritten, one deleted).
    store = InMemoryMessageStore()
    ctx_mem = InMemoryMessageContext()
    sid = "s_img_restart"
    seed_msgs = [
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.USER_INPUT,
            content="Plot fig3 and inspect crop",
            message_index=0,
        ),
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="",
            tool_calls=[
                {
                    "id": "tc_fig",
                    "type": "function",
                    "function": {
                        "name": "file_read",
                        "arguments": '{"path":"/workspace/fig3_resource.png"}',
                    },
                },
                {
                    "id": "tc_crop",
                    "type": "function",
                    "function": {
                        "name": "file_read",
                        "arguments": '{"path":"/workspace/.check/s09_all.png"}',
                    },
                },
            ],
            message_index=1,
        ),
        UnifiedMessage.with_parts(
            session_id=sid,
            message_type=MessageType.TOOL_RESULT,
            tool_name="file_read",
            tool_call_id="tc_fig",
            parts=[
                TextPart(text="Image /workspace/fig3_resource.png"),
                ImagePart(
                    path="/workspace/fig3_resource.png",
                    sha256=sha_v1,
                    mime_type="image/png",
                    width=64,
                    height=64,
                    byte_size=fig_path.stat().st_size,
                ),
            ],
            message_index=2,
        ),
        UnifiedMessage.with_parts(
            session_id=sid,
            message_type=MessageType.TOOL_RESULT,
            tool_name="file_read",
            tool_call_id="tc_crop",
            parts=[
                TextPart(text="Image /workspace/.check/s09_all.png"),
                ImagePart(
                    path="/workspace/.check/s09_all.png",
                    sha256=sha_crop,
                    mime_type="image/png",
                    width=64,
                    height=64,
                    byte_size=crop_path.stat().st_size,
                ),
            ],
            message_index=3,
        ),
    ]
    for m in seed_msgs:
        await store.append(m)
        ctx_mem.append(m)

    # Now mutate workspace exactly like production: overwrite fig3_resource.png (new sha256)
    # and delete .check/s09_all.png, then simulate process restart with a fresh empty VisionImageCache.
    sha_v2 = _write_png(fig_path, (0, 0, 255))
    assert sha_v2 != sha_v1
    crop_path.unlink()
    cold_cache = VisionImageCache()

    # Follow-up text turns where local estimate (~3,000) underestimates real API prompt_tokens (8,900),
    # mirroring the 1.55x tokenizer ratio observed on web_1097acf57a0d.
    u_follow = UnifiedMessage(
        session_id=sid,
        message_type=MessageType.USER_INPUT,
        content="x" * 8_000,  # ~2,000 local tokens
        message_index=4,
    )
    await store.append(u_follow)
    ctx_mem.append(u_follow)

    captured_wires: list[list[dict[str, Any]]] = []

    class _RecordingClient:
        async def stream(self, **kwargs: Any):
            captured_wires.append(kwargs["messages"])
            yield {"delta_content": "分析完成", "finish_reason": None}
            yield {
                "delta_content": "",
                "finish_reason": "stop",
                "usage": {
                    "prompt_tokens": 8_900,
                    "completion_tokens": 20,
                    "total_tokens": 8_920,
                },
            }

    class _SinglePool:
        personal = None

        def credentialed_providers(self) -> frozenset[str]:
            return frozenset({"p1"})

        def for_model(self, _resolved: ResolvedModel) -> Any:
            return _RecordingClient()

    router = ModelRouter(catalog, default_model="vision-m")
    assembler = ContextAssembler(context=ctx_mem, config=cfg)
    caller = LlmCaller(
        pool=_SinglePool(),  # type: ignore[arg-type]
        router=router,
        catalog=catalog,
        default_model="vision-m",
        config=cfg,
        storage_root=str(tmp_path),
        image_cache=cold_cache,
        context=ctx_mem,
    )
    qctx = QueryContext(
        session_id=sid,
        user_input=u_follow.content,
        system_prompt="sys",
        model_override="vision-m",
        user_context={"user_id": "u_repro", "workspace_scope": scope},
    )
    qctx.resolved_model = router.resolve(
        qctx, BuiltContext(messages=[], tools=[]), credentialed_providers=frozenset({"p1"})
    )
    built = await assembler.build(qctx)
    assert built.prompt_snapshot is not None
    assert built.packet_tokens is not None
    assert built.packet_tokens < 8_500  # Heuristic alone is far below 85% compaction trigger!

    events = [ev async for ev in caller.call_streaming(qctx, built)]
    done = [ev for ev in events if isinstance(ev, StreamRoundComplete)]
    assert len(done) == 1
    # Both images degraded to text markers (1 modified, 1 missing), yet usage_anchor MUST be persisted!
    wire_dump = json.dumps(captured_wires[0])
    assert "data:image" not in wire_dump
    anchor = done[0].response.usage_anchor
    assert anchor is not None
    assert anchor["prompt_tokens"] == 8_900
    assert anchor["model_id"] == "vision-m"

    # Persist the assistant reply with the new anchor, add a tiny next user turn,
    # and verify SessionCompactor.should_compact uses usage_anchor and fires proactively!
    a_reply = UnifiedMessage(
        session_id=sid,
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="分析完成",
        metadata={"model_id": "vision-m", USAGE_ANCHOR_META: anchor},
        message_index=5,
    )
    u_next = UnifiedMessage(
        session_id=sid,
        message_type=MessageType.USER_INPUT,
        content="继续",
        message_index=6,
    )
    for m in (a_reply, u_next):
        await store.append(m)
        ctx_mem.append(m)

    compactor = SessionCompactor(
        store=store,
        context=ctx_mem,
        llm_pool=_SinglePool(),  # type: ignore[arg-type]
        model_router=router,
        compaction=cfg.compaction,
        compression=cfg.compression,
    )
    image_budget = ImageBudgetPolicy(
        accepts_images=True,
        max_images=10,
        max_image_bytes=cfg.multimodal.max_request_image_bytes,
    )
    active = list(ctx_mem.get_for_llm(sid, active_only=True))
    acc, _ = estimate_context_tokens(
        active,
        fixed_tokens=count_text("sys"),
        system_prompt="sys",
        model_id="vision-m",
        image_budget=image_budget,
    )
    assert acc.source == "usage_anchor"
    assert acc.total_tokens >= 8_920
    assert compactor.should_compact(
        session_id=sid,
        budget=ContextBudget(
            a_in=10_000, b_system_prompt=count_text("sys"), trigger_ratio=0.85, target_ratio=0.60
        ),
        system_prompt="sys",
        model_id="vision-m",
        image_budget=image_budget,
    )


@pytest.mark.asyncio
async def test_usage_anchor_reanchors_under_max_images_offload_and_stays_fail_closed(
    tmp_path: Path,
) -> None:
    """Offloaded images beyond max_images stay anchored on subsequent text turns; transient failures stay fail-closed."""
    from core.media.normalize import VisionImageCache
    from core.messages.compaction.overflow import ImageBudgetPolicy
    from core.tools.paths import resolve_workspace_path

    scope = user_scope("u_cap")
    imgs: list[ImagePart] = []
    for i, rgb in enumerate(((200, 0, 0), (0, 200, 0), (0, 0, 200), (200, 200, 0))):
        rel = f"/workspace/slide_{i}.png"
        p = resolve_workspace_path(str(tmp_path), scope, rel)
        sha = _write_png(p, rgb)
        imgs.append(
            ImagePart(
                path=rel,
                sha256=sha,
                mime_type="image/png",
                width=512,
                height=512,
                byte_size=p.stat().st_size,
            )
        )

    policy = ImageBudgetPolicy(accepts_images=True, max_images=2, max_image_bytes=20_000_000)

    # 1. Pure unit check on estimate_context_tokens: 3 images with max_images=2 offloads msg #0.
    m0 = UnifiedMessage.with_parts(
        session_id="s_off",
        message_type=MessageType.USER_INPUT,
        parts=[TextPart(text="s0"), imgs[0]],
        message_index=0,
    )
    m1 = UnifiedMessage.with_parts(
        session_id="s_off",
        message_type=MessageType.USER_INPUT,
        parts=[TextPart(text="s1"), imgs[1]],
        message_index=1,
    )
    _, snap_2imgs = estimate_context_tokens(
        [m0, m1],
        fixed_tokens=50,
        system_prompt="sys",
        model_id="vis",
        image_budget=policy,
        build_snapshot=True,
    )
    assert snap_2imgs is not None
    assert snap_2imgs.offloaded_images == ()
    a2 = UnifiedMessage(
        session_id="s_off",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="ok2",
        metadata={
            USAGE_ANCHOR_META: build_usage_anchor(
                model_id="vis", prompt_tokens=2_500, completion_tokens=10, snapshot=snap_2imgs
            )
        },
        message_index=2,
    )
    # Adding 3rd image offloads m0 -> invalidates pre-offload anchor a2 fail-closed, snapshots offloaded=((0, 1),).
    m3 = UnifiedMessage.with_parts(
        session_id="s_off",
        message_type=MessageType.USER_INPUT,
        parts=[TextPart(text="s2"), imgs[2]],
        message_index=3,
    )
    acc_3, snap_3 = estimate_context_tokens(
        [m0, m1, a2, m3],
        fixed_tokens=50,
        system_prompt="sys",
        model_id="vis",
        image_budget=policy,
        build_snapshot=True,
    )
    assert acc_3.source == "heuristic"
    assert snap_3 is not None
    assert snap_3.offloaded_images == ((0, 1),)
    assert snap_3.offloaded_image_count == 1

    # Turn 3 persists a fresh anchor recording offloaded_images=[[0, 1]].
    anchor_3 = build_usage_anchor(
        model_id="vis", prompt_tokens=2_700, completion_tokens=15, snapshot=snap_3
    )
    assert anchor_3 is not None
    assert anchor_3["offloaded_images"] == [[0, 1]]
    a4 = UnifiedMessage(
        session_id="s_off",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="ok3",
        metadata={USAGE_ANCHOR_META: anchor_3},
        message_index=4,
    )
    # Turn 4 (text-only follow-up): same prefix image #0 stays offloaded -> HITS anchor_3!
    m5_text = UnifiedMessage(
        session_id="s_off",
        message_type=MessageType.USER_INPUT,
        content="summarize",
        message_index=5,
    )
    acc_4, _ = estimate_context_tokens(
        [m0, m1, a2, m3, a4, m5_text],
        fixed_tokens=50,
        system_prompt="sys",
        model_id="vis",
        image_budget=policy,
    )
    assert acc_4.source == "usage_anchor"
    assert acc_4.total_tokens == 2_700 + 15 + estimate_message_tokens(m5_text)

    # Turn 5 (4th image added): now m1 is ALSO offloaded -> prefix offloaded changed -> invalidates anchor_3 fail-closed!
    m6_img = UnifiedMessage.with_parts(
        session_id="s_off",
        message_type=MessageType.USER_INPUT,
        parts=[TextPart(text="s3"), imgs[3]],
        message_index=6,
    )
    acc_5, snap_5 = estimate_context_tokens(
        [m0, m1, a2, m3, a4, m5_text, m6_img],
        fixed_tokens=50,
        system_prompt="sys",
        model_id="vis",
        image_budget=policy,
        build_snapshot=True,
    )
    assert acc_5.source == "heuristic"
    assert snap_5 is not None
    assert snap_5.offloaded_images == ((0, 1), (1, 1))

    # 2. LlmCaller end-to-end: predicted offload (1 == 1) writes anchor; unmounted storage_root=None
    #    and images_rejected_by_provider=True still refuse fail-closed.
    catalog = ModelCatalog(
        providers={
            "p1": LlmProvider(id="p1", display_name="P1", kind=LlmProviderKind.OPENAI_COMPAT)
        },
        models={
            "vis": LlmModel(
                id="vis",
                provider_id="p1",
                display_name="Vis",
                context_window=16_000,
                max_output_tokens=512,
                tool_calling_mode="openai",
                input_modalities=("text", "image"),
                max_images_per_request=2,
            )
        },
    )
    cfg = OrchestrationConfig()
    router = ModelRouter(catalog, default_model="vis")

    class _OkPool:
        personal = None

        def credentialed_providers(self) -> frozenset[str]:
            return frozenset({"p1"})

        def for_model(self, _r: ResolvedModel) -> Any:
            return ScriptedLlmClient(
                steps=[
                    LlmScriptStep(
                        content="ok",
                        usage={
                            "prompt_tokens": 2_700,
                            "completion_tokens": 15,
                            "total_tokens": 2_715,
                        },
                    )
                ]
            )

    ctx_mem = InMemoryMessageContext()
    for m in (m0, m1, a2, m3):
        ctx_mem.append(m)
    assembler = ContextAssembler(context=ctx_mem, config=cfg)
    qctx = QueryContext(
        session_id="s_off",
        user_input="s2",
        system_prompt="sys",
        model_override="vis",
        max_images_per_request=2,
        user_context={"user_id": "u_cap", "workspace_scope": scope},
    )
    resolved = router.resolve(
        qctx, BuiltContext(messages=[], tools=[]), credentialed_providers=frozenset({"p1"})
    )
    qctx.resolved_model = resolved
    built = await assembler.build(qctx)

    # Case A: normal predicted offload -> anchor written!
    caller_ok = LlmCaller(
        pool=_OkPool(),  # type: ignore[arg-type]
        router=router,
        catalog=catalog,
        default_model="vis",
        config=cfg,
        storage_root=str(tmp_path),
        image_cache=VisionImageCache(),
        context=ctx_mem,
    )
    done_ok = [
        ev
        for ev in [e async for e in caller_ok.call_streaming(qctx, built)]
        if isinstance(ev, StreamRoundComplete)
    ]
    assert done_ok[0].response.usage_anchor is not None
    assert done_ok[0].response.usage_anchor["offloaded_images"] == [[0, 1]]

    # Case B: storage_root=None -> workspace_unavailable > 0 -> fail-closed (no anchor)!
    caller_no_fs = LlmCaller(
        pool=_OkPool(),  # type: ignore[arg-type]
        router=router,
        catalog=catalog,
        default_model="vis",
        config=cfg,
        storage_root=None,
        image_cache=VisionImageCache(),
        context=ctx_mem,
    )
    done_no_fs = [
        ev
        for ev in [e async for e in caller_no_fs.call_streaming(qctx, built)]
        if isinstance(ev, StreamRoundComplete)
    ]
    assert done_no_fs[0].response.usage_anchor is None

    # Case C: images_rejected_by_provider=True on historical images -> fail-closed (no anchor)!
    ctx_hist = InMemoryMessageContext()
    for m in (m0, m1, a2, m3, a4, m5_text):
        ctx_hist.append(m)
    assembler_hist = ContextAssembler(context=ctx_hist, config=cfg)
    qctx_rej = QueryContext(
        session_id="s_off",
        user_input="summarize",
        system_prompt="sys",
        resolved_model=resolved,
        images_rejected_by_provider=True,
        user_context={"user_id": "u_cap", "workspace_scope": scope},
    )
    built_hist = await assembler_hist.build(qctx_rej)
    done_rej = [
        ev
        for ev in [e async for e in caller_ok.call_streaming(qctx_rej, built_hist)]
        if isinstance(ev, StreamRoundComplete)
    ]
    assert done_rej[0].response.usage_anchor is None

    # Case D: predicted offload (0) != actual offload (1) (e.g., mid-call model fallback with tighter cap) -> fail-closed!
    qctx_loose = QueryContext(
        session_id="s_off",
        user_input="s2",
        system_prompt="sys",
        model_override="vis",
        max_images_per_request=10,
        resolved_model=resolved,
        user_context={"user_id": "u_cap", "workspace_scope": scope},
    )
    built_loose = await assembler.build(qctx_loose)
    assert built_loose.prompt_snapshot is not None
    assert built_loose.prompt_snapshot.offloaded_image_count == 0
    done_mismatch = [
        ev
        for ev in [e async for e in caller_ok.call_streaming(qctx_loose, built_loose)]
        if isinstance(ev, StreamRoundComplete)
    ]
    assert done_mismatch[0].response.usage_anchor is None
