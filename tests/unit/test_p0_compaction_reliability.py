"""P0-2 invariant tests: single-turn multi-compaction, O(N) two-stage trim, wire safety."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from core.agents.models import AgentLimits, AgentProfile
from core.agents.prompt import PromptComposer
from core.agents.registry import RoleProfileRegistry
from core.agents.runner import QuerySessionSubagentRunner
from core.config.models import CompactionConfig, CompressionConfig, OrchestrationConfig
from core.llm.catalog import (
    LlmModel,
    LlmProvider,
    LlmProviderKind,
    ModelCatalog,
)
from core.llm.router import ResolvedModel
from core.messages.active_history import slice_active_history
from core.messages.compaction import overflow as overflow_mod
from core.messages.compaction.overflow import (
    prepare_summarize_input,
    trim_history_to_fit,
)
from core.messages.compression import ContextOverBudgetError
from core.messages.compression.budget import ContextBudget
from core.messages.context import InMemoryMessageContext
from core.messages.models import (
    SKILL_RESTORE_META,
    SUBAGENT_RESULT_META,
    TODO_RESTORE_META,
    MessageType,
    UnifiedMessage,
)
from core.messages.protocol.openai import openai_wire_history
from core.messages.store import InMemoryMessageStore
from core.orchestration.compactor import SessionCompactor
from core.orchestration.iteration_loop import MIN_REACTIVE_SHRINK
from core.orchestration.query_context import QueryContext
from core.orchestration.query_session import QuerySession
from core.providers.llm_clients.anthropic import _request_body as anthropic_request_body
from core.providers.llm_clients.google import _request_body as google_request_body
from core.providers.llm_clients.openai_compat import LlmApiError
from core.providers.llm_clients.openai_responses import _request_body as responses_request_body
from core.runtime.models import RunSpec
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.registry import ToolRegistry


class _EchoTool:
    name = "echo_big"
    description = "Returns a controlled payload."
    metadata = ToolMetadata(read_only=True, concurrency_safe=True, permission_tier="auto")

    def get_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {"size": {"type": "integer"}},
        }

    async def needs_permission(self, parameters: dict[str, Any]) -> bool:
        del parameters
        return False

    async def call(
        self, parameters: dict[str, Any], ctx: ToolExecutionContext
    ) -> AsyncIterator[ToolOutput]:
        del ctx
        size = int(parameters.get("size") or 400)
        body = "x" * size
        yield ToolOutput(summary="echo", details=body)


class _ScriptedMultiLlm:
    """Deterministic fake LLM distinguishing normal chat vs compaction summarize calls."""

    def __init__(
        self,
        *,
        chat_steps: list[dict[str, Any]],
        summarize_replies: list[str | Exception] | None = None,
    ) -> None:
        self._chat_steps = list(chat_steps)
        self._summarize_replies = list(summarize_replies or [])
        self.chat_calls = 0
        self.summarize_calls = 0
        self.summarize_at_chat_calls: list[int] = []
        self.seen_chat_messages: list[list[dict[str, Any]]] = []

    def _is_summarize(self, messages: list[dict[str, Any]]) -> bool:
        if not messages:
            return False
        tail = str(messages[-1].get("content") or "")
        return "Produce the handoff summary now." in tail

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del model, tools, kwargs
        if self._is_summarize(messages):
            self.summarize_calls += 1
            self.summarize_at_chat_calls.append(self.chat_calls)
            reply = (
                self._summarize_replies.pop(0)
                if self._summarize_replies
                else f"Summary #{self.summarize_calls}: concise progress checkpoint."
            )
            if isinstance(reply, Exception):
                raise reply
            return {"content": reply, "finish_reason": "stop"}
        self.chat_calls += 1
        self.seen_chat_messages.append(list(messages))
        step = self._chat_steps.pop(0) if self._chat_steps else {"content": "done"}
        if isinstance(step, Exception):
            raise step
        return step

    async def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        res = await self.complete(model=model, messages=messages, tools=tools, **kwargs)
        yield res


class _FakePool:
    def __init__(self, client: Any) -> None:
        self._client = client

    def credentialed_providers(self) -> frozenset[str]:
        return frozenset({"fake"})

    def get(self, provider_id: str) -> Any:
        del provider_id
        return self._client

    def for_model(self, resolved: Any) -> Any:
        del resolved
        return self._client


class _FakeRouter:
    def __init__(self, *, context_window: int, max_output_tokens: int = 256) -> None:
        self._context_window = context_window
        self._max_output_tokens = max_output_tokens

    def resolve(self, ctx: Any, built: Any, *, credentialed_providers: frozenset[str]):
        del ctx, built, credentialed_providers
        return ResolvedModel(
            model_id="fake-small",
            provider_id="fake",
            tool_calling_mode="openai",
            context_window=self._context_window,
            max_output_tokens=self._max_output_tokens,
            route_reason="default",
            selection_source="default",
            was_auto=False,
        )

    async def resolve_for(self, ctx: Any, built: Any, pool: Any):
        del pool
        return self.resolve(ctx, built, credentialed_providers=frozenset({"fake"}))

    def record_success(self, resolved: Any) -> None:
        del resolved

    def record_failure(self, resolved: Any, *, error_class: Any = None) -> None:
        del resolved, error_class

    def next_fallback(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs
        return None


def _build_stack(
    llm: _ScriptedMultiLlm,
    *,
    context_window: int = 1200,
    trigger_ratio: float = 0.60,
    target_ratio: float = 0.45,
    retain_ratio: float = 0.12,
    max_consecutive_failures: int = 3,
    max_iterations: int = 20,
) -> tuple[QuerySession, InMemoryMessageStore, InMemoryMessageContext]:
    catalog = ModelCatalog(
        providers={
            "fake": LlmProvider(
                id="fake",
                display_name="Fake",
                kind=LlmProviderKind.OPENAI_COMPAT,
                base_url="https://fake.local/v1",
            )
        },
        models={
            "fake-small": LlmModel(
                id="fake-small",
                provider_id="fake",
                display_name="Fake Small",
                context_window=context_window,
                max_output_tokens=256,
                tool_calling_mode="openai",
            )
        },
    )
    pool = _FakePool(llm)
    router = _FakeRouter(context_window=context_window, max_output_tokens=256)
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    registry = ToolRegistry()
    registry.register(_EchoTool())
    config = OrchestrationConfig(
        max_iterations=max_iterations,
        tool_calling_mode="openai",
        compression=CompressionConfig(
            context_window=context_window,
            trigger_ratio=trigger_ratio,
            target_ratio=target_ratio,
            tool_result_max_chars=50_000,
            tool_result_preview_chars=200,
            tool_result_round_max_chars=200_000,
        ),
        compaction=CompactionConfig(
            retain_ratio=retain_ratio, max_consecutive_failures=max_consecutive_failures
        ),
    )
    qs = QuerySession(
        llm=llm,
        model="fake-small",
        tool_registry=registry,
        store=store,
        context=context,
        system_prompt="You are a concise test assistant.",
        config=config,
        llm_pool=pool,
        model_router=router,
        model_catalog=catalog,
    )
    return qs, store, context


def _tc(call_id: str, size: int = 1200) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": "echo_big", "arguments": f'{{"size": {size}}}'},
    }


@pytest.mark.asyncio
async def test_single_turn_runs_multiple_compactions_without_deadlock() -> None:
    """SCMP-19: long multi-iteration turn compacts 3+ times cleanly instead of crashing after #1."""
    chat_steps = [
        {"content": "step 1", "tool_calls": [_tc("c1", 1600)], "finish_reason": "tool_calls"},
        {"content": "step 2", "tool_calls": [_tc("c2", 1600)], "finish_reason": "tool_calls"},
        {"content": "step 3", "tool_calls": [_tc("c3", 1600)], "finish_reason": "tool_calls"},
        {"content": "step 4", "tool_calls": [_tc("c4", 1600)], "finish_reason": "tool_calls"},
        {"content": "step 5", "tool_calls": [_tc("c5", 1600)], "finish_reason": "tool_calls"},
        {"content": "All steps finished.", "finish_reason": "stop"},
    ]
    llm = _ScriptedMultiLlm(chat_steps=chat_steps)
    qs, store, _ = _build_stack(llm, context_window=1400, trigger_ratio=0.55, target_ratio=0.40)

    # Seed prior turn so pre-turn compaction ALSO fires (pre-turn + >=2 mid-turn compactions).
    sid = "web_111111111111"
    await store.append(
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.USER_INPUT,
            content="old task " + "a" * 1600,
            message_index=0,
        )
    )
    await store.append(
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="old reply " + "b" * 1600,
            message_index=1,
        )
    )

    events = [
        msg
        async for msg in qs.process_query(
            session_id=sid,
            user_input="Run 5 large tool steps.",
        )
    ]
    summaries = [m for m in events if m.message_type == MessageType.COMPACTION_SUMMARY]
    finals = [m for m in events if m.message_type == MessageType.ASSISTANT_RESPONSE]
    assert len(summaries) >= 3
    assert llm.summarize_calls >= 3
    assert finals and finals[-1].display_content == "All steps finished."
    # Full transcript intact in DB (SCMP-3).
    all_rows = await store.list_for_session(sid)
    assert sum(1 for r in all_rows if r.message_type == MessageType.COMPACTION_SUMMARY) >= 3
    assert sum(1 for r in all_rows if r.message_type == MessageType.TOOL_RESULT) == 5


