"""LLM semantic compaction invariants."""

from __future__ import annotations

from typing import Any

import pytest
from core.config.models import CompactionConfig, CompressionConfig, OrchestrationConfig
from core.llm.router import ResolvedModel
from core.messages.active_history import slice_active_history
from core.messages.compaction.overflow import (
    estimate_messages_tokens,
    select_compactable_range,
    tool_pairing_balanced_before,
)
from core.messages.compaction.prompts import SUMMARIZATION_PROMPT, SUMMARY_PREFIX
from core.messages.compression import ContextBudget
from core.messages.compression.tokens import estimate_message_tokens
from core.messages.context import InMemoryMessageContext
from core.messages.models import MessageType, UnifiedMessage
from core.messages.store import InMemoryMessageStore
from core.orchestration.compactor import SessionCompactor
from core.orchestration.context_assembler import ContextAssembler
from core.orchestration.query_context import QueryContext
from core.orchestration.tool_policy import ToolPolicy
from core.providers.scripted_llm import LlmScriptStep, ScriptedLlmClient


def _msg(
    session_id: str,
    message_type: MessageType,
    content: str,
    *,
    index: int,
) -> UnifiedMessage:
    return UnifiedMessage(
        session_id=session_id,
        message_type=message_type,
        content=content,
        display_content=content,
        message_index=index,
    )


class _FakePool:
    def __init__(self, client: Any, *, providers: frozenset[str] | None = None) -> None:
        self._client = client
        self._providers = providers if providers is not None else frozenset({"test"})
        self.last_get: str | None = None

    def credentialed_providers(self) -> frozenset[str]:
        return self._providers

    def get(self, provider_id: str) -> Any:
        self.last_get = provider_id
        return self._client


class _FakeRouter:
    def __init__(
        self,
        *,
        provider_id: str = "test",
        model_id: str = "test-model",
        route_reason: str = "user_explicit",
        selection_source: str = "query_override",
        context_window: int = 8192,
        max_output_tokens: int = 1024,
        capture: dict[str, Any] | None = None,
    ) -> None:
        self._provider_id = provider_id
        self._model_id = model_id
        self._route_reason = route_reason
        self._selection_source = selection_source
        self._context_window = context_window
        self._max_output_tokens = max_output_tokens
        self.capture = capture if capture is not None else {}

    def resolve(self, ctx: QueryContext, built: Any, *, credentialed_providers: frozenset[str]):
        del built, credentialed_providers
        self.capture["model_override"] = ctx.model_override
        self.capture["llm_selection"] = (ctx.user_context or {}).get("llm_selection")
        return ResolvedModel(
            model_id=self._model_id,
            provider_id=self._provider_id,
            tool_calling_mode="generic",
            context_window=self._context_window,
            max_output_tokens=self._max_output_tokens,
            route_reason=self._route_reason,
            was_auto=False,
            selection_source=self._selection_source,
        )


class _RecordingLlm:
    """Capture stream()/complete() kwargs; ScriptedLlmClient discards them."""

    def __init__(self, inner: ScriptedLlmClient) -> None:
        self._inner = inner
        self.last_kwargs: dict[str, Any] = {}
        self.stream_calls: int = 0
        self.complete_calls: int = 0

    async def stream(self, **kwargs: Any):
        self.stream_calls += 1
        self.last_kwargs = kwargs
        async for chunk in self._inner.stream(**kwargs):
            yield chunk

    async def complete(self, **kwargs: Any) -> dict[str, Any]:
        self.complete_calls += 1
        self.last_kwargs = kwargs
        return await self._inner.complete(**kwargs)


def _compactor(
    *,
    store: InMemoryMessageStore,
    context: InMemoryMessageContext,
    llm: Any,
    compaction: CompactionConfig,
    compression: CompressionConfig | None = None,
    router: _FakeRouter | None = None,
    pool: _FakePool | None = None,
) -> SessionCompactor:
    return SessionCompactor(
        store=store,
        context=context,
        compaction=compaction,
        compression=compression or CompressionConfig(context_window=8192),
        llm_pool=pool or _FakePool(llm),  # type: ignore[arg-type]
        model_router=router or _FakeRouter(),  # type: ignore[arg-type]
    )


def test_summarization_prompt_preserves_source_identifiers() -> None:
    assert "CONTEXT CHECKPOINT COMPACTION" in SUMMARIZATION_PROMPT
    assert "## Goal & Constraints" in SUMMARIZATION_PROMPT
    assert "## Active Artifacts & Identifiers" in SUMMARIZATION_PROMPT
    assert "NEVER abbreviate paths with `.../`" in SUMMARIZATION_PROMPT
    assert "UNVERIFIED:" in SUMMARIZATION_PROMPT


def test_slice_active_history_without_summary_returns_all() -> None:
    messages = [
        _msg("s", MessageType.USER_INPUT, "a", index=0),
        _msg("s", MessageType.ASSISTANT_RESPONSE, "b", index=1),
    ]
    assert slice_active_history(messages) == messages


def test_slice_active_history_from_latest_summary() -> None:
    messages = [
        _msg("s", MessageType.USER_INPUT, "old", index=0),
        _msg("s", MessageType.ASSISTANT_RESPONSE, "old-a", index=1),
        _msg("s", MessageType.COMPACTION_SUMMARY, "summary-1", index=2),
        _msg("s", MessageType.USER_INPUT, "new", index=3),
        _msg("s", MessageType.COMPACTION_SUMMARY, "summary-2", index=4),
        _msg("s", MessageType.USER_INPUT, "latest", index=5),
    ]
    active = slice_active_history(messages)
    assert [m.content for m in active] == ["summary-2", "latest"]


def test_slice_active_history_keeps_verbatim_tail() -> None:
    summary = UnifiedMessage(
        session_id="s",
        message_type=MessageType.COMPACTION_SUMMARY,
        content="checkpoint",
        message_index=4,
        metadata={"compaction": {"retained_from_index": 2, "covers_until_index": 1}},
    )
    messages = [
        _msg("s", MessageType.USER_INPUT, "prefix-user", index=0),
        _msg("s", MessageType.ASSISTANT_RESPONSE, "prefix-asst", index=1),
        _msg("s", MessageType.USER_INPUT, "tail-user", index=2),
        UnifiedMessage(
            session_id="s",
            message_type=MessageType.TOOL_RESULT,
            content="tail-result",
            tool_call_id="call_1",
            message_index=3,
        ),
        summary,
        _msg("s", MessageType.USER_INPUT, "fresh", index=5),
    ]
    active = slice_active_history(messages)
    assert [m.content for m in active] == [
        "checkpoint",
        "tail-user",
        "tail-result",
        "fresh",
    ]
    assert "prefix-asst" not in [m.content for m in active]


def test_estimate_message_tokens_counts_reasoning_content() -> None:
    visible = UnifiedMessage(
        session_id="s",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="ok",
    )
    thinking = UnifiedMessage(
        session_id="s",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="ok",
        metadata={"reasoning_content": "think " * 80},
    )
    assert estimate_message_tokens(thinking) > estimate_message_tokens(visible)


def _assistant_calls(session_id: str, index: int, *call_ids: str) -> UnifiedMessage:
    return UnifiedMessage(
        session_id=session_id,
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="calling",
        tool_calls=[
            {
                "id": call_id,
                "type": "function",
                "function": {"name": "bash", "arguments": "{}"},
            }
            for call_id in call_ids
        ],
        message_index=index,
    )


def _tool_result(
    session_id: str, index: int, call_id: str, content: str = "done"
) -> UnifiedMessage:
    return UnifiedMessage(
        session_id=session_id,
        message_type=MessageType.TOOL_RESULT,
        content=content,
        tool_name="bash",
        tool_call_id=call_id,
        message_index=index,
    )


def test_select_compactable_range_snaps_to_tool_pair() -> None:
    messages = [
        _msg("s", MessageType.USER_INPUT, "old " + ("u" * 200), index=0),
        _assistant_calls("s", 1, "call_1"),
        _tool_result("s", 2, "call_1"),
    ]
    keep_from = select_compactable_range(messages, retain_tokens=1)
    assert keep_from == 1
    assert tool_pairing_balanced_before(messages, keep_from)
    assert messages[keep_from].tool_calls


