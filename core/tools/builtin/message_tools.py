"""Message retrieval tools — retrieve full tool outputs collapsed during compression."""

from __future__ import annotations

from collections.abc import AsyncIterator

from core.messages.compression.tokens import estimate_tokens
from core.messages.models import MessageType
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput

DEFAULT_EXPAND_MAX_CHARS = 262_144
DEFAULT_EXPAND_MAX_TOKENS = 25_000


class ExpandToolResultTool:
    """Fetch the full, un-collapsed output of an earlier tool result by message id.

    When context compression collapses a large tool result it leaves a
    ``[tool-result-collapsed ... expand_tool_result(message_id="...")]`` pointer.
    The model calls this tool with that id to retrieve the original output on
    demand. Retrieval is strictly scoped to the current session (the store is
    queried by ``ctx.session_id``), so cross-session reads are impossible.

    Retrieval is **bounded**: a single call returns at most
    ``max_chars`` / ``max_tokens`` from the requested ``offset``; the rest is
    paged via ``offset``/``limit``. This guarantees a retrieved result can never
    blow the context window, and (being exempt from collapse) never triggers an
    expand → collapse → expand loop.
    """

    name = "expand_tool_result"
    description = (
        "Read paged un-collapsed output from a [tool-result-collapsed ...] pointer (read-only)."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=30.0,
    )

    def __init__(
        self,
        *,
        max_chars: int = DEFAULT_EXPAND_MAX_CHARS,
        max_tokens: int = DEFAULT_EXPAND_MAX_TOKENS,
    ) -> None:
        self._max_chars = max(1, max_chars)
        self._max_tokens = max(1, max_tokens)

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "message_id": {
                    "type": "string",
                    "description": "ID from collapsed pointer",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "0-based char offset",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Max chars (capped by retrieval window)",
                },
            },
            "required": ["message_id"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        message_id = str(parameters.get("message_id") or "").strip()
        if not message_id:
            yield ToolOutput(
                summary="missing message_id",
                details="message_id is required.",
                is_error=True,
            )
            return
        store = ctx.turn_capabilities.message_store
        if store is None or not hasattr(store, "get_by_id"):
            yield ToolOutput(
                summary="unavailable",
                details="Message store is not available in this context.",
                is_error=True,
            )
            return
        message = await store.get_by_id(ctx.session_id, message_id)
        if message is None or message.session_id != ctx.session_id:
            yield ToolOutput(
                summary="not found",
                details=f"No tool result with message_id={message_id} in this session.",
                is_error=True,
            )
            return
        if message.message_type != MessageType.TOOL_RESULT:
            yield ToolOutput(
                summary="not a tool result",
                details=f"Message {message_id} is not a tool result.",
                is_error=True,
            )
            return

        content = message.tool_result or message.content
        total = len(content)
        offset = _clamp_int(parameters.get("offset"), lo=0, hi=total, default=0)
        limit = parameters.get("limit")
        requested_end = total if limit is None else min(total, offset + max(1, _to_int(limit, 1)))
        # Char cap, then token cap (best-effort proportional trim for CJK-heavy text).
        end = min(requested_end, offset + self._max_chars)
        window = content[offset:end]
        window_tokens = estimate_tokens(window)
        if window and window_tokens > self._max_tokens:
            approx = max(1, int(len(window) * self._max_tokens / window_tokens))
            window = window[:approx]
            end = offset + len(window)

        if end < total or offset > 0:
            window += (
                f"\n[expand_tool_result: showing chars {offset}-{end} of {total}. "
                f"Call again with offset={end} to continue.]"
            )
        yield ToolOutput(
            summary=f"Expanded tool result {message_id} (chars {offset}-{end}/{total})",
            details=window,
        )


def _to_int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _clamp_int(value: object, *, lo: int, hi: int, default: int) -> int:
    return max(lo, min(hi, _to_int(value, default)))
