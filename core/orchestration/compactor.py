"""LLM semantic session compaction (summary as history cut point).

Orchestration service that coordinates prefix-cache-aware summarization through
the shared resilient LLM transport while keeping pure history reduction primitives
in :mod:`core.messages.compaction`.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from core.config.models import (
    CompactionConfig,
    CompressionConfig,
    LlmFallbackConfig,
    LlmRetryConfig,
    MultimodalConfig,
)
from core.llm.catalog import ModelCatalog
from core.llm.errors import is_context_overflow, is_image_budget_exceeded
from core.llm.personal import PERSONAL_PREFIX, ModelAccessError, PersonalModelAccess
from core.llm.router import ModelRouter, ResolvedModel
from core.media.normalize import VisionImageCache
from core.messages.active_history import slice_active_history
from core.messages.compaction.anchors import (
    extract_compaction_anchors,
    render_compaction_anchors,
)
from core.messages.compaction.overflow import (
    MAX_SUMMARIZE_DROP_RETRIES,
    ImageBudgetPolicy,
    TrimOutcome,
    collapse_large_tool_results,
    estimate_messages_tokens,
    make_budget,
    prepare_summarize_input,
    select_compactable_range,
    trim_history_to_fit,
)
from core.messages.compaction.prompts import (
    SUMMARIZATION_PROMPT,
    SUMMARY_PREFIX,
    build_summarization_prompt,
)
from core.messages.compression.budget import ContextBudget
from core.messages.compression.tokens import estimate_tokens, estimate_tools_tokens
from core.messages.compression.usage_anchor import (
    ContextTokenAccounting,
    estimate_context_tokens,
    has_ephemeral_thinking_replay,
)
from core.messages.context import MessageContext
from core.messages.models import (
    PERSONAL_MEMORY_META,
    PLUGIN_CONTEXT_META,
    SKILL_RESTORE_META,
    TODO_RESTORE_META,
    DisplayStyle,
    MessageType,
    UnifiedMessage,
)
from core.messages.protocol.images import (
    historical_image_text,
    summarized_image_text,
    wire_has_images,
)
from core.messages.protocol.openai import openai_wire_history
from core.messages.store import MessageStore
from core.monitoring import get_logger, observe_compression_trigger
from core.orchestration.context_assembler import BuiltContext
from core.orchestration.llm_transport import invoke_auxiliary_llm
from core.orchestration.query_context import QueryContext, latest_assistant_model_id
from core.orchestration.request_images import prepare_outbound_messages, workspace_scope_from
from core.orchestration.tool_policy import ToolPolicy
from core.orchestration.vision_analyzer import analysis_pointer_for, analyzed_image_refs
from core.prompts.directives import compaction_display_notice
from core.providers.llm_clients.pool import LlmClientPool

if TYPE_CHECKING:
    from core.usage import UsageMeterService

logger = get_logger(__name__)

Trigger = Literal["auto", "manual"]

_STUB_MARKERS = (
    "No LLM API key configured",
    "Set ATLAS_LLM_OPENAI_API_KEY",
)

# Destructive checkpoint guard: providers occasionally return HTTP 200 +
# finish_reason="stop" with short safety/moderation refusal prose (e.g.
# "The request was rejected because it was considered high risk"). Bound to
# short, unstructured bodies so real summaries discussing high-risk biology or
# quoting an API error are never falsely rejected.
_REFUSAL_MAX_CHARS = 800
_OVERFLOW_SHRINK_STEPS: tuple[float, ...] = (0.75, 0.55)
_OMITTED_NOTICE_TOKEN_MARGIN = 48
_STRUCTURED_HANDOFF_HEADING_RE = re.compile(r"(?m)^\s{0,3}#{1,4}\s+\S")
_STRUCTURED_BULLET_LINE_RE = re.compile(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+\S")
_STRUCTURED_BOLD_HEADER_RE = re.compile(r"(?m)^\s*\*\*[^*\n]{2,40}\*\*[:：]?")
_REFUSAL_SUMMARY_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Anchored gateway/proxy rejection lines (e.g. MiMo / OpenAI / Volcengine proxies).
    re.compile(
        r"^(?:(?:error|notice|warning)\s*[:：-]\s*)?"
        r"(?:the|your|this)\s+request\s+(?:was|has\s+been)\s+"
        r"(?:rejected|blocked|filtered|refused|denied)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:safety|content|moderation|usage)\s+(?:policy|policies|filter|system|guidelines?)\b"
        r".*\b(?:reject|rejected|block|blocked|violat|refus|cannot|unable)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\b(?:reject|rejected|block|blocked|violat|refus)\w*"
        r".*\b(?:safety|content|moderation|usage)\s+(?:policy|policies|filter|system|guidelines?)\b",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"\bmay\s+contain\s+(?:inappropriate|unsafe|harmful|sensitive)\s+"
        r"(?:content|information|material)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bcontains\s+(?:inappropriate|unsafe|harmful)\s+"
        r"(?:content|information|material)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:i(?:'m|\s+am)\s+sorry[,.]?\s*(?:but\s+)?)?"
        r"(?:i\s+(?:cannot|can't|am\s+unable\s+to)|sorry[,.]?\s*i\s+(?:cannot|can't))\s+"
        r"(?:assist|help|comply|fulfill|process|complete|summarize|generate|respond)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:(?:该|您的|当前|本次)?(?:请求|内容|输入|输出).{0,24}"
        r"(?:被拒绝|被拦截|已被拒绝|存在违规|包含(?:不安全|违规|敏感)|涉嫌违规|无法处理|不予回答))"
        r"|(?:(?:因|由于).{0,16}(?:高风险|安全策略|敏感信息|违规内容).{0,16}(?:拒绝|拦截|无法处理|不能处理))"
    ),
    re.compile(r"(?:触发|违反).*(?:安全|内容|审核|风控)(?:策略|规范|规则|限制)"),
    re.compile(
        r"^(?:抱歉|对不起|很抱歉)[，,。.\s]*"
        r"(?:作为[^，,。.\n]{0,20}[，,]\s*)?"
        r"(?:我)?(?:无法|不能)(?:回答|处理|协助|满足|提供|总结|生成)"
    ),
)


def is_refusal_summary(text: str) -> bool:
    """True when ``text`` looks like a short standalone safety/moderation refusal."""
    stripped = text.strip()
    if not stripped or len(stripped) > _REFUSAL_MAX_CHARS:
        return False
    if _STRUCTURED_HANDOFF_HEADING_RE.search(stripped):
        return False
    if _STRUCTURED_BOLD_HEADER_RE.search(stripped):
        return False
    if len(_STRUCTURED_BULLET_LINE_RE.findall(stripped)) >= 2:
        return False
    return any(pattern.search(stripped) for pattern in _REFUSAL_SUMMARY_PATTERNS)


# Offload synchronous wire-building / fingerprinting work off the event loop once
# history grows past trivial size so one large session never stalls HTTP/WS.
_CPU_OFFLOAD_MIN_MESSAGES = 16
_CPU_OFFLOAD_MIN_CHARS = 16_384

_SUMMARIZE_INSTRUCTION = (
    "Produce the handoff summary now. Do not call any tools; output only the structured summary."
)


def _should_offload(messages: list[UnifiedMessage]) -> bool:
    if len(messages) >= _CPU_OFFLOAD_MIN_MESSAGES:
        return True
    total = 0
    for message in messages:
        total += len(message.content)
        reasoning = message.metadata.get("reasoning_content")
        if isinstance(reasoning, str):
            total += len(reasoning)
        if total >= _CPU_OFFLOAD_MIN_CHARS:
            return True
    return False


async def _run_for_messages(messages: list[UnifiedMessage], fn: Any, *args: Any, **kwargs: Any):
    if _should_offload(messages):
        return await asyncio.to_thread(fn, *args, **kwargs)
    return fn(*args, **kwargs)


@dataclass(frozen=True)
class CompactionResult:
    compacted: bool
    summary_message: UnifiedMessage | None = None
    reason: str = ""
    pre_tokens: int = 0


@dataclass(frozen=True)
class OverflowRecovery:
    """Outcome of trim / recompact when active history exceeds the target budget."""

    fitted: bool
    steps: tuple[str, ...] = ()
    summary_message: UnifiedMessage | None = None
    active_override: tuple[UnifiedMessage, ...] | None = None


class SessionCompactor:
    """Write COMPACTION_SUMMARY into the transcript; later get_for_llm(active_only=True) slices."""

    def __init__(
        self,
        *,
        store: MessageStore,
        context: MessageContext,
        compaction: CompactionConfig,
        compression: CompressionConfig,
        llm_pool: LlmClientPool,
        model_router: ModelRouter,
        model_catalog: ModelCatalog | None = None,
        storage_root: str | None = None,
        multimodal: MultimodalConfig | None = None,
        image_cache: VisionImageCache | None = None,
        max_request_image_bytes: int | None = None,
        llm_retry: LlmRetryConfig | None = None,
        llm_fallback: LlmFallbackConfig | None = None,
        usage_meter: UsageMeterService | None = None,
    ) -> None:
        self._store = store
        self._context = context
        self._compaction = compaction
        self._compression = compression
        self._llm_pool = llm_pool
        self._model_router = model_router
        self._model_catalog = model_catalog
        self._storage_root = storage_root
        self._multimodal = multimodal
        self._image_cache = image_cache
        self._max_request_image_bytes = (
            max_request_image_bytes
            if max_request_image_bytes is not None
            else (
                multimodal.max_request_image_bytes
                if multimodal is not None
                else MultimodalConfig().max_request_image_bytes
            )
        )
        self._llm_retry = llm_retry or LlmRetryConfig()
        self._llm_fallback = llm_fallback or LlmFallbackConfig()
        self._usage_meter = usage_meter
        self._failures: dict[str, int] = {}

    def export_failures(self) -> dict[str, int]:
        return dict(self._failures)

    def import_failures(self, failures: dict[str, int]) -> None:
        self._failures = dict(failures)

    def _circuit_open(self, session_id: str) -> bool:
        return self._failures.get(session_id, 0) >= self._compaction.max_consecutive_failures

    def _note_failure(
        self,
        session_id: str,
        reason: str,
        *,
        pre_tokens: int,
        model_id: str = "",
    ) -> None:
        self._failures[session_id] = self._failures.get(session_id, 0) + 1
        logger.warning(
            "compaction.summarize_failed",
            session_id=session_id,
            reason=reason,
            pre_ctx_size=pre_tokens,
            model_id=model_id,
            consecutive_failures=self._failures[session_id],
        )

    def should_compact(
        self,
        *,
        session_id: str,
        budget: ContextBudget | None = None,
        system_prompt: str = "",
        session_context_prompt: str = "",
        tools: list[dict[str, Any]] | None = None,
        model_id: str | None = None,
        allow_usage_anchor: bool = True,
        replay_blocks_active: bool = False,
        image_budget: ImageBudgetPolicy | None = None,
    ) -> bool:
        if self._circuit_open(session_id):
            return False
        budget = budget or self._default_budget(system_prompt)
        active = list(self._context.get_for_llm(session_id, active_only=True))
        if not active:
            return False
        _, _, accounting = self._collapse_and_count(
            active,
            budget=budget,
            system_prompt=system_prompt,
            session_context_prompt=session_context_prompt,
            tools=tools,
            model_id=model_id,
            allow_usage_anchor=allow_usage_anchor,
            replay_blocks_active=replay_blocks_active,
            image_budget=image_budget,
        )
        return accounting.total_tokens > budget.total_trigger_budget

    def _collapse(self, messages: list[UnifiedMessage]) -> tuple[list[UnifiedMessage], int]:
        """Eager, size-driven tool-result collapse using this session's config."""
        return collapse_large_tool_results(
            list(messages),
            max_chars=self._compression.tool_result_max_chars,
            preview_chars=self._compression.tool_result_preview_chars,
            round_max_chars=self._compression.tool_result_round_max_chars,
        )

    def _collapse_and_count(
        self,
        messages: list[UnifiedMessage],
        *,
        budget: ContextBudget,
        system_prompt: str = "",
        session_context_prompt: str = "",
        tools: list[dict[str, Any]] | None = None,
        model_id: str | None = None,
        allow_usage_anchor: bool = True,
        replay_blocks_active: bool = False,
        image_budget: ImageBudgetPolicy | None = None,
    ) -> tuple[list[UnifiedMessage], int, ContextTokenAccounting]:
        collapsed, count = self._collapse(messages)
        accounting, _ = estimate_context_tokens(
            collapsed,
            fixed_tokens=budget.fixed_prompt_tokens,
            system_prompt=system_prompt,
            session_context_prompt=session_context_prompt,
            tools=tools,
            model_id=model_id,
            allow_usage_anchor=allow_usage_anchor,
            replay_blocks_active=replay_blocks_active,
            image_budget=image_budget,
            build_snapshot=False,
        )
        return collapsed, count, accounting

    def _retain_tokens(
        self,
        budget: ContextBudget,
        *,
        trigger: Trigger,
        override: int | None,
    ) -> int:
        if override is not None:
            return max(0, override)
        if trigger == "manual":
            return 0
        ratio = max(0.0, self._compaction.retain_ratio)
        cap = max(0.0, budget.trigger_ratio - 0.01)
        desired = int(budget.a_in * min(ratio, cap))
        return min(desired, max(0, budget.target_tokens // 2))

    def _prefix_tail(
        self,
        active: list[UnifiedMessage],
        *,
        budget: ContextBudget,
        trigger: Trigger,
        retain_tokens: int | None,
        image_budget: ImageBudgetPolicy | None = None,
    ) -> tuple[list[UnifiedMessage], list[UnifiedMessage], int] | None:
        collapsed, _ = self._collapse(active)
        tokens = self._retain_tokens(budget, trigger=trigger, override=retain_tokens)
        if (
            trigger == "manual"
            and tokens == 0
            and active
            and active[-1].message_type == MessageType.ASSISTANT_RESPONSE
            and not active[-1].tool_calls
        ):
            return (
                list(active),
                [],
                estimate_messages_tokens(collapsed, image_budget=image_budget),
            )
        keep_from = select_compactable_range(collapsed, tokens, image_budget=image_budget)
        if (
            keep_from is not None
            and trigger == "auto"
            and not _has_substantive_messages(active[:keep_from])
        ):
            keep_from = None
        if keep_from is None and tokens > 0:
            keep_from = select_compactable_range(collapsed, 0, image_budget=image_budget)
            if (
                keep_from is not None
                and trigger == "auto"
                and not _has_substantive_messages(active[:keep_from])
            ):
                keep_from = None
        if keep_from is None:
            return None
        return (
            active[:keep_from],
            active[keep_from:],
            estimate_messages_tokens(collapsed, image_budget=image_budget),
        )

    async def maybe_auto_compact(
        self,
        *,
        session_id: str,
        system_prompt: str = "",
        session_context_prompt: str = "",
        tools: list[dict[str, Any]] | None = None,
        user_context: dict[str, Any] | None = None,
        model_override: str | None = None,
        model_id: str | None = None,
        allow_usage_anchor: bool = True,
        budget: ContextBudget | None = None,
        image_budget: ImageBudgetPolicy | None = None,
        personal_access: PersonalModelAccess | None = None,
        username: str = "",
        project_id: str | None = None,
        static_system_prefix: str = "",
        anthropic_turn_blocks: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
        responses_turn_items: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    ) -> CompactionResult:
        budget = budget or self._default_budget(system_prompt)
        if self._circuit_open(session_id):
            return CompactionResult(compacted=False, reason="circuit_open")
        active = list(self._context.get_for_llm(session_id, active_only=True))
        if not active:
            return CompactionResult(compacted=False, reason="below_threshold")
        replay_blocks_active = has_ephemeral_thinking_replay(
            model_id, anthropic_turn_blocks, responses_turn_items
        )
        _, _, accounting = await _run_for_messages(
            active,
            self._collapse_and_count,
            active,
            budget=budget,
            system_prompt=system_prompt,
            session_context_prompt=session_context_prompt,
            tools=tools,
            model_id=model_id,
            allow_usage_anchor=allow_usage_anchor,
            replay_blocks_active=replay_blocks_active,
            image_budget=image_budget,
        )
        if accounting.total_tokens <= budget.total_trigger_budget:
            return CompactionResult(compacted=False, reason="below_threshold")
        return await self.compact_session(
            session_id=session_id,
            trigger="auto",
            system_prompt=system_prompt,
            session_context_prompt=session_context_prompt,
            tools=tools,
            user_context=user_context,
            model_override=model_override,
            budget=budget,
            image_budget=image_budget,
            pre_tokens_override=accounting.total_tokens,
            personal_access=personal_access,
            username=username,
            project_id=project_id,
            static_system_prefix=static_system_prefix,
            anthropic_turn_blocks=anthropic_turn_blocks,
            responses_turn_items=responses_turn_items,
        )

    async def compact_session(
        self,
        *,
        session_id: str,
        trigger: Trigger = "manual",
        system_prompt: str = "",
        session_context_prompt: str = "",
        tools: list[dict[str, Any]] | None = None,
        user_context: dict[str, Any] | None = None,
        model_override: str | None = None,
        active_override: list[UnifiedMessage] | None = None,
        budget: ContextBudget | None = None,
        image_budget: ImageBudgetPolicy | None = None,
        retain_tokens: int | None = None,
        pre_tokens_override: int | None = None,
        strip_images_for_summary: bool = False,
        input_shrink_factor: float = 1.0,
        include_active_user_request: bool = False,
        personal_access: PersonalModelAccess | None = None,
        username: str = "",
        project_id: str | None = None,
        static_system_prefix: str = "",
        anthropic_turn_blocks: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
        responses_turn_items: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    ) -> CompactionResult:
        budget = budget or self._default_budget(system_prompt)

        active = list(
            active_override
            if active_override is not None
            else self._context.get_for_llm(session_id, active_only=True)
        )
        if not active:
            return CompactionResult(compacted=False, reason="empty")

        split = await _run_for_messages(
            active,
            self._prefix_tail,
            active,
            budget=budget,
            trigger=trigger,
            retain_tokens=retain_tokens,
            image_budget=image_budget,
        )
        if split is None:
            return CompactionResult(compacted=False, reason="no_compactable_prefix")
        prefix, tail, history_tokens = split

        pre_tokens = (
            pre_tokens_override
            if pre_tokens_override is not None
            else budget.fixed_prompt_tokens + history_tokens
        )
        covers_until = max(
            (m.message_index for m in prefix if not m.metadata.get("ephemeral")),
            default=0,
        )
        is_update = bool(prefix and prefix[0].message_type == MessageType.COMPACTION_SUMMARY)

        try:
            summary_body, route_meta = await self._summarize(
                prefix,
                full_active=active,
                is_update=is_update,
                has_verbatim_tail=bool(tail),
                input_shrink_factor=input_shrink_factor,
                session_id=session_id,
                system_prompt=system_prompt,
                session_context_prompt=session_context_prompt,
                tools=tools,
                user_context=user_context,
                model_override=model_override,
                personal_access=personal_access,
                username=username,
                project_id=project_id,
                static_system_prefix=static_system_prefix,
                anthropic_turn_blocks=anthropic_turn_blocks,
                responses_turn_items=responses_turn_items,
                strip_images=strip_images_for_summary,
            )
        except ModelAccessError:
            raise
        except Exception as exc:  # noqa: BLE001 — circuit breaker; do not persist partial
            reason = f"summarize_failed:{exc}"
            self._note_failure(session_id, reason, pre_tokens=pre_tokens)
            return CompactionResult(compacted=False, reason=reason, pre_tokens=pre_tokens)

        if route_meta.get("finish_reason") == "length":
            self._note_failure(
                session_id,
                "truncated_summary",
                pre_tokens=pre_tokens,
                model_id=str(route_meta.get("model_id") or ""),
            )
            return CompactionResult(
                compacted=False,
                reason="truncated_summary",
                pre_tokens=pre_tokens,
            )
        if not summary_body.strip():
            self._note_failure(session_id, "empty_summary", pre_tokens=pre_tokens)
            return CompactionResult(
                compacted=False,
                reason="empty_summary",
                pre_tokens=pre_tokens,
            )
        if is_refusal_summary(summary_body):
            self._note_failure(
                session_id,
                "refusal_summary",
                pre_tokens=pre_tokens,
                model_id=str(route_meta.get("model_id") or ""),
            )
            return CompactionResult(
                compacted=False,
                reason="refusal_summary",
                pre_tokens=pre_tokens,
            )

        collapsed_tail, _ = await _run_for_messages(tail, self._collapse, tail)
        tail_tokens = estimate_messages_tokens(collapsed_tail, image_budget=image_budget)
        prefix_tokens = max(0, history_tokens - tail_tokens)
        anchor_ceiling = budget.target_tokens
        if trigger == "auto" and history_tokens > budget.trigger_tokens and prefix_tokens > 1:
            anchor_ceiling = min(anchor_ceiling, prefix_tokens - 1)
        full_history = self._context.get_for_llm(session_id, active_only=False)
        anchors = extract_compaction_anchors(
            prefix,
            tail,
            include_active_user_request=include_active_user_request,
            full_history=full_history,
        )
        content, summary_tokens = _assemble_checkpoint_content(
            summary_body,
            anchors=anchors,
            target_tokens=anchor_ceiling,
        )
        if summary_tokens > budget.target_tokens:
            self._note_failure(session_id, "summary_over_target", pre_tokens=pre_tokens)
            return CompactionResult(
                compacted=False,
                reason="summary_over_target",
                pre_tokens=pre_tokens,
            )
        if (
            trigger == "auto"
            and history_tokens > budget.trigger_tokens
            and summary_tokens + tail_tokens >= history_tokens
        ):
            self._note_failure(
                session_id,
                "summary_not_smaller",
                pre_tokens=pre_tokens,
                model_id=str(route_meta.get("model_id") or ""),
            )
            return CompactionResult(
                compacted=False,
                reason="summary_not_smaller",
                pre_tokens=pre_tokens,
            )
        language = (
            str((user_context or {}).get("language") or "").strip() or None
            if isinstance(user_context, dict)
            else None
        )
        display = compaction_display_notice(language)
        index = await self._store.next_index(session_id)
        persisted_tail = [m for m in tail if not m.metadata.get("ephemeral")]
        ephemeral_tail = [m for m in tail if m.metadata.get("ephemeral")]
        compaction_meta: dict[str, Any] = {
            "trigger": trigger,
            "pre_tokens": pre_tokens,
            "covers_until_index": covers_until,
            "retained_message_count": len(persisted_tail),
            "post_tokens": summary_tokens + tail_tokens,
            **route_meta,
        }
        if persisted_tail:
            compaction_meta["retained_from_index"] = persisted_tail[0].message_index
        # Preserve the session's active sticky model across the compaction boundary
        # so Auto does not silently drop back to default_model on the next turn.
        sticky_model_id = latest_assistant_model_id(active)
        summary_meta: dict[str, Any] = {"compaction": compaction_meta}
        if sticky_model_id:
            summary_meta["model_id"] = sticky_model_id
        message = UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.COMPACTION_SUMMARY,
            content=content,
            display_content=display,
            display_style=DisplayStyle.COMPACTION.value,
            metadata=summary_meta,
            message_index=index,
        )
        await self._store.append(message)
        self._context.append(message)
        for ephemeral in ephemeral_tail:
            self._context.append(ephemeral)
        self._failures[session_id] = 0
        observe_compression_trigger()
        logger.info(
            "compaction.completed",
            session_id=session_id,
            trigger=trigger,
            model_id=str(route_meta.get("model_id") or ""),
            pre_ctx_size=pre_tokens,
            post_ctx_size=summary_tokens + tail_tokens,
            summary_ctx_size=summary_tokens,
            retained_message_count=len(persisted_tail),
            drops=int(route_meta.get("summarize_rounds_dropped") or 0),
            prefix_cache_reused=bool(route_meta.get("summarize_prefix_cache_reused")),
            tail_included=bool(route_meta.get("summarize_tail_included")),
            finish_reason=str(route_meta.get("finish_reason") or "stop"),
        )
        return CompactionResult(
            compacted=True,
            summary_message=message,
            reason="ok",
            pre_tokens=pre_tokens,
        )

    async def ensure_active_fits_budget(
        self,
        *,
        session_id: str,
        system_prompt: str = "",
        session_context_prompt: str = "",
        tools: list[dict[str, Any]] | None = None,
        user_context: dict[str, Any] | None = None,
        model_override: str | None = None,
        model_id: str | None = None,
        allow_usage_anchor: bool = True,
        budget: ContextBudget | None = None,
        image_budget: ImageBudgetPolicy | None = None,
        skip_summarize: bool = False,
        force_image_compact: bool = False,
        force_zero_retain: bool = False,
        input_shrink_factor: float = 1.0,
        personal_access: PersonalModelAccess | None = None,
        username: str = "",
        project_id: str | None = None,
        static_system_prefix: str = "",
        anthropic_turn_blocks: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
        responses_turn_items: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    ) -> OverflowRecovery:
        """Recover only after trigger; a persisted summary must fit target."""
        steps: list[str] = []
        budget = budget or self._default_budget(system_prompt)
        active = list(self._context.get_for_llm(session_id, active_only=True))
        if not active:
            return OverflowRecovery(fitted=True)
        replay_blocks_active = has_ephemeral_thinking_replay(
            model_id, anthropic_turn_blocks, responses_turn_items
        )
        collapsed_view, n, accounting = await _run_for_messages(
            active,
            self._collapse_and_count,
            active,
            budget=budget,
            system_prompt=system_prompt,
            session_context_prompt=session_context_prompt,
            tools=tools,
            model_id=model_id,
            allow_usage_anchor=allow_usage_anchor,
            replay_blocks_active=replay_blocks_active,
            image_budget=image_budget,
        )
        if n:
            steps.append(f"tool_collapse:{n}")
        tokens_fit = accounting.total_tokens <= budget.total_trigger_budget
        if tokens_fit and not force_image_compact:
            if n:
                steps.append("fit_after_tool_collapse")
                return OverflowRecovery(
                    fitted=True,
                    steps=tuple(steps),
                    active_override=tuple(collapsed_view),
                )
            return OverflowRecovery(fitted=True)

        if skip_summarize or self._circuit_open(session_id):
            steps.append("summarize_skipped")
            if tokens_fit:
                return OverflowRecovery(
                    fitted=True,
                    steps=tuple(steps),
                    active_override=tuple(collapsed_view) if n else None,
                )
            return await self._degrade_collapsed(
                collapsed_view,
                budget,
                steps,
                measured_total=accounting.total_tokens,
                system_prompt=system_prompt,
                session_context_prompt=session_context_prompt,
                tools=tools,
                model_id=model_id,
                allow_usage_anchor=allow_usage_anchor,
                replay_blocks_active=replay_blocks_active,
                image_budget=image_budget,
            )

        retain_override = 0 if (force_image_compact or force_zero_retain) else None
        prev_failures = self._failures.get(session_id, 0)
        result = await self.compact_session(
            session_id=session_id,
            trigger="auto",
            system_prompt=system_prompt,
            session_context_prompt=session_context_prompt,
            tools=tools,
            user_context=user_context,
            model_override=model_override,
            active_override=collapsed_view,
            budget=budget,
            image_budget=image_budget,
            retain_tokens=retain_override,
            pre_tokens_override=accounting.total_tokens,
            strip_images_for_summary=force_image_compact,
            input_shrink_factor=input_shrink_factor,
            include_active_user_request=True,
            personal_access=personal_access,
            username=username,
            project_id=project_id,
            static_system_prefix=static_system_prefix,
            anthropic_turn_blocks=anthropic_turn_blocks,
            responses_turn_items=responses_turn_items,
        )
        if retain_override is None and result.reason == "summary_not_smaller":
            # Retained tail left too small a prefix to shrink; fold tail via retain_tokens=0
            # without double-counting the circuit breaker.
            self._failures[session_id] = prev_failures
            steps.append("recompact_retry_zero_retain")
            result = await self.compact_session(
                session_id=session_id,
                trigger="auto",
                system_prompt=system_prompt,
                session_context_prompt=session_context_prompt,
                tools=tools,
                user_context=user_context,
                model_override=model_override,
                active_override=collapsed_view,
                budget=budget,
                image_budget=image_budget,
                retain_tokens=0,
                pre_tokens_override=accounting.total_tokens,
                strip_images_for_summary=force_image_compact,
                input_shrink_factor=input_shrink_factor,
                include_active_user_request=True,
                personal_access=personal_access,
                username=username,
                project_id=project_id,
                static_system_prefix=static_system_prefix,
                anthropic_turn_blocks=anthropic_turn_blocks,
                responses_turn_items=responses_turn_items,
            )
        if result.compacted and result.summary_message is not None:
            steps.append("recompact_image_budget" if force_image_compact else "recompact")
            post = list(self._context.get_for_llm(session_id, active_only=True))
            post_collapsed, n2, post_accounting = await _run_for_messages(
                post,
                self._collapse_and_count,
                post,
                budget=budget,
                system_prompt=system_prompt,
                session_context_prompt=session_context_prompt,
                tools=tools,
                model_id=model_id,
                allow_usage_anchor=False,
                replay_blocks_active=replay_blocks_active,
                image_budget=image_budget,
            )
            if n2:
                steps.append(f"tool_collapse_post:{n2}")
            if post_accounting.total_tokens <= budget.total_target_budget:
                steps.append("fit_after_recompact")
                return OverflowRecovery(
                    fitted=True,
                    steps=tuple(steps),
                    summary_message=result.summary_message,
                    active_override=tuple(post_collapsed) if n2 else None,
                )
            # Post-recompact has no anchor (1.0x local), matching ContextAssembler directly.
            outcome: TrimOutcome = await _run_for_messages(
                post_collapsed,
                trim_history_to_fit,
                post_collapsed,
                budget.target_tokens,
                preserve_summary=True,
                image_budget=image_budget,
            )
            if outcome.rounds_dropped:
                steps.append(f"drop_rounds:{outcome.rounds_dropped}")
            if outcome.steps_dropped:
                steps.append(f"drop_steps:{outcome.steps_dropped}")
            if outcome.remaining_tokens <= budget.target_tokens:
                fitted = True
                steps.append("fit_after_recompact")
            elif outcome.remaining_tokens <= budget.c_available:
                fitted = True
                steps.append("recompact_above_target")
                logger.warning(
                    "compaction.recompact_above_target",
                    remaining_ctx_size=outcome.remaining_tokens,
                    target=budget.target_tokens,
                    window=budget.c_available,
                )
            else:
                fitted = False
                steps.append("still_over_after_recompact")
            return OverflowRecovery(
                fitted=fitted,
                steps=tuple(steps),
                summary_message=result.summary_message,
                active_override=tuple(outcome.messages),
            )

        steps.append(f"recompact_failed:{result.reason}")
        if tokens_fit:
            return OverflowRecovery(
                fitted=True,
                steps=tuple(steps),
                active_override=tuple(collapsed_view) if n else None,
            )
        return await self._degrade_collapsed(
            collapsed_view,
            budget,
            steps,
            measured_total=accounting.total_tokens,
            system_prompt=system_prompt,
            session_context_prompt=session_context_prompt,
            tools=tools,
            model_id=model_id,
            allow_usage_anchor=allow_usage_anchor,
            replay_blocks_active=replay_blocks_active,
            image_budget=image_budget,
        )

    async def _degrade_collapsed(
        self,
        collapsed_view: list[UnifiedMessage],
        budget: ContextBudget,
        steps: list[str],
        *,
        measured_total: int | None = None,
        system_prompt: str = "",
        session_context_prompt: str = "",
        tools: list[dict[str, Any]] | None = None,
        model_id: str | None = None,
        allow_usage_anchor: bool = True,
        replay_blocks_active: bool = False,
        image_budget: ImageBudgetPolicy | None = None,
    ) -> OverflowRecovery:
        """SCMP-15: fold + O(N) two-stage trim toward trigger (view only)."""
        local_total = budget.fixed_prompt_tokens + await _run_for_messages(
            collapsed_view, estimate_messages_tokens, collapsed_view, image_budget=image_budget
        )
        effective_measured = local_total if measured_total is None else measured_total
        target_trigger = _scale_history_budget(
            budget.total_trigger_budget,
            budget.fixed_prompt_tokens,
            local_total=local_total,
            measured_total=effective_measured,
        )
        target_available = _scale_history_budget(
            budget.total_input_budget,
            budget.fixed_prompt_tokens,
            local_total=local_total,
            measured_total=effective_measured,
        )
        outcome: TrimOutcome = await _run_for_messages(
            collapsed_view,
            trim_history_to_fit,
            collapsed_view,
            target_trigger,
            preserve_summary=True,
            summary_fallback_max_tokens=target_available,
            image_budget=image_budget,
        )
        if outcome.rounds_dropped:
            steps.append(f"degrade_drop_rounds:{outcome.rounds_dropped}")
        if outcome.steps_dropped:
            steps.append(f"degrade_drop_steps:{outcome.steps_dropped}")
        if outcome.dropped_summary:
            steps.append("degrade_drop_summary")
        final_acc, _ = await _run_for_messages(
            outcome.messages,
            estimate_context_tokens,
            outcome.messages,
            fixed_tokens=budget.fixed_prompt_tokens,
            system_prompt=system_prompt,
            session_context_prompt=session_context_prompt,
            tools=tools,
            model_id=model_id,
            allow_usage_anchor=allow_usage_anchor,
            replay_blocks_active=replay_blocks_active,
            image_budget=image_budget,
            build_snapshot=False,
        )
        if final_acc.total_tokens <= budget.total_trigger_budget:
            steps.append("fit_after_degrade")
            return OverflowRecovery(
                fitted=True,
                steps=tuple(steps),
                active_override=tuple(outcome.messages),
            )
        if final_acc.total_tokens <= budget.total_input_budget:
            steps.append("degrade_above_trigger")
            logger.warning(
                "compaction.degrade_above_trigger",
                remaining_ctx_size=final_acc.total_tokens,
                trigger=budget.total_trigger_budget,
                window=budget.total_input_budget,
            )
            return OverflowRecovery(
                fitted=True,
                steps=tuple(steps),
                active_override=tuple(outcome.messages),
            )
        steps.append("still_over_after_degrade")
        return OverflowRecovery(
            fitted=False,
            steps=tuple(steps),
            active_override=tuple(outcome.messages),
        )

    def _prepare_summarize_payload(
        self,
        prefix: list[UnifiedMessage],
        *,
        full_active: list[UnifiedMessage] | None = None,
        is_update: bool = False,
        has_verbatim_tail: bool = False,
        reuse_prefix: bool = True,
        system_prompt: str = "",
        session_context_prompt: str = "",
        wire_tools: list[dict[str, Any]] | None,
        max_input: int,
        image_budget: ImageBudgetPolicy | None = None,
        allow_full_active: bool = True,
        strip_reasoning: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None, int, int, bool, bool]:
        tools_tokens = estimate_tools_tokens(wire_tools)
        effective_tools = wire_tools

        def _render_prompts(*, tail_included: bool, omitted_count: int) -> tuple[str, str, str]:
            body = build_summarization_prompt(
                is_update=is_update,
                has_verbatim_tail=has_verbatim_tail,
                tail_included=tail_included,
                omitted_count=omitted_count,
            )
            sys_text = system_prompt if reuse_prefix else body
            inst_text = (
                f"{body}\n\n{_SUMMARIZE_INSTRUCTION}" if reuse_prefix else _SUMMARIZE_INSTRUCTION
            )
            fixed_text = f"{sys_text}\n\n{inst_text}"
            if session_context_prompt:
                fixed_text = f"{fixed_text}\n\n{session_context_prompt}"
            return sys_text, inst_text, fixed_text

        # Single-timeline fast path: feed full active history (prefix + tail) when it
        # fits max_input with zero drops and without sacrificing tools/KV cache.
        if allow_full_active and full_active is not None and len(full_active) > len(prefix):
            sys_full, inst_full, fixed_full = _render_prompts(tail_included=True, omitted_count=0)
            if estimate_tokens(fixed_full) + tools_tokens < max_input:
                collapsed_full, projected_full = collapse_large_tool_results(
                    full_active,
                    max_chars=self._compression.tool_result_max_chars,
                    preview_chars=self._compression.tool_result_preview_chars,
                    round_max_chars=self._compression.tool_result_round_max_chars,
                )
                full_tokens = estimate_messages_tokens(
                    collapsed_full,
                    system_prompt=fixed_full,
                    image_budget=image_budget,
                )
                if full_tokens + tools_tokens <= max_input:
                    messages = _summarize_request_messages(
                        collapsed_full,
                        system_content=sys_full,
                        session_context_prompt=session_context_prompt,
                        instruction=inst_full,
                        strip_reasoning=strip_reasoning,
                    )
                    return messages, effective_tools, 0, projected_full, True, False

        sys_text, inst_text, fixed_prompt = _render_prompts(tail_included=False, omitted_count=0)
        fixed_text_tokens = estimate_tokens(fixed_prompt)
        if effective_tools and fixed_text_tokens + tools_tokens >= max_input:
            effective_tools = None
            tools_tokens = 0
        if fixed_text_tokens + tools_tokens >= max_input:
            raise RuntimeError("summarize_prompt_exceeds_model_budget")
        working, drops, projected = prepare_summarize_input(
            prefix,
            system_prompt=fixed_prompt,
            max_input_tokens=max_input,
            max_chars=self._compression.tool_result_max_chars,
            preview_chars=self._compression.tool_result_preview_chars,
            round_max_chars=self._compression.tool_result_round_max_chars,
            max_drops=MAX_SUMMARIZE_DROP_RETRIES,
            extra_fixed_tokens=tools_tokens + _OMITTED_NOTICE_TOKEN_MARGIN,
            image_budget=image_budget,
        )
        summary_rewrote_tools = any(
            isinstance(m.metadata.get("tool_result_preview"), dict)
            and bool(m.metadata["tool_result_preview"].get("summary_compacted"))
            for m in working
        )
        if drops > 0:
            sys_text, inst_text, fixed_prompt = _render_prompts(
                tail_included=False,
                omitted_count=drops,
            )
        summarize_tokens = estimate_messages_tokens(
            working,
            system_prompt=fixed_prompt,
            image_budget=image_budget,
        )
        if summarize_tokens + tools_tokens > max_input and effective_tools:
            # Drop tools before failing if history alone fits the model window.
            effective_tools = None
            tools_tokens = 0
        if summarize_tokens + tools_tokens > max_input:
            raise RuntimeError("summarize_input_still_over_budget")
        messages = _summarize_request_messages(
            working,
            system_content=sys_text,
            session_context_prompt=session_context_prompt,
            instruction=inst_text,
            strip_reasoning=strip_reasoning,
        )
        return messages, effective_tools, drops, projected, False, summary_rewrote_tools

    async def _summarize(
        self,
        prefix: list[UnifiedMessage],
        *,
        full_active: list[UnifiedMessage] | None = None,
        is_update: bool = False,
        has_verbatim_tail: bool = False,
        input_shrink_factor: float = 1.0,
        session_id: str,
        system_prompt: str = "",
        session_context_prompt: str = "",
        tools: list[dict[str, Any]] | None = None,
        user_context: dict[str, Any] | None,
        model_override: str | None,
        personal_access: PersonalModelAccess | None,
        username: str = "",
        project_id: str | None = None,
        static_system_prefix: str = "",
        anthropic_turn_blocks: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
        responses_turn_items: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
        strip_images: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        personal = bool(model_override and model_override.startswith(PERSONAL_PREFIX))
        credentialed = self._llm_pool.credentialed_providers()
        if not personal and not credentialed:
            raise RuntimeError("no_credentialed_llm")
        reuse_prefix = bool(system_prompt.strip())
        base_prompt = build_summarization_prompt(
            is_update=is_update,
            has_verbatim_tail=has_verbatim_tail,
            tail_included=bool(full_active and len(full_active) > len(prefix)),
        )
        system_content = system_prompt if reuse_prefix else base_prompt
        effective_session_ctx = session_context_prompt if reuse_prefix else ""
        route_instruction = (
            f"{base_prompt}\n\n{_SUMMARIZE_INSTRUCTION}" if reuse_prefix else _SUMMARIZE_INSTRUCTION
        )
        candidate_tools = list(tools) if (reuse_prefix and tools) else None

        # Summarization follows the active turn's resolved model (preserving BYOK isolation).
        effective_override = model_override
        ctx_dict = dict(user_context or {})
        effective_username = username or str(ctx_dict.get("username") or "")
        effective_project_id = (
            project_id
            if project_id is not None
            else (str(ctx_dict.get("project_id") or "") or None)
        )
        ctx = QueryContext(
            session_id=session_id,
            user_input="Produce the handoff summary now.",
            system_prompt=system_content,
            session_context_prompt=effective_session_ctx,
            tools=[],
            user_context=ctx_dict,
            model_override=effective_override,
            sticky_model_id=latest_assistant_model_id(
                full_active if full_active is not None else prefix
            ),
            tool_policy=ToolPolicy(),
            username=effective_username,
            project_id=effective_project_id,
        )
        # Route on collapsed view so ModelRouter never tokenizes multi-MB raw tool stdout.
        route_source = full_active if (full_active and not strip_images) else prefix
        collapsed_for_route, _ = await _run_for_messages(route_source, self._collapse, route_source)
        route_messages = await _run_for_messages(
            collapsed_for_route,
            _summarize_request_messages,
            collapsed_for_route,
            system_content=system_content,
            session_context_prompt=effective_session_ctx,
            instruction=route_instruction,
        )
        built = BuiltContext(
            messages=route_messages,
            tools=candidate_tools or [],
            diagnostics={"compaction": True},
        )
        resolved = (
            await self._model_router.resolve_for(
                ctx, built, self._llm_pool, personal_access=personal_access
            )
            if personal
            else await _run_for_messages(
                collapsed_for_route,
                self._model_router.resolve,
                ctx,
                built,
                credentialed_providers=credentialed,
            )
        )
        if (
            resolved.provider_id == "scripted"
            or "scripted" in resolved.route_reason
            or resolved.route_reason == "platform_fallback"
        ):
            raise RuntimeError("llm_unavailable_scripted_fallback")

        last_payload_meta: dict[str, Any] = {
            "drops": 0,
            "projected": 0,
            "wire_tools": candidate_tools,
            "tail_included": False,
            "summary_rewrote_tools": False,
        }

        async def _prepare_for_model(
            target: ResolvedModel,
            *,
            allow_tools: bool = True,
            force_strip_images: bool = strip_images,
            allow_full_active: bool = not strip_images,
            shrink_factor: float = 1.0,
            strip_reasoning: bool = False,
        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None]:
            target_image_budget = (
                ImageBudgetPolicy(accepts_images=False)
                if force_strip_images
                else self._summarize_image_policy(target)
            )
            base_shrink = min(1.0, max(0.25, float(input_shrink_factor)))
            effective_max_input = max(256, int(target.context_window * base_shrink * shrink_factor))
            offload_source = full_active if (allow_full_active and full_active) else prefix
            (
                messages,
                wire_tools,
                drops,
                projected,
                tail_included,
                summary_rewrote_tools,
            ) = await _run_for_messages(
                offload_source,
                self._prepare_summarize_payload,
                prefix,
                full_active=full_active,
                is_update=is_update,
                has_verbatim_tail=has_verbatim_tail,
                reuse_prefix=reuse_prefix,
                system_prompt=system_prompt,
                session_context_prompt=effective_session_ctx,
                wire_tools=candidate_tools if allow_tools else None,
                max_input=effective_max_input,
                image_budget=target_image_budget,
                allow_full_active=allow_full_active,
                strip_reasoning=strip_reasoning,
            )
            messages = await self._project_summarize_messages(
                messages,
                target,
                session_id=session_id,
                user_context=user_context,
                image_budget=target_image_budget,
                strip_images=force_strip_images,
            )
            last_payload_meta["drops"] = drops
            last_payload_meta["projected"] = projected
            last_payload_meta["wire_tools"] = wire_tools
            last_payload_meta["tail_included"] = tail_included
            last_payload_meta["summary_rewrote_tools"] = summary_rewrote_tools
            return messages, wire_tools

        async def _invoke_once(
            *,
            target_resolved: ResolvedModel,
            allow_tools: bool,
            force_strip_images: bool,
            allow_full_active: bool,
            shrink_factor: float = 1.0,
            disable_thinking: bool = False,
            excluded_models: frozenset[str] = frozenset(),
            initial_switches: int = 0,
        ):
            call_built = (
                built
                if allow_tools
                else BuiltContext(
                    messages=route_messages,
                    tools=[],
                    diagnostics={"compaction": True},
                )
            )
            return await invoke_auxiliary_llm(
                pool=self._llm_pool,
                router=self._model_router,
                ctx=ctx,
                built=call_built,
                resolved=target_resolved,
                prepare_payload=lambda target: _prepare_for_model(
                    target,
                    allow_tools=allow_tools,
                    force_strip_images=force_strip_images,
                    allow_full_active=allow_full_active,
                    shrink_factor=shrink_factor,
                    strip_reasoning=disable_thinking,
                ),
                retry_config=self._llm_retry,
                fallback_config=self._llm_fallback,
                usage_meter=self._usage_meter,
                username=effective_username,
                project_id=effective_project_id,
                personal=personal,
                max_output_cap=self._compaction.summarize_max_output_tokens,
                static_system_prefix=static_system_prefix if reuse_prefix else "",
                anthropic_turn_blocks=anthropic_turn_blocks,
                responses_turn_items=responses_turn_items,
                disable_thinking=disable_thinking,
                excluded_models=excluded_models,
                initial_switches=initial_switches,
            )

        stripped_images = strip_images
        thinking_disabled = False
        active_shrink_factor = 1.0
        try:
            outcome = await _invoke_once(
                target_resolved=resolved,
                allow_tools=True,
                force_strip_images=strip_images,
                allow_full_active=not strip_images,
            )
        except Exception as exc:
            if (
                not stripped_images
                and wire_has_images(route_messages)
                and is_image_budget_exceeded(exc)
            ):
                stripped_images = True
                logger.warning(
                    "compaction.summarize_strip_images_retry",
                    session_id=session_id,
                    model=resolved.model_id,
                    error=str(exc),
                )
                outcome = await _invoke_once(
                    target_resolved=resolved,
                    allow_tools=False,
                    force_strip_images=True,
                    allow_full_active=False,
                )
            elif is_context_overflow(exc):
                outcome = None
                last_exc: Exception = exc
                # If Attempt 1 sent full_active or tools, shed tail & tools at 1.0 first
                # before shrinking max_input and dropping older prefix rounds.
                shrink_ladder = (
                    (1.0, *_OVERFLOW_SHRINK_STEPS)
                    if (last_payload_meta["tail_included"] or last_payload_meta["wire_tools"])
                    else _OVERFLOW_SHRINK_STEPS
                )
                for factor in shrink_ladder:
                    logger.warning(
                        "compaction.summarize_overflow_shrink_retry",
                        session_id=session_id,
                        model=resolved.model_id,
                        shrink_factor=factor,
                        error=str(last_exc),
                    )
                    try:
                        outcome = await _invoke_once(
                            target_resolved=resolved,
                            allow_tools=False,
                            force_strip_images=stripped_images,
                            allow_full_active=False,
                            shrink_factor=factor,
                        )
                        active_shrink_factor = factor
                        break
                    except Exception as shrink_exc:
                        last_exc = shrink_exc
                        if not is_context_overflow(shrink_exc):
                            raise
                if outcome is None:
                    raise last_exc from None
            else:
                raise

        # If the model attempted tool calls instead of producing summary text
        # when tools were passed for prefix-cache alignment, retry once tool-free.
        # Skip when finish_reason == "length" so thinking-exhausted responses go
        # directly to the single disable_thinking retry below.
        if (
            outcome.finish_reason != "length"
            and (not outcome.content or outcome.called_tools)
            and last_payload_meta["wire_tools"]
        ):
            outcome = await _invoke_once(
                target_resolved=outcome.resolved_model,
                allow_tools=False,
                force_strip_images=stripped_images,
                allow_full_active=bool(last_payload_meta["tail_included"]),
                shrink_factor=active_shrink_factor,
                excluded_models=outcome.tried_models,
                initial_switches=outcome.switches_used,
            )

        # If a thinking-enabled model exhausted max_output_tokens mid-summary,
        # retry once with thinking disabled so we never persist truncated prose.
        if outcome.finish_reason == "length" and outcome.resolved_model.thinking == "enabled":
            thinking_disabled = True
            logger.warning(
                "compaction.summarize_length_retry_disable_thinking",
                session_id=session_id,
                model=outcome.resolved_model.model_id,
            )
            outcome = await _invoke_once(
                target_resolved=outcome.resolved_model,
                allow_tools=False,
                force_strip_images=stripped_images,
                allow_full_active=False,
                shrink_factor=active_shrink_factor,
                disable_thinking=True,
                excluded_models=outcome.tried_models,
                initial_switches=outcome.switches_used,
            )

        content = outcome.content
        final_resolved = outcome.resolved_model
        if any(marker in content for marker in _STUB_MARKERS):
            raise RuntimeError("llm_stub_response")
        prefix_cache_reused = bool(
            reuse_prefix
            and not stripped_images
            and not thinking_disabled
            and last_payload_meta["drops"] == 0
            and not last_payload_meta["summary_rewrote_tools"]
            and final_resolved.model_id == resolved.model_id
            and (not candidate_tools or bool(last_payload_meta["wire_tools"]))
        )
        route_meta = {
            "model_id": final_resolved.model_id,
            "provider_id": final_resolved.provider_id,
            "selection_source": final_resolved.selection_source,
            "route_reason": final_resolved.route_reason,
            "finish_reason": outcome.finish_reason,
            "summarize_rounds_dropped": last_payload_meta["drops"],
            "summarize_tool_results_projected": last_payload_meta["projected"],
            "summarize_prefix_cache_reused": prefix_cache_reused,
            "summarize_tail_included": bool(last_payload_meta["tail_included"]),
        }
        return content, route_meta

    def _summarize_image_policy(self, resolved: ResolvedModel) -> ImageBudgetPolicy:
        """Single source of truth for summarize-request image caps and budgeting."""
        catalog = self._model_catalog
        model = catalog.get_model(resolved.model_id) if catalog is not None else None
        accepts = bool(model is not None and model.accepts_images())
        max_images = model.max_images_per_request if model is not None else None
        return ImageBudgetPolicy(
            accepts_images=accepts,
            max_images=max_images,
            max_image_bytes=self._max_request_image_bytes,
        )

    async def _project_summarize_messages(
        self,
        messages: list[dict[str, Any]],
        resolved: ResolvedModel,
        *,
        session_id: str,
        user_context: dict[str, Any] | None,
        image_budget: ImageBudgetPolicy | None = None,
        strip_images: bool = False,
    ) -> list[dict[str, Any]]:
        catalog = self._model_catalog
        model = catalog.get_model(resolved.model_id) if catalog is not None else None
        policy = image_budget or self._summarize_image_policy(resolved)
        describe = analysis_pointer_for(analyzed_image_refs(self._context.get_all(session_id)))
        detail = model.default_image_detail if model is not None else "auto"
        ctx_dict = dict(user_context or {})
        outcome = await prepare_outbound_messages(
            messages,
            accepts_images=policy.accepts_images,
            storage_root=self._storage_root,
            workspace_scope=workspace_scope_from(ctx_dict),
            user_id=str(ctx_dict.get("user_id") or "") or None,
            config=self._multimodal,
            cache=self._image_cache,
            max_request_image_bytes=self._max_request_image_bytes,
            max_images=policy.max_images,
            detail=detail,
            describe=describe,
            historical_fallback=summarized_image_text if strip_images else historical_image_text,
        )
        return outcome.messages

    def _default_budget(self, system_prompt: str) -> ContextBudget:
        return make_budget(
            context_window=self._compression.context_window,
            system_prompt=system_prompt,
            trigger_ratio=self._compression.trigger_ratio,
            target_ratio=self._compression.target_ratio,
        )


def _summarize_request_messages(
    messages: list[UnifiedMessage],
    *,
    system_content: str = SUMMARIZATION_PROMPT.strip(),
    session_context_prompt: str = "",
    instruction: str,
    strip_reasoning: bool = False,
) -> list[dict[str, Any]]:
    """Prefix wire for the summarizer; mirrors ContextAssembler._with_prefix."""
    prefix: list[dict[str, Any]] = [{"role": "system", "content": system_content}]
    if session_context_prompt:
        prefix.append({"role": "user", "content": session_context_prompt})
    history_wire = openai_wire_history(messages)
    if strip_reasoning:
        history_wire = [
            {k: v for k, v in item.items() if k != "reasoning_content"} for item in history_wire
        ]
    return [
        *prefix,
        *history_wire,
        {"role": "user", "content": instruction},
    ]


def _scale_history_budget(
    total_budget: int,
    fixed_prompt_tokens: int,
    *,
    local_total: int,
    measured_total: int,
) -> int:
    """Translate a calibrated/anchored total budget into a local history-token budget.

    Solving ``(fixed + history) / ratio <= total_budget`` gives
    ``history <= total_budget * ratio - fixed``.
    """
    if measured_total > local_total > 0:
        ratio = local_total / measured_total
        return max(0, int(total_budget * ratio) - fixed_prompt_tokens)
    return max(0, total_budget - fixed_prompt_tokens)


def _has_substantive_messages(messages: list[UnifiedMessage]) -> bool:
    """True when ``messages`` contains real content beyond prior summaries / restores."""
    return any(
        item.message_type != MessageType.COMPACTION_SUMMARY
        and not item.metadata.get(SKILL_RESTORE_META)
        and not item.metadata.get(TODO_RESTORE_META)
        and not item.metadata.get(PERSONAL_MEMORY_META)
        and not item.metadata.get(PLUGIN_CONTEXT_META)
        for item in messages
    )


def _format_summary_content(summary_body: str, anchors_block: str = "") -> str:
    base = f"{SUMMARY_PREFIX.strip()}\n\n{summary_body.strip()}"
    if not anchors_block.strip():
        return base
    return f"{base}\n\n{anchors_block.strip()}"


def _assemble_checkpoint_content(
    summary_body: str,
    *,
    anchors: Any,
    target_tokens: int,
) -> tuple[str, int]:
    """Combine LLM summary + deterministic anchors without overflowing ``target_tokens``."""
    base_content = _format_summary_content(summary_body)
    anchors_block = render_compaction_anchors(anchors)
    if not anchors_block:
        return base_content, estimate_tokens(base_content)
    full_content = _format_summary_content(summary_body, anchors_block)
    full_tokens = estimate_tokens(full_content)
    if full_tokens <= target_tokens:
        return full_content, full_tokens
    # Trim verbose verbatim user request before shedding compact file/job anchors.
    compact_block = render_compaction_anchors(anchors, include_user_request=False)
    if compact_block:
        compact_content = _format_summary_content(summary_body, compact_block)
        compact_tokens = estimate_tokens(compact_content)
        if compact_tokens <= target_tokens:
            return compact_content, compact_tokens
    return base_content, estimate_tokens(base_content)


def estimate_active_tokens(
    context: MessageContext,
    *,
    session_id: str,
    system_prompt: str = "",
) -> int:
    active = slice_active_history(context.get_all(session_id))
    return estimate_messages_tokens(active, system_prompt=system_prompt)