def test_tool_pairing_balanced_before_is_local_contiguous_group() -> None:
    contiguous = [
        _msg("s", MessageType.USER_INPUT, "q", index=0),
        _assistant_calls("s", 1, "c1"),
        _tool_result("s", 2, "c1"),
    ]
    assert tool_pairing_balanced_before(contiguous, 1)
    assert not tool_pairing_balanced_before(contiguous, 2)
    assert tool_pairing_balanced_before(contiguous, 3)

    interrupted = [
        _assistant_calls("s", 0, "a", "b"),
        _msg("s", MessageType.SYSTEM, "job finished", index=1),
        _tool_result("s", 2, "a"),
        _tool_result("s", 3, "b"),
    ]
    assert tool_pairing_balanced_before(interrupted, 1)
    assert tool_pairing_balanced_before(interrupted, 2)


def test_select_compactable_range_does_not_snap_past_historical_leak() -> None:
    """Job-notice / dual-loop leaks must not drag the cut back across the session."""
    messages = [
        _msg("s", MessageType.USER_INPUT, "early", index=0),
        _assistant_calls("s", 1, "old_a", "old_b"),
        _msg("s", MessageType.SYSTEM, "job finished", index=2),
    ]
    for index in range(3, 12):
        messages.append(
            _msg("s", MessageType.USER_INPUT, f"round {index} " + ("x" * 80), index=index)
        )
    messages.extend(
        [
            _assistant_calls("s", 12, "recent"),
            _tool_result("s", 13, "recent"),
            _msg("s", MessageType.USER_INPUT, "latest", index=14),
        ]
    )
    keep_from = select_compactable_range(messages, retain_tokens=1)
    assert keep_from == 14
    assert tool_pairing_balanced_before(messages, keep_from)


@pytest.mark.asyncio
async def test_summarize_downgrades_orphan_tool_results_on_wire() -> None:
    session_id = "orphan_sum"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    history = [
        _msg(session_id, MessageType.USER_INPUT, "ask", index=0),
        _msg(session_id, MessageType.ASSISTANT_RESPONSE, "plain", index=1),
        _tool_result(session_id, 2, "call_orphan", "orphan-body"),
        _msg(session_id, MessageType.USER_INPUT, "later " + ("d" * 400), index=3),
    ]
    for message in history:
        await store.append(message)
        context.append(message)
    llm = _RecordingLlm(ScriptedLlmClient(steps=[LlmScriptStep(content="handoff")]))
    result = await _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
    ).compact_session(session_id=session_id, trigger="manual")
    assert result.compacted is True
    wire = llm.last_kwargs.get("messages") or []
    saw_tool_calls = False
    for item in wire:
        if item.get("role") == "tool":
            assert saw_tool_calls
        saw_tool_calls = bool(item.get("tool_calls"))
    assert any("[orphan_tool_result:" in str(item.get("content")) for item in wire)


def test_should_compact_counts_reasoning_content() -> None:
    session_id = "reason_budget"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    message = UnifiedMessage(
        session_id=session_id,
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="short",
        metadata={"reasoning_content": "r" * 4000},
        message_index=0,
    )
    context.append(message)
    budget = ContextBudget(a_in=1000, b_system_prompt=0, trigger_ratio=0.5, target_ratio=0.3)
    llm = ScriptedLlmClient(steps=[LlmScriptStep(content="unused")])
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
    )
    visible = estimate_message_tokens(
        UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="short",
        )
    )
    assert visible <= budget.trigger_tokens
    assert compactor.should_compact(session_id=session_id, budget=budget) is True


def test_semantic_budget_uses_resolved_model_window_and_compression_ratios() -> None:
    context = InMemoryMessageContext()
    config = OrchestrationConfig(
        compaction=CompactionConfig(),
        compression=CompressionConfig(
            context_window=9999,
            trigger_ratio=0.75,
            target_ratio=0.60,
        ),
    )
    ctx = QueryContext(
        session_id="resolved_budget",
        user_input="hello",
        system_prompt="system",
        tools=[],
        tool_policy=ToolPolicy(),
        auxiliary_prompt_tokens=100,
        resolved_model=ResolvedModel(
            model_id="small-model",
            provider_id="test",
            tool_calling_mode="generic",
            context_window=4000,
            max_output_tokens=300,
            route_reason="user_explicit",
            was_auto=False,
            selection_source="query_override",
        ),
    )

    budget = ContextAssembler(context=context, config=config).budget_for(ctx)

    assert budget.a_in == 4000
    assert budget.b_auxiliary_prompt == 100
    assert budget.trigger_ratio == 0.75
    assert budget.target_ratio == 0.60
    # 输出预留（此处 300）不再从窗口扣除：窗口即输入压力预算。
    assert budget.c_available == 4000 - budget.fixed_prompt_tokens
    assert budget.total_trigger_budget == int(4000 * 0.75)


@pytest.mark.asyncio
async def test_trigger_water_level_sends_single_timeline_and_retains_tail() -> None:
    """SCMP-17：单时间线优先送完整 active（含尾巴）消解裂脑并复用缓存；active 视图仍只替前缀、保原文尾巴。"""
    session_id = "trigger_fits_summary"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    window, output_reserve = 4000, 65_536
    compression = CompressionConfig(
        context_window=window,
        trigger_ratio=0.85,
        target_ratio=0.70,
    )
    tail_marker = "TAIL-KEEP-ME"
    prefix_marker = "PREFIX-SUMMARIZE-ME"
    for index in range(8):
        marker = prefix_marker if index < 6 else tail_marker
        message = _msg(
            session_id,
            MessageType.USER_INPUT,
            f"{marker} round-{index} " + "d" * 400,
            index=index,
        )
        await store.append(message)
        context.append(message)

    summarize_cap = 32_768
    llm = _RecordingLlm(ScriptedLlmClient(steps=[LlmScriptStep(content="handoff summary")]))
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(retain_ratio=0.16, summarize_max_output_tokens=summarize_cap),
        compression=compression,
        router=_FakeRouter(context_window=window, max_output_tokens=output_reserve),
    )
    result = await compactor.compact_session(
        session_id=session_id,
        trigger="auto",
        user_context=None,
        model_override=None,
    )

    assert result.compacted is True
    sent = str(llm.last_kwargs.get("messages") or [])
    assert prefix_marker in sent
    # Full active fits window -> single-timeline fast path includes tail in summarizer view
    # with explicit tail guidance so the summary never contradicts recent completed work.
    assert tail_marker in sent
    assert "stay verbatim immediately after this checkpoint" in sent
    active = context.get_for_llm(session_id, active_only=True)
    assert active[0].message_type == MessageType.COMPACTION_SUMMARY
    assert any(tail_marker in m.content for m in active)
    assert not any(f"{prefix_marker} round-0" in m.content for m in active)
    assert llm.last_kwargs.get("max_output_tokens") == summarize_cap
    assert llm.last_kwargs["max_output_tokens"] < output_reserve


@pytest.mark.asyncio
async def test_compactor_writes_summary_and_preserves_full_transcript() -> None:
    session_id = "compact_s1"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    for index, (kind, text) in enumerate(
        [
            (MessageType.USER_INPUT, "investigate EGFR"),
            (MessageType.ASSISTANT_RESPONSE, "tooling " + ("x" * 200)),
            (MessageType.USER_INPUT, "also check SAR"),
        ]
    ):
        message = _msg(session_id, kind, text, index=index)
        await store.append(message)
        context.append(message)

    llm = ScriptedLlmClient(steps=[LlmScriptStep(content="EGFR handoff summary")])
    capture: dict[str, Any] = {}
    pool = _FakePool(llm)
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        compression=CompressionConfig(context_window=500),
        router=_FakeRouter(capture=capture),
        pool=pool,
    )
    result = await compactor.compact_session(
        session_id=session_id,
        trigger="manual",
        user_context={"llm_selection": "session-model"},
        model_override=None,
    )
    assert result.compacted is True
    assert result.summary_message is not None
    assert SUMMARY_PREFIX[:40] in result.summary_message.content
    assert "EGFR handoff summary" in result.summary_message.content
    assert pool.last_get == "test"
    assert capture["llm_selection"] == "session-model"
    meta = (result.summary_message.metadata or {}).get("compaction") or {}
    assert meta.get("model_id") == "test-model"
    assert meta.get("provider_id") == "test"
    assert meta.get("post_tokens", 10**9) <= int(500 * 0.7)

    full = await store.list_for_session(session_id)
    assert any(
        m.message_type == MessageType.USER_INPUT and m.content == "investigate EGFR" for m in full
    )
    active = context.get_for_llm(session_id, active_only=True)
    assert active[0].message_type == MessageType.COMPACTION_SUMMARY
    assert any(m.content == "also check SAR" for m in active)
    assert not any(m.content == "tooling " + ("x" * 200) for m in active)


