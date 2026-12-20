"""Context reduction primitives: eager tool-result collapse + round drop.

Two independent policies govern context reduction:

- ``collapse_large_tool_results``: **eager, size-driven** replacement of oversized
  tool results with a head + retrievable ``expand_tool_result`` pointer. It does
  NOT look at the overall context budget, so a given tool result renders the same
  way turn-to-turn (prefix-cache stable). Canonical messages / DB rows are never
  mutated (SCMP-10) — this returns a wire-only view.
- ``drop_oldest_round``: last-resort trimming used by the summary path and overflow
  recovery when collapse + summary still do not fit the model window.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.messages.compression.budget import ContextBudget
from core.messages.compression.tokens import (
    ImageBudgetPolicy as ImageBudgetPolicy,
)
from core.messages.compression.tokens import (
    estimate_message_tokens,
    estimate_message_tokens_list,
    estimate_tokens,
    has_active_vision_offload,
    image_part_token_delta,
    offload_image_delta,
    offloaded_image_summary,
    wire_image_parts,
)
from core.messages.compression.tokens import (
    estimate_messages_tokens as estimate_messages_tokens,
)
from core.messages.models import (
    JOB_CALLBACK_SOURCE,
    PERSONAL_MEMORY_META,
    PLUGIN_CONTEXT_META,
    SKILL_RESTORE_META,
    TODO_RESTORE_META,
    MessageType,
    UnifiedMessage,
    is_model_only_metadata,
)
from core.messages.parts import TextPart
from core.messages.protocol.images import encoded_size

# Drop prefix rounds until the summarizer request itself fits. A tiny cap
# (previously 3) left thinking-heavy sessions unable to compact.
MAX_SUMMARIZE_DROP_RETRIES = 10_000

# Wire marker + retrieval tool identity (protocol constants, not tunable config).
TOOL_RESULT_PREVIEW_MARKER = "[tool-result-collapsed"
EXPAND_TOOL_NAME = "expand_tool_result"
_SUMMARY_COMPACT_PREVIEW_CHARS = 400
# Execution tools put stack traces / exit codes at the tail; preserve both ends.
_HEAD_TAIL_PREVIEW_TOOLS = frozenset({"bash", "python"})


_offload_image_delta = offload_image_delta
_has_active_vision_offload = has_active_vision_offload
_offloaded_image_summary = offloaded_image_summary
_image_part_token_delta = image_part_token_delta
_estimate_message_tokens_list = estimate_message_tokens_list


def _apply_image_deltas(
    messages: list[UnifiedMessage],
    base_tokens: list[int],
    indices: list[int],
    image_budget: ImageBudgetPolicy | None,
) -> list[int]:
    """Adjust precomputed ``base_tokens`` for ``indices`` under ``image_budget``."""
    subset = [messages[i] for i in indices]
    adjusted = [base_tokens[i] for i in indices]
    deltas = _image_part_token_delta(subset, image_budget)
    for pos, delta in deltas.items():
        adjusted[pos] = max(0, adjusted[pos] + delta)
    return adjusted


def _drop_chunks_with_pinned_images(
    messages: list[UnifiedMessage],
    base_tokens: list[int],
    pinned_indices: list[int],
    chunks: list[list[int]],
    *,
    limit: int,
    max_tokens: int,
    fixed_tokens: int,
    image_budget: ImageBudgetPolicy,
) -> tuple[int, int]:
    """O(N) chunk drop when pinned prefix messages carry images that may resurrect.

    When later chunks containing wire-surviving images are dropped, image cap
    headroom grows monotonically and earlier pinned images resurrect from
    offloaded text back to full pixels. One backward pass over ``chunks`` plus
    one monotonic pointer over pinned images tracks the exact wire total in
    O(N) without re-calling ``estimate_message_tokens``.
    """
    enforce_count = image_budget.max_images is not None and image_budget.max_images > 0
    enforce_bytes = image_budget.max_image_bytes is not None and image_budget.max_image_bytes > 0
    max_images = image_budget.max_images or 0
    max_bytes = image_budget.max_image_bytes or 0

    n_chunks = len(chunks)
    suffix_tokens = [0] * (n_chunks + 1)
    suffix_count = [0] * (n_chunks + 1)
    suffix_bytes = [0] * (n_chunks + 1)
    suffix_saturated = [False] * (n_chunks + 1)

    suf_raw = 0
    suf_count = 0
    suf_bytes = 0
    suf_sat = False
    for k in range(n_chunks - 1, -1, -1):
        for idx in reversed(chunks[k]):
            msg_delta = 0
            for part in reversed(wire_image_parts(messages[idx])):
                size = encoded_size(int(part.byte_size or 0))
                fits_count = not enforce_count or suf_count + 1 <= max_images
                fits_bytes = not enforce_bytes or suf_bytes + size <= max_bytes
                if not suf_sat and fits_count and fits_bytes:
                    suf_count += 1
                    suf_bytes += size
                else:
                    suf_sat = True
                    msg_delta += _offload_image_delta(part, accepts_images=True)
            suf_raw += max(0, base_tokens[idx] + msg_delta)
        suffix_tokens[k] = suf_raw
        suffix_count[k] = suf_count
        suffix_bytes[k] = suf_bytes
        suffix_saturated[k] = suf_sat

    pinned_imgs: list[tuple[int, int, int]] = []
    pin_msg_delta = [0] * len(pinned_indices)
    for p_pos, idx in enumerate(pinned_indices):
        for part in wire_image_parts(messages[idx]):
            size = encoded_size(int(part.byte_size or 0))
            delta = _offload_image_delta(part, accepts_images=True)
            pinned_imgs.append((p_pos, size, delta))
            pin_msg_delta[p_pos] += delta

    pinned_total = sum(
        max(0, base_tokens[idx] + pin_msg_delta[p_pos]) for p_pos, idx in enumerate(pinned_indices)
    )
    pin_keep_from = len(pinned_imgs)
    pin_kept_count = 0
    pin_kept_bytes = 0

    dropped = 0
    while True:
        if not suffix_saturated[dropped]:
            while pin_keep_from > 0:
                p_pos, p_size, p_delta = pinned_imgs[pin_keep_from - 1]
                if enforce_count and suffix_count[dropped] + pin_kept_count + 1 > max_images:
                    break
                if enforce_bytes and suffix_bytes[dropped] + pin_kept_bytes + p_size > max_bytes:
                    break
                pin_keep_from -= 1
                pin_kept_count += 1
                pin_kept_bytes += p_size
                msg_idx = pinned_indices[p_pos]
                old_val = max(0, base_tokens[msg_idx] + pin_msg_delta[p_pos])
                pin_msg_delta[p_pos] -= p_delta
                new_val = max(0, base_tokens[msg_idx] + pin_msg_delta[p_pos])
                pinned_total += new_val - old_val
        total = pinned_total + suffix_tokens[dropped]
        if dropped >= limit or fixed_tokens + total <= max_tokens:
            return dropped, total
        dropped += 1


def make_budget(
    *,
    context_window: int,
    system_prompt: str,
    trigger_ratio: float,
    target_ratio: float,
    auxiliary_prompt_tokens: int = 0,
) -> ContextBudget:
    system_tokens = estimate_tokens(system_prompt)
    return ContextBudget(
        a_in=context_window,
        b_system_prompt=system_tokens,
        b_auxiliary_prompt=auxiliary_prompt_tokens,
        trigger_ratio=trigger_ratio,
        target_ratio=target_ratio,
    )


def _is_collapsible(message: UnifiedMessage, exempt_tool_names: frozenset[str]) -> bool:
    return (
        message.message_type == MessageType.TOOL_RESULT
        and message.tool_name not in exempt_tool_names
        and "tool_result_preview" not in message.metadata
    )


def collapse_large_tool_results(
    messages: list[UnifiedMessage],
    *,
    max_chars: int,
    preview_chars: int,
    round_max_chars: int,
    exempt_tool_names: frozenset[str] = frozenset({EXPAND_TOOL_NAME}),
) -> tuple[list[UnifiedMessage], int]:
    """Eagerly collapse oversized tool results to a head + expand pointer.

    Size-driven and independent of the overall budget. Two gates:

    1. per-result: any tool result whose content exceeds ``max_chars``.
    2. per-batch aggregate: within one contiguous tool-result batch (one
       ``assistant.tool_calls`` step), if collapsible tool results still sum to
       more than ``round_max_chars``, collapse the largest remaining ones
       (largest-first) until that batch is under budget. Grouping per tool batch
       rather than across an entire multi-iteration user turn guarantees that
       completed earlier iterations are never mutated retroactively, preserving
       LLM KV-cache prefixes.

    ``expand_tool_result`` outputs are exempt — collapsing them would create an
    expand → collapse → expand loop; they are bounded by their own retrieval
    window instead. Already-collapsed results are skipped (idempotent).
    Returns ``(messages, number_collapsed)``.
    """
    result = list(messages)
    collapsed = 0

    for index, message in enumerate(result):
        if _is_collapsible(message, exempt_tool_names) and len(message.content) > max_chars:
            result[index] = _collapse_tool_result(message, preview_chars=preview_chars)
            collapsed += 1

    for batch_indices in _tool_batch_index_groups(result):
        eligible = [i for i in batch_indices if _is_collapsible(result[i], exempt_tool_names)]
        total = sum(len(result[i].content) for i in eligible)
        if total <= round_max_chars:
            continue
        for i in sorted(eligible, key=lambda i: len(result[i].content), reverse=True):
            if total <= round_max_chars:
                break
            before = len(result[i].content)
            if before <= preview_chars:
                break
            result[i] = _collapse_tool_result(result[i], preview_chars=preview_chars)
            collapsed += 1
            total -= before - len(result[i].content)

    return result, collapsed


def _tool_batch_index_groups(messages: list[UnifiedMessage]) -> list[list[int]]:
    """Group contiguous ``TOOL_RESULT`` indices (one tool-call step per batch).

    Once an iteration's tool batch completes and the next assistant turn starts,
    its indices never grow again, so per-batch collapse is strictly prefix-stable.
    """
    batches: list[list[int]] = []
    current: list[int] = []
    for index, message in enumerate(messages):
        if message.message_type == MessageType.TOOL_RESULT:
            current.append(index)
        elif current:
            batches.append(current)
            current = []
    if current:
        batches.append(current)
    return batches


def _collapse_tool_result(message: UnifiedMessage, *, preview_chars: int) -> UnifiedMessage:
    """Bounded preview + one actionable pointer. Noisy diagnostics live in metadata only.

    Execution tools (``bash`` / ``python``) keep a 40% head + 60% tail window so both
    the spill-path header and trailing tracebacks / exit codes stay visible without
    burning an extra ``expand_tool_result`` round-trip.
    """
    original = message.content
    if (
        message.tool_name in _HEAD_TAIL_PREVIEW_TOOLS
        and preview_chars >= 32
        and len(original) > preview_chars
    ):
        head_budget = max(16, int(preview_chars * 0.4))
        tail_budget = max(16, preview_chars - head_budget)
        head = original[:head_budget]
        nl_head = head.rfind("\n")
        if nl_head >= head_budget // 2:
            head = head[:nl_head]
        tail = original[-tail_budget:]
        nl_tail = tail.find("\n")
        if 0 < nl_tail <= tail_budget // 2:
            tail = tail[nl_tail + 1 :]
        omitted = max(0, len(original) - len(head) - len(tail))
        preview = f"{head}\n... [{omitted} chars omitted] ...\n{tail}"
    else:
        head = original[:preview_chars]
        # Prefer a newline boundary for a cleaner preview when one is reasonably close.
        newline = head.rfind("\n")
        if newline >= preview_chars // 2:
            head = head[:newline]
        omitted = len(original) - len(head)
        preview = head
    pointer = (
        f"\n{TOOL_RESULT_PREVIEW_MARKER}: {omitted} chars omitted — call "
        f'expand_tool_result(message_id="{message.id}") for the full output '
        f"(supports offset/limit paging)]"
    )
    collapsed = f"{preview}{pointer}"
    updates: dict = {
        "content": collapsed,
        "metadata": {
            **message.metadata,
            "tool_result_preview": {
                "source_message_id": message.id,
                "tool_name": message.tool_name,
                "is_error": message.is_error,
                "original_chars": len(original),
                "preview_chars": len(collapsed),
            },
        },
    }
    if message.tool_result:
        updates["tool_result"] = collapsed
    if message.content_parts:
        # Preserve image parts verbatim while syncing the text projection invariant.
        updates["content_parts"] = [TextPart(text=collapsed), *message.images()]
    return message.model_copy(update=updates)


_RESTORE_META_KEYS = (SKILL_RESTORE_META, TODO_RESTORE_META)


def _is_restore_message(message: UnifiedMessage) -> bool:
    return any(bool(message.metadata.get(key)) for key in _RESTORE_META_KEYS)


def _is_round_start(message: UnifiedMessage) -> bool:
    """True when ``message`` starts a distinct conversation round.

    Model-only injections (skill/todo restores, sub-agent completion/reconciliation
    notices) stay attached to their host round instead of splitting a single long
    turn, while real user turns, job callbacks, and refreshed personal memory
    snapshots start distinct rounds.
    """
    if message.message_type == MessageType.COMPACTION_SUMMARY:
        return True
    if message.message_type == MessageType.USER_INPUT:
        return (
            not is_model_only_metadata(message.metadata)
            or message.metadata.get("source") == JOB_CALLBACK_SOURCE
            or bool(message.metadata.get(PERSONAL_MEMORY_META))
            or bool(message.metadata.get(PLUGIN_CONTEXT_META))
        )
    return False


def _round_index_groups(
    messages: list[UnifiedMessage],
    indices: list[int] | None = None,
) -> list[list[int]]:
    """Group message indices into rounds starting at each real USER_INPUT / summary."""
    scan = list(range(len(messages))) if indices is None else indices
    groups: list[list[int]] = []
    current: list[int] = []
    for index in scan:
        starts_round = _is_round_start(messages[index])
        if starts_round and current:
            groups.append(current)
            current = [index]
        else:
            current.append(index)
    if current:
        groups.append(current)
    return groups


def _atomic_step_index_groups(
    messages: list[UnifiedMessage],
    indices: list[int],
) -> list[list[int]]:
    """Partition indices into atomic wire steps matching ``openai_wire_history``.

    Each ``assistant.tool_calls`` row plus its immediately contiguous
    ``TOOL_RESULT`` rows forms one indivisible step; every other row is a
    single-message step.
    """
    steps: list[list[int]] = []
    pos = 0
    total = len(indices)
    while pos < total:
        idx = indices[pos]
        if messages[idx].tool_calls:
            group = [idx]
            pos += 1
            while pos < total and messages[indices[pos]].message_type == MessageType.TOOL_RESULT:
                group.append(indices[pos])
                pos += 1
            steps.append(group)
        else:
            steps.append([idx])
            pos += 1
    return steps


@dataclass(frozen=True)
class TrimOutcome:
    """Result of O(N) two-stage history trimming (rounds, then intra-round atomic steps)."""

    messages: list[UnifiedMessage]
    rounds_dropped: int
    steps_dropped: int
    remaining_tokens: int
    dropped_summary: bool = False


def trim_history_to_fit(
    messages: list[UnifiedMessage],
    max_tokens: int,
    *,
    fixed_tokens: int = 0,
    max_drops: int | None = None,
    preserve_summary: bool = True,
    summary_fallback_max_tokens: int | None = None,
    image_budget: ImageBudgetPolicy | None = None,
) -> TrimOutcome:
    """Trim history in strict O(N) while preserving anchors and tool pairing.

    1. Precompute ``estimate_message_tokens`` once per message.
    2. When ``preserve_summary=True`` and ``messages[0]`` is ``COMPACTION_SUMMARY``,
       pin the summary (plus immediately contiguous skill/todo restores) as an anchor.
    3. Stage 1: drop oldest complete rounds (keeping at least the newest round).
    4. Stage 2: if still over ``max_tokens``, pin the surviving round's opening real
       ``USER_INPUT`` (if present) and drop oldest complete atomic tool steps
       (``assistant.tool_calls + TOOL_RESULT*``), keeping at least the newest step.
       If leading restores still push over ``max_tokens``, drop restores before summary.
    5. Stage 3 (optional): only when ``summary_fallback_max_tokens`` is given, still
       exceeds that hard ceiling, and a real opening ``USER_INPUT`` anchor exists,
       drop the prior-turn summary anchor so the newest user request can still proceed.
    """
    if not messages:
        return TrimOutcome([], 0, 0, 0)
    base_tokens = [estimate_message_tokens(m) for m in messages]
    deltas = _image_part_token_delta(messages, image_budget)
    msg_tokens = (
        [max(0, base_tokens[i] + deltas.get(i, 0)) for i in range(len(messages))]
        if deltas
        else list(base_tokens)
    )
    total = sum(msg_tokens)
    vision_offload = _has_active_vision_offload(image_budget)

    anchor_indices: list[int] = []
    body_indices: list[int] = []
    if preserve_summary and messages[0].message_type == MessageType.COMPACTION_SUMMARY:
        anchor_indices.append(0)
        for index in range(1, len(messages)):
            if _is_restore_message(messages[index]):
                anchor_indices.append(index)
            else:
                body_indices.append(index)
    else:
        body_indices = list(range(len(messages)))
    if not body_indices:
        return TrimOutcome(list(messages), 0, 0, total)

    groups = _round_index_groups(messages, body_indices)
    # Never let trailing model-only sync rows (e.g. mid-turn personal memory or
    # plugin context reminders appended after compaction) form a fake final round
    # that causes Stage 1 to drop the preceding real user turn.
    while len(groups) >= 2 and all(
        is_model_only_metadata(messages[i].metadata) for i in groups[-1]
    ):
        groups[-2].extend(groups.pop())
    drop_budget = max_drops if max_drops is not None else None

    round_limit = len(groups) - 1
    if drop_budget is not None:
        round_limit = min(round_limit, max(0, drop_budget))
    if (
        vision_offload
        and image_budget is not None
        and any(wire_image_parts(messages[i]) for i in anchor_indices)
    ):
        rounds_dropped, total = _drop_chunks_with_pinned_images(
            messages,
            base_tokens,
            anchor_indices,
            groups,
            limit=round_limit,
            max_tokens=max_tokens,
            fixed_tokens=fixed_tokens,
            image_budget=image_budget,
        )
    else:
        round_tokens = [sum(msg_tokens[i] for i in group) for group in groups]
        rounds_dropped = 0
        while rounds_dropped < round_limit and fixed_tokens + total > max_tokens:
            total -= round_tokens[rounds_dropped]
            rounds_dropped += 1

    if fixed_tokens + total <= max_tokens:
        kept_indices = sorted(
            [
                *anchor_indices,
                *(i for group in groups[rounds_dropped:] for i in group),
            ]
        )
        return TrimOutcome(
            [messages[i] for i in kept_indices],
            rounds_dropped,
            0,
            total,
        )

    # Stage 2: single surviving round still exceeds budget — trim oldest complete
    # atomic steps inside that round while pinning the opening user goal anchor.
    last_round = groups[-1]
    if last_round and _is_round_start(messages[last_round[0]]):
        round_anchor = [last_round[0]]
        step_body = last_round[1:]
    else:
        round_anchor = []
        step_body = list(last_round)

    steps = _atomic_step_index_groups(messages, step_body)
    step_limit = max(0, len(steps) - 1)
    if drop_budget is not None:
        step_limit = min(step_limit, max(0, drop_budget - rounds_dropped))
    stage2_pinned = [*anchor_indices, *round_anchor]
    pinned_has_images = vision_offload and any(wire_image_parts(messages[i]) for i in stage2_pinned)
    if pinned_has_images and image_budget is not None:
        steps_dropped, total = _drop_chunks_with_pinned_images(
            messages,
            base_tokens,
            stage2_pinned,
            steps,
            limit=step_limit,
            max_tokens=max_tokens,
            fixed_tokens=fixed_tokens,
            image_budget=image_budget,
        )
    else:
        step_tokens = [sum(msg_tokens[i] for i in step) for step in steps]
        steps_dropped = 0
        while steps_dropped < step_limit and fixed_tokens + total > max_tokens:
            total -= step_tokens[steps_dropped]
            steps_dropped += 1

    # If leading restore rows after a summary push over budget, shed restores before summary.
    kept_anchor = list(anchor_indices)
    tail_step_indices = [i for step in steps[steps_dropped:] for i in step]
    while len(kept_anchor) > 1 and fixed_tokens + total > max_tokens:
        dropped_idx = kept_anchor.pop()
        if pinned_has_images:
            kept_now = sorted([*kept_anchor, *round_anchor, *tail_step_indices])
            total = sum(_apply_image_deltas(messages, base_tokens, kept_now, image_budget))
        else:
            total -= msg_tokens[dropped_idx]

    # Stage 3: hard-ceiling fallback — shed stale prior-turn summary ONLY if a real
    # opening USER_INPUT anchor survives so every provider still begins with role="user".
    dropped_summary = False
    if (
        summary_fallback_max_tokens is not None
        and fixed_tokens + total > summary_fallback_max_tokens
        and kept_anchor
        and round_anchor
    ):
        if pinned_has_images:
            kept_anchor = []
            kept_now = sorted([*round_anchor, *tail_step_indices])
            total = sum(_apply_image_deltas(messages, base_tokens, kept_now, image_budget))
        else:
            for idx in kept_anchor:
                total -= msg_tokens[idx]
            kept_anchor = []
        dropped_summary = True

    kept_indices = sorted(
        [
            *kept_anchor,
            *round_anchor,
            *tail_step_indices,
        ]
    )
    return TrimOutcome(
        [messages[i] for i in kept_indices],
        rounds_dropped,
        steps_dropped,
        total,
        dropped_summary=dropped_summary,
    )


def group_rounds(messages: list[UnifiedMessage]) -> list[list[UnifiedMessage]]:
    """Split active history into rounds starting at each USER_INPUT / summary boundary."""
    return [[messages[i] for i in group] for group in _round_index_groups(messages)]


def drop_oldest_round(messages: list[UnifiedMessage]) -> list[UnifiedMessage] | None:
    """Drop the oldest round; keep at least one round. None if cannot drop."""
    groups = _round_index_groups(messages)
    if len(groups) < 2:
        return None
    return [messages[i] for group in groups[1:] for i in group]


def drop_oldest_rounds_to_fit(
    messages: list[UnifiedMessage],
    max_tokens: int,
    *,
    fixed_tokens: int = 0,
    max_drops: int | None = None,
    image_budget: ImageBudgetPolicy | None = None,
) -> tuple[list[UnifiedMessage], int, int]:
    """Drop oldest complete rounds in O(N) until ``fixed_tokens + remaining <= max_tokens``.

    Each message's token count is evaluated once instead of re-tokenizing the
    entire tail on every dropped round. Always preserves at least the newest
    round (matching :func:`drop_oldest_round`). Returns
    ``(trimmed_messages, drops, remaining_tokens)``.
    """
    groups = _round_index_groups(messages)
    if not groups:
        return [], 0, 0
    msg_tokens = _estimate_message_tokens_list(messages, image_budget=image_budget)
    round_tokens = [sum(msg_tokens[i] for i in group) for group in groups]
    total = sum(round_tokens)
    limit = len(groups) - 1
    if max_drops is not None:
        limit = min(limit, max(0, max_drops))
    drops = 0
    while drops < limit and fixed_tokens + total > max_tokens:
        total -= round_tokens[drops]
        drops += 1
    if drops == 0:
        return list(messages), 0, total
    start_index = groups[drops][0]
    return list(messages[start_index:]), drops, total


def tool_pairing_balanced_before(messages: list[UnifiedMessage], index: int) -> bool:
    """True when cutting before ``index`` does not split a contiguous tool group.

    A group is ``assistant.tool_calls`` immediately followed by its ``TOOL_RESULT``
    rows — the same boundary ``openai_wire_history`` uses. System notices, a
    second assistant turn, or dual-loop ``tool_calls`` close the previous group
    (missing results are synthesized on the wire). A global unmatched-call
    counter is wrong: one leaked pair then poisons every later cut.
    """
    if index <= 0 or index >= len(messages):
        return True
    if messages[index].message_type != MessageType.TOOL_RESULT:
        return True
    start = _contiguous_tool_group_start(messages, index)
    return start is None


def _contiguous_tool_group_start(
    messages: list[UnifiedMessage],
    index: int,
) -> int | None:
    """Assistant index of the contiguous tool group containing ``index``, if any."""
    if index < 0 or index >= len(messages):
        return None
    cursor = index
    if messages[cursor].message_type != MessageType.TOOL_RESULT:
        return None
    while cursor > 0 and messages[cursor - 1].message_type == MessageType.TOOL_RESULT:
        cursor -= 1
    previous = cursor - 1
    if previous >= 0 and messages[previous].tool_calls:
        return previous
    return None


def select_compactable_range(
    messages: list[UnifiedMessage],
    retain_tokens: int,
    *,
    image_budget: ImageBudgetPolicy | None = None,
) -> int | None:
    """Return the list index where the verbatim tail starts, or ``None``.

    Walks atomic wire steps (``assistant.tool_calls + TOOL_RESULT*`` or a single
    message) newest-first, pricing each step atomically so neither tool pairing
    nor a large boundary step can overshoot ``retain_tokens``. Always retains at
    least the newest step; returns ``len(messages)`` if ``retain_tokens == 0`` and
    only one step exists, or ``None`` when the whole list is the tail.
    """
    if not messages:
        return None
    retain_tokens = max(0, retain_tokens)
    msg_tokens = _estimate_message_tokens_list(messages, image_budget=image_budget)
    steps = _atomic_step_index_groups(messages, list(range(len(messages))))
    if not steps:
        return None
    accumulated = 0
    keep_from = len(messages)
    for step in reversed(steps):
        step_tokens = sum(msg_tokens[i] for i in step)
        if keep_from < len(messages) and accumulated + step_tokens > retain_tokens:
            break
        accumulated += step_tokens
        keep_from = step[0]
        if accumulated >= retain_tokens:
            break
    if keep_from <= 0:
        return len(messages) if retain_tokens == 0 else None
    return keep_from


def _compact_tool_results_for_summary(
    messages: list[UnifiedMessage],
    *,
    preview_chars: int,
) -> tuple[list[UnifiedMessage], int]:
    """Shorten surviving tool results before dropping entire rounds from summarizer input.

    Only invoked when eager collapse still overflows ``max_input_tokens``. Never mutates
    canonical DB rows, never truncates ``USER_INPUT`` / ``ASSISTANT_RESPONSE``, and skips
    rewrites that would not strictly shorten the content.
    """
    compacted: list[UnifiedMessage] = []
    shortened = 0
    for message in messages:
        if message.message_type == MessageType.TOOL_RESULT and len(message.content) > preview_chars:
            base = message
            prior_preview = message.metadata.get("tool_result_preview")
            if isinstance(prior_preview, dict):
                marker_pos = message.content.rfind(f"\n{TOOL_RESULT_PREVIEW_MARKER}")
                if marker_pos >= 0:
                    base = message.model_copy(update={"content": message.content[:marker_pos]})
            if len(base.content) > preview_chars:
                candidate = _collapse_tool_result(base, preview_chars=preview_chars)
                if len(candidate.content) < len(message.content):
                    meta = dict(candidate.metadata)
                    preview_meta = dict(meta["tool_result_preview"])
                    preview_meta["summary_compacted"] = True
                    if isinstance(prior_preview, dict) and "original_chars" in prior_preview:
                        preview_meta["original_chars"] = prior_preview["original_chars"]
                    meta["tool_result_preview"] = preview_meta
                    candidate = candidate.model_copy(update={"metadata": meta})
                    compacted.append(candidate)
                    shortened += 1
                    continue
        compacted.append(message)
    return compacted, shortened


def prepare_summarize_input(
    messages: list[UnifiedMessage],
    *,
    system_prompt: str,
    max_input_tokens: int,
    max_chars: int,
    preview_chars: int,
    round_max_chars: int,
    max_drops: int = MAX_SUMMARIZE_DROP_RETRIES,
    extra_fixed_tokens: int = 0,
    image_budget: ImageBudgetPolicy | None = None,
) -> tuple[list[UnifiedMessage], int, int]:
    """Collapse oversized tools eagerly, shorten tool outputs on overflow, then trim O(N).

    When ``messages`` already fits ``max_input_tokens`` after eager collapse, tool
    results under ``max_chars`` stay verbatim (SCMP-9). Only when the input would
    otherwise drop entire rounds/steps do we shorten surviving tool results to a
    compact head/tail preview first, preserving every user/assistant arc before
    falling back to two-stage round/step dropping.
    """
    working, projected = collapse_large_tool_results(
        messages,
        max_chars=max_chars,
        preview_chars=preview_chars,
        round_max_chars=round_max_chars,
    )
    fixed_tokens = estimate_tokens(system_prompt) + max(0, extra_fixed_tokens)
    outcome = trim_history_to_fit(
        working,
        max_input_tokens,
        fixed_tokens=fixed_tokens,
        max_drops=max_drops,
        preserve_summary=True,
        image_budget=image_budget,
    )
    drops = outcome.rounds_dropped + outcome.steps_dropped
    if drops > 0:
        compact_preview = min(preview_chars, _SUMMARY_COMPACT_PREVIEW_CHARS)
        if any(
            m.message_type == MessageType.TOOL_RESULT and len(m.content) > compact_preview
            for m in working
        ):
            shrunk, extra_projected = _compact_tool_results_for_summary(
                working,
                preview_chars=compact_preview,
            )
            if extra_projected > 0:
                shrunk_outcome = trim_history_to_fit(
                    shrunk,
                    max_input_tokens,
                    fixed_tokens=fixed_tokens,
                    max_drops=max_drops,
                    preserve_summary=True,
                    image_budget=image_budget,
                )
                shrunk_drops = shrunk_outcome.rounds_dropped + shrunk_outcome.steps_dropped
                if shrunk_drops < drops or (
                    shrunk_drops == drops
                    and shrunk_outcome.remaining_tokens < outcome.remaining_tokens
                ):
                    return shrunk_outcome.messages, shrunk_drops, projected + extra_projected
    return outcome.messages, drops, projected
