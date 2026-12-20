"""Image blocks on the internal wire.

The renderers emit a *reference* block rather than provider syntax, and the
bytes are inlined only in the last hop before the HTTP call. That ordering is
what makes MM-1 structural instead of a rule people have to remember: nothing
that gets persisted, logged or replayed has ever seen base64.

The internal wire is OpenAI-shaped throughout (``AnthropicClient`` and
``GeminiClient`` adapt at the boundary), so ``inline_image_refs`` produces
``image_url`` blocks and provider conversion happens in
:func:`to_anthropic_content` / :func:`to_gemini_parts`.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from core.messages.parts import ImagePart
from core.providers.tokens import count_text, count_tool_call_tokens, estimate_image

IMAGE_REF_BLOCK = "image_ref"
_OPENAI_IMAGE_BLOCK_TYPES = frozenset({"image_url", "input_image"})
TEXT_BLOCK = "text"

OFFLOADED_IMAGE_TEXT = (
    "[image omitted: this request exceeded the image payload limit. "
    "Call file_read on the image path if you need to view it again.]"
)
UNRESOLVED_IMAGE_TEXT = (
    "[image unavailable: the file could not be loaded from the workspace. "
    "Do not guess its contents; tell the user it could not be read.]"
)


def offloaded_image_text(block: dict[str, Any]) -> str:
    path = str(block.get("path") or "").strip()
    if path:
        return (
            f"[image omitted ({path}): this request exceeded the image payload limit. "
            f"Call file_read('{path}') if you need to view it again.]"
        )
    return OFFLOADED_IMAGE_TEXT


def unresolved_image_text(block: dict[str, Any]) -> str:
    path = str(block.get("path") or "").strip()
    if path:
        return (
            f"[image unavailable: {path} could not be read from the workspace. "
            "Do not guess its contents; tell the user it is missing or unreadable.]"
        )
    return UNRESOLVED_IMAGE_TEXT


def modified_image_text(block: dict[str, Any]) -> str:
    path = str(block.get("path") or "").strip()
    label = f" ({path})" if path else ""
    hint = f" Call file_read('{path}') to inspect the current version if needed." if path else ""
    return f"[image{label} omitted: the file on disk was modified after this read.{hint}]"


def historical_image_text(block: dict[str, Any]) -> str:
    """Stand-in for an earlier turn's image when the current model cannot see it."""
    name = str(block.get("display_name") or block.get("path") or "").strip()
    label = f" ({name})" if name else ""
    return (
        f"[image{label} omitted: it was viewed in an earlier turn. "
        "The current model cannot see images; do not invent its contents.]"
    )


def summarized_image_text(block: dict[str, Any]) -> str:
    """Stand-in when stripping previously viewed images during compaction summarization."""
    path = str(block.get("path") or block.get("display_name") or "").strip()
    if path:
        return (
            f"[image ({path}) omitted for summarization: it was already viewed in an "
            f"earlier turn; rely on the assistant's prior observations and keep path "
            f"'{path}' in case visual re-inspection is needed later.]"
        )
    return (
        "[image omitted for summarization: it was already viewed in an earlier turn; "
        "rely on the assistant's prior observations.]"
    )


# base64 把每 3 字节编成 4 个字符：上限管的是请求体，所以按编码后的大小算。
_BASE64_NUMERATOR = 4
_BASE64_DENOMINATOR = 3


def image_ref_key(block: dict[str, Any]) -> str:
    path = str(block.get("path") or "")
    sha256 = str(block.get("sha256") or "")
    if path and sha256:
        return f"{path}#{sha256}"
    return sha256 or path


def image_ref_block(part: ImagePart, *, detail: str = "auto") -> dict[str, Any]:
    return {
        "type": IMAGE_REF_BLOCK,
        "path": part.path,
        "sha256": part.sha256,
        "mime_type": part.mime_type,
        "width": part.width,
        "height": part.height,
        "byte_size": part.byte_size,
        "detail": detail,
        "display_name": part.display_name,
    }


def text_block(text: str) -> dict[str, Any]:
    return {"type": TEXT_BLOCK, "text": text}


