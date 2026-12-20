"""Stateless provider usage-anchored context token accounting.

Authoritative context occupancy comes from the provider's own ``usage.prompt_tokens``
(plus ``completion_tokens`` for non-reasoning replies), with the fast local
CJK/UTF-8 estimator covering only messages appended since that anchor.

Safety invariants (fail-closed, zero global mutable state):
- An anchor is honored only when anchor schema version, ``model_id`` (selection_id),
  fixed prefix fingerprint (system prompt + session context + tools + ephemeral
  thinking replay state), and the full priced message prefix fingerprint match
  exactly. Compaction, tool-result edits, rewinds, model switches, or reactive
  overflow shrinking all invalidate the anchor and fall back cleanly to local
  estimation.
- Implausibly low ``prompt_tokens`` (below 25% of local text tokens once
  ``local_text_total >= 500``) are rejected fail-closed so buggy/uncached-only
  proxies can never disable compaction.
- Reasoning/thinking turns anchor ``prompt_tokens`` before the assistant reply
  without trusting ``completion_tokens`` as guaranteed-replayed input, avoiding
  cross-turn phantom token inflation on models that drop prior thinking.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from core.messages.compression.tokens import (
    ImageBudgetPolicy,
    estimate_message_text_tokens,
    estimate_message_tokens,
    estimate_messages_tokens,
    offloaded_image_summary,
    wire_image_parts,
)
from core.messages.models import UnifiedMessage

USAGE_ANCHOR_META = "usage_anchor"
_ANCHOR_VERSION = 1

# Physical sanity floor: no real BPE tokenizer compresses natural text/code
# below 25% of ceil(ASCII/4) + 1 tok/CJK (>16 ASCII chars or >4 CJK chars per token).
# Rejects broken proxies that report only uncached tokens or stub constants.
_PROMPT_SANITY_MIN_TEXT_TOKENS = 500
_PROMPT_SANITY_MIN_RATIO = 0.25


@dataclass(frozen=True)
class PromptSnapshot:
    """Immutable pre-call view of the prompt sent to an LLM provider."""

    fixed_fingerprint: str
    prefix_count: int
    prefix_fingerprint: str
    local_text_total: int = 0
    offloaded_images: tuple[tuple[int, int], ...] = ()

    @property
    def offloaded_image_count(self) -> int:
        return sum(count for _, count in self.offloaded_images)


@dataclass(frozen=True)
class ContextTokenAccounting:
    """Whole-packet context size estimate (fixed prompt + active history)."""

    total_tokens: int
    source: Literal["usage_anchor", "heuristic"]
    anchor_index: int | None = None


def has_thinking_blocks(
    anthropic_content: Sequence[dict[str, Any]] | None = None,
    responses_output_items: Sequence[dict[str, Any]] | None = None,
) -> bool:
    """True when provider output blocks contain signed/encrypted thinking items."""
    if anthropic_content and any(
        isinstance(b, dict) and b.get("type") in {"thinking", "redacted_thinking"}
        for b in anthropic_content
    ):
        return True
    return bool(
        responses_output_items
        and any(
            isinstance(item, dict) and item.get("type") == "reasoning"
            for item in responses_output_items
        )
    )


def has_ephemeral_thinking_replay(
    model_key: str | None,
    anthropic_turn_blocks: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    responses_turn_items: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
) -> bool:
    """True when ephemeral in-turn thinking blocks will be replayed for ``model_key``."""
    if not model_key:
        return False
    anth = (anthropic_turn_blocks or {}).get(model_key)
    if anth and any(has_thinking_blocks(anthropic_content=blocks) for blocks in anth.values()):
        return True
    resp = (responses_turn_items or {}).get(model_key)
    return bool(
        resp and any(has_thinking_blocks(responses_output_items=items) for items in resp.values())
    )


def is_plausible_prompt_tokens(prompt_tokens: int, local_text_total: int) -> bool:
    """Return False when ``prompt_tokens`` violates the physical text compression floor."""
    if prompt_tokens <= 0:
        return False
    if local_text_total >= _PROMPT_SANITY_MIN_TEXT_TOKENS:
        return prompt_tokens >= int(local_text_total * _PROMPT_SANITY_MIN_RATIO)
    return True


def _digest_json(payload: Any) -> str:
    raw = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        default=str,
    )
    return hashlib.blake2b(raw.encode("utf-8", errors="replace"), digest_size=16).hexdigest()


def fixed_prompt_fingerprint(
    system_prompt: str,
    session_context_prompt: str = "",
    tools: list[dict[str, Any]] | None = None,
    *,
    replay_blocks_active: bool = False,
) -> str:
    """Stable digest of the fixed prefix (system, session context, tools, replay state)."""
    return _digest_json(
        [system_prompt, session_context_prompt, tools or [], bool(replay_blocks_active)]
    )


def _countable_tool_calls(tool_calls: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    if not tool_calls:
        return []
    cleaned: list[dict[str, Any]] = []
    for call in tool_calls:
        if isinstance(call, dict) and "extra_content" in call:
            cleaned.append({k: v for k, v in call.items() if k != "extra_content"})
        else:
            cleaned.append(call)
    return cleaned


def message_wire_fingerprint(message: UnifiedMessage) -> str:
    """Digest of one message's provider-visible fields (ignores DB/UI metadata)."""
    reasoning = message.metadata.get("reasoning_content")
    images = [
        [part.ref_key, part.width, part.height, part.mime_type]
        for part in wire_image_parts(message)
    ]
    payload: dict[str, Any] = {
        "type": message.message_type.value,
        "content": message.content,
    }
    if images:
        payload["images"] = images
    if message.tool_calls:
        payload["tool_calls"] = _countable_tool_calls(message.tool_calls)
    if message.tool_call_id:
        payload["tool_call_id"] = message.tool_call_id
    if message.tool_name:
        payload["tool_name"] = message.tool_name
    if isinstance(reasoning, str) and reasoning:
        payload["reasoning_content"] = reasoning
    return _digest_json(payload)