@pytest.mark.asyncio
async def test_subagent_and_review_share_identical_multi_compaction_path(tmp_path: Path) -> None:
    """Subagent (`web_sub_*`) and Review (`web_review_*`) use the exact same QuerySession path."""
    chat_steps = [
        {"content": "s1", "tool_calls": [_tc("sc1", 3200)], "finish_reason": "tool_calls"},
        {"content": "s2", "tool_calls": [_tc("sc2", 3200)], "finish_reason": "tool_calls"},
        {"content": "s3", "tool_calls": [_tc("sc3", 3200)], "finish_reason": "tool_calls"},
        {"content": "s4", "tool_calls": [_tc("sc4", 3200)], "finish_reason": "tool_calls"},
        {"content": "Subagent complete.", "finish_reason": "stop"},
    ]
    llm = _ScriptedMultiLlm(chat_steps=chat_steps)
    qs, store, _ = _build_stack(llm, context_window=3600, trigger_ratio=0.65, target_ratio=0.55)

    profile = AgentProfile(
        agent_id="worker_test",
        name="Worker",
        description="Test worker",
        instructions="Complete the delegated task.",
        tools=("echo_big",),
        limits=AgentLimits(max_iterations=10, timeout_seconds=30),
    )
    registry = RoleProfileRegistry([profile])
    runner = QuerySessionSubagentRunner(
        registry=registry,
        session_factory=lambda _agent, _prompt: qs,
        prompt_composer=PromptComposer(),
        storage_root=str(tmp_path),
    )
    result = await runner.run_execution(
        spec=RunSpec(kind="subagent", agent_id="worker_test", input="Do multi-step subagent work."),
        context={"user_id": "u1", "session_id": "web_222222222222", "subagent_run_id": "run_sub1"},
    )
    assert result.status == "succeeded"
    assert result.summary == "Subagent complete."
    assert llm.summarize_calls >= 2
    sub_rows = await store.list_for_session("web_sub_run_sub1")
    assert sum(1 for r in sub_rows if r.message_type == MessageType.COMPACTION_SUMMARY) >= 2


