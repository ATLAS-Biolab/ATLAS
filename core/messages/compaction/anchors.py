"""Deterministic non-LLM anchors extracted from the compacted message span.

Pure, zero-I/O, zero-schema extraction: scans only verified successful tool
results in the current compacted prefix (no persisted shadow schema, no mutable
external job scraping) so exact workspace paths, saved tool-output paths, and
an in-flight turn's verbatim user request survive without LLM paraphrase drift.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from core.messages.models import (
    JOB_CALLBACK_SOURCE,
    MessageType,
    UnifiedMessage,
    is_model_only_metadata,
)

ANCHORS_OPEN_TAG = "<workspace-anchors>"
ANCHORS_CLOSE_TAG = "</workspace-anchors>"

_MAX_MODIFIED_FILES = 15
_MAX_READ_FILES = 10
_MAX_SPILL_FILES = 8
_MAX_ACTIVE_USER_CHARS = 1_500

_MODIFY_TOOLS = frozenset({"file_write", "file_edit"})
_READ_TOOLS = frozenset({"file_read"})
_INTERNAL_PATH_SEGMENTS = ("/.todos/", "/.memory/")
_SPILL_PATH_RE = re.compile(r"/workspace/\.jobs/[A-Za-z0-9._/\-]+")


@dataclass(frozen=True)
class CompactionAnchors:
    """Bounded, deterministic facts anchored into a ``COMPACTION_SUMMARY``."""

    modified_files: tuple[str, ...] = ()
    read_files: tuple[str, ...] = ()
    spill_files: tuple[str, ...] = ()
    active_user_request: str = ""

    def is_empty(self) -> bool:
        return not (
            self.modified_files or self.read_files or self.spill_files or self.active_user_request
        )


_ACTIVE_USER_HEADER = "Active user request (verbatim):"


def extract_compaction_anchors(
    prefix: list[UnifiedMessage],
    tail: list[UnifiedMessage],
    *,
    include_active_user_request: bool = False,
    full_history: list[UnifiedMessage] | None = None,
) -> CompactionAnchors:
    """Extract verified file paths, spill paths, and optional mid-turn user request.

    - Only successful (``not is_error``) ``TOOL_RESULT`` messages contribute file
      and spill paths, avoiding failed/denied typo paths.
    - When chained mid-turn compaction (C#2, C#3, ...) runs within the same
      unfinished turn, ``full_history`` lets us scan from the current turn's
      originating ``USER_INPUT`` up through ``prefix`` so verified file paths
      and the verbatim user request survive across repeated compactions inside
      one long turn without adding any shadow schema.
    - ``active_user_request`` is extracted ONLY when ``include_active_user_request``
      is True (mid-turn compaction of an unfinished turn) and ``tail`` does not
      already contain a real ``USER_INPUT``.
    """
    tail_has_user = any(_is_real_user_input(m) for m in tail)
    scan_messages = _resolve_anchor_span(
        prefix,
        tail_has_user=tail_has_user,
        full_history=full_history,
    )
    call_paths = _index_tool_call_paths(scan_messages)
    modified: list[str] = []
    read: list[str] = []
    spills: list[str] = []

    for msg in scan_messages:
        if msg.message_type != MessageType.TOOL_RESULT or msg.is_error:
            continue
        name = (msg.tool_name or "").strip()
        if name in _MODIFY_TOOLS or name in _READ_TOOLS:
            path = _result_file_path(msg, call_paths)
            if path:
                _push_unique(modified if name in _MODIFY_TOOLS else read, path)
        if msg.content:
            for match in _SPILL_PATH_RE.findall(msg.content):
                cleaned = match.rstrip(".,;:)'\"]>`")
                if cleaned:
                    _push_unique(spills, cleaned)

    modified_capped = tuple(modified[-_MAX_MODIFIED_FILES:])
    modified_set = set(modified_capped)
    read_capped = tuple(p for p in read if p not in modified_set)[-_MAX_READ_FILES:]
    spills_capped = tuple(spills[-_MAX_SPILL_FILES:])

    active_user_request = ""
    if include_active_user_request and not tail_has_user:
        latest_user = next(
            (
                (m.display_content.strip() or m.content.strip())
                for m in reversed(scan_messages)
                if _is_real_user_input(m)
            ),
            "",
        )
        if not latest_user and prefix and prefix[0].message_type == MessageType.COMPACTION_SUMMARY:
            latest_user = _extract_prior_active_user_request(prefix[0].content)
        if latest_user:
            active_user_request = _bound_text(latest_user, max_chars=_MAX_ACTIVE_USER_CHARS)

    return CompactionAnchors(
        modified_files=modified_capped,
        read_files=read_capped,
        spill_files=spills_capped,
        active_user_request=active_user_request,
    )


def render_compaction_anchors(
    anchors: CompactionAnchors,
    *,
    include_user_request: bool = True,
) -> str:
    """Render deterministic anchors as a compact block appended to the summary."""
    lines: list[str] = []
    if anchors.modified_files:
        lines.append("Modified files:")
        lines.extend(f"- {path}" for path in anchors.modified_files)
    if anchors.read_files:
        lines.append("Read files:")
        lines.extend(f"- {path}" for path in anchors.read_files)
    if anchors.spill_files:
        lines.append("Saved tool outputs:")
        lines.extend(f"- {path}" for path in anchors.spill_files)
    if include_user_request and anchors.active_user_request:
        lines.append(_ACTIVE_USER_HEADER)
        lines.append(anchors.active_user_request)
    if not lines:
        return ""
    return f"{ANCHORS_OPEN_TAG}\n" + "\n".join(lines) + f"\n{ANCHORS_CLOSE_TAG}"


def _resolve_anchor_span(
    prefix: list[UnifiedMessage],
    *,
    tail_has_user: bool,
    full_history: list[UnifiedMessage] | None,
) -> list[UnifiedMessage]:
    """Expand chained same-turn compaction back to the active turn's ``USER_INPUT``."""
    if (
        tail_has_user
        or not full_history
        or not prefix
        or prefix[0].message_type != MessageType.COMPACTION_SUMMARY
    ):
        return prefix

    id_to_idx = {m.id: idx for idx, m in enumerate(full_history)}
    summary_idx = id_to_idx.get(prefix[0].id)
    end_idx: int | None = None
    for msg in reversed(prefix):
        pos = id_to_idx.get(msg.id)
        if pos is not None:
            end_idx = pos
            break
    if summary_idx is None or end_idx is None or end_idx < summary_idx:
        return prefix

    turn_start: int | None = None
    for idx in range(end_idx, -1, -1):
        if _is_real_user_input(full_history[idx]):
            turn_start = idx
            break
    if turn_start is None or turn_start >= summary_idx:
        return prefix
    return full_history[turn_start : end_idx + 1]


def _extract_prior_active_user_request(summary_content: str) -> str:
    """Fallback carry-forward when mid-turn compaction resumes after restart."""
    if not summary_content:
        return ""
    open_pos = summary_content.rfind(ANCHORS_OPEN_TAG)
    close_pos = summary_content.rfind(ANCHORS_CLOSE_TAG)
    if open_pos == -1 or close_pos <= open_pos:
        return ""
    block = summary_content[open_pos + len(ANCHORS_OPEN_TAG) : close_pos]
    marker = f"\n{_ACTIVE_USER_HEADER}\n"
    idx = block.find(marker)
    if idx == -1:
        if block.lstrip().startswith(f"{_ACTIVE_USER_HEADER}\n"):
            return block.lstrip()[len(_ACTIVE_USER_HEADER) + 1 :].strip()
        return ""
    return block[idx + len(marker) :].strip()


def _is_real_user_input(message: UnifiedMessage) -> bool:
    if message.message_type != MessageType.USER_INPUT:
        return False
    if is_model_only_metadata(message.metadata):
        return False
    if message.metadata.get("source") == JOB_CALLBACK_SOURCE:
        return False
    return bool(message.display_content.strip() or message.content.strip())


def _index_tool_call_paths(messages: list[UnifiedMessage]) -> dict[str, str]:
    """Map ``tool_call_id`` -> validated file path from assistant tool calls."""
    by_id: dict[str, str] = {}
    for msg in messages:
        if not msg.tool_calls:
            continue
        for call in msg.tool_calls:
            if not isinstance(call, dict):
                continue
            call_id = str(call.get("id") or "").strip()
            fn = call.get("function")
            if not call_id or not isinstance(fn, dict):
                continue
            name = str(fn.get("name") or "").strip()
            if name not in _MODIFY_TOOLS and name not in _READ_TOOLS:
                continue
            path = _clean_path(_parse_json_dict(fn.get("arguments")).get("path"))
            if path:
                by_id[call_id] = path
    return by_id


def _result_file_path(message: UnifiedMessage, call_paths: dict[str, str]) -> str:
    data = message.metadata.get("data")
    if isinstance(data, dict):
        params = data.get("tool_params")
        if isinstance(params, dict):
            path = _clean_path(params.get("path"))
            if path:
                return path
    if message.tool_params:
        path = _clean_path(_parse_json_dict(message.tool_params).get("path"))
        if path:
            return path
    if message.tool_call_id:
        return call_paths.get(message.tool_call_id, "")
    return ""


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _clean_path(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    path = raw.strip()
    if not path or "\n" in path or len(path) > 300:
        return ""
    if any(seg in path for seg in _INTERNAL_PATH_SEGMENTS):
        return ""
    return path


def _push_unique(items: list[str], value: str) -> None:
    if value in items:
        items.remove(value)
    items.append(value)


def _bound_text(text: str, *, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    head_len = int(max_chars * 0.7)
    tail_len = max(64, max_chars - head_len - 32)
    omitted = len(text) - head_len - tail_len
    head = text[:head_len].rstrip()
    tail = text[-tail_len:].lstrip()
    return f"{head}\n... [{omitted} chars omitted] ...\n{tail}"
