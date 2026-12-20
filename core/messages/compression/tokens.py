"""Token estimation and image-budget wire accounting for compression."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from core.messages.models import ImagePart, MessageType, UnifiedMessage
from core.messages.protocol.images import (
    encoded_size,
    historical_image_text,
    offloaded_image_text,
)
from core.providers.tokens import count_text, count_tool_call_tokens, estimate_image


@dataclass(frozen=True)
class ImageBudgetPolicy:
    """Outbound image caps that determine which images remain pixels on the wire."""

    accepts_images: bool = True
    max_images: int | None = None
    max_image_bytes: int | None = None


def wire_image_parts(message: UnifiedMessage) -> tuple[ImagePart, ...]:
    """Return image parts that are actually rendered onto the LLM wire.

    Matches ``core/messages/protocol/openai.py``: ``generate_image`` tool results
    attach ``ImagePart`` for UI rendering only and never re-send pixels to the model.
    """
    if message.message_type == MessageType.TOOL_RESULT and message.tool_name == "generate_image":
        return ()
    return tuple(message.images())


def estimate_tokens(text: str) -> int:
    return count_text(text)


def estimate_tools_tokens(tools: list[dict[str, Any]] | None) -> int:
    """Estimate compact wire JSON tokens of tool schema declarations."""
    if not tools:
        return 0
    return estimate_tokens(
        json.dumps(tools, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    )


def estimate_message_text_tokens(
    message: UnifiedMessage,
    *,
    include_reasoning: bool = True,
) -> int:
    """Estimate non-image model-visible fields of one canonical message."""
    total = estimate_tokens(message.content)
    if message.tool_calls:
        for call in message.tool_calls:
            total += count_tool_call_tokens(call)
    if include_reasoning:
        reasoning = message.metadata.get("reasoning_content")
        if isinstance(reasoning, str) and reasoning:
            # Preserved Thinking: historical reasoning_content stays on the append-only
            # wire across turns until compaction reclaims it.
            total += estimate_tokens(reasoning)
    if message.message_type == MessageType.SYSTEM:
        total += 1
    return total


def estimate_message_tokens(message: UnifiedMessage) -> int:
    """Estimate the canonical fields that are actually rendered onto the LLM wire."""
    total = estimate_message_text_tokens(message)
    # 附件是引用，字符串很短但送到模型的是像素；不单独计一次就等于把上千 token
    # 当成免费的。
    for part in wire_image_parts(message):
        total += estimate_image(width=part.width, height=part.height)
    return total


def offload_image_delta(part: ImagePart, *, accepts_images: bool) -> int:
    pixel_tokens = estimate_image(width=part.width, height=part.height)
    placeholder = (
        offloaded_image_text({"path": part.path})
        if accepts_images
        else historical_image_text({"display_name": part.display_name, "path": part.path})
    )
    return estimate_tokens(placeholder) - pixel_tokens


def has_active_vision_offload(image_budget: ImageBudgetPolicy | None) -> bool:
    if image_budget is None or not image_budget.accepts_images:
        return False
    enforce_count = image_budget.max_images is not None and image_budget.max_images > 0
    enforce_bytes = image_budget.max_image_bytes is not None and image_budget.max_image_bytes > 0
    return enforce_count or enforce_bytes


def offloaded_image_summary(
    messages: list[UnifiedMessage],
    image_budget: ImageBudgetPolicy | None,
) -> tuple[dict[int, int], tuple[tuple[int, int], ...]]:
    """Return ``(token_deltas_by_msg_idx, offloaded_counts_by_msg_idx)``.

    ``offloaded_counts_by_msg_idx`` records ``(msg_idx, offloaded_count)`` pairs
    only when ``image_budget.accepts_images`` is True (i.e. images dropped by
    ``offload_request_images`` under ``max_images`` / ``max_image_bytes``).
    """
    if image_budget is None:
        return {}, ()
    enforce_count = image_budget.max_images is not None and image_budget.max_images > 0
    enforce_bytes = image_budget.max_image_bytes is not None and image_budget.max_image_bytes > 0
    if image_budget.accepts_images and not enforce_count and not enforce_bytes:
        return {}, ()
    entries: list[tuple[int, ImagePart]] = []
    for idx, msg in enumerate(messages):
        for part in wire_image_parts(msg):
            entries.append((idx, part))
    if not entries:
        return {}, ()
    keep_from = len(entries)
    if image_budget.accepts_images:
        max_images = image_budget.max_images or 0
        max_bytes = image_budget.max_image_bytes or 0
        kept_bytes = 0
        for kept_count, pos in enumerate(range(len(entries) - 1, -1, -1)):
            part = entries[pos][1]
            size = encoded_size(int(part.byte_size or 0))
            if enforce_count and kept_count + 1 > max_images:
                break
            if enforce_bytes and kept_bytes + size > max_bytes:
                break
            kept_bytes += size
            keep_from = pos
    if keep_from == 0:
        return {}, ()
    deltas: dict[int, int] = {}
    counts: dict[int, int] = {}
    for msg_idx, part in entries[:keep_from]:
        delta = offload_image_delta(part, accepts_images=image_budget.accepts_images)
        deltas[msg_idx] = deltas.get(msg_idx, 0) + delta
        if image_budget.accepts_images:
            counts[msg_idx] = counts.get(msg_idx, 0) + 1
    offloaded_counts = tuple(sorted(counts.items()))
    return deltas, offloaded_counts


def image_part_token_delta(
    messages: list[UnifiedMessage],
    image_budget: ImageBudgetPolicy | None,
) -> dict[int, int]:
    """Per-message token adjustment for images that will be stripped/offloaded on wire.

    ``estimate_message_tokens`` prices every ``ImagePart`` as full pixels. When
    the target model does not accept images, or when ``offload_request_images``
    will drop older images beyond ``max_images`` / ``max_image_bytes`` before
    HTTP send, replace those images' pixel cost with their compact placeholder
    text cost so budgeting matches the actual outbound payload.
    """
    deltas, _ = offloaded_image_summary(messages, image_budget)
    return deltas


def estimate_message_tokens_list(
    messages: list[UnifiedMessage],
    *,
    image_budget: ImageBudgetPolicy | None = None,
) -> list[int]:
    """Return per-message wire token estimates in O(N), honoring ``image_budget``."""
    base = [estimate_message_tokens(m) for m in messages]
    deltas = image_part_token_delta(messages, image_budget)
    if not deltas:
        return base
    for idx, delta in deltas.items():
        base[idx] = max(0, base[idx] + delta)
    return base


def estimate_messages_tokens(
    messages: list[UnifiedMessage],
    *,
    system_prompt: str = "",
    image_budget: ImageBudgetPolicy | None = None,
) -> int:
    return estimate_tokens(system_prompt) + sum(
        estimate_message_tokens_list(messages, image_budget=image_budget)
    )
