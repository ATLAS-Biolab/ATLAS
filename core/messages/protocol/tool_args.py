"""Safe parsing of LLM tool-call argument payloads."""

from __future__ import annotations

import json
from typing import Any


def parse_function_arguments(args_raw: Any) -> tuple[dict[str, Any], bool, str | None]:
    """Try to obtain an object for Atlas tool execution without raising.

    Returns ``(parameters, is_incomplete, raw)``.

    ``raw`` is always the original payload when it was a string (or a
    stringified non-object). JSON is only one attempt to produce a ``dict``
    for builtin tools — arguments on the wire are a string and are not
    required to be JSON. Parse failure / empty / non-object means
    ``is_incomplete=True`` so the executor can pair a synthetic tool_result
    and skip execution. The call itself is never discarded.
    """
    if args_raw is None:
        return {}, True, None
    if isinstance(args_raw, dict):
        return dict(args_raw), False, None
    if not isinstance(args_raw, str):
        try:
            return dict(args_raw), False, None
        except (TypeError, ValueError):
            return {}, True, str(args_raw)

    raw = args_raw
    if not raw.strip():
        return {}, True, raw
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}, True, raw
    if not isinstance(parsed, dict):
        return {}, True, raw
    return parsed, False, raw


def argument_parse_failure(raw: str | None) -> str | None:
    """Parser error when arguments are invalid but were not cut off.

    ``None`` means the payload looks truncated, so the executor keeps the
    write-splitting hint. A finished payload that is simply not a JSON object
    returns the decoder message only.
    """
    if raw is None or not raw.strip():
        return "arguments were empty"
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        if _payload_was_truncated(raw, exc):
            return None
        return str(exc)
    if isinstance(parsed, dict):
        return None
    return f"arguments must be a JSON object, got {type(parsed).__name__}"


def _payload_was_truncated(raw: str, exc: json.JSONDecodeError) -> bool:
    """True when the decoder stopped because the payload ended early."""
    if exc.msg.startswith("Unterminated"):
        return True
    return exc.pos >= len(raw)
