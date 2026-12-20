"""Context assembly over active semantic history with eager tool-result collapse."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from core.config.models import CompressionConfig, OrchestrationConfig
from core.messages.compaction.overflow import (
    ImageBudgetPolicy,
    collapse_large_tool_results,
)
from core.messages.compression import (
    ContextBudget,
    ContextOverBudgetError,
    ContextTokenAccounting,
    PromptSnapshot,
    estimate_context_tokens,
    estimate_message_tokens,
    estimate_tokens,
    estimate_tools_tokens,
)
from core.messages.context import MessageContext
from core.messages.models import MessageType, UnifiedMessage
from core.messages.protocol.images import wire_has_images
from core.messages.protocol.openai import openai_wire_history
from core.orchestration.query_context import QueryContext
from core.orchestration.tool_schema import tools_to_llm_schema
from core.prompts.directives import wrap_system_reminder


@dataclass
class BuiltContext:
    messages: list[dict]
    tools: list[dict]
    diagnostics: dict | None = None
    prompt_snapshot: PromptSnapshot | None = None
    packet_tokens: int | None = None
    has_images: bool = False


class ContextAssembler:
    def __init__(
        self,
        *,
        context: MessageContext,
        config: OrchestrationConfig,
    ) -> None:
        self._context = context
        self._config = config

    async def build(self, ctx: QueryContext) -> BuiltContext:
        if ctx.auxiliary_prompt_tokens <= 0:
            ctx.auxiliary_prompt_tokens = await self.estimate_auxiliary_prompt_tokens(ctx)
        return await self._build_semantic(ctx)

    async def estimate_auxiliary_prompt_tokens(self, ctx: QueryContext) -> int:
        """Estimate tool schemas and leading session context outside history."""
        tools = tools_to_llm_schema(ctx.tools)
        tooling = estimate_tools_tokens(tools)
        session_ctx = (
            estimate_tokens(ctx.session_context_prompt) if ctx.session_context_prompt else 0
        )
        return tooling + session_ctx

    def budget_for(self, ctx: QueryContext) -> ContextBudget:
        system_message = UnifiedMessage(
            session_id=ctx.session_id,
            message_type=MessageType.SYSTEM,
            content=ctx.system_prompt,
            display_content=ctx.system_prompt,
        )
        return self._budget(ctx, system_message)

    def image_budget_for(self, ctx: QueryContext) -> ImageBudgetPolicy:
        """Outbound image cap policy matching ``LlmCaller._prepare_messages``."""
        return ImageBudgetPolicy(
            accepts_images=ctx.accepts_images and not ctx.images_rejected_by_provider,
            max_images=ctx.max_images_per_request,
            max_image_bytes=self._config.multimodal.max_request_image_bytes,
        )

    async def _build_semantic(self, ctx: QueryContext) -> BuiltContext:
        """Render active history from latest COMPACTION_SUMMARY with eager tool collapse."""
        # The single pre-turn reducer (QuerySession._recover_semantic_overflow)
        # produces the fitted active view in ``semantic_active_override``. When
        # present, the assembler renders it. The eager tool-result collapse below
        # is idempotent (already-collapsed results are skipped), so it safely
        # covers mid-turn growth (tool results appended between iterations clear
        # the override) while never letting an oversized tool result reach the wire.
        pre_reduced = ctx.semantic_active_override is not None
        if pre_reduced:
            canonical = list(ctx.semantic_active_override)
        else:
            canonical = list(self._context.get_for_llm(ctx.session_id, active_only=True))
        has_ephemeral_repair = bool(ctx.repair_prompt)
        if ctx.repair_prompt:
            repair_content = wrap_system_reminder(ctx.repair_prompt)
            canonical.append(
                UnifiedMessage(
                    session_id=ctx.session_id,
                    message_type=MessageType.SYSTEM,
                    content=repair_content,
                    display_content="",
                )
            )
        system_message = UnifiedMessage(
            session_id=ctx.session_id,
            message_type=MessageType.SYSTEM,
            content=ctx.system_prompt,
            display_content=ctx.system_prompt,
        )
        budget = self._budget(ctx, system_message)
        image_budget = self.image_budget_for(ctx)
        comp = self._config.compression
        tools = tools_to_llm_schema(ctx.tools)
        model_id = ctx.resolved_model.selection_id if ctx.resolved_model is not None else None
        allow_anchor = ctx.reactive_shrink >= 1.0
        replay_blocks_active = ctx.has_replay_blocks(model_id)
        # Transient repair prompts are not persisted in MessageContext, so skip
        # capturing a usage anchor for that single request.
        build_snapshot = not has_ephemeral_repair
        recovery_steps = list(ctx.overflow_recovery_steps)
        # Eager, size-driven collapse (idempotent): no oversized tool result ever
        # reaches the wire, independent of the overall budget.
        if _should_offload_messages(canonical):
            canonical, n, accounting, snapshot, wire = await asyncio.to_thread(
                _prepare_semantic_wire,
                canonical,
                comp,
                budget,
                system_prompt=ctx.system_prompt,
                session_context_prompt=ctx.session_context_prompt,
                tools=tools,
                model_id=model_id,
                allow_usage_anchor=allow_anchor,
                replay_blocks_active=replay_blocks_active,
                image_budget=image_budget,
                build_snapshot=build_snapshot,
            )
        else:
            canonical, n, accounting, snapshot, wire = _prepare_semantic_wire(
                canonical,
                comp,
                budget,
                system_prompt=ctx.system_prompt,
                session_context_prompt=ctx.session_context_prompt,
                tools=tools,
                model_id=model_id,
                allow_usage_anchor=allow_anchor,
                replay_blocks_active=replay_blocks_active,
                image_budget=image_budget,
                build_snapshot=build_snapshot,
            )
        if n and not pre_reduced:
            recovery_steps.append(f"assemble_tool_collapse:{n}")
            ctx.semantic_active_override = canonical
        messages = self._with_prefix(ctx, wire)
        diagnostics = {
            "compaction_mode": "semantic",
            "compression_changed": bool(recovery_steps),
            "active_messages": len(canonical),
            "total_tokens": max(0, accounting.total_tokens - budget.fixed_prompt_tokens),
            "packet_tokens": accounting.total_tokens,
            "token_source": accounting.source,
            "budget": budget.c_available,
            "overflow_recovery": recovery_steps,
        }
        return BuiltContext(
            messages=messages,
            tools=tools,
            diagnostics=diagnostics,
            prompt_snapshot=snapshot,
            packet_tokens=accounting.total_tokens,
            has_images=wire_has_images(wire),
        )

    def _with_prefix(self, ctx: QueryContext, llm_messages: list[dict]) -> list[dict]:
        """Emit static system wire first, then optional per-session user context."""
        prefix: list[dict] = [{"role": "system", "content": ctx.system_prompt}]
        if ctx.session_context_prompt:
            prefix.append({"role": "user", "content": ctx.session_context_prompt})
        return [*prefix, *llm_messages]

    def _budget(self, ctx: QueryContext, system_message: UnifiedMessage) -> ContextBudget:
        comp = self._config.compression
        # Window is the conversation model's own window (single source of truth).
        # compression.context_window is only a last-resort fallback when no model
        # has been resolved yet (e.g. previews before routing).
        if ctx.resolved_model is not None:
            context_window = ctx.resolved_model.context_window
        else:
            context_window = comp.context_window
        system_prompt_tokens = estimate_message_tokens(system_message)
        if ctx.reactive_shrink < 1.0:
            # 收缩后仍要容得下固定提示，否则预算退化为 0 且无法解释。
            floor = system_prompt_tokens + max(0, ctx.auxiliary_prompt_tokens) + 1
            context_window = max(floor, int(context_window * ctx.reactive_shrink))
        return ContextBudget(
            a_in=context_window,
            b_system_prompt=system_prompt_tokens,
            b_auxiliary_prompt=ctx.auxiliary_prompt_tokens,
            trigger_ratio=comp.trigger_ratio,
            target_ratio=comp.target_ratio,
        )


_CPU_OFFLOAD_MIN_MESSAGES = 16
_CPU_OFFLOAD_MIN_CHARS = 16_384


def _should_offload_messages(messages: list[UnifiedMessage]) -> bool:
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


def _prepare_semantic_wire(
    canonical: list[UnifiedMessage],
    comp: CompressionConfig,
    budget: ContextBudget,
    *,
    system_prompt: str,
    session_context_prompt: str,
    tools: list[dict[str, Any]],
    model_id: str | None,
    allow_usage_anchor: bool,
    replay_blocks_active: bool,
    image_budget: ImageBudgetPolicy | None = None,
    build_snapshot: bool,
) -> tuple[list[UnifiedMessage], int, ContextTokenAccounting, PromptSnapshot | None, list[dict]]:
    collapsed, count = collapse_large_tool_results(
        canonical,
        max_chars=comp.tool_result_max_chars,
        preview_chars=comp.tool_result_preview_chars,
        round_max_chars=comp.tool_result_round_max_chars,
    )
    accounting, snapshot = estimate_context_tokens(
        collapsed,
        fixed_tokens=budget.fixed_prompt_tokens,
        system_prompt=system_prompt,
        session_context_prompt=session_context_prompt,
        tools=tools,
        model_id=model_id,
        allow_usage_anchor=allow_usage_anchor,
        replay_blocks_active=replay_blocks_active,
        image_budget=image_budget,
        build_snapshot=build_snapshot,
    )
    if accounting.total_tokens > budget.total_input_budget:
        raise ContextOverBudgetError(
            "Context still exceeds budget after tool collapse and recompaction; "
            "shorten the latest input or clear older turns"
        )
    wire = openai_wire_history(collapsed)
    return collapsed, count, accounting, snapshot, wire
