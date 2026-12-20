"""Streaming accumulation & thought-tag splitting for OpenAI-compatible clients."""

from __future__ import annotations

import json
from typing import Any

from core.providers.llm_clients.google_compat import has_google_signature
from core.usage.normalization import opt_nonneg_int


def _trailing_tag_prefix(buf: str, tag: str) -> int:
    limit = min(len(buf), len(tag) - 1)
    for size in range(limit, 0, -1):
        if buf.endswith(tag[:size]):
            return size
    return 0


class ThoughtTagSplitter:
    """Extract a leading ``<thought>...</thought>`` block from streamed content."""

    _OPEN = "<thought>"
    _CLOSE = "</thought>"
    _STRAY_CLOSES = ("</thought>", "</think>")

    def __init__(self) -> None:
        self._state = "init"
        self._buf = ""
        self._thought_started = False
        self._buf_is_thought = False

    def feed_thought(self, text: str) -> str:
        """Consume explicit thought text (``reasoning_content`` / ``extra_content.google.thought``).

        Google AI Studio may wrap flagged thought chunks in ``<thought>`` and emit the
        closing ``</thought>`` in a subsequent unflagged ``content`` chunk. Strip the
        wrapper and mark ``in_thought`` so ``feed()`` swallows the stray closing tag.
        """
        if not text:
            return ""
        if not self._thought_started and self._state == "init":
            combined = self._buf + text
            if combined.startswith(self._OPEN):
                self._buf = ""
                self._buf_is_thought = False
                self._thought_started = True
                self._state = "in_thought"
                text = combined[len(self._OPEN) :]
                if not text:
                    return ""
            elif self._OPEN.startswith(combined):
                self._buf = combined
                self._buf_is_thought = True
                return ""
            else:
                self._buf = ""
                self._buf_is_thought = False
                self._thought_started = True
                text = combined
        if self._state == "in_thought":
            self._buf += text
            self._buf_is_thought = True
            end = self._buf.find(self._CLOSE)
            if end != -1:
                reasoning = self._buf[:end]
                self._buf = ""
                self._buf_is_thought = False
                self._state = "content"
                return reasoning
            keep = _trailing_tag_prefix(self._buf, self._CLOSE)
            if keep:
                reasoning = self._buf[:-keep]
                self._buf = self._buf[-keep:]
            else:
                reasoning = self._buf
                self._buf = ""
                self._buf_is_thought = False
            return reasoning
        return text

    def feed(self, text: str) -> tuple[str, str]:
        if not text:
            return "", ""
        if self._state == "content":
            return "", text
        if self._state == "init":
            if self._buf_is_thought and self._buf:
                thought_prefix = self._buf
                self._buf = ""
                self._buf_is_thought = False
                sub_reasoning, visible = self.feed(text)
                return thought_prefix + sub_reasoning, visible
            self._buf += text
            if self._buf.startswith(self._OPEN):
                rest = self._buf[len(self._OPEN) :]
                self._buf = ""
                self._buf_is_thought = False
                self._thought_started = True
                self._state = "in_thought"
                return self.feed(rest) if rest else ("", "")
            lower_buf = self._buf.lower()
            for stray in self._STRAY_CLOSES:
                if lower_buf.startswith(stray):
                    after = self._buf[len(stray) :].lstrip("\n")
                    self._buf = ""
                    self._buf_is_thought = False
                    self._state = "content"
                    return "", after
            if self._OPEN.startswith(self._buf) or any(
                stray.startswith(lower_buf) for stray in self._STRAY_CLOSES
            ):
                return "", ""
            out = self._buf
            self._buf = ""
            self._buf_is_thought = False
            self._state = "content"
            return "", out
        self._buf += text
        end = self._buf.find(self._CLOSE)
        if end != -1:
            reasoning = self._buf[:end]
            after = self._buf[end + len(self._CLOSE) :].lstrip("\n")
            self._buf = ""
            self._buf_is_thought = False
            self._state = "content"
            return reasoning, after
        keep = _trailing_tag_prefix(self._buf, self._CLOSE)
        if keep:
            reasoning = self._buf[:-keep]
            self._buf = self._buf[-keep:]
        else:
            reasoning = self._buf
            self._buf = ""
            self._buf_is_thought = False
        return reasoning, ""

    def flush(self) -> tuple[str, str]:
        if not self._buf:
            return "", ""
        out = self._buf
        was_thought = self._state == "in_thought" or self._buf_is_thought
        self._buf = ""
        self._buf_is_thought = False
        self._state = "content"
        return (out, "") if was_thought else ("", out)