def _prefix_fingerprint_from_list(fingerprints: Sequence[str], count: int) -> str:
    if count <= 0:
        return _digest_json([])
    return _digest_json(list(fingerprints[:count]))


def build_usage_anchor(
    *,
    model_id: str,
    prompt_tokens: int,
    completion_tokens: int,
    snapshot: PromptSnapshot,
    fixed_fingerprint_override: str | None = None,
    assistant_span: int = 1,
    has_reasoning: bool = False,
) -> dict[str, Any] | None:
    """Build a serializable usage anchor dict for persistence on the assistant row."""
    if not model_id or not is_plausible_prompt_tokens(prompt_tokens, snapshot.local_text_total):
        return None
    # When reasoning/thinking was produced, completion_tokens mixes replayable and
    # non-replayable tokens across providers; anchor prompt_tokens before this reply
    # and let local estimation cover the assistant row until the next provider call.
    effective_completion = 0 if has_reasoning else max(0, int(completion_tokens))
    payload: dict[str, Any] = {
        "v": _ANCHOR_VERSION,
        "model_id": model_id,
        "prompt_tokens": int(prompt_tokens),
        "completion_tokens": effective_completion,
        "fixed_fingerprint": fixed_fingerprint_override or snapshot.fixed_fingerprint,
        "prefix_count": int(snapshot.prefix_count),
        "prefix_fingerprint": snapshot.prefix_fingerprint,
        "assistant_span": max(1, int(assistant_span)),
        "has_reasoning": bool(has_reasoning),
        "local_text_total": max(0, int(snapshot.local_text_total)),
    }
    if snapshot.offloaded_images:
        payload["offloaded_images"] = [[idx, count] for idx, count in snapshot.offloaded_images]
    return payload