@pytest.mark.asyncio
async def test_compactor_eager_collapses_large_tool_result_in_summary_input() -> None:
    from core.messages.compaction.overflow import TOOL_RESULT_PREVIEW_MARKER

    class CapturingLlm(ScriptedLlmClient):
        completed_messages: list[dict[str, Any]]

        async def stream(self, *, model, messages, tools=None, **kwargs):
            self.completed_messages = list(messages)
            async for chunk in super().stream(
                model=model,
                messages=messages,
                tools=tools,
                **kwargs,
            ):
                yield chunk

    session_id = "compact_preview"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    large_details = "HEAD-FACT\n" + ("X" * 3000) + "\nTAIL-FACT"
    messages = [
        _msg(session_id, MessageType.USER_INPUT, "investigate", index=0),
        UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.TOOL_RESULT,
            content=large_details,
            tool_result=large_details,
            tool_name="bash",
            message_index=1,
        ),
        _msg(session_id, MessageType.TOOL_RESULT, "recent-one", index=2),
        _msg(session_id, MessageType.TOOL_RESULT, "recent-two", index=3),
    ]
    for message in messages:
        await store.append(message)
        context.append(message)

    llm = CapturingLlm(steps=[LlmScriptStep(content="verified handoff")])
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        # Small eager thresholds so the large result collapses regardless of budget.
        compression=CompressionConfig(
            context_window=8192,
            tool_result_max_chars=200,
            tool_result_preview_chars=40,
        ),
        router=_FakeRouter(context_window=8192, max_output_tokens=50),
    )

    result = await compactor.compact_session(session_id=session_id)

    assert result.compacted is True
    sent = "\n".join(str(item.get("content") or "") for item in llm.completed_messages)
    assert TOOL_RESULT_PREVIEW_MARKER in sent
    assert "HEAD-FACT" in sent  # head preserved
    # Single-timeline fast path sees the whole active slice when it fits window,
    # while active_only keeps only the summary + verbatim tail ("recent-two").
    assert "recent-one" in sent
    assert "recent-two" in sent
    active = context.get_for_llm(session_id, active_only=True)
    assert any("recent-two" in m.content for m in active)
    assert not any("recent-one" in m.content for m in active)
    # collapsed preview carries a retrievable pointer to the source message
    assert f'expand_tool_result(message_id="{messages[1].id}")' in sent
    assert messages[1].content == large_details  # canonical unchanged
    meta = (result.summary_message.metadata if result.summary_message else {}).get("compaction", {})
    assert meta.get("summarize_tool_results_projected") == 1


@pytest.mark.asyncio
async def test_compactor_follows_turn_model_and_rejects_retired_fields() -> None:
    with pytest.raises(TypeError):
        CompactionConfig(model="compact-model")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        CompactionConfig(enabled=False)  # type: ignore[call-arg]

    session_id = "compact_override"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    message = _msg(session_id, MessageType.USER_INPUT, "hello " + ("z" * 200), index=0)
    await store.append(message)
    context.append(message)
    llm = ScriptedLlmClient(steps=[LlmScriptStep(content="ok summary")])
    capture: dict[str, Any] = {}
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        router=_FakeRouter(capture=capture, model_id="turn-model"),
    )
    result = await compactor.compact_session(
        session_id=session_id,
        user_context={"llm_selection": "session-model"},
        model_override="turn-model",
    )
    assert result.compacted is True
    assert capture["model_override"] == "turn-model"


@pytest.mark.asyncio
async def test_semantic_target_is_not_used_as_trigger() -> None:
    session_id = "compact_thresholds"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    message = _msg(session_id, MessageType.USER_INPUT, "x" * 3000, index=0)
    await store.append(message)
    context.append(message)
    history_tokens = estimate_message_tokens(message)
    budget = ContextBudget(
        a_in=1000,
        b_system_prompt=0,
        trigger_ratio=0.85,
        target_ratio=0.70,
    )
    assert budget.target_tokens < history_tokens <= budget.trigger_tokens

    llm = ScriptedLlmClient(steps=[LlmScriptStep(content="must not run")])
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
    )

    assert compactor.should_compact(session_id=session_id, budget=budget) is False
    recovery = await compactor.ensure_active_fits_budget(
        session_id=session_id,
        budget=budget,
    )
    assert recovery.fitted is True
    assert recovery.steps == ()
    assert llm._index == 0  # noqa: SLF001


@pytest.mark.asyncio
async def test_compactor_failure_does_not_persist_summary() -> None:
    session_id = "compact_s3"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    message = _msg(session_id, MessageType.USER_INPUT, "hello " + ("y" * 400), index=0)
    await store.append(message)
    context.append(message)

    class BoomLlm:
        async def stream(self, **kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("boom")
            yield {}  # pragma: no cover

        async def complete(self, **kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("boom")

    compactor = _compactor(
        store=store,
        context=context,
        llm=BoomLlm(),
        compaction=CompactionConfig(),
    )
    result = await compactor.compact_session(session_id=session_id, trigger="auto")
    assert result.compacted is False
    assert "summarize_failed" in result.reason
    full = await store.list_for_session(session_id)
    assert all(m.message_type != MessageType.COMPACTION_SUMMARY for m in full)


@pytest.mark.asyncio
async def test_compactor_rejects_no_credentials() -> None:
    session_id = "compact_no_creds"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    message = _msg(session_id, MessageType.USER_INPUT, "hello " + ("y" * 400), index=0)
    await store.append(message)
    context.append(message)
    llm = ScriptedLlmClient(
        steps=[
            LlmScriptStep(
                content="No LLM API key configured. Set ATLAS_LLM_OPENAI_API_KEY or OPENAI_API_KEY."
            )
        ]
    )
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        pool=_FakePool(llm, providers=frozenset()),
    )
    result = await compactor.compact_session(session_id=session_id)
    assert result.compacted is False
    assert "no_credentialed_llm" in result.reason
    full = await store.list_for_session(session_id)
    assert all(m.message_type != MessageType.COMPACTION_SUMMARY for m in full)


@pytest.mark.asyncio
async def test_compactor_rejects_scripted_fallback_route() -> None:
    session_id = "compact_scripted"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    message = _msg(session_id, MessageType.USER_INPUT, "hello " + ("y" * 400), index=0)
    await store.append(message)
    context.append(message)
    llm = ScriptedLlmClient(steps=[LlmScriptStep(content="should not persist")])
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        router=_FakeRouter(provider_id="scripted", route_reason="scripted_fallback"),
    )
    result = await compactor.compact_session(session_id=session_id)
    assert result.compacted is False
    assert "llm_unavailable_scripted_fallback" in result.reason
    full = await store.list_for_session(session_id)
    assert all(m.message_type != MessageType.COMPACTION_SUMMARY for m in full)


@pytest.mark.asyncio
async def test_assembler_semantic_excludes_pre_summary_messages() -> None:
    session_id = "compact_s4"
    context = InMemoryMessageContext()
    for index, (kind, text) in enumerate(
        [
            (MessageType.USER_INPUT, "ancient"),
            (MessageType.ASSISTANT_RESPONSE, "ancient-reply"),
            (MessageType.COMPACTION_SUMMARY, f"{SUMMARY_PREFIX}\ncheckpoint"),
            (MessageType.USER_INPUT, "fresh question"),
        ]
    ):
        context.append(_msg(session_id, kind, text, index=index))

    config = OrchestrationConfig(
        compaction=CompactionConfig(),
        compression=CompressionConfig(context_window=8192, trigger_ratio=0.9, target_ratio=0.8),
    )
    assembler = ContextAssembler(context=context, config=config)
    ctx = QueryContext(
        session_id=session_id,
        user_input="fresh question",
        system_prompt="You are Atlas.",
        tools=[],
        tool_policy=ToolPolicy(),
    )
    built = await assembler.build(ctx)
    joined = "\n".join(str(item.get("content") or "") for item in built.messages)
    assert "ancient-reply" not in joined
    assert "fresh question" in joined
    assert "checkpoint" in joined
    assert built.diagnostics is not None
    assert built.diagnostics.get("compaction_mode") == "semantic"


