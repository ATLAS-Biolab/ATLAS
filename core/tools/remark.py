"""User-facing tool remark shown next to the fold title."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from core.tools.base import ToolOutput

REMARK_MAX_UNITS = 15
REMARK_MAX_CHARS = REMARK_MAX_UNITS  # CJK: 15 characters
REMARK_MAX_WORDS = REMARK_MAX_UNITS  # Latin: 15 whitespace-separated words

_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")

REMARK_PROPERTY: dict[str, Any] = {
    "remark": {
        "type": "string",
        "description": (f"Action description label (≤{REMARK_MAX_WORDS} words or CJK chars)"),
    }
}


def clip_remark(value: object, *, max_units: int = REMARK_MAX_UNITS) -> str:
    """Strip and hard-cut: CJK by characters, otherwise by words."""
    text = str(value or "").strip()
    if not text:
        return ""
    if _CJK_RE.search(text):
        return text[:max_units]
    return " ".join(text.split()[:max_units])


def apply_remark(output: ToolOutput, parameters: dict[str, Any] | None) -> ToolOutput:
    """On success, prefer the agent remark as the fold-header summary."""
    if output.is_error:
        return output
    remark = clip_remark((parameters or {}).get("remark"))
    if not remark:
        return output
    return replace(output, summary=remark)


# Pending tool_call cards: show what is about to run (command/path/query).
# Never ship `content` / full source — a large file_write would stall the WS card.
_PENDING_PREVIEW_KEYS = ("command", "path", "query", "url", "pattern", "code", "task", "prompt")
_PENDING_PARAM_KEYS = ("remark", "name", "path", "query", "url", "pattern", "command", "prompt")
_PENDING_PREVIEW_MAX = 80
_PENDING_PARAM_MAX = 200


def pending_tool_summary(parameters: dict[str, Any] | None) -> str:
    """One-line preview for an in-flight tool_call card (not persisted)."""
    params = parameters or {}
    remark = clip_remark(params.get("remark"))
    if remark:
        return remark
    for key in _PENDING_PREVIEW_KEYS:
        raw = params.get(key)
        if not isinstance(raw, str):
            continue
        text = raw.strip()
        if not text:
            continue
        if key == "code":
            text = text.splitlines()[0].strip()
        if not text:
            continue
        if len(text) <= _PENDING_PREVIEW_MAX:
            return text
        return f"{text[: _PENDING_PREVIEW_MAX - 3]}..."
    return ""


def pending_tool_details(parameters: dict[str, Any] | None) -> str:
    """Fold body for in-flight cards: the generation prompt, not the remark."""
    raw = (parameters or {}).get("prompt")
    if not isinstance(raw, str):
        return ""
    return raw.strip()


def pending_display_params(parameters: dict[str, Any] | None) -> dict[str, str]:
    """Safe subset for the in-flight tool_call card (no file body / code)."""
    slim: dict[str, str] = {}
    for key in _PENDING_PARAM_KEYS:
        raw = (parameters or {}).get(key)
        if not isinstance(raw, str):
            continue
        text = raw.strip()
        if not text:
            continue
        if len(text) > _PENDING_PARAM_MAX:
            text = f"{text[: _PENDING_PARAM_MAX - 3]}..."
        slim[key] = text
    return slim