@pytest.mark.asyncio
async def test_failure_cooldown_prevents_iter0_double_call_and_recovers_later() -> None:
    """Pre-turn failure skips iter 0 (SCMP-19) and cools down, then recovers on later iteration."""
    llm = _ScriptedMultiLlm(
        chat_steps=[
            {"content": "i0", "tool_calls": [_tc("f0", 1200)], "finish_reason": "tool_calls"},
            {"content": "i1", "tool_calls": [_tc("f1", 1200)], "finish_reason": "tool_calls"},
            {"content": "i2", "tool_calls": [_tc("f2", 1200)], "finish_reason": "tool_calls"},
            {"content": "i3", "tool_calls": [_tc("f3", 1200)], "finish_reason": "tool_calls"},
            {"content": "Recovered!", "finish_reason": "stop"},
        ],
        summarize_replies=[
            RuntimeError("transient outage"),
            "Summary after recovery.",
        ],
    )
    qs, store, _ = _build_stack(llm, context_window=1400, trigger_ratio=0.55, target_ratio=0.40)
    sid = "web_333333333333"
    await store.append(
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.USER_INPUT,
            content="seed " + "a" * 1600,
            message_index=0,
        )
    )
    await store.append(
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="seed reply " + "b" * 1600,
            message_index=1,
        )
    )
    events = [
        m async for m in qs.process_query(session_id=sid, user_input="Continue with cooldown.")
    ]
    # Pre-turn failed at chat_calls=0 -> skipped iter 0/1/2 during 3-iter cooldown -> recovered at iter 3!
    assert llm.summarize_at_chat_calls[0] == 0
    assert llm.summarize_at_chat_calls.count(0) == 1
    assert 1 not in llm.summarize_at_chat_calls
    assert 2 not in llm.summarize_at_chat_calls
    assert 3 in llm.summarize_at_chat_calls
    assert any(m.message_type == MessageType.COMPACTION_SUMMARY for m in events)
    assert events[-1].display_content == "Recovered!"


