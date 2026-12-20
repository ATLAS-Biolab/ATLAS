"""Truncation / incomplete tool-call recovery.

Incomplete calls stay on the assistant message. ToolExecutor pairs each one
with a synthetic tool_result and skips execution. This module
only recovers ``finish_reason=length`` when there is no tool call to pair:
queue a continue prompt so the loop does not treat the cut-off text as a
final answer.
"""

from __future__ import annotations

from core.messages.parsed import ParsedOutput, ToolCall
from core.orchestration.query_context import QueryContext

_LENGTH = (
    "Output token limit hit. Resume directly — no apology, no recap. "
    "Pick up mid-thought if that is where the cut happened. "
    "Continue by emitting complete tool calls — one file per call — not a "
    "description of the intended write. For a large file, file_write a first "
    "slice then file_edit to append; do not recap."
)


class TruncationRepair:
    LENGTH_CONTINUE_PROMPT = _LENGTH
    REPAIR_PROMPT = _LENGTH

    def handle(self, ctx: QueryContext, parsed: ParsedOutput) -> ParsedOutput:
        # Calls (complete or incomplete) are kept; the executor pairs results.
        if parsed.tool_calls:
            return parsed
        if parsed.finish_reason != "length":
            return parsed
        if ctx.repair_budget_left():
            ctx.queue_repair_prompt(self.LENGTH_CONTINUE_PROMPT)
            ctx.consume_repair_budget()
        return parsed

    @staticmethod
    def mark_incomplete_from_raw(parsed: ParsedOutput) -> ParsedOutput:
        """Helper for parsers to flag partial tool calls."""
        repaired: list[ToolCall] = []
        for call in parsed.tool_calls:
            if call.raw and call.raw.endswith("..."):
                repaired.append(
                    ToolCall(
                        tool_name=call.tool_name,
                        parameters=call.parameters,
                        tool_call_id=call.tool_call_id,
                        is_incomplete=True,
                        raw=call.raw,
                    )
                )
            else:
                repaired.append(call)
        parsed.tool_calls = repaired
        return parsed