def encoded_size(byte_size: int) -> int:
    return -(-byte_size * _BASE64_NUMERATOR // _BASE64_DENOMINATOR)


def _blocks(message: dict[str, Any]) -> list[dict[str, Any]]:
    content = message.get("content")
    if isinstance(content, list):
        return [block for block in content if isinstance(block, dict)]
    return []


def iter_image_refs(messages: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for message in messages:
        for block in _blocks(message):
            if block.get("type") == IMAGE_REF_BLOCK:
                yield block


def messages_since_last_user(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The current turn on the wire: last ``user`` message and everything after it."""
    last_user = -1
    for index, message in enumerate(messages):
        if message.get("role") == "user":
            last_user = index
    if last_user < 0:
        return []
    return list(messages[last_user:])


def collect_image_refs(messages: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    """Distinct ``(ref_key, path, sha256)`` tuples in wire order."""
    seen: dict[str, tuple[str, str, str]] = {}
    for block in iter_image_refs(messages):
        key = image_ref_key(block)
        if key and key not in seen:
            seen[key] = (key, str(block.get("path") or ""), str(block.get("sha256") or ""))
    return list(seen.values())


def collect_image_keys(messages: list[dict[str, Any]]) -> list[str]:
    return [item[0] for item in collect_image_refs(messages)]


def _openai_image_detail(block: dict[str, Any]) -> str:
    image_obj = block.get("image_url")
    if isinstance(image_obj, dict):
        return str(image_obj.get("detail") or "auto")
    return str(block.get("detail") or "auto")


def wire_has_images(messages: list[dict[str, Any]]) -> bool:
    """True when wire messages contain internal ``image_ref`` or OpenAI image blocks."""
    for message in messages:
        if not isinstance(message, dict):
            continue
        for block in _blocks(message):
            kind = block.get("type")
            if kind == IMAGE_REF_BLOCK or kind in _OPENAI_IMAGE_BLOCK_TYPES:
                return True
    return False


def wire_text(content: Any) -> str:
    """Flatten wire content to text; image blocks contribute nothing."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return "" if content is None else str(content)
    return "\n".join(
        str(block.get("text") or "")
        for block in content
        if isinstance(block, dict) and block.get("type") == TEXT_BLOCK
    )


@dataclass(frozen=True)
class WireImageCost:
    """Per-``image_ref`` sizing for single-pass per-model wire token estimation."""

    encoded_bytes: int
    pixel_tokens: int
    offloaded_tokens: int
    historical_tokens: int


@dataclass(frozen=True)
class WireTokenBreakdown:
    """Precomputed text + image token components for rendered wire messages."""

    non_image_tokens: int
    images: tuple[WireImageCost, ...] = ()

    def tokens_for(
        self,
        *,
        accepts_images: bool = True,
        max_images: int | None = None,
        max_bytes: int | None = None,
    ) -> int:
        if not self.images:
            return self.non_image_tokens
        if not accepts_images:
            return self.non_image_tokens + sum(img.historical_tokens for img in self.images)
        enforce_count = max_images is not None and max_images > 0
        enforce_bytes = max_bytes is not None and max_bytes > 0
        if not enforce_count and not enforce_bytes:
            return self.non_image_tokens + sum(img.pixel_tokens for img in self.images)
        cap_images = max_images or 0
        cap_bytes = max_bytes or 0
        keep_from = len(self.images)
        kept_bytes = 0
        for kept_count, pos in enumerate(range(len(self.images) - 1, -1, -1)):
            img = self.images[pos]
            if enforce_count and kept_count + 1 > cap_images:
                break
            if enforce_bytes and kept_bytes + img.encoded_bytes > cap_bytes:
                break
            kept_bytes += img.encoded_bytes
            keep_from = pos
        return (
            self.non_image_tokens
            + sum(img.offloaded_tokens for img in self.images[:keep_from])
            + sum(img.pixel_tokens for img in self.images[keep_from:])
        )


def analyze_wire_tokens(messages: list[dict[str, Any]]) -> WireTokenBreakdown:
    """Scan rendered messages once to split text tokens from per-image costs."""
    non_image = 0
    images: list[WireImageCost] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        non_image += count_text(wire_text(content))
        for block in _blocks(message):
            kind = block.get("type")
            if kind == IMAGE_REF_BLOCK:
                images.append(
                    WireImageCost(
                        encoded_bytes=encoded_size(int(block.get("byte_size") or 0)),
                        pixel_tokens=estimate_image(
                            width=int(block.get("width") or 0),
                            height=int(block.get("height") or 0),
                            detail=str(block.get("detail") or "auto"),
                        ),
                        offloaded_tokens=count_text(offloaded_image_text(block)),
                        historical_tokens=count_text(historical_image_text(block)),
                    )
                )
            elif kind in _OPENAI_IMAGE_BLOCK_TYPES:
                # Without decoded image dimensions on raw OpenAI image_url payloads,
                # use a conservative 1024x1024 image tile estimate instead of 0 tokens.
                non_image += estimate_image(
                    width=1024, height=1024, detail=_openai_image_detail(block)
                )
        tool_calls = message.get("tool_calls")
        if isinstance(tool_calls, list):
            for call in tool_calls:
                non_image += count_tool_call_tokens(call)
        reasoning = message.get("reasoning_content")
        if isinstance(reasoning, str) and reasoning:
            non_image += count_text(reasoning)
    return WireTokenBreakdown(non_image_tokens=non_image, images=tuple(images))


def estimate_wire_tokens(
    messages: list[dict[str, Any]],
    *,
    accepts_images: bool = True,
    max_images: int | None = None,
    max_bytes: int | None = None,
) -> int:
    """Structure-aware estimate for already-rendered messages."""
    return analyze_wire_tokens(messages).tokens_for(
        accepts_images=accepts_images,
        max_images=max_images,
        max_bytes=max_bytes,
    )


def apply_image_detail(
    messages: list[dict[str, Any]],
    *,
    detail: str,
) -> list[dict[str, Any]]:
    """Stamp the model's ``detail`` preference onto reference blocks."""
    if detail == "auto":
        return messages
    rewritten: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            rewritten.append(message)
            continue
        touched = False
        blocks: list[Any] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == IMAGE_REF_BLOCK:
                touched = True
                blocks.append({**block, "detail": detail})
                continue
            blocks.append(block)
        rewritten.append({**message, "content": blocks} if touched else message)
    return rewritten


def replace_image_refs(
    messages: list[dict[str, Any]],
    *,
    describe: Callable[[dict[str, Any]], str | None],
    historical_fallback: Callable[[dict[str, Any]], str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Swap every image reference for text, for a model that cannot see images."""
    current_ids: set[int] | None = None
    if historical_fallback is not None:
        current_ids = {id(block) for block in iter_image_refs(messages_since_last_user(messages))}
    rewritten: list[dict[str, Any]] = []
    unresolved = 0
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            rewritten.append(message)
            continue
        blocks: list[Any] = []
        touched = False
        for block in content:
            if not isinstance(block, dict) or block.get("type") != IMAGE_REF_BLOCK:
                blocks.append(block)
                continue
            replacement = describe(block)
            if (
                replacement is None
                and current_ids is not None
                and historical_fallback is not None
                and id(block) not in current_ids
            ):
                replacement = historical_fallback(block)
            if replacement is None:
                unresolved += 1
                blocks.append(block)
                continue
            touched = True
            blocks.append(text_block(replacement))
        rewritten.append({**message, "content": blocks} if touched else message)
    return rewritten, unresolved


def offload_request_images(
    messages: list[dict[str, Any]],
    *,
    max_bytes: int,
    max_images: int | None = None,
    describe: Callable[[dict[str, Any]], str | None] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Drop oldest images until both image count and encoded bytes fit the caps."""
    enforce_bytes = max_bytes > 0
    enforce_count = max_images is not None and max_images > 0
    if not enforce_bytes and not enforce_count:
        return messages, 0
    refs = list(iter_image_refs(messages))
    if not refs:
        return messages, 0
    total = sum(encoded_size(int(block.get("byte_size") or 0)) for block in refs)
    remaining = len(refs)
    over_bytes = enforce_bytes and total > max_bytes
    over_count = enforce_count and remaining > max_images
    if not over_bytes and not over_count:
        return messages, 0
    doomed: set[int] = set()
    for block in refs:
        if (not enforce_bytes or total <= max_bytes) and (
            not enforce_count or remaining <= max_images
        ):
            break
        doomed.add(id(block))
        total -= encoded_size(int(block.get("byte_size") or 0))
        remaining -= 1
    if not doomed:
        return messages, 0
    rewritten: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            rewritten.append(message)
            continue
        blocks: list[Any] = []
        touched = False
        for block in content:
            if isinstance(block, dict) and id(block) in doomed:
                touched = True
                replacement = describe(block) if describe is not None else None
                blocks.append(text_block(replacement or offloaded_image_text(block)))
                continue
            blocks.append(block)
        rewritten.append({**message, "content": blocks} if touched else message)
    return rewritten, len(doomed)


def inline_image_refs(
    messages: list[dict[str, Any]],
    blobs: dict[str, tuple[bytes, str]],
    *,
    modified: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Replace reference blocks with OpenAI ``image_url`` data URLs.

    A missing or overwritten workspace image becomes explicit text rather than
    a dropped block or mismatched pixels (MM-6, MM-7).
    """
    rewritten: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            rewritten.append(message)
            continue
        blocks: list[Any] = []
        touched = False
        for block in content:
            if not isinstance(block, dict) or block.get("type") != IMAGE_REF_BLOCK:
                blocks.append(block)
                continue
            touched = True
            key = image_ref_key(block)
            resolved = blobs.get(key)
            if resolved is None:
                fallback = (
                    modified_image_text(block) if key in modified else unresolved_image_text(block)
                )
                blocks.append(text_block(fallback))
                continue
            data, mime_type = resolved
            encoded = base64.b64encode(data).decode("ascii")
            effective_mime = mime_type or str(block.get("mime_type") or "image/png")
            blocks.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{effective_mime};base64,{encoded}",
                        "detail": str(block.get("detail") or "auto"),
                    },
                }
            )
        rewritten.append({**message, "content": blocks} if touched else message)
    return rewritten


def to_anthropic_content(content: Any) -> str | list[dict[str, Any]]:
    """Adapt OpenAI-shaped content to Anthropic blocks."""
    if not isinstance(content, list):
        return str(content) if content is not None else ""
    blocks: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == TEXT_BLOCK:
            blocks.append({"type": TEXT_BLOCK, "text": str(block.get("text") or "")})
            continue
        if kind == "image_url":
            image = block.get("image_url")
            url = str(image.get("url") or "") if isinstance(image, dict) else ""
            media_type, _, data = _split_data_url(url)
            if data:
                blocks.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": media_type,
                            "data": data,
                        },
                    }
                )
            continue
        blocks.append(block)
    return blocks


def to_gemini_parts(content: Any) -> list[dict[str, Any]]:
    """Adapt OpenAI-shaped content to native Google Gemini ``parts``."""
    if not isinstance(content, list):
        text = str(content) if content is not None else ""
        return [{"text": text}] if text else []
    parts: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == TEXT_BLOCK:
            text = str(block.get("text") or "")
            if text:
                parts.append({"text": text})
            continue
        if kind == "image_url":
            image = block.get("image_url")
            url = str(image.get("url") or "") if isinstance(image, dict) else ""
            media_type, _, data = _split_data_url(url)
            if data:
                parts.append(
                    {
                        "inlineData": {
                            "mimeType": media_type or "image/png",
                            "data": data,
                        }
                    }
                )
            continue
    return parts


def _split_data_url(url: str) -> tuple[str, str, str]:
    if not url.startswith("data:"):
        return "", "", ""
    header, _, payload = url[len("data:") :].partition(",")
    media_type, _, encoding = header.partition(";")
    return media_type, encoding, payload