def _is_complete_json_object(raw: str) -> bool:
    stripped = raw.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return False
    try:
        return isinstance(json.loads(stripped), dict)
    except json.JSONDecodeError:
        return False


def _merge_extra_content(entry: dict[str, Any], incoming: Any) -> None:
    """Keep populated Google thought_signature intact across streamed tool deltas."""
    if not isinstance(incoming, dict):
        return
    if has_google_signature(entry) and not has_google_signature({"extra_content": incoming}):
        return
    entry["extra_content"] = incoming


class ToolCallAccumulator:
    """Assemble streamed ``delta.tool_calls`` across OpenAI & Gemini dialects.

    Google AI Studio / Vertex AI OpenAI-compat streams omit ``index`` (or reuse
    ``index: 0``) across parallel tool calls while assigning a unique ``id`` per
    call. Indexing strictly by ``item.get("index", 0)`` concatenates parallel
    calls into one invalid ``name1name2`` + ``{...}{...}`` payload.
    """

    def __init__(self) -> None:
        self._slots: dict[int, dict[str, Any]] = {}
        self._by_id: dict[str, int] = {}
        self._by_raw_index: dict[int, int] = {}
        self._announced_slots: set[int] = set()
        self._next_slot = 0

    def _allocate(self, preferred: int | None = None) -> int:
        if preferred is not None and preferred not in self._slots:
            slot = preferred
        else:
            while self._next_slot in self._slots:
                self._next_slot += 1
            slot = self._next_slot
            self._next_slot += 1
        self._slots[slot] = {
            "id": "",
            "type": "function",
            "function": {"name": "", "arguments": ""},
        }
        return slot

    def _starts_new_call_after_complete(
        self,
        existing: dict[str, Any],
        item: dict[str, Any],
        raw_id: str,
    ) -> bool:
        if raw_id and existing["id"] and existing["id"] == raw_id:
            return False
        fn = item.get("function") if isinstance(item.get("function"), dict) else {}
        existing_fn = existing["function"]
        return bool(
            fn.get("name")
            and existing_fn.get("name")
            and _is_complete_json_object(str(existing_fn.get("arguments") or ""))
        )

    def _resolve_slot(self, item: dict[str, Any], position: int) -> int:
        raw_index = item.get("index")
        raw_id = str(item.get("id") or "")
        if raw_id and raw_id in self._by_id:
            return self._by_id[raw_id]
        if raw_index is not None:
            idx = int(raw_index)
            existing_slot = self._by_raw_index.get(idx)
            if existing_slot is not None:
                existing = self._slots[existing_slot]
                if (
                    raw_id and existing["id"] and existing["id"] != raw_id
                ) or self._starts_new_call_after_complete(existing, item, raw_id):
                    slot = self._allocate()
                    self._by_raw_index[idx] = slot
                    if raw_id:
                        self._by_id[raw_id] = slot
                    return slot
                if raw_id:
                    self._by_id[raw_id] = existing_slot
                return existing_slot
            slot = self._allocate(preferred=idx)
            self._by_raw_index[idx] = slot
            if raw_id:
                self._by_id[raw_id] = slot
            return slot
        if raw_id:
            slot = self._allocate()
            self._by_id[raw_id] = slot
            return slot
        if position == 0 and self._slots:
            latest_slot = max(self._slots)
            if self._starts_new_call_after_complete(self._slots[latest_slot], item, raw_id):
                return self._allocate()
            return latest_slot
        return self._allocate()

    def merge(self, delta_tool_calls: list[Any]) -> list[str]:
        newly_named: list[str] = []
        for position, item in enumerate(delta_tool_calls):
            if not isinstance(item, dict):
                continue
            slot = self._resolve_slot(item, position)
            entry = self._slots[slot]
            if item.get("id"):
                entry["id"] = str(item["id"])
            if item.get("type"):
                entry["type"] = str(item["type"])
            if item.get("extra_content"):
                _merge_extra_content(entry, item["extra_content"])
            fn = item.get("function") or {}
            if isinstance(fn, dict):
                if fn.get("name"):
                    incoming_name = str(fn["name"])
                    existing_name = str(entry["function"].get("name") or "")
                    if not existing_name:
                        entry["function"]["name"] = incoming_name
                    elif incoming_name != existing_name:
                        entry["function"]["name"] = existing_name + incoming_name
                if fn.get("arguments"):
                    entry["function"]["arguments"] = str(
                        entry["function"].get("arguments") or ""
                    ) + str(fn["arguments"])
            name = str(entry["function"].get("name") or "").strip()
            if name and slot not in self._announced_slots:
                self._announced_slots.add(slot)
                newly_named.append(name)
        return newly_named

    def as_list(self) -> list[dict[str, Any]] | None:
        if not self._slots:
            return None
        calls = [self._slots[index] for index in sorted(self._slots)]
        cleaned = [call for call in calls if call.get("id") or call.get("function", {}).get("name")]
        return cleaned or None


