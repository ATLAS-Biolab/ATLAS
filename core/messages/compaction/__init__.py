"""Pure history compaction primitives and prompt constants.

Stateful LLM orchestration lives in :mod:`core.orchestration.compactor` so
:mod:`core.messages` stays strictly acyclic below :mod:`core.orchestration`.
"""

from core.messages.compaction.anchors import (
    ANCHORS_CLOSE_TAG,
    ANCHORS_OPEN_TAG,
    CompactionAnchors,
    extract_compaction_anchors,
    render_compaction_anchors,
)
from core.messages.compaction.overflow import (
    ImageBudgetPolicy,
    TrimOutcome,
    collapse_large_tool_results,
    estimate_messages_tokens,
    make_budget,
    prepare_summarize_input,
    select_compactable_range,
    trim_history_to_fit,
)
from core.messages.compaction.prompts import (
    SUMMARIZATION_PROMPT,
    SUMMARY_PREFIX,
    build_summarization_prompt,
)

__all__ = [
    "ANCHORS_CLOSE_TAG",
    "ANCHORS_OPEN_TAG",
    "CompactionAnchors",
    "ImageBudgetPolicy",
    "SUMMARIZATION_PROMPT",
    "SUMMARY_PREFIX",
    "TrimOutcome",
    "build_summarization_prompt",
    "collapse_large_tool_results",
    "estimate_messages_tokens",
    "extract_compaction_anchors",
    "make_budget",
    "prepare_summarize_input",
    "render_compaction_anchors",
    "select_compactable_range",
    "trim_history_to_fit",
]