@pytest.mark.asyncio
async def test_assembler_always_uses_unified_semantic_mode() -> None:
    session_id = "compact_s5"
    context = InMemoryMessageContext()
    context.append(_msg(session_id, MessageType.USER_INPUT, "keep-me", index=0))
    config = OrchestrationConfig(compaction=CompactionConfig())
    assembler = ContextAssembler(context=context, config=config)
    ctx = QueryContext(
        session_id=session_id,
        user_input="keep-me",
        system_prompt="sys",
        tools=[],
        tool_policy=ToolPolicy(),
    )
    built = await assembler.build(ctx)
    joined = "\n".join(str(item.get("content") or "") for item in built.messages)
    assert "keep-me" in joined
    assert built.diagnostics is not None
    assert built.diagnostics.get("compaction_mode") == "semantic"


_COLLAPSE_KW = {"max_chars": 200, "preview_chars": 40, "round_max_chars": 10**9}


def test_collapse_replaces_large_tool_result_without_touching_canonical() -> None:
    from core.messages.compaction.overflow import (
        TOOL_RESULT_PREVIEW_MARKER,
        collapse_large_tool_results,
        estimate_messages_tokens,
    )

    session_id = "ov1"
    large_details = "HEAD-EVIDENCE\n" + ("T" * 4000) + "\nTAIL-EVIDENCE"
    messages = [
        _msg(session_id, MessageType.USER_INPUT, "u1", index=0),
        UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.TOOL_RESULT,
            content=large_details,
            display_content="UI-only summary",
            tool_name="bash",
            tool_result=large_details,
            message_index=1,
        ),
        UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.TOOL_RESULT,
            content="recent-tool",
            display_content="recent-tool",
            message_index=2,
        ),
    ]
    original = messages[1].content
    budgeted, n = collapse_large_tool_results(messages, **_COLLAPSE_KW)

    assert n == 1
    assert messages[1].content == original  # canonical input unchanged
    assert TOOL_RESULT_PREVIEW_MARKER in budgeted[1].content
    assert "HEAD-EVIDENCE" in budgeted[1].content  # head preserved
    assert "TAIL-EVIDENCE" in budgeted[1].content  # bash/python tail preserved too
    # actionable, retrievable pointer carries the source message id
    assert f'expand_tool_result(message_id="{messages[1].id}")' in budgeted[1].content
    assert budgeted[1].display_content == "UI-only summary"  # UI projection untouched
    assert budgeted[1].metadata["tool_result_preview"]["source_message_id"] == messages[1].id
    assert budgeted[2].content == "recent-tool"  # small result stays verbatim
    assert estimate_messages_tokens(budgeted) < estimate_messages_tokens(messages)


def test_collapse_is_size_driven_not_position_driven() -> None:
    """Even the newest result collapses if it is oversized."""
    from core.messages.compaction.overflow import (
        TOOL_RESULT_PREVIEW_MARKER,
        collapse_large_tool_results,
    )

    messages = [
        _msg("size", MessageType.TOOL_RESULT, "old-" + ("A" * 4000), index=0),
        _msg("size", MessageType.TOOL_RESULT, "latest-" + ("B" * 4000), index=1),
    ]

    budgeted, projected = collapse_large_tool_results(messages, **_COLLAPSE_KW)

    assert projected == 2  # no "newest is protected" exemption anymore
    assert TOOL_RESULT_PREVIEW_MARKER in budgeted[0].content
    assert TOOL_RESULT_PREVIEW_MARKER in budgeted[1].content


def test_collapse_is_deterministic_and_prefix_stable() -> None:
    from core.messages.compaction.overflow import collapse_large_tool_results

    messages = [
        _msg("stable", MessageType.TOOL_RESULT, "a-" + ("A" * 4000), index=0),
        _msg("stable", MessageType.TOOL_RESULT, "b-" + ("B" * 4000), index=1),
        _msg("stable", MessageType.TOOL_RESULT, "c-" + ("C" * 4000), index=2),
        _msg("stable", MessageType.TOOL_RESULT, "small", index=3),
    ]
    first, n1 = collapse_large_tool_results(messages, **_COLLAPSE_KW)
    second, n2 = collapse_large_tool_results(messages, **_COLLAPSE_KW)
    # Deterministic across runs (same collapse set, same content).
    assert n1 == n2 == 3
    assert [m.content for m in first] == [m.content for m in second]
    # Every oversized result collapses regardless of position; small ones stay.
    collapsed = [i for i, m in enumerate(first) if "tool-result-collapsed" in m.content]
    assert collapsed == [0, 1, 2]
    assert first[-1].content == "small"


def test_collapse_is_idempotent() -> None:
    from core.messages.compaction.overflow import collapse_large_tool_results

    messages = [_msg("idem", MessageType.TOOL_RESULT, "big-" + ("H" * 4000), index=0)]
    once, n1 = collapse_large_tool_results(messages, **_COLLAPSE_KW)
    twice, n2 = collapse_large_tool_results(once, **_COLLAPSE_KW)
    assert n1 == 1
    assert n2 == 0  # already collapsed → skipped
    assert [m.content for m in once] == [m.content for m in twice]


def test_collapse_only_touches_oversized_results() -> None:
    from core.messages.compaction.overflow import (
        TOOL_RESULT_PREVIEW_MARKER,
        collapse_large_tool_results,
    )

    messages = [
        _msg("only_large", MessageType.TOOL_RESULT, "huge-" + ("H" * 8000), index=0),
        _msg("only_large", MessageType.TOOL_RESULT, "mid-" + ("M" * 400), index=1),
        _msg("only_large", MessageType.TOOL_RESULT, "recent", index=2),
    ]
    budgeted, projected = collapse_large_tool_results(
        messages, max_chars=1000, preview_chars=100, round_max_chars=10**9
    )

    assert projected == 1
    assert TOOL_RESULT_PREVIEW_MARKER in budgeted[0].content
    assert budgeted[1].content == messages[1].content  # under threshold → untouched
    assert budgeted[2].content == "recent"


def test_collapse_exempts_expand_tool_outputs() -> None:
    from core.messages.compaction.overflow import (
        EXPAND_TOOL_NAME,
        collapse_large_tool_results,
    )

    messages = [
        UnifiedMessage(
            session_id="exempt",
            message_type=MessageType.TOOL_RESULT,
            content="expanded-" + ("E" * 8000),
            tool_result="expanded-" + ("E" * 8000),
            tool_name=EXPAND_TOOL_NAME,
            message_index=0,
        ),
    ]
    budgeted, projected = collapse_large_tool_results(messages, **_COLLAPSE_KW)
    # expand outputs are never collapsed (would loop); bounded by their own window.
    assert projected == 0
    assert budgeted[0].content == messages[0].content


def test_collapse_round_aggregate_largest_first() -> None:
    from core.messages.compaction.overflow import (
        TOOL_RESULT_PREVIEW_MARKER,
        collapse_large_tool_results,
    )

    # Each result is under max_chars individually, but together they exceed the
    # per-round aggregate → the largest collapses first until the round fits.
    messages = [
        _msg("agg", MessageType.USER_INPUT, "ask", index=0),
        _msg("agg", MessageType.TOOL_RESULT, "L-" + ("L" * 900), index=1),
        _msg("agg", MessageType.TOOL_RESULT, "M-" + ("M" * 600), index=2),
        _msg("agg", MessageType.TOOL_RESULT, "S-" + ("S" * 300), index=3),
    ]
    budgeted, projected = collapse_large_tool_results(
        messages, max_chars=5000, preview_chars=40, round_max_chars=1200
    )

    assert projected == 1  # collapsing the largest alone brings the round under 1200
    assert TOOL_RESULT_PREVIEW_MARKER in budgeted[1].content  # largest collapsed
    assert budgeted[2].content == messages[2].content
    assert budgeted[3].content == messages[3].content