def _parse_anchor(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("v") != _ANCHOR_VERSION:
        return None
    try:
        prompt_tokens = int(raw.get("prompt_tokens") or 0)
        completion_tokens = max(0, int(raw.get("completion_tokens") or 0))
        prefix_count = int(raw.get("prefix_count", -1))
        assistant_span = max(1, int(raw.get("assistant_span") or 1))
        local_text_total = max(0, int(raw.get("local_text_total") or 0))
    except (TypeError, ValueError):
        return None
    model_id = raw.get("model_id")
    fixed_fp = raw.get("fixed_fingerprint")
    prefix_fp = raw.get("prefix_fingerprint")
    if (
        prompt_tokens <= 0
        or prefix_count < 0
        or not isinstance(model_id, str)
        or not model_id
        or not isinstance(fixed_fp, str)
        or not fixed_fp
        or not isinstance(prefix_fp, str)
        or not prefix_fp
    ):
        return None
    raw_offloaded = raw.get("offloaded_images")
    offloaded_pairs: list[tuple[int, int]] = []
    if raw_offloaded is not None:
        if not isinstance(raw_offloaded, list):
            return None
        for entry in raw_offloaded:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                return None
            try:
                m_idx = int(entry[0])
                cnt = int(entry[1])
            except (TypeError, ValueError):
                return None
            if m_idx < 0 or cnt <= 0:
                return None
            offloaded_pairs.append((m_idx, cnt))
    return {
        "model_id": model_id,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "fixed_fingerprint": fixed_fp,
        "prefix_count": prefix_count,
        "prefix_fingerprint": prefix_fp,
        "assistant_span": assistant_span,
        "has_reasoning": bool(raw.get("has_reasoning", False)),
        "local_text_total": local_text_total,
        "offloaded_images": tuple(sorted(offloaded_pairs)),
    }


def estimate_context_tokens(
    collapsed: Sequence[UnifiedMessage],
    *,
    fixed_tokens: int,
    system_prompt: str = "",
    session_context_prompt: str = "",
    tools: list[dict[str, Any]] | None = None,
    model_id: str | None = None,
    allow_usage_anchor: bool = True,
    replay_blocks_active: bool = False,
    image_budget: ImageBudgetPolicy | None = None,
    build_snapshot: bool = False,
) -> tuple[ContextTokenAccounting, PromptSnapshot | None]:
    """Compute whole-packet tokens via valid usage anchor + local delta, or fallback.

    Verifies the anchor prefix in O(prefix) wire-fingerprint work and estimates only
    O(delta) tokens when anchored, short-circuiting mismatched anchors before hashing
    when ``build_snapshot=False``.
    """
    anchor_candidate: tuple[int, dict[str, Any]] | None = None
    if allow_usage_anchor and model_id:
        for idx in range(len(collapsed) - 1, -1, -1):
            parsed = _parse_anchor(collapsed[idx].metadata.get(USAGE_ANCHOR_META))
            if parsed is not None:
                anchor_candidate = (idx, parsed)
                break

    viable_candidate: tuple[int, dict[str, Any]] | None = None
    if anchor_candidate is not None:
        idx, parsed = anchor_candidate
        expected_prefix_count = idx - (parsed["assistant_span"] - 1)
        if parsed["model_id"] == model_id and parsed["prefix_count"] == expected_prefix_count:
            viable_candidate = (idx, parsed)

    need_fixed_fp = build_snapshot or viable_candidate is not None
    fixed_fp = (
        fixed_prompt_fingerprint(
            system_prompt,
            session_context_prompt,
            tools,
            replay_blocks_active=replay_blocks_active,
        )
        if need_fixed_fp
        else ""
    )

    fixed_matches = (
        viable_candidate is not None and viable_candidate[1]["fixed_fingerprint"] == fixed_fp
    )
    msg_fps: list[str] = []
    if build_snapshot:
        msg_fps = [message_wire_fingerprint(m) for m in collapsed]
    elif fixed_matches and viable_candidate is not None:
        prefix_count = viable_candidate[1]["prefix_count"]
        msg_fps = [message_wire_fingerprint(m) for m in collapsed[:prefix_count]]

    matched_anchor: dict[str, Any] | None = None
    matched_idx: int | None = None
    if fixed_matches and viable_candidate is not None:
        idx, parsed = viable_candidate
        prefix_count = parsed["prefix_count"]
        if _prefix_fingerprint_from_list(msg_fps, prefix_count) == parsed["prefix_fingerprint"]:
            matched_anchor = parsed
            matched_idx = idx

    img_deltas, offloaded_counts = (
        offloaded_image_summary(list(collapsed), image_budget) if image_budget else ({}, ())
    )
    if matched_anchor is not None:
        if image_budget is None:
            if matched_anchor["offloaded_images"]:
                matched_anchor = None
                matched_idx = None
        elif image_budget.accepts_images:
            prefix_offloaded = tuple(
                (i, c) for i, c in offloaded_counts if i < matched_anchor["prefix_count"]
            )
            if prefix_offloaded != matched_anchor["offloaded_images"]:
                # Outbound image cap changed which images inside the anchored prefix are offloaded,
                # so the previously billed prefix pixels no longer match the wire; fail closed.
                matched_anchor = None
                matched_idx = None

    if matched_anchor is not None and matched_idx is not None:
        prompt_tokens = matched_anchor["prompt_tokens"]
        completion_tokens = matched_anchor["completion_tokens"]
        if not matched_anchor["has_reasoning"] and completion_tokens > 0:
            prior_base = prompt_tokens + completion_tokens
            assistant_slice = collapsed[matched_anchor["prefix_count"] : matched_idx + 1]
            delta_start = matched_idx + 1
            delta_slice = collapsed[delta_start:]
        else:
            prior_base = prompt_tokens
            assistant_slice = ()
            delta_start = matched_anchor["prefix_count"]
            delta_slice = collapsed[delta_start:]

        delta_tokens = sum(
            estimate_message_tokens(m) + img_deltas.get(delta_start + offset, 0)
            for offset, m in enumerate(delta_slice)
        )
        total_tokens = prior_base + delta_tokens

        snapshot: PromptSnapshot | None = None
        if build_snapshot:
            # Physical sanity floor counts only unconditionally wire-sent text
            # (excludes reasoning_content, which Anthropic/Responses/Google drop across turns).
            prior_local_text = matched_anchor["local_text_total"]
            if prior_local_text > 0:
                extra_text = sum(
                    estimate_message_text_tokens(m, include_reasoning=False)
                    for m in (*assistant_slice, *delta_slice)
                )
                local_text_total = prior_local_text + extra_text
            else:
                local_text_total = fixed_tokens + sum(
                    estimate_message_text_tokens(m, include_reasoning=False) for m in collapsed
                )
            snapshot = PromptSnapshot(
                fixed_fingerprint=fixed_fp,
                prefix_count=len(collapsed),
                prefix_fingerprint=_prefix_fingerprint_from_list(msg_fps, len(collapsed)),
                local_text_total=local_text_total,
                offloaded_images=offloaded_counts,
            )
        return (
            ContextTokenAccounting(
                total_tokens=total_tokens,
                source="usage_anchor",
                anchor_index=matched_idx,
            ),
            snapshot,
        )

    # Fail-closed fallback: full local estimation (honoring image_budget when provided).
    total_tokens = fixed_tokens + estimate_messages_tokens(
        list(collapsed), image_budget=image_budget
    )
    snapshot = None
    if build_snapshot:
        local_text_total = fixed_tokens + sum(
            estimate_message_text_tokens(m, include_reasoning=False) for m in collapsed
        )
        snapshot = PromptSnapshot(
            fixed_fingerprint=fixed_fp,
            prefix_count=len(collapsed),
            prefix_fingerprint=_prefix_fingerprint_from_list(msg_fps, len(collapsed)),
            local_text_total=local_text_total,
            offloaded_images=offloaded_counts,
        )
    return (
        ContextTokenAccounting(
            total_tokens=total_tokens,
            source="heuristic",
            anchor_index=None,
        ),
        snapshot,
    )
