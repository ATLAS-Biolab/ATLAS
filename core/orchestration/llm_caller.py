"""LLM caller using injected LlmClient port and model routing."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from core.config.models import OrchestrationConfig
from core.llm.catalog import ModelCatalog
from core.llm.errors import (
    LlmApiError,
    ModelInputModalityUnsupportedError,
    NoModelAvailableError,
)
from core.llm.retry import RetryDecision, RetryPolicy
from core.llm.router import ModelRouter, ResolvedModel
from core.media.normalize import VisionImageCache
from core.messages.compression.usage_anchor import (
    build_usage_anchor,
    fixed_prompt_fingerprint,
    has_thinking_blocks,
    is_plausible_prompt_tokens,
)
from core.messages.context import MessageContext
from core.messages.parsed import RawResponse
from core.messages.protocol.images import (
    collect_image_keys,
    historical_image_text,
    replace_image_refs,
    wire_has_images,
)
from core.monitoring import get_logger, observe_llm_call_failure, observe_llm_fallback
from core.orchestration.context_assembler import BuiltContext
from core.orchestration.llm_transport import (
    FALLBACK_ERROR_CLASSES,
    apply_output_cap,
    content_filter_stop_error,
    empty_stop_error,
    is_reasoning_only_stop,
    record_llm_usage,
)
from core.orchestration.prompts import apply_vision_capability_note
from core.orchestration.query_context import QueryContext
from core.orchestration.request_images import prepare_outbound_messages, workspace_scope_from
from core.orchestration.stream_events import (
    StreamRoundComplete,
    StreamTextChunk,
    StreamToolStarted,
)
from core.orchestration.vision_analyzer import analysis_pointer_for, analyzed_image_refs
from core.providers.llm_clients.pool import LlmClientPool
from core.usage import merge_usage_dicts
from core.usage.normalization import normalize_usage_counts

if TYPE_CHECKING:
    from core.usage import UsageMeterService

logger = get_logger(__name__)

# 只有"这个模型现在不好用"才值得换模。
_FALLBACK_ERROR_CLASSES = FALLBACK_ERROR_CLASSES


@dataclass(frozen=True)
class _PreparedOutbound:
    messages: list[dict[str, Any]]
    wire_images_altered: bool = False


@dataclass
class _RoundState:
    """单次尝试的流式累积状态；重试时整体丢弃重建。"""

    content_parts: list[str] = field(default_factory=list)
    reasoning_parts: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] | None = None
    anthropic_content: list[dict[str, Any]] | None = field(default=None, repr=False)
    responses_output_items: list[dict[str, Any]] | None = field(default=None, repr=False)
    has_thinking: bool = False
    finish_reason: str = "stop"
    saw_stream_delta: bool = False
    streamed_to_callback: bool = False
    text_stream_closed: bool = False
    reasoning_closed: bool = False
    usage: dict[str, int] | None = None
    announced_tools: set[str] = field(default_factory=set)
    pending_tool_names: list[str] = field(default_factory=list)

    @property
    def content(self) -> str:
        return "".join(self.content_parts)

    @property
    def reasoning(self) -> str:
        return "".join(self.reasoning_parts)

    @property
    def has_output(self) -> bool:
        """已产生可见输出后不得透明重试：会让前端出现重复文本并重复消耗上游 Token。"""
        return self.streamed_to_callback or bool(self.content_parts) or bool(self.reasoning_parts)

    def absorb(self, payload: dict[str, Any]) -> str | None:
        """吸收一个 provider chunk，返回需要下发的文本（无则 None）。"""
        if payload.get("tool_calls") is not None:
            self.tool_calls = payload.get("tool_calls")
        delta_tool_names = payload.get("delta_tool_names")
        if isinstance(delta_tool_names, list):
            for raw_name in delta_tool_names:
                if isinstance(raw_name, str) and raw_name.strip():
                    self.pending_tool_names.append(raw_name.strip())
        if payload.get("anthropic_content") is not None:
            self.anthropic_content = payload["anthropic_content"]
        if payload.get("responses_output_items") is not None:
            self.responses_output_items = payload["responses_output_items"]
        if payload.get("has_thinking"):
            self.has_thinking = True
        if payload.get("finish_reason"):
            self.finish_reason = str(payload.get("finish_reason"))
        # Usage 通常在 [DONE] 前后的独立 chunk 里；忽略空占位并按字段合并增量分片
        self.usage = merge_usage_dicts(self.usage, payload.get("usage"))
        reasoning = payload.get("delta_reasoning") or payload.get("reasoning_content")
        if reasoning:
            self.reasoning_parts.append(str(reasoning))
        delta = payload.get("delta_content")
        if delta:
            self.saw_stream_delta = True
            text = str(delta)
            self.content_parts.append(text)
            return text
        if payload.get("content") and not self.saw_stream_delta:
            text = str(payload.get("content"))
            if text:
                self.content_parts.append(text)
                return text
        return None

    def new_tool_names(self) -> list[str]:
        """Tool names first seen on this round (arguments may still be streaming)."""
        names: list[str] = []
        if self.pending_tool_names:
            for name in self.pending_tool_names:
                if name and name not in self.announced_tools:
                    self.announced_tools.add(name)
                    names.append(name)
            self.pending_tool_names.clear()
        for item in self.tool_calls or []:
            if not isinstance(item, dict):
                continue
            fn = item.get("function")
            raw = ""
            if isinstance(fn, dict):
                raw = str(fn.get("name") or "")
            if not raw:
                raw = str(item.get("name") or "")
            name = raw.strip()
            if not name or name in self.announced_tools:
                continue
            self.announced_tools.add(name)
            names.append(name)
        return names


class LlmCaller:
    def __init__(
        self,
        *,
        pool: LlmClientPool,
        router: ModelRouter,
        catalog: ModelCatalog,
        default_model: str,
        config: OrchestrationConfig,
        usage_meter: UsageMeterService | None = None,
        storage_root: str | None = None,
        image_cache: VisionImageCache | None = None,
        context: MessageContext | None = None,
    ) -> None:
        self._pool = pool
        self._router = router
        self._catalog = catalog
        self._default_model = default_model
        self._config = config
        self._usage_meter = usage_meter
        self._storage_root = storage_root
        self._image_cache = image_cache
        # 只用于查"这张图有没有已存在的视觉分析"；LlmCaller 不写
        # 消息，写入是 VisionAnalyzer 与 IterationLoop 的职责。
        self._context = context
        self._retry = RetryPolicy(config.llm_retry)

    async def call(self, ctx: QueryContext, built: BuiltContext) -> RawResponse:
        complete: RawResponse | None = None
        async for event in self.call_streaming(ctx, built):
            if isinstance(event, StreamRoundComplete):
                complete = event.response
        if complete is None:
            seq = ctx.next_llm_call_seq()
            return RawResponse(content="", finish_reason="stop", llm_call_seq=seq)
        return complete

    async def call_streaming(
        self,
        ctx: QueryContext,
        built: BuiltContext,
    ) -> AsyncIterator[StreamTextChunk | StreamRoundComplete]:
        if ctx.cancelled:
            return
        resolved = ctx.resolved_model
        if resolved is None:
            resolved = await self._router.resolve_for(ctx, built, self._pool)
            ctx.resolved_model = resolved
        self._sync_image_capability(ctx, resolved, built)
        client = self._pool.for_model(resolved)
        seq = ctx.next_llm_call_seq()
        tools = built.tools or None
        prepared = await self._prepare_messages_with_meta(ctx, built, resolved)
        messages = prepared.messages

        # L1 同模型退避重试（首 token 之前）→ L2 熔断 → L3 换模型。
        attempt = 0
        reasoning_stop_retried = False
        started = time.monotonic()
        attempt_latency_ms: int | None = None
        switches = 0
        attempted: list[tuple[str, str]] = []
        tried_models: set[str] = {resolved.model_id}
        while True:
            state = _RoundState()
            attempt_started = time.monotonic()
            attempt_recorded = False
            attempt_completed = False

            def _record_once(
                target_state: _RoundState = state,
                target_resolved: ResolvedModel = resolved,
            ) -> None:
                nonlocal attempt_recorded
                if attempt_recorded:
                    return
                attempt_recorded = True
                if (
                    self._usage_meter is not None
                    and ctx.username
                    and not target_resolved.is_scripted_fallback
                ):
                    self._fire_and_forget_record(
                        username=ctx.username,
                        model=target_resolved.model_id,
                        usage=target_state.usage,
                        session_id=ctx.session_id,
                        project_id=ctx.project_id,
                        credential_source=target_resolved.credential_source,
                    )

            def _has_partial_activity(target_state: _RoundState = state) -> bool:
                return (
                    target_state.has_output
                    or bool(target_state.tool_calls)
                    or bool(target_state.announced_tools or target_state.pending_tool_names)
                    or target_state.usage is not None
                )

            if ctx.cancelled:
                return
            try:
                request_options = resolved.request_kwargs()
                if ctx.session_id:
                    request_options["prompt_cache_key"] = ctx.session_id
                if ctx.compiled_prompt is not None and ctx.compiled_prompt.static_text:
                    request_options["static_system_prefix"] = ctx.compiled_prompt.static_text
                if blocks := ctx.anthropic_turn_blocks.get(resolved.selection_id):
                    request_options["anthropic_turn_blocks"] = blocks
                if resp_items := ctx.responses_turn_items.get(resolved.selection_id):
                    request_options["responses_turn_items"] = resp_items
                async with contextlib.aclosing(
                    client.stream(
                        model=resolved.api_model(),
                        messages=messages,
                        tools=tools,
                        tool_calling_mode=resolved.tool_calling_mode,
                        **request_options,
                    )
                ) as payloads:
                    async for payload in payloads:
                        if ctx.cancelled:
                            # Absorb usage already returned on this frame before stopping output.
                            has_frame_response = False
                            if isinstance(payload, dict):
                                state.usage = merge_usage_dicts(state.usage, payload.get("usage"))
                                has_frame_response = any(
                                    payload.get(k)
                                    for k in (
                                        "delta_content",
                                        "content",
                                        "delta_reasoning",
                                        "reasoning_content",
                                        "tool_calls",
                                        "delta_tool_names",
                                    )
                                )
                            if _has_partial_activity() or has_frame_response:
                                _record_once()
                            return
                        text = state.absorb(payload)
                        reasoning = payload.get("delta_reasoning") or payload.get(
                            "reasoning_content"
                        )
                        if (
                            reasoning
                            and ctx.reasoning_callback is not None
                            and not state.reasoning_closed
                        ):
                            await ctx.reasoning_callback(str(reasoning), False)
                        if ctx.cancelled:
                            if _has_partial_activity():
                                _record_once()
                            return
                        new_tools = state.new_tool_names()
                        if new_tools:
                            # 模型转入工具参数流式生成时收束前序思考/文本流，避免无 loading 态。
                            await _close_reasoning(ctx, state)
                            await _close_text_stream(ctx, state)
                            for tool_name in new_tools:
                                yield StreamToolStarted(tool_name=tool_name)
                        if text is None:
                            continue
                        # 正文开始后思考阶段结束，前端应立刻折叠，不必等整轮走完。
                        await _close_reasoning(ctx, state)
                        if ctx.cancelled:
                            if _has_partial_activity():
                                _record_once()
                            return
                        yield StreamTextChunk(text=text)
                        if ctx.stream_callback is not None and not ctx.cancelled:
                            state.streamed_to_callback = True
                            state.text_stream_closed = False
                            await ctx.stream_callback(text, False)
                attempt_completed = True
                attempt_latency_ms = max(0, int((time.monotonic() - attempt_started) * 1000))
                apply_output_cap(state, resolved)
                filtered = content_filter_stop_error(state)
                if filtered is not None:
                    await _close_reasoning(ctx, state)
                    _record_once()
                    raise filtered
                tracker = (ctx.user_context.get("_ports") or {}).get("subagent_tracker")
                subagents_in_flight = bool(
                    tracker is not None and (tracker.has_active() or tracker.has_completed())
                )
                if not subagents_in_flight:
                    empty = empty_stop_error(state)
                    if empty is not None:
                        _record_once()
                        raise empty
                    if is_reasoning_only_stop(state):
                        await _close_reasoning(ctx, state)
                        _record_once()
                        if not reasoning_stop_retried and not state.streamed_to_callback:
                            reasoning_stop_retried = True
                            logger.warning(
                                "llm.reasoning_only_stop_retry",
                                model=resolved.model_id,
                                session_id=ctx.session_id,
                                completion_tokens=int(
                                    (state.usage or {}).get("completion_tokens") or 0
                                ),
                            )
                            continue
                        raise LlmApiError(
                            "model returned reasoning only with no response content or tool calls",
                            error_class="transient",
                        )
            except Exception as exc:
                if _has_partial_activity():
                    _record_once()
                decision = self._retry.decide(
                    attempt=attempt,
                    exc=exc,
                    elapsed_ms=(time.monotonic() - started) * 1000.0,
                    has_output=state.has_output,
                )
                self._log_attempt_failure(resolved, ctx, attempt, exc, decision)
                if decision.retry:
                    await asyncio.sleep(decision.delay_seconds)
                    attempt += 1
                    continue
                self._router.record_failure(resolved, error_class=decision.error_class)
                attempted.append((resolved.model_id, decision.reason))
                candidate = self._next_model(
                    ctx,
                    built,
                    failed=resolved,
                    error_class=decision.error_class,
                    has_output=state.has_output,
                    switches=switches,
                    tried_models=tried_models,
                )
                if candidate is None:
                    if len(attempted) > 1:
                        raise NoModelAvailableError(
                            "all fallback candidates failed: "
                            + "; ".join(f"{model}({reason})" for model, reason in attempted),
                            attempted=tuple(attempted),
                        ) from exc
                    raise
                previous = resolved
                resolved = candidate
                ctx.resolved_model = candidate  # 本轮后续迭代黏在健康模型上
                self._sync_image_capability(ctx, candidate, built)
                tried_models.add(candidate.model_id)
                client = self._pool.for_model(candidate)
                # 换模后请求体必须重建：新模型的图片能力与 detail 默认值都可能不同，
                # 沿用上一个模型的载荷会把图片送给看不懂它的模型。
                prepared = await self._prepare_messages_with_meta(ctx, built, candidate)
                messages = prepared.messages
                switches += 1
                attempt = 0
                reasoning_stop_retried = False
                started = time.monotonic()
                observe_llm_fallback(
                    from_model=previous.model_id,
                    to_model=candidate.model_id,
                    error_class=decision.error_class,
                )
                logger.warning(
                    "llm.fallback",
                    from_model=previous.model_id,
                    to_model=candidate.model_id,
                    error_class=decision.error_class,
                    session_id=ctx.session_id,
                )
                if ctx.route_callback is not None:
                    await ctx.route_callback(previous, candidate, candidate.route_reason)
                continue
            except BaseException:
                if attempt_completed or _has_partial_activity():
                    _record_once()
                raise
            self._router.record_success(resolved)
            # Record using the catalog model id rather than a differing provider wire name.
            _record_once()
            break

        if ctx.cancelled:
            return
        tool_calls = state.tool_calls
        replay_blocks_sent = ctx.has_replay_blocks(resolved.selection_id)
        if state.anthropic_content and tool_calls:
            # Signed blocks are only replayed within the same query and model selection.
            ctx.anthropic_turn_blocks.setdefault(resolved.selection_id, {})[tool_calls[0]["id"]] = (
                state.anthropic_content
            )
        if state.responses_output_items and tool_calls:
            # Encrypted reasoning items are only replayed within the same query and model selection.
            ctx.responses_turn_items.setdefault(resolved.selection_id, {})[tool_calls[0]["id"]] = (
                state.responses_output_items
            )
        finish_reason = state.finish_reason
        last_usage = state.usage
        full_content = state.content
        await _close_reasoning(ctx, state)
        if ctx.stream_callback is not None:
            if state.streamed_to_callback:
                await _close_text_stream(ctx, state)
            elif full_content:
                state.text_stream_closed = True
                await ctx.stream_callback(full_content, True)

        normalized_usage = normalize_usage_counts(last_usage)
        prompt_tokens = normalized_usage.prompt_tokens
        completion_tokens = normalized_usage.completion_tokens
        cached_tokens = normalized_usage.cached_tokens
        reasoning_tokens = int((last_usage or {}).get("reasoning_tokens") or 0)
        latency_ms = attempt_latency_ms
        has_reasoning = bool(
            state.reasoning
            or state.has_thinking
            or reasoning_tokens > 0
            or has_thinking_blocks(state.anthropic_content, state.responses_output_items)
        )
        usage_anchor: dict[str, Any] | None = None
        if (
            built.prompt_snapshot is not None
            and not prepared.wire_images_altered
            and is_plausible_prompt_tokens(prompt_tokens, built.prompt_snapshot.local_text_total)
        ):
            actual_fixed_fp = fixed_prompt_fingerprint(
                ctx.system_prompt,
                ctx.session_context_prompt,
                built.tools,
                replay_blocks_active=replay_blocks_sent,
            )
            usage_anchor = build_usage_anchor(
                model_id=resolved.selection_id,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                snapshot=built.prompt_snapshot,
                fixed_fingerprint_override=actual_fixed_fp,
                has_reasoning=has_reasoning,
            )

        yield StreamRoundComplete(
            response=RawResponse(
                content=full_content,
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                llm_call_seq=seq,
                model_id=resolved.model_id,
                reasoning_content=state.reasoning,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cached_tokens=cached_tokens,
                reasoning_tokens=reasoning_tokens,
                latency_ms=latency_ms,
                usage_anchor=usage_anchor,
            )
        )

    def _sync_image_capability(
        self,
        ctx: QueryContext,
        resolved: ResolvedModel,
        built: BuiltContext,
    ) -> None:
        """Keep ``accepts_images`` and the vision system note aligned with ``resolved``.

        L3 换模会改能力：文本→视觉必须补上 file_read 读图像素说明，反向则撤掉，
        并改已经拼好的 system 消息，避免下一跳还带着上一模型的句子。
        """
        model = self._catalog.get_model(resolved.model_id)
        ctx.accepts_images = True if model is None else model.accepts_images()
        ctx.max_images_per_request = model.max_images_per_request if model is not None else None
        has_file_read = any(tool.name == "file_read" for tool in ctx.tools)
        want_vision = ctx.accepts_images and not ctx.images_rejected_by_provider and has_file_read
        if ctx.compiled_prompt is not None:
            ctx.compiled_prompt = ctx.compiled_prompt.with_vision(want_vision)
            ctx.system_prompt = ctx.compiled_prompt.render()
        else:
            ctx.system_prompt = apply_vision_capability_note(ctx.system_prompt, want_vision)
        for message in built.messages:
            if message.get("role") == "system" and isinstance(message.get("content"), str):
                message["content"] = ctx.system_prompt
                return

    async def _prepare_messages(
        self,
        ctx: QueryContext,
        built: BuiltContext,
        resolved: ResolvedModel,
    ) -> list[dict[str, Any]]:
        return (await self._prepare_messages_with_meta(ctx, built, resolved)).messages

    async def _prepare_messages_with_meta(
        self,
        ctx: QueryContext,
        built: BuiltContext,
        resolved: ResolvedModel,
    ) -> _PreparedOutbound:
        """Turn image references into a provider payload for ``resolved``.

        Current-turn attachments still refuse rather than strip when the model
        cannot see them (MM-7). Historical pictures are already in the
        transcript: they become a marker, not a new vision call.
        """
        if not wire_has_images(built.messages):
            return _PreparedOutbound(messages=built.messages)
        model = self._catalog.get_model(resolved.model_id)
        accepts = not (
            ctx.images_rejected_by_provider or (model is not None and not model.accepts_images())
        )
        messages = built.messages
        describe = (
            analysis_pointer_for(analyzed_image_refs(self._context.get_all(ctx.session_id)))
            if self._context is not None
            else None
        )
        if not accepts:
            messages = self._degrade_images(ctx, messages, resolved)
        detail = model.default_image_detail if model is not None else "auto"
        max_images = model.max_images_per_request if model is not None else None
        outcome = await prepare_outbound_messages(
            messages,
            accepts_images=accepts,
            storage_root=self._storage_root,
            workspace_scope=workspace_scope_from(ctx.user_context),
            user_id=str(ctx.user_context.get("user_id") or "") or None,
            config=self._config.multimodal,
            cache=self._image_cache,
            max_request_image_bytes=self._config.multimodal.max_request_image_bytes,
            max_images=max_images,
            detail=detail,
            describe=describe,
        )
        # 只记计数与字节数：base64、原始字节与本地路径一律不得进日志。
        logger.info(
            "llm.multimodal_request",
            model=resolved.model_id,
            provider=resolved.provider_id,
            image_count=outcome.image_count,
            image_total_bytes=outcome.total_bytes,
            images_offloaded=outcome.offloaded,
            session_id=ctx.session_id,
        )
        # Expected offloaded count predicted by ContextAssembler's ImageBudgetPolicy for
        # this model; disk-verified modified/missing images degrade deterministically to
        # text markers on subsequent turns too, so only unpredicted offload deltas,
        # unmounted storage, or runtime provider rejections invalidate anchor writes.
        expected_offloaded = (
            built.prompt_snapshot.offloaded_image_count
            if built.prompt_snapshot is not None and accepts
            else 0
        )
        return _PreparedOutbound(
            messages=outcome.messages,
            wire_images_altered=(
                outcome.offloaded != expected_offloaded
                or outcome.workspace_unavailable > 0
                or ctx.images_rejected_by_provider
            ),
        )

    def _degrade_images(
        self,
        ctx: QueryContext,
        messages: list[dict[str, Any]],
        resolved: ResolvedModel,
    ) -> list[dict[str, Any]]:
        """Swap images for text the current model can read."""
        analyzed = (
            analyzed_image_refs(self._context.get_all(ctx.session_id))
            if self._context is not None
            else frozenset()
        )
        degraded, unresolved = replace_image_refs(
            messages,
            describe=analysis_pointer_for(analyzed),
            historical_fallback=historical_image_text,
        )
        if unresolved:
            raise ModelInputModalityUnsupportedError(
                f"model {resolved.model_id} does not accept image input",
                model_id=resolved.model_id,
                image_count=len(collect_image_keys(messages)),
            )
        return degraded

    def _next_model(
        self,
        ctx: QueryContext,
        built: BuiltContext,
        *,
        failed: ResolvedModel,
        error_class: str,
        has_output: bool,
        switches: int,
        tried_models: set[str],
    ) -> ResolvedModel | None:
        """挑降级候选；不该换模时返回 None，由调用方抛原始异常。"""
        # 已经吐过字：换模型会让用户看到两段拼接的回答，且前半段已产生上游消耗。
        if has_output:
            return None
        # permanent 换模型不会变好，context_overflow 归 IterationLoop 的窗口收缩管。
        if error_class not in _FALLBACK_ERROR_CLASSES:
            return None
        if switches >= self._config.llm_fallback.max_switches:
            return None
        return self._router.resolve_fallback(
            ctx,
            built,
            failed=failed,
            error_class=error_class,
            credentialed_providers=self._pool.credentialed_providers(),
            excluded=frozenset(tried_models),
        )

    def _log_attempt_failure(
        self,
        resolved: ResolvedModel,
        ctx: QueryContext,
        attempt: int,
        exc: BaseException,
        decision: RetryDecision,
    ) -> None:
        """结构化落盘，便于按 provider/model/error_class 聚合。

        字段而非拼好的句子：``scripts/llm_failure_report.py`` 靠 ``error_class``
        把 429 拆成「平台配额耗尽」和「限速」，用正则从散文里抠会漂。
        """
        status = getattr(exc, "status_code", None)
        observe_llm_call_failure(
            provider=resolved.provider_id,
            model=resolved.model_id,
            error_class=decision.error_class,
            status=status,
            outcome="retried" if decision.retry else "gave_up",
        )
        fields: dict[str, Any] = {
            "provider": resolved.provider_id,
            "model": resolved.model_id,
            "attempt": attempt + 1,
            "max_attempts": self._retry.max_attempts(decision.error_class),
            "status": status,
            "error_class": decision.error_class,
            "reason": decision.reason,
            "session_id": ctx.session_id,
        }
        if decision.retry:
            logger.warning(
                "llm.call_failed",
                outcome="retried",
                delay_seconds=round(decision.delay_seconds, 3),
                **fields,
            )
            return
        # context_overflow 由 IterationLoop 的窗口收缩接手，不是终态失败。
        log = logger.warning if decision.error_class == "context_overflow" else logger.error
        log("llm.call_failed", outcome="gave_up", error=str(exc), **fields)

    def _fire_and_forget_record(
        self,
        *,
        username: str,
        model: str,
        usage: dict[str, Any] | None,
        session_id: str,
        project_id: str | None,
        credential_source: str,
    ) -> None:
        """Schedule tracked async usage recording; failures are logged and never propagate."""
        record_llm_usage(
            self._usage_meter,
            username=username,
            model=model,
            usage=usage,
            session_id=session_id,
            project_id=project_id,
            credential_source=credential_source,
        )


async def _close_reasoning(ctx: QueryContext, state: _RoundState) -> None:
    if state.reasoning_closed or ctx.reasoning_callback is None or not state.reasoning:
        return
    state.reasoning_closed = True
    await ctx.reasoning_callback("", True)


async def _close_text_stream(ctx: QueryContext, state: _RoundState) -> None:
    if state.text_stream_closed or ctx.stream_callback is None or not state.streamed_to_callback:
        return
    state.text_stream_closed = True
    await ctx.stream_callback("", True)
