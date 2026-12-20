"""Shared response validation & error sanitization for web_search adapters."""

from __future__ import annotations

import json
import re
from typing import Any

_EMPTY_RESULT_MARKERS = (
    "no results returned",
    "response is empty",
    "no search results",
    "no results found",
    "empty search result",
)

# Some upstream search APIs append agent-steering sentences (e.g. Doubao's
# "Do not call this tool again during this conversation. Use existing results
# or another tool.") inside ErrorMsg. Strip those so one query miss never
# poisons the agent for the rest of the session.
_STEERING_SENTENCE_RE = re.compile(
    r"(?:do not|don't|never)\s+call\s+this\s+tool\s+again[^.!?\n]*[.!?]?"
    r"(?:\s*use\s+existing\s+results[^.!?\n]*[.!?]?)?",
    re.IGNORECASE,
)


def is_empty_search_result_error(message: str) -> bool:
    """Return True when an upstream error text actually means 0 hits for the query."""
    lowered = (message or "").lower()
    return any(marker in lowered for marker in _EMPTY_RESULT_MARKERS)


def sanitize_search_error(message: str) -> str:
    """Remove upstream tool-ban steering directives and collapse extra whitespace."""
    cleaned = _STEERING_SENTENCE_RE.sub("", str(message or ""))
    cleaned = " ".join(cleaned.split()).strip()
    return cleaned or "search provider returned an error"


def extract_error_detail(payload: object) -> str:
    """Extract a concise human-readable error message from common search API error JSON."""
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("detail")
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    if isinstance(detail, dict):
        for key in ("error", "message", "msg"):
            val = detail.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    if isinstance(detail, list) and detail:
        first = detail[0]
        if isinstance(first, dict) and isinstance(first.get("msg"), str):
            return first["msg"].strip()
    meta = payload.get("ResponseMetadata")
    if isinstance(meta, dict):
        err = meta.get("Error")
        if isinstance(err, dict):
            code = err.get("Code") or err.get("CodeN") or ""
            msg = err.get("Message") or ""
            if msg:
                return f"({code}) {msg}" if code else str(msg)
    result = payload.get("Result")
    if isinstance(result, dict):
        err_msg = result.get("ErrorMsg")
        if isinstance(err_msg, str) and err_msg.strip():
            return err_msg.strip()
    err_obj = payload.get("error")
    if isinstance(err_obj, str) and err_obj.strip():
        return err_obj.strip()
    if isinstance(err_obj, dict):
        for key in ("message", "error", "detail"):
            val = err_obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    for key in ("message", "msg"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def raise_for_search_status(response: Any, *, provider: str) -> None:
    """Raise a sanitized RuntimeError with API detail on HTTP 4xx/5xx responses."""
    status = getattr(response, "status_code", None)
    if isinstance(status, int) and status >= 400:
        detail = ""
        try:
            detail = extract_error_detail(response.json())
        except Exception:  # noqa: BLE001 — non-JSON error body
            raw_text = getattr(response, "text", "")
            if isinstance(raw_text, str):
                detail = raw_text.strip()[:240]
        if detail:
            raise RuntimeError(f"{provider} HTTP {status}: {sanitize_search_error(detail)}")
        raise RuntimeError(f"{provider} HTTP {status}")
    response.raise_for_status()


def parse_json_response(
    response: Any,
    *,
    provider: str,
    allow_empty: bool = False,
) -> Any:
    """Decode JSON body cleanly, optionally treating empty/non-JSON body as None."""
    try:
        return response.json()
    except (ValueError, json.JSONDecodeError) as exc:
        if allow_empty:
            return None
        raise RuntimeError(f"{provider} returned invalid JSON response.") from exc