def normalize_usage(usage: dict[str, Any]) -> dict[str, int] | None:
    """Parse provider usage fields without fabricating omitted ``0``s or derived totals.

    Extracts ``cached_tokens`` from multiple provider formats:
    - OpenAI / DeepSeek: ``prompt_tokens_details.cached_tokens``
    - DeepSeek native: ``prompt_cache_hit_tokens`` (top-level)
    - Kimi native: ``cached_tokens`` (top-level)
    - Anthropic-style: ``cache_read_input_tokens`` (top-level)
    """
    prompt = opt_nonneg_int(usage, "prompt_tokens", "input_tokens", allow_numeric_str=True)
    completion = opt_nonneg_int(usage, "completion_tokens", "output_tokens", allow_numeric_str=True)
    raw_total = opt_nonneg_int(usage, "total_tokens", allow_numeric_str=True)

    details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details")
    nested_cached = (
        opt_nonneg_int(details, "cached_tokens", allow_numeric_str=True)
        if isinstance(details, dict)
        else None
    )
    top_cached = opt_nonneg_int(
        usage,
        "prompt_cache_hit_tokens",
        "cached_tokens",
        "cache_read_input_tokens",
        allow_numeric_str=True,
    )
    if nested_cached is not None and nested_cached > 0:
        cached: int | None = nested_cached
    elif top_cached is not None and top_cached > 0:
        cached = top_cached
    else:
        cached = nested_cached if nested_cached is not None else top_cached

    comp_details = usage.get("completion_tokens_details") or usage.get("output_tokens_details")
    reasoning = (
        opt_nonneg_int(comp_details, "reasoning_tokens", allow_numeric_str=True)
        if isinstance(comp_details, dict)
        else None
    )

    if (
        (prompt or 0) == 0
        and (completion or 0) == 0
        and (raw_total or 0) == 0
        and (cached or 0) == 0
        and (reasoning or 0) == 0
    ):
        return None

    result: dict[str, int] = {}
    if prompt is not None:
        result["prompt_tokens"] = prompt
    if completion is not None:
        result["completion_tokens"] = completion
    if raw_total is not None:
        result["total_tokens"] = raw_total
    if cached is not None:
        result["cached_tokens"] = cached
    if reasoning is not None and reasoning > 0:
        result["reasoning_tokens"] = reasoning
    return result


def finalize_stream_payload(
    accumulated: ToolCallAccumulator,
    *,
    finish_reason: str,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"delta_content": "", "finish_reason": finish_reason}
    merged = accumulated.as_list()
    if merged is not None:
        payload["tool_calls"] = merged
    if usage is not None:
        payload["usage"] = usage
    return payload