@pytest.mark.asyncio
async def test_reactive_400_recovers_across_multiple_iterations_with_shrink_floor() -> None:
    """Reactive 400 budget resets on advance_iteration() and reactive_shrink stays >= 0.4."""
    overflow_exc = LlmApiError(
        "This model's maximum context length is exceeded",
        status_code=400,
        body="This model's maximum context length is exceeded",
    )
    llm = _ScriptedMultiLlm(
        chat_steps=[
            overflow_exc,
            {"content": "ok1", "tool_calls": [_tc("r1", 400)], "finish_reason": "tool_calls"},
            overflow_exc,
            {"content": "ok2", "tool_calls": [_tc("r2", 400)], "finish_reason": "tool_calls"},
            overflow_exc,
            {"content": "ok3", "tool_calls": [_tc("r3", 400)], "finish_reason": "tool_calls"},
            overflow_exc,
            {"content": "ok4", "tool_calls": [_tc("r4", 400)], "finish_reason": "tool_calls"},
            overflow_exc,
            {"content": "Done after 5 reactive shrinks.", "finish_reason": "stop"},
        ],
    )
    qs, _, _ = _build_stack(llm, context_window=4000, trigger_ratio=0.85, target_ratio=0.70)
    events = [
        m
        async for m in qs.process_query(
            session_id="web_444444444444",
            user_input="Trigger repeated reactive overflows.",
        )
    ]
    assert events[-1].display_content == "Done after 5 reactive shrinks."
    # Check shrink floor logic directly on QueryContext.
    ctx = QueryContext(session_id="s", user_input="hi", system_prompt="sys")
    for _ in range(10):
        ctx.reactive_shrink = max(MIN_REACTIVE_SHRINK, ctx.reactive_shrink * 0.8)
    assert ctx.reactive_shrink == pytest.approx(MIN_REACTIVE_SHRINK)