def test_collapse_per_tool_batch_preserves_prior_prefix_cache() -> None:
    """Multi-iteration turns must NEVER retroactively collapse earlier tool batches."""
    from core.messages.compaction.overflow import (
        TOOL_RESULT_PREVIEW_MARKER,
        collapse_large_tool_results,
    )

    # Batch 1 (iteration 1): 800 + 800 = 1600 <= round_max_chars (2000) -> stays verbatim.
    # Batch 2 (iteration 2): 800 + 800 = 1600 <= round_max_chars (2000) -> stays verbatim.
    # Combined across iterations is 3200 > 2000, yet Batch 1 MUST NOT mutate!
    messages_iter1 = [
        _msg("kv", MessageType.USER_INPUT, "subagent task", index=0),
        _msg("kv", MessageType.ASSISTANT_RESPONSE, "step 1", index=1),
        _msg("kv", MessageType.TOOL_RESULT, "B1A-" + ("a" * 800), index=2),
        _msg("kv", MessageType.TOOL_RESULT, "B1B-" + ("b" * 800), index=3),
    ]
    out1, n1 = collapse_large_tool_results(
        messages_iter1, max_chars=5000, preview_chars=40, round_max_chars=2000
    )
    assert n1 == 0

    messages_iter2 = [
        *messages_iter1,
        _msg("kv", MessageType.ASSISTANT_RESPONSE, "step 2", index=4),
        _msg("kv", MessageType.TOOL_RESULT, "B2A-" + ("c" * 800), index=5),
        _msg("kv", MessageType.TOOL_RESULT, "B2B-" + ("d" * 800), index=6),
    ]
    out2, n2 = collapse_large_tool_results(
        messages_iter2, max_chars=5000, preview_chars=40, round_max_chars=2000
    )
    assert n2 == 0
    assert [m.content for m in out2[: len(out1)]] == [m.content for m in out1]

    # Batch 3 exceeds round_max_chars on its own -> only Batch 3 collapses; Batches 1 & 2 stay byte-identical.
    messages_iter3 = [
        *messages_iter2,
        _msg("kv", MessageType.ASSISTANT_RESPONSE, "step 3", index=7),
        _msg("kv", MessageType.TOOL_RESULT, "B3A-" + ("e" * 1500), index=8),
        _msg("kv", MessageType.TOOL_RESULT, "B3B-" + ("f" * 900), index=9),
    ]
    out3, n3 = collapse_large_tool_results(
        messages_iter3, max_chars=5000, preview_chars=40, round_max_chars=2000
    )
    assert n3 == 1
    assert [m.content for m in out3[: len(out2)]] == [m.content for m in out2]
    assert TOOL_RESULT_PREVIEW_MARKER in out3[8].content
    assert out3[9].content == messages_iter3[9].content


def test_prepare_summarize_input_keeps_full_details_when_they_fit() -> None:
    from core.messages.compaction.overflow import prepare_summarize_input

    messages = [
        _msg("summary_full", MessageType.USER_INPUT, "inspect", index=0),
        UnifiedMessage(
            session_id="summary_full",
            message_type=MessageType.TOOL_RESULT,
            content="VERIFIED-DETAILS",
            tool_result="VERIFIED-DETAILS",
            display_content="short UI summary",
            message_index=1,
        ),
    ]

    working, drops, projected = prepare_summarize_input(
        messages,
        system_prompt="compact",
        max_input_tokens=1000,
        max_chars=50_000,
        preview_chars=2_000,
        round_max_chars=200_000,
    )

    assert [message.content for message in working] == ["inspect", "VERIFIED-DETAILS"]
    assert drops == 0
    assert projected == 0


def test_prepare_summarize_input_does_not_silently_truncate_last_round() -> None:
    from core.messages.compaction.overflow import (
        estimate_messages_tokens,
        prepare_summarize_input,
    )

    message = _msg("summary_fail", MessageType.USER_INPUT, "U" * 4000, index=0)
    working, drops, projected = prepare_summarize_input(
        [message],
        system_prompt="compact",
        max_input_tokens=100,
        max_chars=50_000,
        preview_chars=2_000,
        round_max_chars=200_000,
    )

    assert working[0].content == message.content
    assert estimate_messages_tokens(working, system_prompt="compact") > 100
    assert drops == 0
    assert projected == 0


def test_drop_oldest_round_keeps_latest() -> None:
    from core.messages.compaction.overflow import drop_oldest_round, group_rounds

    session_id = "ov2"
    messages = [
        _msg(session_id, MessageType.USER_INPUT, "old", index=0),
        UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="calling",
            tool_calls=[
                {
                    "id": "call_old",
                    "type": "function",
                    "function": {"name": "bash", "arguments": "{}"},
                }
            ],
            message_index=1,
        ),
        UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.TOOL_RESULT,
            content="old-result",
            tool_call_id="call_old",
            message_index=2,
        ),
        _msg(session_id, MessageType.USER_INPUT, "new", index=3),
        _msg(session_id, MessageType.ASSISTANT_RESPONSE, "a2", index=4),
    ]
    assert len(group_rounds(messages)) == 2
    trimmed = drop_oldest_round(messages)
    assert trimmed is not None
    assert [m.content for m in trimmed] == ["new", "a2"]
    assert drop_oldest_round(trimmed) is None


@pytest.mark.asyncio
async def test_ensure_active_fits_with_tool_collapse_only() -> None:
    session_id = "ov3"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    for index, (kind, text) in enumerate(
        [
            (MessageType.USER_INPUT, "ask"),
            (MessageType.TOOL_RESULT, "X" * 8000),
            (MessageType.TOOL_RESULT, "Y" * 100),
            (MessageType.TOOL_RESULT, "Z" * 100),
        ]
    ):
        if kind == MessageType.TOOL_RESULT:
            message = UnifiedMessage(
                session_id=session_id,
                message_type=kind,
                content=text,
                display_content=text,
                message_index=index,
            )
        else:
            message = _msg(session_id, kind, text, index=index)
        await store.append(message)
        context.append(message)

    llm = ScriptedLlmClient(steps=[LlmScriptStep(content="should not need recompact")])
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        compression=CompressionConfig(
            context_window=400,
            trigger_ratio=0.9,
            target_ratio=0.7,
            tool_result_max_chars=200,
            tool_result_preview_chars=40,
        ),
    )
    recovery = await compactor.ensure_active_fits_budget(session_id=session_id, system_prompt="sys")
    assert recovery.fitted is True
    assert any(step.startswith("tool_collapse") for step in recovery.steps)
    assert recovery.summary_message is None
    assert recovery.active_override is not None
    assert llm._index == 0  # noqa: SLF001 — no summarize call
    # DB unchanged
    full = await store.list_for_session(session_id)
    assert full[1].content.startswith("X")


@pytest.mark.asyncio
async def test_ensure_active_recompacts_when_trim_insufficient() -> None:
    session_id = "ov4"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    # Huge user messages cannot be reduced by tool-result preview alone.
    for index, text in enumerate(["U" * 2000, "V" * 2000, "W" * 2000]):
        message = _msg(session_id, MessageType.USER_INPUT, text, index=index)
        await store.append(message)
        context.append(message)

    llm = ScriptedLlmClient(steps=[LlmScriptStep(content="handoff after overflow")])
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        compression=CompressionConfig(
            context_window=500,
            trigger_ratio=0.9,
            target_ratio=0.5,
        ),
    )
    recovery = await compactor.ensure_active_fits_budget(session_id=session_id, system_prompt="sys")
    assert "recompact" in recovery.steps or recovery.fitted
    if recovery.summary_message is not None:
        assert "handoff after overflow" in recovery.summary_message.content
        active = context.get_for_llm(session_id, active_only=True)
        assert active[0].message_type == MessageType.COMPACTION_SUMMARY


