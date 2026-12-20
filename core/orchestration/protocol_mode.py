"""Resolve effective tool-calling mode from query context."""

from __future__ import annotations

from core.config.models import OrchestrationConfig
from core.orchestration.query_context import QueryContext


def effective_tool_calling_mode(ctx: QueryContext, config: OrchestrationConfig) -> str:
    if ctx.resolved_model is not None:
        mode = ctx.resolved_model.tool_calling_mode
    else:
        mode = config.tool_calling_mode
    if mode not in {"generic", "openai", "anthropic"}:
        return "generic"
    return mode