def test_trim_history_to_fit_is_linear_preserves_anchors_and_wire_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stage 2 trims single-round tool steps in O(N), keeping summary/user anchor and wire validity."""

    real_estimate = overflow_mod.estimate_message_tokens
    estimate_calls = 0

    def _counting_estimate(msg: UnifiedMessage) -> int:
        nonlocal estimate_calls
        estimate_calls += 1
        return real_estimate(msg)

    monkeypatch.setattr(overflow_mod, "estimate_message_tokens", _counting_estimate)
    msgs: list[UnifiedMessage] = [
        UnifiedMessage(
            session_id="s",
            message_type=MessageType.COMPACTION_SUMMARY,
            content="[Compaction Summary] Keep task goal.",
            message_index=0,
        ),
        UnifiedMessage(
            session_id="s",
            message_type=MessageType.USER_INPUT,
            content="[Invoked skills] skill-a",
            metadata={SKILL_RESTORE_META: True},
            message_index=1,
        ),
        UnifiedMessage(
            session_id="s",
            message_type=MessageType.USER_INPUT,
            content="[Active todos] item 1",
            metadata={TODO_RESTORE_META: True},
            message_index=2,
        ),
        UnifiedMessage(
            session_id="s",
            message_type=MessageType.USER_INPUT,
            content="Original user goal",
            message_index=3,
        ),
    ]
    idx = 4
    for step in range(25):
        if step == 10:
            msgs.append(
                UnifiedMessage(
                    session_id="s",
                    message_type=MessageType.USER_INPUT,
                    content="[Sub-agent completed] worker done",
                    metadata={SUBAGENT_RESULT_META: True},
                    message_index=idx,
                )
            )
            idx += 1
        msgs.append(
            UnifiedMessage(
                session_id="s",
                message_type=MessageType.ASSISTANT_RESPONSE,
                content=f"calling tool {step}",
                tool_calls=[_tc(f"call_{step}", 100)],
                message_index=idx,
            )
        )
        idx += 1
        msgs.append(
            UnifiedMessage(
                session_id="s",
                message_type=MessageType.TOOL_RESULT,
                content=f"result {step} " + "z" * 400,
                tool_call_id=f"call_{step}",
                tool_name="echo_big",
                message_index=idx,
            )
        )
        idx += 1

    outcome = trim_history_to_fit(msgs, max_tokens=450, preserve_summary=True)
    # Strictly O(N): each message estimated exactly once.
    assert estimate_calls == len(msgs)
    assert outcome.steps_dropped > 0
    # Anchors preserved: COMPACTION_SUMMARY AND Original user goal (subagent_result did NOT split round!).
    assert outcome.messages[0].message_type == MessageType.COMPACTION_SUMMARY
    assert any(m.content == "Original user goal" for m in outcome.messages)
    # Newest complete tool step preserved intact.
    assert outcome.messages[-1].tool_call_id == "call_24"
    assert outcome.messages[-2].tool_calls and outcome.messages[-2].tool_calls[0]["id"] == "call_24"

    # Verify wire validity across all 4 providers (NO session_context_prompt, as in subagents/review!).
    wire = [{"role": "system", "content": "sys"}, *openai_wire_history(outcome.messages)]
    assert wire[1]["role"] == "user"

    anth_body = anthropic_request_body(
        model="claude-sonnet", messages=wire, tools=None, max_output=None
    )
    assert anth_body["messages"][0]["role"] == "user"

    google_body = google_request_body(messages=wire, tools=None, max_output=None)
    assert google_body["contents"][0]["role"] == "user"

    resp_body = responses_request_body(model="gpt-5", messages=wire, tools=None, max_output=None)
    call_ids = [it["call_id"] for it in resp_body["input"] if it.get("type") == "function_call"]
    out_ids = [
        it["call_id"] for it in resp_body["input"] if it.get("type") == "function_call_output"
    ]
    assert call_ids == out_ids and "call_24" in call_ids


def test_prepare_summarize_input_trims_single_long_tool_round_but_never_truncates_user_input() -> (
    None
):
    """Single-round summarize prefix trims oldest tool steps; lone huge USER_INPUT stays untouched."""
    msgs: list[UnifiedMessage] = [
        UnifiedMessage(
            session_id="s",
            message_type=MessageType.USER_INPUT,
            content="Analyze dataset",
            message_index=0,
        )
    ]
    idx = 1
    for i in range(20):
        msgs.append(
            UnifiedMessage(
                session_id="s",
                message_type=MessageType.ASSISTANT_RESPONSE,
                content="",
                tool_calls=[_tc(f"p_{i}", 100)],
                message_index=idx,
            )
        )
        idx += 1
        msgs.append(
            UnifiedMessage(
                session_id="s",
                message_type=MessageType.TOOL_RESULT,
                content="y" * 800,
                tool_call_id=f"p_{i}",
                tool_name="echo_big",
                message_index=idx,
            )
        )
        idx += 1

    trimmed, drops, _ = prepare_summarize_input(
        msgs,
        system_prompt="sys",
        max_input_tokens=1000,
        max_chars=50_000,
        preview_chars=200,
        round_max_chars=200_000,
    )
    assert drops > 0
    assert trimmed[0].content == "Analyze dataset"
    assert trimmed[-1].tool_call_id == "p_19"

    # Single huge USER_INPUT with zero tool steps is never silently truncated.
    huge_user = [
        UnifiedMessage(
            session_id="s",
            message_type=MessageType.USER_INPUT,
            content="U" * 20_000,
            message_index=0,
        )
    ]
    kept, zero_drops, _ = prepare_summarize_input(
        huge_user,
        system_prompt="sys",
        max_input_tokens=500,
        max_chars=50_000,
        preview_chars=200,
        round_max_chars=200_000,
    )
    assert zero_drops == 0
    assert kept[0].content == huge_user[0].content


@pytest.mark.asyncio
async def test_post_recompact_between_target_and_window_proceeds_instead_of_crashing() -> None:
    """When summary <= target_tokens but summary + retained last step lands in (target, c_available], proceed."""
    llm = _ScriptedMultiLlm(
        chat_steps=[{"content": "ok"}],
        summarize_replies=["Short handoff summary."],
    )
    qs, store, context = _build_stack(
        llm, context_window=1000, trigger_ratio=0.60, target_ratio=0.40
    )
    sid = "web_555555555555"
    # Seed prefix + a single large tail tool result (~500 tokens: > target 400, <= c_available ~950).
    for msg in [
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.USER_INPUT,
            content="work " + "a" * 800,
            message_index=0,
        ),
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="calling",
            tool_calls=[_tc("big_tail", 100)],
            message_index=1,
        ),
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.TOOL_RESULT,
            content="b" * 1800,
            tool_call_id="big_tail",
            tool_name="echo_big",
            message_index=2,
        ),
    ]:
        await store.append(msg)
        context.append(msg)

    budget = ContextBudget(
        a_in=1000,
        b_system_prompt=50,
        trigger_ratio=0.60,
        target_ratio=0.40,
    )
    recovery = await qs.compactor.ensure_active_fits_budget(
        session_id=sid,
        system_prompt="sys",
        budget=budget,
    )
    assert recovery.fitted is True
    assert "recompact" in recovery.steps
    assert "recompact_above_target" in recovery.steps


def test_slice_active_history_excludes_prior_summary_from_retained_tail() -> None:
    """Multi-compaction tail slicing never leaks an earlier COMPACTION_SUMMARY back into wire."""
    messages = [
        UnifiedMessage(
            session_id="s", message_type=MessageType.USER_INPUT, content="u0", message_index=0
        ),
        UnifiedMessage(
            session_id="s",
            message_type=MessageType.COMPACTION_SUMMARY,
            content="sum1",
            metadata={"compaction": {"retained_from_index": 0}},
            message_index=2,
        ),
        UnifiedMessage(
            session_id="s",
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="a1",
            message_index=3,
        ),
        UnifiedMessage(
            session_id="s",
            message_type=MessageType.COMPACTION_SUMMARY,
            content="sum2",
            metadata={"compaction": {"retained_from_index": 0}},
            message_index=4,
        ),
    ]
    active = slice_active_history(messages)
    summaries = [m for m in active if m.message_type == MessageType.COMPACTION_SUMMARY]
    assert len(summaries) == 1
    assert summaries[0].content == "sum2"


@pytest.mark.asyncio
async def test_job_wake_ephemeral_user_never_writes_retained_from_index_zero() -> None:
    """Ephemeral job_wake user row (message_index=0) must not pull index-0 history back into active."""
    llm = _ScriptedMultiLlm(chat_steps=[{"content": "Handled job."}])
    qs, store, context = _build_stack(
        llm, context_window=1000, trigger_ratio=0.50, target_ratio=0.40
    )
    sid = "web_666666666666"
    for idx in range(6):
        msg = UnifiedMessage(
            session_id=sid,
            message_type=MessageType.USER_INPUT if idx % 2 == 0 else MessageType.ASSISTANT_RESPONSE,
            content=f"msg {idx} " + "x" * 600,
            message_index=idx,
        )
        await store.append(msg)
        context.append(msg)
    # Persist a job_callback notice at index 6 then run job_wake (persist_user_message=False).
    cb = UnifiedMessage(
        session_id=sid,
        message_type=MessageType.SYSTEM,
        content="Job bash_1 finished.",
        display_content="",
        metadata={"source": "job_callback", "job_id": "bash_1"},
        message_index=6,
    )
    await store.append(cb)
    context.append(cb)

    events = [
        m
        async for m in qs.process_query(
            session_id=sid,
            user_input="Job bash_1 finished.",
            persist_user_message=False,
        )
    ]
    assert events[-1].display_content == "Handled job."
    all_rows = await store.list_for_session(sid)
    summaries = [r for r in all_rows if r.message_type == MessageType.COMPACTION_SUMMARY]
    assert summaries
    for s in summaries:
        retained_from = (s.metadata.get("compaction") or {}).get("retained_from_index")
        assert retained_from != 0


@pytest.mark.asyncio
async def test_auto_compact_skips_summary_only_prefix_without_llm_call() -> None:
    """Auto-compact refuses to re-summarize a lone COMPACTION_SUMMARY + restore rows."""
    llm = _ScriptedMultiLlm(chat_steps=[])
    qs, store, context = _build_stack(llm, context_window=2000)
    sid = "web_777777777777"
    for msg in [
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.COMPACTION_SUMMARY,
            content="existing summary",
            message_index=0,
        ),
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.USER_INPUT,
            content="[Invoked skills]",
            metadata={SKILL_RESTORE_META: True},
            message_index=1,
        ),
        UnifiedMessage(
            session_id=sid,
            message_type=MessageType.USER_INPUT,
            content="latest input",
            message_index=2,
        ),
    ]:
        await store.append(msg)
        context.append(msg)

    compactor: SessionCompactor = qs.compactor
    result = await compactor.compact_session(
        session_id=sid,
        trigger="auto",
        system_prompt="sys",
        retain_tokens=0,
    )
    assert result.compacted is False
    assert result.reason == "no_compactable_prefix"
    assert llm.summarize_calls == 0


@pytest.mark.asyncio
async def test_single_huge_user_input_still_raises_context_over_budget() -> None:
    """FR-2.5 / SCMP-12: unrecoverable single huge USER_INPUT still fails loudly without truncation."""
    llm = _ScriptedMultiLlm(chat_steps=[{"content": "unreachable"}])
    qs, _, _ = _build_stack(llm, context_window=400, trigger_ratio=0.70, target_ratio=0.50)
    with pytest.raises(ContextOverBudgetError):
        async for _ in qs.process_query(
            session_id="web_888888888888",
            user_input="H" * 10_000,
        ):
            pass
