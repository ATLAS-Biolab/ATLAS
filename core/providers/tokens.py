"""Token counting port and deterministic CJK/UTF-8-aware estimator.

The counter is a process-level singleton so synchronous call sites
(`estimate_tokens`, `TokenService`) do not each need an injected dependency.
Tests or specialized deployments may swap it via :func:`set_token_counter`.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Protocol, runtime_checkable

# OpenAI high-detail tile formula: scale long edge to 2048, short edge to 768,
# then 512×512 tiles at 170 tokens each plus 85 base tokens.
_TILE_PX = 512
_TILE_TOKENS = 170
_BASE_TOKENS = 85
_LOW_DETAIL_TOKENS = 85
_MAX_LONG_SIDE = 2048
_MAX_SHORT_SIDE = 768
# Anthropic vision rule: proportionally resize so long edge <= 1568 and total
# pixels <= 1.15M, then ceil(pixels / 750) (~1,534–1,600 tokens max per image).
_ANTHROPIC_MAX_LONG_SIDE = 1568
_ANTHROPIC_MAX_PIXELS = 1_150_000
_ANTHROPIC_PX_PER_TOKEN = 750

# Structural framing tokens per tool call (name/arguments wrapper overhead).
_TOOL_CALL_OVERHEAD_TOKENS = 4

# Single C-level regex pass matching CJK/Kana/Hangul/fullwidth codepoints
# (~1 token each across modern BPE vocabularies).
_CJK_DENSE_RE = re.compile(
    r"[\u1100-\u11ff\u2e80-\u9fff\ua960-\ua97f\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]"
)


def image_token_estimate(*, width: int, height: int, detail: str = "auto") -> int:
    """Conservative image cost in tokens; geometry-derived, not tokenizer-derived.

    A reference string is a handful of tokens while the image it points at can be
    over a thousand, so treating attachments as free is how a session silently
    walks past its window. Vendors disagree on the formula, so we take the larger
    of the OpenAI tile count and the Anthropic resized-pixel rule: over-reserving
    costs a little headroom, under-reserving costs a rejected request mid-conversation.
    """
    if width <= 0 or height <= 0:
        return _BASE_TOKENS
    if detail == "low":
        return _LOW_DETAIL_TOKENS

    long_side, short_side = max(width, height), min(width, height)
    if long_side > _MAX_LONG_SIDE:
        scale = _MAX_LONG_SIDE / long_side
        long_side, short_side = _MAX_LONG_SIDE, max(1, int(short_side * scale))
    if short_side > _MAX_SHORT_SIDE:
        scale = _MAX_SHORT_SIDE / short_side
        short_side, long_side = _MAX_SHORT_SIDE, max(1, int(long_side * scale))
    tiles = math.ceil(long_side / _TILE_PX) * math.ceil(short_side / _TILE_PX)
    openai_like = _BASE_TOKENS + _TILE_TOKENS * tiles

    anth_w, anth_h = float(width), float(height)
    anth_long = max(anth_w, anth_h)
    if anth_long > _ANTHROPIC_MAX_LONG_SIDE:
        scale = _ANTHROPIC_MAX_LONG_SIDE / anth_long
        anth_w *= scale
        anth_h *= scale
    anth_pixels = anth_w * anth_h
    if anth_pixels > _ANTHROPIC_MAX_PIXELS:
        scale = math.sqrt(_ANTHROPIC_MAX_PIXELS / anth_pixels)
        anth_w *= scale
        anth_h *= scale
    anthropic_like = math.ceil((anth_w * anth_h) / _ANTHROPIC_PX_PER_TOKEN)
    return max(openai_like, anthropic_like)


@runtime_checkable
class TokenCounter(Protocol):
    def count_text(self, text: str) -> int: ...

    def estimate_image(self, *, width: int, height: int, detail: str = "auto") -> int: ...


class HeuristicTokenCounter:
    """Zero-dependency, deterministic CJK/UTF-8-aware token estimator.

    - Pure ASCII takes the O(1) CPython ``isascii()`` fast path: ``ceil(len / 4)``.
    - CJK / Kana / Hangul / fullwidth codepoints count ~1 token each in one C
      regex pass (avoiding both ``len // 4`` under-counting and legacy ``1.7x``
      inflation on modern Chinese-friendly vocabularies).
    - Remaining non-ASCII scripts (Cyrillic, Arabic, Greek, Hindi, emoji, etc.)
      count by ``ceil(utf8_bytes / 4)`` so 2-3 byte scripts are not under-counted.
    """

    def count_text(self, text: str) -> int:
        if not text:
            return 0
        if text.isascii():
            return (len(text) + 3) // 4
        stripped = _CJK_DENSE_RE.sub("", text)
        cjk_dense = len(text) - len(stripped)
        if not stripped:
            return cjk_dense
        other_bytes = len(stripped.encode("utf-8", errors="replace"))
        return cjk_dense + ((other_bytes + 3) // 4)

    def estimate_image(self, *, width: int, height: int, detail: str = "auto") -> int:
        return image_token_estimate(width=width, height=height, detail=detail)


_counter: TokenCounter = HeuristicTokenCounter()


def set_token_counter(counter: TokenCounter) -> None:
    """Install the process-wide token counter."""
    global _counter
    _counter = counter


def get_token_counter() -> TokenCounter:
    return _counter


def count_text(text: str) -> int:
    return _counter.count_text(text)


def estimate_image(*, width: int, height: int, detail: str = "auto") -> int:
    # 图片成本由几何决定，不由分词器决定，所以缺失该方法的旧 counter 直接落到
    # 共享纯函数，而不是被当成零成本。
    estimator = getattr(_counter, "estimate_image", None)
    if estimator is None:
        return image_token_estimate(width=width, height=height, detail=detail)
    return estimator(width=width, height=height, detail=detail)


def _compact_json(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError):
        return str(value)


def count_tool_call_tokens(call: Any) -> int:
    """Estimate wire tokens of one tool-call payload without Python repr inflation.

    Counts only model-visible ``name`` and compact JSON ``arguments`` / ``input``,
    ignoring opaque provider blobs such as ``extra_content`` (Gemini thought signatures).
    """
    if not isinstance(call, dict):
        return count_text(str(call))
    fn = call.get("function")
    if isinstance(fn, dict):
        name = str(fn.get("name") or "")
        args_text = _compact_json(fn.get("arguments"))
        return count_text(name) + count_text(args_text) + _TOOL_CALL_OVERHEAD_TOKENS
    if "name" in call and ("arguments" in call or "input" in call):
        name = str(call.get("name") or "")
        payload = call.get("arguments") if "arguments" in call else call.get("input")
        return count_text(name) + count_text(_compact_json(payload)) + _TOOL_CALL_OVERHEAD_TOKENS
    countable = {k: v for k, v in call.items() if k != "extra_content"}
    return count_text(_compact_json(countable))
