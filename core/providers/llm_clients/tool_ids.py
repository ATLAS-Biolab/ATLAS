"""Cross-provider tool_call_id normalization (Anthropic & OpenAI Responses limits)."""

from __future__ import annotations

import hashlib
import re

# Default cap matches Anthropic (`^[a-zA-Z0-9_-]{1,64}$`) and OpenAI Responses (64 chars);
# strict OpenAI Chat endpoints can pass `max_length=40`.
_INVALID_CHARS_RE = re.compile(r"[^a-zA-Z0-9_-]")


class ToolCallIdNormalizer:
    """Deterministically normalize foreign tool_call IDs within a single request.

    IDs that already satisfy ``^[a-zA-Z0-9_-]{1,max_length}$`` pass through unchanged.
    Non-conforming or oversized IDs from another provider are mapped identically
    across both the assistant tool call and its matching tool result.
    """

    def __init__(self, *, max_length: int = 64) -> None:
        self._max_length = max(16, max_length)
        self._valid_re = re.compile(rf"^[a-zA-Z0-9_-]{{1,{self._max_length}}}$")
        self._map: dict[str, str] = {}
        self._used: set[str] = set()

    def normalize(self, raw_id: str) -> str:
        raw = str(raw_id or "")
        if raw in self._map:
            return self._map[raw]
        if self._valid_re.match(raw) and raw not in self._used:
            self._map[raw] = raw
            self._used.add(raw)
            return raw
        cleaned = _INVALID_CHARS_RE.sub("_", raw).strip("_") or "call"
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
        prefix = cleaned[: self._max_length - 1 - len(digest)]
        candidate = f"{prefix}_{digest}" if prefix else f"c_{digest}"
        counter = 1
        while candidate in self._used:
            suffix = f"_{counter}"
            max_prefix = self._max_length - 1 - len(digest) - len(suffix)
            head = cleaned[: max(0, max_prefix)]
            candidate = f"{head}_{digest}{suffix}" if head else f"c_{digest}{suffix}"
            counter += 1
        self._map[raw] = candidate
        self._used.add(candidate)
        return candidate
