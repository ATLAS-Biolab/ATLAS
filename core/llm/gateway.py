"""OpenAI-compatible LLM gateway consolidated on ModelRouter, RetryPolicy, and TokenCounter."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from core.config.models import LlmFallbackConfig, LlmRetryConfig
from core.llm.errors import NoModelAvailableError
from core.llm.personal import ModelAccessError
from core.llm.retry import RetryPolicy
from core.llm.router import ModelRouter, ResolvedModel
from core.messages.protocol.images import estimate_wire_tokens
from core.monitoring import (
    get_logger,
    observe_llm_call_failure,
    observe_llm_fallback,
    observe_llm_tokens,
)
from core.providers.llm_clients.pool import LlmClientPool
from core.providers.tokens import count_text, count_tool_call_tokens
from core.usage import (
    NormalizedUsage,
    UsageMeterService,
    merge_usage_dicts,
    normalize_usage_counts,
)

logger = get_logger(__name__)

_FALLBACK_ERROR_CLASSES = frozenset({"transient", "rate_limited", "quota_exhausted"})


@dataclass(frozen=True)
class GatewayCompletionResult:
    """Non-streaming completion payload plus optional degradation provenance."""

    payload: dict[str, Any]
    degraded_from: str | None = None


@dataclass(frozen=True)
class GatewayStreamHandle:
    """Pre-validated streaming response handle plus optional degradation provenance."""

    chunks: AsyncIterator[dict[str, Any]]
    degraded_from: str | None = None


class LlmGatewayService:
    def __init__(
        self,
        *,
        pool: LlmClientPool,
        router: ModelRouter,
        default_model: str = ModelRouter.AUTO,
        usage_meter: UsageMeterService | None = None,
        retry_config: LlmRetryConfig | None = None,
        fallback_config: LlmFallbackConfig | None = None,
    ) -> None:
        self._pool = pool
        self._router = router
        self._default_model = (default_model or ModelRouter.AUTO).strip() or ModelRouter.AUTO
        self._usage_meter = usage_meter
        self._retry_config = retry_config or LlmRetryConfig()
        self._retry = RetryPolicy(self._retry_config)
        self._fallback_config = fallback_config or router.fallback_config

    async def list_models(self, user_id: str) -> list[dict[str, Any]]:
        return [
            {
                "id": item.selection_id,
                "object": "model",
                "owned_by": item.provider_id,
            }
            for item in await self._pool.available_models(user_id)
        ]

    async def chat_completions(self, *, user, body: dict[str, Any]) -> GatewayCompletionResult:
        if body.get("stream"):
            raise ValueError("use open_chat_stream for streaming requests")
        resolved, messages, tools, caller_max_tokens = await self._prepare_request(
            user=user, body=body
        )
        current, result = await self._complete_resilient(
            resolved=resolved,
            messages=messages,
            tools=tools,
            caller_max_tokens=caller_max_tokens,
        )
        content = str(result.get("content") or "")
        reasoning = str(result.get("reasoning_content") or "")
        tool_calls = _normalize_openai_tool_calls(result.get("tool_calls"), include_index=False)
        usage = await self._record_usage(
            user=user,
            resolved=current,
            messages=messages,
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            usage_data=result.get("usage"),
        )
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if reasoning:
            message["reasoning_content"] = reasoning
        if tool_calls:
            message["tool_calls"] = tool_calls
        degraded_from = _degraded_from(resolved, current)
        payload = {
            "id": f"chatcmpl-{uuid4().hex[:12]}",
            "object": "chat.completion",
            "model": current.selection_id,
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": result.get("finish_reason") or "stop",
                }
            ],
            "usage": usage,
        }
        return GatewayCompletionResult(payload=payload, degraded_from=degraded_from)

    async def open_chat_stream(self, *, user, body: dict[str, Any]) -> GatewayStreamHandle:
        """Validate/authorize eagerly, then return an SSE chunk handle."""
        resolved, messages, tools, caller_max_tokens = await self._prepare_request(
            user=user, body=body
        )
        stream_options = body.get("stream_options")
        include_usage = isinstance(stream_options, dict) and bool(
            stream_options.get("include_usage")
        )
        chunks = self._stream_chunks(
            user=user,
            resolved=resolved,
            messages=messages,
            tools=tools,
            caller_max_tokens=caller_max_tokens,
            include_usage=include_usage,
        )
        return GatewayStreamHandle(chunks=chunks, degraded_from=resolved.degraded_from)

    async def _prepare_request(
        self, *, user, body: dict[str, Any]
    ) -> tuple[ResolvedModel, list[dict[str, Any]], list[dict[str, Any]] | None, int | None]:
        messages = _validate_messages(body.get("messages"))
        tools = body.get("tools")
        raw_model = body.get("model")
        selection = str(raw_model).strip() if raw_model is not None else ""
        if not selection:
            selection = self._default_model
        resolved = await self._router.resolve_direct(
            selection,
            user_id=user.id,
            pool=self._pool,
            messages=messages,
            tools=tools,
        )
        caller_cap = _parse_positive_int(
            body.get("max_completion_tokens")
            if body.get("max_completion_tokens") is not None
            else body.get("max_tokens")
        )
        return resolved, messages, tools, caller_cap

    def _build_request_kwargs(
        self, resolved: ResolvedModel, *, caller_max_tokens: int | None
    ) -> dict[str, Any]:
        kwargs = resolved.request_kwargs()
        if caller_max_tokens is not None:
            catalog_cap = kwargs.get("max_output_tokens")
            kwargs["max_output_tokens"] = (
                min(catalog_cap, caller_max_tokens)
                if isinstance(catalog_cap, int) and catalog_cap > 0
                else caller_max_tokens
            )
        return kwargs

    async def _complete_resilient(
        self,
        *,
        resolved: ResolvedModel,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        caller_max_tokens: int | None,
    ) -> tuple[ResolvedModel, dict[str, Any]]:
        current = resolved
        attempt = 0
        switches = 0
        started = time.monotonic()
        tried_models: set[str] = {current.model_id}
        attempted: list[tuple[str, str]] = []
        while True:
            client = self._pool.for_model(current)
            request_kwargs = self._build_request_kwargs(
                current, caller_max_tokens=caller_max_tokens
            )
            try:
                result = await client.complete(
                    model=current.api_model(),
                    messages=messages,
                    tools=tools,
                    **request_kwargs,
                )
            except ModelAccessError:
                raise
            except Exception as exc:
                next_model, delay = self._handle_attempt_error(
                    current=current,
                    exc=exc,
                    attempt=attempt,
                    started=started,
                    has_output=False,
                    messages=messages,
                    tools=tools,
                    switches=switches,
                    tried_models=tried_models,
                    attempted=attempted,
                )
                if delay is not None:
                    await asyncio.sleep(delay)
                    attempt += 1
                    continue
                assert next_model is not None
                current = next_model
                switches += 1
                attempt = 0
                started = time.monotonic()
                continue
            self._router.record_success(current)
            return current, result

    async def _stream_chunks(
        self,
        *,
        user,
        resolved: ResolvedModel,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        caller_max_tokens: int | None,
        include_usage: bool,
    ) -> AsyncIterator[dict[str, Any]]:
        completion_id = f"chatcmpl-{uuid4().hex[:12]}"
        created = int(time.time())
        current = resolved
        attempt = 0
        switches = 0
        started = time.monotonic()
        tried_models: set[str] = {current.model_id}
        attempted: list[tuple[str, str]] = []

        state = _StreamAttemptState()
        has_output = False
        completed_ok = False
        usage_recorded = False

        try:
            while True:
                client = self._pool.for_model(current)
                request_kwargs = self._build_request_kwargs(
                    current, caller_max_tokens=caller_max_tokens
                )
                state = _StreamAttemptState()
                try:
                    async with contextlib.aclosing(
                        client.stream(
                            model=current.api_model(),
                            messages=messages,
                            tools=tools,
                            **request_kwargs,
                        )
                    ) as payloads:
                        async for payload in payloads:
                            delta = state.absorb(payload)
                            if delta:
                                has_output = True
                                yield _stream_chunk(
                                    completion_id,
                                    created,
                                    current.selection_id,
                                    delta=delta,
                                    finish_reason=None,
                                )
                except ModelAccessError:
                    raise
                except Exception as exc:
                    next_model, delay = self._handle_attempt_error(
                        current=current,
                        exc=exc,
                        attempt=attempt,
                        started=started,
                        has_output=has_output,
                        messages=messages,
                        tools=tools,
                        switches=switches,
                        tried_models=tried_models,
                        attempted=attempted,
                    )
                    # Record non-missing usage from a failed attempt before retrying/falling back.
                    prev_usage = state.last_usage
                    state.last_usage = None
                    if _has_countable_usage(prev_usage):
                        await self._record_usage(
                            user=user,
                            resolved=current,
                            messages=messages,
                            content="".join(state.content_parts),
                            reasoning="".join(state.reasoning_parts),
                            tool_calls=state.tool_calls,
                            usage_data=prev_usage,
                        )
                    if delay is not None:
                        await asyncio.sleep(delay)
                        attempt += 1
                        continue
                    assert next_model is not None
                    current = next_model
                    switches += 1
                    attempt = 0
                    started = time.monotonic()
                    continue

                self._router.record_success(current)
                completed_ok = True
                yield _stream_chunk(
                    completion_id,
                    created,
                    current.selection_id,
                    delta={},
                    finish_reason=state.finish_reason or "stop",
                )
                usage_recorded = True
                usage = await self._record_usage(
                    user=user,
                    resolved=current,
                    messages=messages,
                    content="".join(state.content_parts),
                    reasoning="".join(state.reasoning_parts),
                    tool_calls=state.tool_calls,
                    usage_data=state.last_usage,
                )
                if include_usage:
                    yield {
                        "id": completion_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": current.selection_id,
                        "choices": [],
                        "usage": usage,
                    }
                break
        finally:
            if not usage_recorded and (
                has_output or completed_ok or _has_countable_usage(state.last_usage)
            ):
                usage_recorded = True
                try:
                    await self._record_usage(
                        user=user,
                        resolved=current,
                        messages=messages,
                        content="".join(state.content_parts),
                        reasoning="".join(state.reasoning_parts),
                        tool_calls=state.tool_calls,
                        usage_data=state.last_usage,
                    )
                except Exception:
                    logger.warning("gateway stream disconnect usage record failed", exc_info=True)

    def _handle_attempt_error(
        self,
        *,
        current: ResolvedModel,
        exc: Exception,
        attempt: int,
        started: float,
        has_output: bool,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        switches: int,
        tried_models: set[str],
        attempted: list[tuple[str, str]],
    ) -> tuple[ResolvedModel | None, float | None]:
        """Unified L1 retry / L2 circuit / L3 fallback error handler for complete & stream."""
        decision = self._retry.decide(
            attempt=attempt,
            exc=exc,
            elapsed_ms=(time.monotonic() - started) * 1000.0,
            has_output=has_output,
        )
        observe_llm_call_failure(
            provider=current.provider_id,
            model=current.model_id,
            error_class=decision.error_class,
            status=getattr(exc, "status_code", None),
            outcome="retried" if decision.retry else "gave_up",
        )
        if decision.retry:
            return None, decision.delay_seconds
        self._router.record_failure(current, error_class=decision.error_class)
        attempted.append((current.model_id, decision.reason))
        candidate = (
            None
            if has_output
            else self._next_fallback(
                messages=messages,
                tools=tools,
                failed=current,
                error_class=decision.error_class,
                switches=switches,
                tried_models=tried_models,
            )
        )
        if candidate is None:
            if len(attempted) > 1:
                raise NoModelAvailableError(
                    "all fallback candidates failed: "
                    + "; ".join(f"{model}({reason})" for model, reason in attempted),
                    attempted=tuple(attempted),
                ) from exc
            raise exc
        tried_models.add(candidate.model_id)
        observe_llm_fallback(
            from_model=current.model_id,
            to_model=candidate.model_id,
            error_class=decision.error_class,
        )
        return candidate, None

    def _next_fallback(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        failed: ResolvedModel,
        error_class: str,
        switches: int,
        tried_models: set[str],
    ) -> ResolvedModel | None:
        if error_class not in _FALLBACK_ERROR_CLASSES:
            return None
        if switches >= self._fallback_config.max_switches:
            return None
        return self._router.resolve_direct_fallback(
            messages=messages,
            tools=tools,
            failed=failed,
            error_class=error_class,
            credentialed_providers=self._pool.credentialed_providers(),
            excluded=frozenset(tried_models),
        )

    async def _record_usage(
        self,
        *,
        user,
        resolved: ResolvedModel,
        messages: list[dict[str, Any]],
        content: str,
        reasoning: str,
        tool_calls: list[dict[str, Any]] | None,
        usage_data: Any,
    ) -> dict[str, int]:
        model_id = resolved.model_id
        resolved_usage = _resolve_usage_counts(
            usage_data,
            messages=messages,
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
        )
        if not resolved.is_scripted_fallback:
            observe_llm_tokens(model=model_id, kind="prompt", amount=resolved_usage.prompt_tokens)
            observe_llm_tokens(
                model=model_id, kind="completion", amount=resolved_usage.completion_tokens
            )

            if self._usage_meter is not None:
                await self._usage_meter.record_shielded(
                    username=user.username,
                    model=model_id,
                    prompt_tokens=resolved_usage.prompt_tokens,
                    completion_tokens=resolved_usage.completion_tokens,
                    total_tokens=resolved_usage.total_tokens,
                    cached_tokens=resolved_usage.cached_tokens,
                    credential_source=resolved.credential_source,
                    usage_source=resolved_usage.usage_source,
                )

        return {
            "prompt_tokens": resolved_usage.prompt_tokens,
            "completion_tokens": resolved_usage.completion_tokens,
            "total_tokens": resolved_usage.total_tokens,
        }


class _StreamAttemptState:
    """Mutable accumulator for one streaming attempt; discarded on retry/fallback."""

    def __init__(self) -> None:
        self.content_parts: list[str] = []
        self.reasoning_parts: list[str] = []
        self.tool_calls: list[dict[str, Any]] | None = None
        self.last_usage: dict[str, Any] | None = None
        self.finish_reason: str | None = None
        self._sent_role = False
        self._emitted_tool_calls = False

    def absorb(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {}
        self.last_usage = merge_usage_dicts(self.last_usage, payload.get("usage"))
        if payload.get("finish_reason"):
            self.finish_reason = str(payload["finish_reason"])
        delta: dict[str, Any] = {}
        reasoning = payload.get("delta_reasoning") or payload.get("reasoning_content")
        if reasoning:
            reasoning_str = str(reasoning)
            self.reasoning_parts.append(reasoning_str)
            delta["reasoning_content"] = reasoning_str
        text = payload.get("delta_content")
        if not text and payload.get("content") and not self.content_parts:
            text = payload["content"]
        if text:
            text_str = str(text)
            self.content_parts.append(text_str)
            delta["content"] = text_str
        raw_calls = payload.get("tool_calls")
        if raw_calls:
            normalized = _normalize_openai_tool_calls(raw_calls, include_index=True)
            if normalized:
                self.tool_calls = _normalize_openai_tool_calls(raw_calls, include_index=False)
                if not self._emitted_tool_calls:
                    self._emitted_tool_calls = True
                    delta["tool_calls"] = normalized
        if delta and not self._sent_role:
            self._sent_role = True
            delta = {"role": "assistant", **delta}
        return delta


def _validate_messages(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("messages required")
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"messages[{idx}] must be an object")
        role = item.get("role")
        if not isinstance(role, str) or not role.strip():
            raise ValueError(f"messages[{idx}].role is required")
    return raw


def _parse_positive_int(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ValueError("max_tokens must be a positive integer")
    return raw


def _degraded_from(initial: ResolvedModel, final: ResolvedModel) -> str | None:
    if initial.degraded_from:
        return initial.degraded_from
    if final.model_id != initial.model_id:
        return initial.model_id
    return None


def _normalize_openai_tool_calls(
    raw_calls: Any, *, include_index: bool
) -> list[dict[str, Any]] | None:
    """Ensure every OpenAI tool_call has JSON-stringified arguments (and index for SSE)."""
    if not isinstance(raw_calls, list) or not raw_calls:
        return None
    normalized: list[dict[str, Any]] = []
    for idx, call in enumerate(raw_calls):
        if not isinstance(call, dict):
            continue
        fn = call.get("function")
        if not isinstance(fn, dict):
            continue
        args = fn.get("arguments")
        if isinstance(args, str):
            args_str = args
        elif args is None:
            args_str = "{}"
        else:
            args_str = json.dumps(args, ensure_ascii=False)
        entry: dict[str, Any] = {
            "id": str(call.get("id") or f"call_{idx}"),
            "type": str(call.get("type") or "function"),
            "function": {
                "name": str(fn.get("name") or ""),
                "arguments": args_str,
            },
        }
        if include_index:
            entry["index"] = idx
        normalized.append(entry)
    return normalized or None


def _stream_chunk(
    completion_id: str,
    created: int,
    model: str,
    *,
    delta: dict[str, Any],
    finish_reason: str | None,
) -> dict[str, Any]:
    return {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [
            {
                "index": 0,
                "delta": delta,
                "finish_reason": finish_reason,
            }
        ],
    }


def _has_countable_usage(usage_data: Any) -> bool:
    return (
        isinstance(usage_data, dict)
        and normalize_usage_counts(usage_data).usage_source != "missing"
    )


def _resolve_usage_counts(
    usage_data: Any,
    *,
    messages: list[dict[str, Any]],
    content: str,
    reasoning: str,
    tool_calls: list[dict[str, Any]] | None,
) -> NormalizedUsage:
    normalized = normalize_usage_counts(usage_data if isinstance(usage_data, dict) else None)
    if normalized.usage_source in ("provider", "partial"):
        return normalized
    prompt_tokens, completion_tokens, total_tokens = _estimate_canonical_usage(
        messages, content, reasoning, tool_calls
    )
    return NormalizedUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cached_tokens=0,
        usage_source="estimated",
    )


def _estimate_canonical_usage(
    messages: list[dict[str, Any]],
    completion: str,
    reasoning: str,
    tool_calls: list[dict[str, Any]] | None,
) -> tuple[int, int, int]:
    """Fallback token estimate using the process-wide CJK-aware TokenCounter."""
    prompt_tokens = max(1, estimate_wire_tokens(messages))
    completion_tokens = count_text(completion) if completion else 0
    if reasoning:
        completion_tokens += count_text(reasoning)
    if tool_calls:
        completion_tokens += sum(count_tool_call_tokens(tc) for tc in tool_calls)
    return prompt_tokens, completion_tokens, prompt_tokens + completion_tokens
