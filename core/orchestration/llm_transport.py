"""Shared low-level resilient LLM invocation and usage recording for orchestration.

Reused by both :class:`core.orchestration.llm_caller.LlmCaller` (interactive turns)
and :class:`core.orchestration.compactor.SessionCompactor` (semantic compaction) so
auxiliary LLM calls inherit L1 retry, L2 circuit-breaker updates, L3 model fallback,
``prompt_cache_key``, in-turn thinking/responses replay blocks, and ``usage_meter``
recording without coupling to UI streaming callbacks or turn-state mutations.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from core.config.models import LlmFallbackConfig, LlmRetryConfig
from core.llm.errors import LlmApiError, NoModelAvailableError
from core.llm.personal import ModelAccessError
from core.llm.retry import RetryPolicy
from core.llm.router import ResolvedModel
from core.monitoring import get_logger, observe_llm_call_failure, observe_llm_fallback
from core.usage import merge_usage_dicts, normalize_usage_counts

if TYPE_CHECKING:
    from core.orchestration.context_assembler import BuiltContext
    from core.orchestration.query_context import QueryContext
    from core.usage import UsageMeterService

logger = get_logger(__name__)

# 只有"这个模型现在不好用"才值得换模。
FALLBACK_ERROR_CLASSES = frozenset({"transient", "rate_limited", "quota_exhausted"})
_BARE_THINKING_TAGS_RE = re.compile(r"</?(?:thought|think)>", re.IGNORECASE)


class _CompletionState(Protocol):
    @property
    def content(self) -> str: ...

    @property
    def reasoning(self) -> str: ...

    tool_calls: list[dict[str, Any]] | None
    finish_reason: str
    usage: dict[str, int] | None


def visible_content(text: str) -> str:
    """Visible text after stripping stray bare thinking-tag delimiters."""
    return _BARE_THINKING_TAGS_RE.sub("", text).strip()


def apply_output_cap(
    state: _CompletionState,
    resolved: ResolvedModel,
    *,
    max_output_cap: int = 0,
) -> None:
    """If usage filled the output cap with no visible act, treat as ``length``.

    DeepSeek thinking can consume every completion token and still send
    ``finish_reason=stop``. TruncationRepair only runs on ``length``.
    """
    if visible_content(state.content) or state.tool_calls:
        return
    if state.finish_reason in {"length", "content_filter"}:
        return
    completion = int((state.usage or {}).get("completion_tokens") or 0)
    caps = [n for n in (resolved.max_output_tokens, max_output_cap) if n > 0]
    cap = min(caps) if caps else 0
    if cap > 0 and completion >= cap - 1:
        state.finish_reason = "length"


def content_filter_stop_error(
    state: _CompletionState,
    *,
    allow_partial_text: bool = True,
) -> LlmApiError | None:
    """Stop caused by an upstream safety/content filter.

    Interactive chat may preserve partial visible text (``allow_partial_text=True``),
    whereas destructive checkpoints like semantic compaction must reject any
    ``content_filter`` stop even when the gateway returned refusal prose.
    """
    if state.finish_reason != "content_filter":
        return None
    if allow_partial_text and (visible_content(state.content) or state.tool_calls):
        return None
    return LlmApiError(
        "model response was blocked by content filter",
        error_class="permanent",
    )


def empty_stop_error(state: _CompletionState) -> LlmApiError | None:
    """A non-length stop with no visible text, tools, or reasoning is a provider glitch."""
    if visible_content(state.content) or state.tool_calls or state.reasoning.strip():
        return None
    if state.finish_reason in {"length", "content_filter"}:
        return None
    return LlmApiError(
        "model returned a completed response with no content",
        error_class="transient",
    )


def is_reasoning_only_stop(state: _CompletionState) -> bool:
    """Thinking-only stop with no visible content or tool calls (below output cap)."""
    return (
        not visible_content(state.content)
        and not state.tool_calls
        and bool(state.reasoning.strip())
        and state.finish_reason not in {"length", "content_filter"}
    )


@dataclass(frozen=True)
class AuxiliaryLlmResult:
    """Normalized outcome of one resilient non-interactive LLM invocation."""

    content: str
    called_tools: bool
    resolved_model: ResolvedModel
    usage: dict[str, int] | None = None
    finish_reason: str = "stop"
    tried_models: frozenset[str] = frozenset()
    switches_used: int = 0


@dataclass
class _AuxiliaryStreamState:
    content_parts: list[str] = field(default_factory=list)
    reasoning_parts: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] | None = None
    finish_reason: str = "stop"
    usage: dict[str, int] | None = None
    saw_delta: bool = False

    @property
    def content(self) -> str:
        return "".join(self.content_parts)

    @property
    def reasoning(self) -> str:
        return "".join(self.reasoning_parts)

    @property
    def called_tools(self) -> bool:
        return bool(self.tool_calls)


def record_llm_usage(
    usage_meter: UsageMeterService | None,
    *,
    username: str,
    model: str,
    usage: dict[str, Any] | None,
    session_id: str,
    project_id: str | None,
    credential_source: str,
) -> None:
    """Schedule tracked async usage recording; failures are logged and never propagate.

    Records every actual LLM request (including missing-usage responses as
    ``usage_source="missing"`` with ``calls=1``).
    """
    if usage_meter is None:
        return
    if not username:
        logger.warning("llm.usage_dropped_missing_username", model=model)
        return
    normalized = normalize_usage_counts(usage)
    usage_meter.record_background(
        username=username,
        model=model,
        prompt_tokens=normalized.prompt_tokens,
        completion_tokens=normalized.completion_tokens,
        total_tokens=normalized.total_tokens,
        cached_tokens=normalized.cached_tokens,
        session_id=session_id,
        project_id=project_id or "",
        credential_source=credential_source,
        usage_source=normalized.usage_source,
    )


def _resolve_client(pool: Any, resolved: ResolvedModel, *, personal: bool) -> Any:
    for_model = getattr(pool, "for_model", None)
    if callable(for_model):
        return for_model(resolved)
    if personal:
        raise RuntimeError("personal_model_pool_missing_for_model")
    return pool.get(resolved.provider_id)


def _is_scripted_fallback(resolved: ResolvedModel) -> bool:
    return resolved.is_scripted_fallback or "scripted" in resolved.route_reason


def _build_auxiliary_request_kwargs(
    resolved: ResolvedModel,
    *,
    session_id: str,
    max_output_cap: int = 0,
    static_system_prefix: str = "",
    anthropic_turn_blocks: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    responses_turn_items: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    disable_thinking: bool = False,
) -> dict[str, Any]:
    kwargs = dict(resolved.request_kwargs())
    if disable_thinking:
        if "thinking" in kwargs:
            kwargs["thinking"] = "disabled"
        kwargs.pop("reasoning_effort", None)
    caps = [n for n in (resolved.max_output_tokens, max_output_cap) if n > 0]
    if caps:
        kwargs["max_output_tokens"] = min(caps)
        if resolved.output_token_param == "max_completion_tokens":
            kwargs.setdefault("output_token_param", "max_completion_tokens")
    if session_id:
        kwargs["prompt_cache_key"] = session_id
    if static_system_prefix:
        kwargs["static_system_prefix"] = static_system_prefix
    if not disable_thinking:
        if anthropic_turn_blocks and (blocks := anthropic_turn_blocks.get(resolved.selection_id)):
            kwargs["anthropic_turn_blocks"] = blocks
        if responses_turn_items and (items := responses_turn_items.get(resolved.selection_id)):
            kwargs["responses_turn_items"] = items
    return kwargs


async def _collect_stream_or_complete(
    client: Any,
    *,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    state: _AuxiliaryStreamState | None = None,
    **kwargs: Any,
) -> _AuxiliaryStreamState:
    """Collect text, reasoning, finish_reason, and usage over stream or complete."""
    if state is None:
        state = _AuxiliaryStreamState()
    stream_fn = getattr(client, "stream", None)
    if not callable(stream_fn):
        response = await client.complete(
            model=model,
            messages=messages,
            tools=tools,
            **kwargs,
        )
        content = response.get("content")
        if content:
            state.content_parts.append(str(content))
        reasoning = response.get("reasoning_content") or response.get("delta_reasoning")
        if reasoning:
            state.reasoning_parts.append(str(reasoning))
        if response.get("tool_calls"):
            state.tool_calls = list(response["tool_calls"])
        if response.get("finish_reason"):
            state.finish_reason = str(response["finish_reason"])
        if isinstance(response.get("usage"), dict):
            state.usage = response["usage"]
        return state

    async with contextlib.aclosing(
        stream_fn(
            model=model,
            messages=messages,
            tools=tools,
            **kwargs,
        )
    ) as payloads:
        async for payload in payloads:
            if not isinstance(payload, dict):
                continue
            state.usage = merge_usage_dicts(state.usage, payload.get("usage"))
            if payload.get("tool_calls"):
                state.tool_calls = list(payload["tool_calls"])
            if payload.get("finish_reason"):
                state.finish_reason = str(payload["finish_reason"])
            reasoning = payload.get("delta_reasoning") or payload.get("reasoning_content")
            if reasoning:
                state.reasoning_parts.append(str(reasoning))
            delta = payload.get("delta_content")
            if delta:
                state.saw_delta = True
                state.content_parts.append(str(delta))
                continue
            if payload.get("content") and not state.saw_delta:
                state.content_parts.append(str(payload["content"]))
    return state


async def _select_prepared_fallback(
    *,
    pool: Any,
    router: Any,
    ctx: QueryContext,
    built: BuiltContext,
    current: ResolvedModel,
    error_class: str,
    fb_cfg: LlmFallbackConfig,
    retry_policy: RetryPolicy,
    switches: int,
    tried_models: set[str],
    attempted: list[tuple[str, str]],
    prepare_payload: Callable[
        [ResolvedModel], Awaitable[tuple[list[dict[str, Any]], list[dict[str, Any]] | None]]
    ],
    personal: bool,
    reject_scripted: bool,
) -> tuple[ResolvedModel, Any, list[dict[str, Any]], list[dict[str, Any]] | None] | None:
    """Resolve and prepare the next fallback candidate, skipping broken candidates."""
    resolve_fallback = getattr(router, "resolve_fallback", None)
    record_failure = getattr(router, "record_failure", None)
    if (
        not fb_cfg.enabled
        or not callable(resolve_fallback)
        or error_class not in FALLBACK_ERROR_CLASSES
        or switches >= fb_cfg.max_switches
    ):
        return None
    while switches < fb_cfg.max_switches:
        candidate = resolve_fallback(
            ctx,
            built,
            failed=current,
            error_class=error_class,
            credentialed_providers=pool.credentialed_providers(),
            excluded=frozenset(tried_models),
        )
        if candidate is None or candidate.model_id in tried_models:
            return None
        if reject_scripted and _is_scripted_fallback(candidate):
            return None
        if personal and candidate.personal_access is None:
            return None
        tried_models.add(candidate.model_id)
        try:
            cand_client = _resolve_client(pool, candidate, personal=personal)
            cand_messages, cand_wire_tools = await prepare_payload(candidate)
        except ModelAccessError:
            raise
        except Exception as setup_exc:
            setup_decision = retry_policy.decide(
                attempt=0, exc=setup_exc, elapsed_ms=0.0, has_output=False
            )
            if callable(record_failure):
                record_failure(candidate, error_class=setup_decision.error_class)
            attempted.append((candidate.model_id, f"prepare_failed:{setup_decision.reason}"))
            logger.warning(
                "llm.auxiliary_fallback_prepare_failed",
                from_model=current.model_id,
                to_model=candidate.model_id,
                error=str(setup_exc),
                session_id=ctx.session_id,
            )
            continue
        return candidate, cand_client, cand_messages, cand_wire_tools
    return None


async def invoke_auxiliary_llm(
    *,
    pool: Any,
    router: Any,
    ctx: QueryContext,
    built: BuiltContext,
    resolved: ResolvedModel,
    prepare_payload: Callable[
        [ResolvedModel], Awaitable[tuple[list[dict[str, Any]], list[dict[str, Any]] | None]]
    ],
    retry_config: LlmRetryConfig | None = None,
    fallback_config: LlmFallbackConfig | None = None,
    usage_meter: UsageMeterService | None = None,
    username: str = "",
    project_id: str | None = None,
    personal: bool = False,
    max_output_cap: int = 0,
    static_system_prefix: str = "",
    anthropic_turn_blocks: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    responses_turn_items: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    reject_scripted: bool = True,
    allow_partial_content_filter: bool = False,
    disable_thinking: bool = False,
    excluded_models: frozenset[str] = frozenset(),
    initial_switches: int = 0,
) -> AuxiliaryLlmResult:
    """Run a resilient non-interactive LLM call (L1 retry, L2 breaker, L3 fallback, usage)."""
    retry_policy = RetryPolicy(retry_config or LlmRetryConfig())
    fb_cfg = fallback_config or LlmFallbackConfig()
    record_failure = getattr(router, "record_failure", None)
    record_success = getattr(router, "record_success", None)

    current = resolved
    messages, wire_tools = await prepare_payload(current)
    client = _resolve_client(pool, current, personal=personal)

    attempt = 0
    reasoning_stop_retried = False
    switches = max(0, initial_switches)
    started = time.monotonic()
    attempted: list[tuple[str, str]] = []
    tried_models: set[str] = set(excluded_models) | {current.model_id}

    while True:
        state = _AuxiliaryStreamState()
        attempt_recorded = False

        def _record_once(
            target_state: _AuxiliaryStreamState = state,
            target_model: ResolvedModel = current,
        ) -> None:
            nonlocal attempt_recorded
            if attempt_recorded:
                return
            attempt_recorded = True
            if target_model.is_scripted_fallback:
                return
            record_llm_usage(
                usage_meter,
                username=username,
                model=target_model.model_id,
                usage=target_state.usage,
                session_id=ctx.session_id,
                project_id=project_id,
                credential_source=target_model.credential_source,
            )

        def _has_partial_activity(target_state: _AuxiliaryStreamState = state) -> bool:
            return bool(
                target_state.content_parts
                or target_state.reasoning_parts
                or target_state.tool_calls
                or target_state.usage is not None
            )

        try:
            request_kwargs = _build_auxiliary_request_kwargs(
                current,
                session_id=ctx.session_id,
                max_output_cap=max_output_cap,
                static_system_prefix=static_system_prefix,
                anthropic_turn_blocks=anthropic_turn_blocks,
                responses_turn_items=responses_turn_items,
                disable_thinking=disable_thinking,
            )
            await _collect_stream_or_complete(
                client,
                model=current.api_model(),
                messages=messages,
                tools=wire_tools,
                state=state,
                tool_calling_mode=current.tool_calling_mode,
                **request_kwargs,
            )
            apply_output_cap(state, current, max_output_cap=max_output_cap)
            filtered = content_filter_stop_error(
                state,
                allow_partial_text=allow_partial_content_filter,
            )
            if filtered is not None:
                _record_once()
                raise filtered
            empty = empty_stop_error(state)
            if empty is not None:
                _record_once()
                raise empty
            if is_reasoning_only_stop(state):
                _record_once()
                if not reasoning_stop_retried:
                    reasoning_stop_retried = True
                    logger.warning(
                        "llm.auxiliary_reasoning_only_stop_retry",
                        model=current.model_id,
                        session_id=ctx.session_id,
                        completion_tokens=int((state.usage or {}).get("completion_tokens") or 0),
                    )
                    continue
                raise LlmApiError(
                    "model returned reasoning only with no response content or tool calls",
                    error_class="transient",
                )
        except ModelAccessError:
            raise
        except Exception as exc:
            if not attempt_recorded and _has_partial_activity():
                _record_once()
            decision = retry_policy.decide(
                attempt=attempt,
                exc=exc,
                elapsed_ms=(time.monotonic() - started) * 1000.0,
                has_output=False,
            )
            observe_llm_call_failure(
                provider=current.provider_id,
                model=current.model_id,
                error_class=decision.error_class,
                status=getattr(exc, "status_code", None),
                outcome="retried" if decision.retry else "gave_up",
            )
            if decision.retry:
                logger.warning(
                    "llm.auxiliary_call_failed",
                    outcome="retried",
                    provider=current.provider_id,
                    model=current.model_id,
                    attempt=attempt + 1,
                    delay_seconds=round(decision.delay_seconds, 3),
                    error_class=decision.error_class,
                    session_id=ctx.session_id,
                )
                await asyncio.sleep(decision.delay_seconds)
                attempt += 1
                continue

            if callable(record_failure):
                record_failure(current, error_class=decision.error_class)
            attempted.append((current.model_id, decision.reason))
            selected = await _select_prepared_fallback(
                pool=pool,
                router=router,
                ctx=ctx,
                built=built,
                current=current,
                error_class=decision.error_class,
                fb_cfg=fb_cfg,
                retry_policy=retry_policy,
                switches=switches,
                tried_models=tried_models,
                attempted=attempted,
                prepare_payload=prepare_payload,
                personal=personal,
                reject_scripted=reject_scripted,
            )
            if selected is None:
                if len(attempted) > 1:
                    raise NoModelAvailableError(
                        "all fallback candidates failed: "
                        + "; ".join(f"{model}({reason})" for model, reason in attempted),
                        attempted=tuple(attempted),
                    ) from exc
                raise

            previous = current
            current, client, messages, wire_tools = selected
            switches += 1
            attempt = 0
            reasoning_stop_retried = False
            started = time.monotonic()
            observe_llm_fallback(
                from_model=previous.model_id,
                to_model=current.model_id,
                error_class=decision.error_class,
            )
            logger.warning(
                "llm.auxiliary_fallback",
                from_model=previous.model_id,
                to_model=current.model_id,
                error_class=decision.error_class,
                session_id=ctx.session_id,
            )
            continue
        except BaseException:
            if not attempt_recorded and _has_partial_activity():
                _record_once()
            raise

        if callable(record_success):
            record_success(current)
        _record_once()
        break

    return AuxiliaryLlmResult(
        content=visible_content(state.content),
        called_tools=state.called_tools,
        resolved_model=current,
        usage=state.usage,
        finish_reason=state.finish_reason,
        tried_models=frozenset(tried_models),
        switches_used=switches,
    )
