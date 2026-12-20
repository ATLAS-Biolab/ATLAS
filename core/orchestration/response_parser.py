"""Response parsing via protocol layer."""

from __future__ import annotations

from core.config.models import OrchestrationConfig
from core.messages.compression.usage_anchor import USAGE_ANCHOR_META
from core.messages.continue_rail import extract_continue_rail
from core.messages.models import MessageType, UnifiedMessage
from core.messages.parsed import ParsedOutput, RawResponse
from core.messages.protocol.anthropic import AnthropicParser
from core.messages.protocol.generic import GenericParser
from core.messages.protocol.openai import OpenAIParser
from core.orchestration.protocol_mode import effective_tool_calling_mode
from core.orchestration.query_context import QueryContext


class ResponseParser:
    def __init__(self, *, config: OrchestrationConfig) -> None:
        self._config = config
        self._parsers = {
            "generic": GenericParser(),
            "openai": OpenAIParser(),
            "anthropic": AnthropicParser(),
        }

    def parse(self, ctx: QueryContext, raw: RawResponse) -> ParsedOutput:
        mode = effective_tool_calling_mode(ctx, self._config)
        parser = self._parsers.get(mode, GenericParser())
        parsed = parser.parse(session_id=ctx.session_id, raw=raw)
        if ctx.round_message_id:
            for idx, message in enumerate(parsed.persist):
                if message.message_type == MessageType.ASSISTANT_RESPONSE:
                    parsed.persist[idx] = message.model_copy(update={"id": ctx.round_message_id})
                    break
        parsed.persist = [_apply_continue_rail(message) for message in parsed.persist]
        if parsed.persist:
            trace_patch: dict[str, object] = {}
            finish_reason = parsed.finish_reason or raw.finish_reason
            if finish_reason:
                trace_patch["finish_reason"] = finish_reason
            if raw.latency_ms is not None:
                trace_patch["duration_ms"] = raw.latency_ms
            if (
                raw.prompt_tokens
                or raw.completion_tokens
                or raw.cached_tokens
                or raw.reasoning_tokens
            ):
                usage_meta: dict[str, int] = {
                    "prompt_tokens": raw.prompt_tokens,
                    "completion_tokens": raw.completion_tokens,
                }
                if raw.cached_tokens:
                    usage_meta["cached_tokens"] = raw.cached_tokens
                if raw.reasoning_tokens:
                    usage_meta["reasoning_tokens"] = raw.reasoning_tokens
                trace_patch["usage"] = usage_meta
            if trace_patch:
                # Attach LLM span metadata to the assistant row (GenericParser may emit
                # [ASSISTANT_RESPONSE, TOOL_CALL] and strip TOOL_CALL on the final turn).
                trace_idx = next(
                    (
                        idx
                        for idx, message in enumerate(parsed.persist)
                        if message.message_type == MessageType.ASSISTANT_RESPONSE
                    ),
                    len(parsed.persist) - 1,
                )
                target = parsed.persist[trace_idx]
                parsed.persist[trace_idx] = target.model_copy(
                    update={"metadata": {**target.metadata, **trace_patch}}
                )
            if raw.usage_anchor:
                last = parsed.persist[-1]
                parsed.persist[-1] = last.model_copy(
                    update={
                        "metadata": {
                            **last.metadata,
                            USAGE_ANCHOR_META: {
                                **raw.usage_anchor,
                                "assistant_span": len(parsed.persist),
                            },
                        }
                    }
                )
        return parsed


def _apply_continue_rail(message: UnifiedMessage) -> UnifiedMessage:
    """Move the rail markers out of canonical content into metadata.

    Stripping happens before persistence so the markers never come back as
    context on the next iteration. Only a final assistant turn (no tool calls)
    gets a rendered rail; markers on a tool-calling turn are dropped silently.
    """
    if "---" not in message.content:
        return message
    parsed = extract_continue_rail(message.content)
    if parsed.visible == message.content:
        return message

    fields: dict[str, object] = {"content": parsed.visible}
    if message.display_content:
        fields["display_content"] = extract_continue_rail(message.display_content).visible
    is_final = message.message_type == MessageType.ASSISTANT_RESPONSE and not message.tool_calls
    if parsed.rail is not None and is_final:
        metadata = dict(message.metadata)
        data = dict(metadata.get("data") or {})
        data["continue_rail"] = parsed.rail.to_dict()
        metadata["data"] = data
        fields["metadata"] = metadata
    return message.model_copy(update=fields)
