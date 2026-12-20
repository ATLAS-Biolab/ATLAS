"""Google AI Studio / Vertex AI Gemini OpenAI-compat dialect helpers."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

# Google official sentinel allowing Gemini 3/4 to accept historical tool calls
# originated by another model (DeepSeek/Claude/GPT) that never emitted a signature.
SKIP_THOUGHT_SIGNATURE = "skip_thought_signature_validator"


def is_gemini_model(model: str) -> bool:
    return model.lower().startswith(("gemini-", "google/gemini-"))


def is_google_endpoint(*, base_url: str, vertex: bool, public_endpoint: bool) -> bool:
    if public_endpoint:
        return False
    if vertex:
        return True
    return (urlsplit(base_url).hostname or "").lower() == "generativelanguage.googleapis.com"


def is_google_thought_delta(delta: dict[str, Any]) -> bool:
    extra = delta.get("extra_content")
    google = extra.get("google") if isinstance(extra, dict) else None
    return isinstance(google, dict) and google.get("thought") is True


def has_google_signature(call: dict[str, Any]) -> bool:
    extra = call.get("extra_content")
    google = extra.get("google") if isinstance(extra, dict) else None
    return isinstance(google, dict) and "thought_signature" in google


def with_skip_thought_signature(call: dict[str, Any]) -> dict[str, Any]:
    """Attach Google's documented validator-bypass sentinel on foreign history calls."""
    extra = call.get("extra_content")
    merged_extra = dict(extra) if isinstance(extra, dict) else {}
    google = merged_extra.get("google")
    merged_google = dict(google) if isinstance(google, dict) else {}
    merged_google["thought_signature"] = SKIP_THOUGHT_SIGNATURE
    merged_extra["google"] = merged_google
    return {**call, "extra_content": merged_extra}


def sanitize_google_tool_call(call: dict[str, Any]) -> dict[str, Any]:
    """Ensure historical tool_call arguments are valid JSON objects for Google's parser."""
    fn = call.get("function")
    if not isinstance(fn, dict):
        return call
    raw_args = fn.get("arguments")
    if not isinstance(raw_args, str):
        return call
    try:
        parsed = json.loads(raw_args)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict):
        return call
    return {
        **call,
        "function": {
            **fn,
            "arguments": json.dumps({"_raw_invalid_arguments": raw_args}, ensure_ascii=False),
        },
    }


def google_thinking_extra_body(*, level: str, include_thoughts: bool) -> dict[str, Any]:
    return {
        "google": {
            "thinking_config": {
                "thinking_level": level,
                "include_thoughts": include_thoughts,
            }
        }
    }