@pytest.mark.asyncio
async def test_reactive_prompt_too_long_shrinks_and_retries_once() -> None:
    from core.config.models import OrchestrationConfig
    from core.orchestration.query_session import QuerySession
    from core.providers.llm_clients.openai_compat import LlmApiError
    from core.tools.registry import ToolRegistry

    class OverflowThenOkClient:
        def __init__(self) -> None:
            self.calls = 0

        async def stream(self, *, model, messages, tools=None, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise LlmApiError("context length exceeded", status_code=400)
            yield {"delta_content": "recovered", "finish_reason": "stop"}

        async def complete(self, *, model, messages, tools=None, **kwargs):
            return {"content": "recovered"}

    client = OverflowThenOkClient()
    session = QuerySession(
        llm=client,
        model="test-model",
        tool_registry=ToolRegistry(),
        store=InMemoryMessageStore(),
        context=InMemoryMessageContext(),
        system_prompt="sys",
        config=OrchestrationConfig(),
    )
    outputs = [
        message
        async for message in session.process_query(
            session_id="reactive", user_input="hello", user_context={"user_id": "u1"}
        )
    ]
    assert client.calls == 2  # retried exactly once after prompt_too_long
    assert any(getattr(m, "display_content", "") == "recovered" for m in outputs)


@pytest.mark.asyncio
async def test_assembler_applies_override_and_hard_fails_when_still_over() -> None:
    from core.messages.compression import ContextOverBudgetError

    session_id = "ov5"
    context = InMemoryMessageContext()
    huge = "Z" * 20000
    context.append(_msg(session_id, MessageType.USER_INPUT, huge, index=0))
    config = OrchestrationConfig(
        compaction=CompactionConfig(),
        compression=CompressionConfig(context_window=200, trigger_ratio=0.9, target_ratio=0.5),
    )
    assembler = ContextAssembler(context=context, config=config)
    ctx = QueryContext(
        session_id=session_id,
        user_input=huge,
        system_prompt="sys",
        tools=[],
        tool_policy=ToolPolicy(),
    )
    with pytest.raises(ContextOverBudgetError):
        await assembler.build(ctx)


@pytest.mark.asyncio
async def test_hot_reload_preserves_failure_counts() -> None:
    from core.orchestration.query_session import QuerySession
    from core.tools.registry import ToolRegistry

    session = QuerySession(
        llm=ScriptedLlmClient(steps=[LlmScriptStep(content="ok")]),
        model="test-model",
        tool_registry=ToolRegistry(),
        store=InMemoryMessageStore(),
        context=InMemoryMessageContext(),
        system_prompt="sys",
        config=OrchestrationConfig(),
    )
    session.compactor.import_failures({"web_keep": 2})
    session.apply_orchestration_config(OrchestrationConfig())
    assert session.compactor.export_failures()["web_keep"] == 2


@pytest.mark.asyncio
async def test_summarize_projects_historical_images_for_text_model() -> None:
    from core.media.normalize import sha256_hex
    from core.messages.parts import ImagePart, TextPart
    from core.messages.protocol.images import IMAGE_REF_BLOCK

    session_id = "scmp18"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    part = ImagePart(
        path="/workspace/uploads/shot.png",
        sha256=sha256_hex(b"compact-img"),
        mime_type="image/png",
        width=32,
        height=32,
        byte_size=64,
        display_name="shot.png",
    )
    message = UnifiedMessage.with_parts(
        parts=[TextPart(text="look " + ("y" * 400)), part],
        session_id=session_id,
        message_type=MessageType.USER_INPUT,
        message_index=0,
    )
    await store.append(message)
    context.append(message)
    inner = ScriptedLlmClient(steps=[LlmScriptStep(content="handoff without pixels")])
    llm = _RecordingLlm(inner)
    result = await _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
    ).compact_session(session_id=session_id, trigger="auto")
    assert result.compacted is True
    wire = llm.last_kwargs.get("messages") or []
    assert not any(
        isinstance(block, dict) and block.get("type") == IMAGE_REF_BLOCK
        for item in wire
        for block in (item.get("content") if isinstance(item.get("content"), list) else [])
    )
    assert any(
        "cannot see images" in str(item.get("content"))
        or (
            isinstance(item.get("content"), list)
            and any("cannot see images" in str(block) for block in item["content"])
        )
        for item in wire
    )


@pytest.mark.asyncio
async def test_overflow_skips_second_summarize_and_drops_to_trigger() -> None:
    session_id = "scmp19"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    for index in range(6):
        message = _msg(
            session_id, MessageType.USER_INPUT, f"turn-{index} " + ("z" * 400), index=index
        )
        await store.append(message)
        context.append(message)

    class CountingBoom:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(self, **kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            raise RuntimeError("boom")

    llm = CountingBoom()
    budget = ContextBudget(
        a_in=900,
        b_system_prompt=10,
        trigger_ratio=0.5,
        target_ratio=0.3,
    )
    compactor = _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        compression=CompressionConfig(context_window=900, trigger_ratio=0.5, target_ratio=0.3),
    )
    first = await compactor.maybe_auto_compact(session_id=session_id, budget=budget)
    assert first.compacted is False
    assert "summarize_failed" in first.reason
    assert llm.calls == 1
    recovery = await compactor.ensure_active_fits_budget(
        session_id=session_id,
        budget=budget,
        skip_summarize=True,
    )
    assert llm.calls == 1
    assert "summarize_skipped" in recovery.steps
    assert recovery.fitted is True
    assert recovery.summary_message is None
    assert recovery.active_override is not None
    assert estimate_messages_tokens(list(recovery.active_override)) <= budget.trigger_tokens
    full = await store.list_for_session(session_id)
    assert len(full) == 6
    assert all(m.message_type != MessageType.COMPACTION_SUMMARY for m in full)


