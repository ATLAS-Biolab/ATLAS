"""Layered doom-loop guard for repeated identical no-progress tool calls.

Protects every agent running on ``QuerySession`` (main chat, personal assistant,
subagents, job_wake, review, Dream) with a single mechanism and zero new wire
contracts:

- Tracks ``(canonical_tool_name, canonical_args)`` ignoring cosmetic ``remark``
  fields, plus the outcome fingerprint ``(is_error, sha256(content))``.
- Only counts calls that make **no progress**:
  - Consecutive identical calls that either fail (``is_error=True``) or return
    identical non-error output; OR
  - Repeated identical failing calls within the same turn without any
    intervening successful progress (catches 2-tool A->B->A->B error loops).
- Resets automatically whenever a call succeeds with new output or different
  arguments (so legitimate edit->test or growing-log reads never false-positive).
- Soft nudge at ``nudge_threshold`` (default 3): appends a concise directive to
  ``ToolResult.content`` telling the model to change approach.
- Hard block at ``block_threshold`` (default 5): short-circuits before execution
  with a paired ``ToolResult(is_error=True, extra_data={"code": "tool_loop_blocked"})``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from core.tools.base import ToolResult

DEFAULT_LOOP_NUDGE_THRESHOLD = 3
DEFAULT_LOOP_BLOCK_THRESHOLD = 5
_IGNORED_PARAM_KEYS = frozenset({"remark"})
_MAX_FINGERPRINT_CHARS = 8_192


def tool_call_signature(tool_name: str, parameters: dict[str, Any] | None) -> str:
    """Stable hash of canonical tool name + functional arguments (excluding ``remark``)."""
    filtered = {
        key: value for key, value in (parameters or {}).items() if key not in _IGNORED_PARAM_KEYS
    }
    encoded = json.dumps(
        filtered,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256(encoded.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"{tool_name}:{digest}"


def _outcome_signature(*, is_error: bool, content: str) -> str:
    sample = content.strip()[:_MAX_FINGERPRINT_CHARS]
    digest = hashlib.sha256(sample.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"{'err' if is_error else 'ok'}:{digest}"


@dataclass
class ToolLoopGuard:
    """Per-turn repeated-call detector shared across iterations of one turn."""

    nudge_threshold: int = DEFAULT_LOOP_NUDGE_THRESHOLD
    block_threshold: int = DEFAULT_LOOP_BLOCK_THRESHOLD
    _last_call_sig: str | None = field(default=None, init=False, repr=False)
    _last_outcome_sig: str | None = field(default=None, init=False, repr=False)
    _consecutive_streak: int = field(default=0, init=False, repr=False)
    _error_counts: dict[str, int] = field(default_factory=dict, init=False, repr=False)

    def _prior_count(self, signature: str) -> int:
        streak = self._consecutive_streak if self._last_call_sig == signature else 0
        return max(streak, self._error_counts.get(signature, 0))

    def should_block(self, signature: str) -> bool:
        """True when executing ``signature`` again would reach ``block_threshold``."""
        if self.block_threshold <= 0:
            return False
        return self._prior_count(signature) >= self.block_threshold - 1

    def record_and_nudge(
        self,
        signature: str,
        *,
        tool_name: str,
        is_error: bool,
        content: str,
    ) -> str | None:
        """Record a completed tool outcome and return a soft nudge suffix if needed."""
        outcome_sig = _outcome_signature(is_error=is_error, content=content)
        if signature == self._last_call_sig and (is_error or outcome_sig == self._last_outcome_sig):
            self._consecutive_streak += 1
        else:
            self._last_call_sig = signature
            self._last_outcome_sig = outcome_sig
            self._consecutive_streak = 1

        if is_error:
            self._error_counts[signature] = self._error_counts.get(signature, 0) + 1
        elif self._consecutive_streak == 1:
            # A successful call with new arguments or changed output means forward
            # progress — clear prior error streaks (e.g. legitimate edit -> test loop).
            self._error_counts.clear()

        count = max(self._consecutive_streak, self._error_counts.get(signature, 0))
        if self.nudge_threshold > 0 and count >= self.nudge_threshold:
            return (
                f"\n\n[Loop guard] '{tool_name}' has now been called {count} times with "
                "identical arguments without progress. Do not retry the exact same call "
                "again — change parameters, try a different approach, or report the "
                "blocker to the user."
            )
        return None

    def blocked_result(
        self,
        *,
        tool_call_id: str,
        tool_name: str,
        language: str | None,
    ) -> ToolResult:
        """Synthesize a paired error ToolResult without executing the blocked tool."""
        summary = (
            f"{tool_name} blocked (repeated identical calls)"
            if language == "en-US"
            else f"{tool_name} 已拦截（连续重复相同调用）"
        )
        return ToolResult(
            tool_call_id=tool_call_id,
            content=(
                f"Loop guard blocked repeated call to '{tool_name}' with identical "
                f"arguments after {self.block_threshold - 1} prior attempts without "
                "progress. Do NOT invoke this tool with the same arguments again. "
                "Switch to a different approach, change parameters, or stop and explain "
                "the blocker clearly to the user."
            ),
            summary=summary,
            is_error=True,
            extra_data={"code": "tool_loop_blocked"},
        )