def test_drop_oldest_rounds_to_fit_is_linear_in_message_count() -> None:
    """P0 regression: dropping R rounds must count each message once (O(N), not O(R^2))."""
    from core.messages.compaction.overflow import drop_oldest_round, drop_oldest_rounds_to_fit
    from core.providers.tokens import get_token_counter, set_token_counter

    class CountingCounter:
        def __init__(self) -> None:
            self.calls = 0

        def count_text(self, text: str) -> int:
            self.calls += 1
            return max(1, len(text) // 4) if text else 0

        def estimate_image(self, *, width: int, height: int, detail: str = "auto") -> int:
            del width, height, detail
            return 85

    messages: list[UnifiedMessage] = []
    for round_idx in range(80):
        messages.append(
            _msg("lin", MessageType.USER_INPUT, f"u{round_idx}-" + ("a" * 396), index=round_idx * 2)
        )
        messages.append(
            _msg(
                "lin",
                MessageType.ASSISTANT_RESPONSE,
                f"a{round_idx}-" + ("b" * 396),
                index=round_idx * 2 + 1,
            )
        )

    counter = CountingCounter()
    original = get_token_counter()
    try:
        set_token_counter(counter)
        trimmed, drops, remaining_tokens = drop_oldest_rounds_to_fit(messages, max_tokens=2_000)
    finally:
        set_token_counter(original)

    assert drops == 70
    assert len(trimmed) == 20
    assert remaining_tokens <= 2_000
    # Strictly linear: exactly 1 count_text call per message (160), not O(R^2) (~7,000+).
    assert counter.calls == len(messages)

    # Exact equivalence with repeated drop_oldest_round.
    ref = list(messages)
    for _ in range(drops):
        nxt = drop_oldest_round(ref)
        assert nxt is not None
        ref = nxt
    assert [m.message_index for m in trimmed] == [m.message_index for m in ref]


def test_prepare_summarize_input_is_linear_across_many_rounds() -> None:
    """P0 regression: prepare_summarize_input drops rounds in O(N), not O(R^2)."""
    from core.messages.compaction.overflow import prepare_summarize_input
    from core.providers.tokens import get_token_counter, set_token_counter

    class CountingCounter:
        def __init__(self) -> None:
            self.calls = 0

        def count_text(self, text: str) -> int:
            self.calls += 1
            return max(1, len(text) // 4) if text else 0

        def estimate_image(self, *, width: int, height: int, detail: str = "auto") -> int:
            del width, height, detail
            return 85

    messages = [
        _msg("prep_lin", MessageType.USER_INPUT, f"r{i}-" + ("x" * 396), index=i) for i in range(60)
    ]
    counter = CountingCounter()
    original = get_token_counter()
    try:
        set_token_counter(counter)
        working, drops, projected = prepare_summarize_input(
            messages,
            system_prompt="system prompt",
            max_input_tokens=1_000,
            max_chars=50_000,
            preview_chars=2_000,
            round_max_chars=200_000,
        )
    finally:
        set_token_counter(original)

    assert drops >= 50
    assert projected == 0
    assert len(working) <= 10
    # 1 call for system_prompt + 1 call per message (60) = 61 total.
    assert counter.calls == len(messages) + 1


@pytest.mark.asyncio
async def test_ensure_active_fits_budget_collapses_before_counting() -> None:
    """P0 regression: raw multi-MB tool output must be collapsed BEFORE token counting runs."""
    from core.providers.tokens import get_token_counter, set_token_counter

    class MaxLenTrackingCounter:
        def __init__(self) -> None:
            self.max_len_seen = 0

        def count_text(self, text: str) -> int:
            self.max_len_seen = max(self.max_len_seen, len(text))
            return max(1, len(text) // 4) if text else 0

        def estimate_image(self, *, width: int, height: int, detail: str = "auto") -> int:
            del width, height, detail
            return 85

    session_id = "collapse_first"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    huge_stdout = "H" * 1_000_000
    for message in [
        _msg(session_id, MessageType.USER_INPUT, "run script", index=0),
        UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.TOOL_RESULT,
            content=huge_stdout,
            tool_result=huge_stdout,
            tool_name="bash",
            message_index=1,
        ),
    ]:
        await store.append(message)
        context.append(message)

    counter = MaxLenTrackingCounter()
    original = get_token_counter()
    try:
        set_token_counter(counter)
        compactor = _compactor(
            store=store,
            context=context,
            llm=ScriptedLlmClient(steps=[]),
            compaction=CompactionConfig(),
            compression=CompressionConfig(
                context_window=8_192,
                tool_result_max_chars=10_000,
                tool_result_preview_chars=500,
            ),
        )
        recovery = await compactor.ensure_active_fits_budget(
            session_id=session_id, system_prompt="sys"
        )
    finally:
        set_token_counter(original)

    assert recovery.fitted is True
    assert "tool_collapse:1" in recovery.steps
    assert recovery.active_override is not None
    # The raw 1,000,000-char stdout must never have been tokenized.
    assert counter.max_len_seen < 2_000


@pytest.mark.asyncio
async def test_query_session_runs_overflow_recovery_once_before_first_llm_call() -> None:
    """P0 regression: process_query must not run _recover_semantic_overflow twice on iter 0."""
    from core.orchestration.query_session import QuerySession
    from core.tools.registry import ToolRegistry

    session = QuerySession(
        llm=ScriptedLlmClient(steps=[LlmScriptStep(content="done")]),
        model="test-model",
        tool_registry=ToolRegistry(),
        store=InMemoryMessageStore(),
        context=InMemoryMessageContext(),
        system_prompt="sys",
        config=OrchestrationConfig(),
    )
    calls = 0
    original_ensure = session.compactor.ensure_active_fits_budget

    async def counting_ensure(*args: Any, **kwargs: Any):
        nonlocal calls
        calls += 1
        return await original_ensure(*args, **kwargs)

    session.compactor.ensure_active_fits_budget = counting_ensure  # type: ignore[method-assign]
    outputs = [
        m
        async for m in session.process_query(
            session_id="once_per_iter", user_input="hi", user_context={"user_id": "u1"}
        )
    ]
    assert any(getattr(m, "display_content", "") == "done" for m in outputs)
    assert calls == 1


@pytest.mark.asyncio
async def test_large_active_session_degrade_is_fast_and_does_not_block_event_loop() -> None:
    """P0 performance + responsiveness: 85 rounds + 1MB bash output stays fast & off-loop."""
    import asyncio
    import time

    from core.providers.tokens import HeuristicTokenCounter, get_token_counter, set_token_counter

    session_id = "perf_85_rounds"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    idx = 0
    for r in range(85):
        u = _msg(session_id, MessageType.USER_INPUT, f"round-{r} " + ("query " * 120), index=idx)
        idx += 1
        a = UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content=f"answer-{r} " + ("analysis " * 150),
            metadata={"reasoning_content": f"think-{r} " + ("step " * 200)},
            message_index=idx,
        )
        idx += 1
        context.append(u)
        context.append(a)
        if r == 40:
            big = UnifiedMessage(
                session_id=session_id,
                message_type=MessageType.TOOL_RESULT,
                content="X" * 1_000_000,
                tool_result="X" * 1_000_000,
                tool_name="bash",
                message_index=idx,
            )
            idx += 1
            context.append(big)

    original = get_token_counter()
    try:
        set_token_counter(HeuristicTokenCounter())
        compactor = _compactor(
            store=store,
            context=context,
            llm=ScriptedLlmClient(steps=[]),
            compaction=CompactionConfig(),
            compression=CompressionConfig(context_window=20_000),
        )
        budget = ContextBudget(
            a_in=20_000, b_system_prompt=100, trigger_ratio=0.85, target_ratio=0.7
        )

        ticks = 0
        stop = asyncio.Event()

        async def heartbeat() -> None:
            nonlocal ticks
            while not stop.is_set():
                ticks += 1
                await asyncio.sleep(0.005)

        hb = asyncio.create_task(heartbeat())
        try:
            t0 = time.perf_counter()
            first = await compactor.ensure_active_fits_budget(
                session_id=session_id, budget=budget, skip_summarize=True
            )
            cold_s = time.perf_counter() - t0
            t1 = time.perf_counter()
            second = await compactor.ensure_active_fits_budget(
                session_id=session_id, budget=budget, skip_summarize=True
            )
            warm_s = time.perf_counter() - t1
        finally:
            stop.set()
            await hb
    finally:
        set_token_counter(original)

    assert first.fitted is True
    assert second.fitted is True
    assert any(s.startswith("degrade_drop_rounds:") for s in first.steps)
    # Both passes run linearly in O(N) via the zero-dependency CJK/UTF-8 counter.
    assert cold_s < 5.0
    assert warm_s < 0.5
    assert ticks >= 1


@pytest.mark.asyncio
async def test_summarize_streams_and_ignores_reasoning_deltas() -> None:
    """P1: compaction uses stream() (avoiding 120s complete ReadTimeout) and drops reasoning."""
    session_id = "stream_summary"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    for index, text in enumerate(["first turn " + ("a" * 300), "second turn " + ("b" * 300)]):
        m = _msg(session_id, MessageType.USER_INPUT, text, index=index)
        await store.append(m)
        context.append(m)

    class ThinkingStreamLlm:
        def __init__(self) -> None:
            self.stream_calls = 0
            self.complete_calls = 0

        async def stream(self, **kwargs: Any):
            del kwargs
            self.stream_calls += 1
            yield {"delta_reasoning": "PRIVATE-CHAIN-OF-THOUGHT"}
            yield {"delta_content": "concise "}
            yield {"delta_content": "checkpoint"}
            yield {"delta_content": "", "finish_reason": "stop"}

        async def complete(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            self.complete_calls += 1
            raise AssertionError("summarize must prefer stream() over complete()")

    llm = ThinkingStreamLlm()
    result = await _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
    ).compact_session(session_id=session_id, trigger="manual")

    assert result.compacted is True
    assert llm.stream_calls == 1
    assert llm.complete_calls == 0
    assert result.summary_message is not None
    assert "concise checkpoint" in result.summary_message.content
    assert "PRIVATE-CHAIN-OF-THOUGHT" not in result.summary_message.content


@pytest.mark.asyncio
async def test_summarize_reuses_conversation_system_prompt_and_tools_for_prefix_cache() -> None:
    """P1: keep conversation system_prompt + tools prefix intact; put compaction directive last."""
    session_id = "prefix_cache_sum"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    for index, text in enumerate(["turn-1 " + ("x" * 200), "turn-2 " + ("y" * 200)]):
        m = _msg(session_id, MessageType.USER_INPUT, text, index=index)
        await store.append(m)
        context.append(m)

    sample_tools = [
        {
            "type": "function",
            "function": {
                "name": "bash",
                "description": "Run shell",
                "parameters": {"type": "object"},
            },
        }
    ]
    llm = _RecordingLlm(ScriptedLlmClient(steps=[LlmScriptStep(content="cached prefix summary")]))
    result = await _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        router=_FakeRouter(context_window=8_192),
    ).compact_session(
        session_id=session_id,
        trigger="manual",
        system_prompt="EXACT-CONVERSATION-SYSTEM-PROMPT",
        tools=sample_tools,
    )

    assert result.compacted is True
    assert llm.stream_calls == 1
    wire = llm.last_kwargs["messages"]
    assert wire[0] == {"role": "system", "content": "EXACT-CONVERSATION-SYSTEM-PROMPT"}
    assert wire[-1]["role"] == "user"
    assert SUMMARIZATION_PROMPT.strip() in wire[-1]["content"]
    assert llm.last_kwargs["tools"] == sample_tools
    meta = (result.summary_message.metadata if result.summary_message else {}).get("compaction", {})
    assert meta.get("summarize_prefix_cache_reused") is True


@pytest.mark.asyncio
async def test_summarize_retries_without_tools_when_model_emits_tool_call_instead_of_text() -> None:
    """P1 fallback: if a model returns empty text when tools are attached, retry once tool-free."""
    session_id = "retry_no_tools"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    for index, text in enumerate(["turn-1 " + ("x" * 200), "turn-2 " + ("y" * 200)]):
        m = _msg(session_id, MessageType.USER_INPUT, text, index=index)
        await store.append(m)
        context.append(m)

    class ToolCallThenSummaryLlm:
        def __init__(self) -> None:
            self.seen_tools: list[Any] = []

        async def stream(self, *, tools=None, **kwargs: Any):
            del kwargs
            self.seen_tools.append(tools)
            if tools:
                yield {
                    "delta_content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "bash", "arguments": "{}"},
                        }
                    ],
                    "finish_reason": "tool_calls",
                }
                return
            yield {"delta_content": "clean fallback summary", "finish_reason": "stop"}

    llm = ToolCallThenSummaryLlm()
    sample_tools = [
        {"type": "function", "function": {"name": "bash", "parameters": {"type": "object"}}}
    ]
    result = await _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        router=_FakeRouter(context_window=8_192),
    ).compact_session(
        session_id=session_id,
        trigger="manual",
        system_prompt="CONVERSATION-SYSTEM",
        tools=sample_tools,
    )

    assert result.compacted is True
    assert len(llm.seen_tools) == 2
    assert llm.seen_tools[0] == sample_tools
    assert llm.seen_tools[1] is None
    assert result.summary_message is not None
    assert "clean fallback summary" in result.summary_message.content


@pytest.mark.asyncio
async def test_compactor_retries_tool_free_when_model_emits_preamble_with_tool_call() -> None:
    """A model saying 'Let me check...' plus a tool call must NOT become the handoff summary."""
    session_id = "retry_preamble_tools"
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    for index, text in enumerate(["turn-1 " + ("x" * 200), "turn-2 " + ("y" * 200)]):
        m = _msg(session_id, MessageType.USER_INPUT, text, index=index)
        await store.append(m)
        context.append(m)

    class PreambleToolThenSummaryLlm:
        def __init__(self) -> None:
            self.seen_tools: list[Any] = []

        async def stream(self, *, tools=None, **kwargs: Any):
            del kwargs
            self.seen_tools.append(tools)
            if tools:
                yield {"delta_content": "Let me inspect the workspace first."}
                yield {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "ls", "arguments": "{}"},
                        }
                    ],
                    "finish_reason": "tool_calls",
                }
                return
            yield {"delta_content": "verified handoff summary", "finish_reason": "stop"}

    llm = PreambleToolThenSummaryLlm()
    sample_tools = [
        {"type": "function", "function": {"name": "ls", "parameters": {"type": "object"}}}
    ]
    result = await _compactor(
        store=store,
        context=context,
        llm=llm,
        compaction=CompactionConfig(),
        router=_FakeRouter(context_window=8_192),
    ).compact_session(
        session_id=session_id,
        trigger="manual",
        system_prompt="CONVERSATION-SYSTEM",
        tools=sample_tools,
    )

    assert result.compacted is True
    assert len(llm.seen_tools) == 2
    assert llm.seen_tools[1] is None
    assert result.summary_message is not None
    assert "verified handoff summary" in result.summary_message.content
    assert "Let me inspect" not in result.summary_message.content


def test_estimate_message_tokens_excludes_gemini_thought_signature_blob() -> None:
    base_call = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "web_search", "arguments": '{"q":"TIMP1"}'},
    }
    plain = UnifiedMessage(
        session_id="sig_tokens",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="",
        tool_calls=[base_call],
    )
    signed = UnifiedMessage(
        session_id="sig_tokens",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="",
        tool_calls=[
            {
                **base_call,
                "extra_content": {"google": {"thought_signature": "A" * 6000}},
            }
        ],
    )
    assert estimate_message_tokens(signed) == estimate_message_tokens(plain)


def test_context_overflow_markers_recognize_gemini_responses_and_anthropic() -> None:
    from core.llm.errors import LlmApiError, is_context_overflow

    samples = [
        "The input token count (1200000) exceeds the maximum number of tokens allowed (1048576)",
        "Your input exceeds the context window of this model. Please adjust your input.",
        "input length and max_tokens exceed context limit: 205000 > 200000",
    ]
    for msg in samples:
        exc = LlmApiError(msg, status_code=400, body=msg)
        assert is_context_overflow(exc) is True, f"Missed overflow marker: {msg}"


@pytest.mark.asyncio
async def test_manual_compact_context_mirrors_live_query_prefix_and_session_context(
    tmp_path,
) -> None:
    """Manual /compact must emit the exact same [system, <session_context>, tools]
    prefix as process_query so long-session KV caches stay warm across compaction."""
    from core.llm.catalog import ModelCatalog
    from core.messages.compaction.overflow import estimate_messages_tokens
    from core.orchestration.composer_injector import ComposerInjectionResult
    from core.orchestration.query_session import QuerySession
    from core.skills.catalog import SkillCatalogRender
    from core.tools.builtin.deferred_tools import ToolCallTool, ToolSearchTool
    from core.tools.paths import member_scope
    from core.tools.registry import ToolRegistry
    from tests.fakes.echo_tool import EchoTool

    recorded: list[dict[str, Any]] = []

    class _CapturingLlm(ScriptedLlmClient):
        async def stream(self, *, model, messages, tools=None, **kwargs):
            recorded.append(
                {
                    "messages": list(messages),
                    "tools": list(tools) if tools is not None else None,
                }
            )
            async for chunk in super().stream(
                model=model, messages=messages, tools=tools, **kwargs
            ):
                yield chunk

    llm = _CapturingLlm(
        steps=[
            LlmScriptStep(content="First reply", finish_reason="stop"),
            LlmScriptStep(content="Compact handoff summary", finish_reason="stop"),
        ]
    )
    registry = ToolRegistry()
    registry.register(EchoTool())
    registry.register(ToolSearchTool())
    registry.register(ToolCallTool())

    async def _workers(_uid: str) -> str:
        return "Available sub-agents:\n- `worker` — Specialist"

    def _skills(_q: str) -> SkillCatalogRender:
        return SkillCatalogRender(
            text="[Available skills]\n- `demo` — Demo skill",
            entries=(),
            shown=1,
            total=1,
            truncated=False,
            budget_chars=8000,
            budget_chars_used=32,
            degradation_level=0,
        )

    class _SessionPool(_FakePool):
        personal = None

        def for_model(self, resolved: Any) -> Any:
            del resolved
            return self._client

    class _SessionRouter(_FakeRouter):
        async def resolve_for(self, ctx: QueryContext, built: Any, pool: Any, **kwargs: Any):
            del kwargs
            return self.resolve(ctx, built, credentialed_providers=pool.credentialed_providers())

        def record_success(self, resolved: Any) -> None:
            del resolved

    session = QuerySession(
        llm=llm,
        model="test-model",
        tool_registry=registry,
        store=InMemoryMessageStore(),
        context=InMemoryMessageContext(),
        system_prompt="BASE-SYSTEM",
        config=OrchestrationConfig(compaction=CompactionConfig()),
        storage_root=str(tmp_path),
        llm_pool=_SessionPool(llm),  # type: ignore[arg-type]
        model_router=_SessionRouter(context_window=32_768),  # type: ignore[arg-type]
        model_catalog=ModelCatalog(providers={}, models={}),
        worker_catalog_hook=_workers,
        skills_catalog_hook=_skills,
    )
    chat_id = "web_123456abcdef"
    user_ctx = {
        "user_id": "u1",
        "session_id": chat_id,
        "project_id": "proj_demo",
        "project_name": "Demo Project",
        "workspace_scope": member_scope("proj_demo", "u1"),
    }
    composer = ComposerInjectionResult(
        system_fragments=["[Installed plugins]\n- ExampleSvc (`example`)"]
    )
    [
        _
        async for _ in session.process_query(
            session_id=chat_id,
            user_input="hello",
            language="zh-CN",
            user_context=user_ctx,
            composer_context=composer,
        )
    ]

    # Manual /compact without explicitly re-passing composer_context or language
    result = await session.compact_context(session_id=chat_id, user_context=user_ctx)
    assert result.compacted is True
    assert len(recorded) == 2

    live_req, compact_req = recorded[0], recorded[1]
    assert compact_req["messages"][0] == live_req["messages"][0]
    assert compact_req["messages"][1] == live_req["messages"][1]
    assert "<system-reminder>" in compact_req["messages"][1]["content"]
    assert "## Session Context" in compact_req["messages"][1]["content"]
    assert compact_req["tools"] == live_req["tools"]

    # Preserved Thinking: prior turns' reasoning_content stays on the append-only
    # wire and therefore stays accounted for in the context token budget.
    prior_asst = UnifiedMessage(
        session_id=chat_id,
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="done",
        metadata={"reasoning_content": "old-thought " * 500},
    )
    msgs_prev_turn = [
        UnifiedMessage(session_id=chat_id, message_type=MessageType.USER_INPUT, content="q1"),
        prior_asst,
        UnifiedMessage(session_id=chat_id, message_type=MessageType.USER_INPUT, content="q2"),
    ]
    msgs_active_turn = [
        UnifiedMessage(session_id=chat_id, message_type=MessageType.USER_INPUT, content="q1"),
        prior_asst,
    ]
    assert estimate_messages_tokens(msgs_prev_turn) > estimate_messages_tokens(msgs_active_turn)
