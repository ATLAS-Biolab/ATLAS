"""Multimodal message parts.

``UnifiedMessage`` stays the single canonical model: parts extend it rather than
introducing a parallel multimodal message. ``content`` remains the text
projection so every existing consumer (search, summaries, logs) keeps working
unchanged, while ``content_parts`` carries the authoritative mixed content.
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, TypeAdapter, field_validator

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

ImageSource = Literal[
    "workspace_file",
    "tool_result",
    # Historical tags kept for clean deserialization of old rows.
    "chat_upload",
    "browser_screenshot",
]


class TextPart(BaseModel):
    type: Literal["text"] = "text"
    text: str

    model_config = {"extra": "forbid"}


class ImagePart(BaseModel):
    """Internal claim ticket referencing a workspace image — never raw bytes (MM-P2).

    ``path`` and ``sha256`` never enter the LLM prompt as text: the outbound
    renderer resolves pixels from the hot LRU cache or workspace disk right
    before the provider HTTP call, verifying ``sha256`` so overwritten files
    never silently mutate an earlier turn.

    ``detail`` is deliberately absent: OpenAI's ``low/high/auto`` has no
    counterpart in the Anthropic or Gemini APIs, so it is a rendering decision
    driven by model capability, not canonical content.
    """

    type: Literal["image"] = "image"
    path: str
    sha256: str
    mime_type: str
    width: int
    height: int
    byte_size: int
    display_name: str | None = None
    source: ImageSource = "workspace_file"

    model_config = {"extra": "forbid"}

    @field_validator("path")
    @classmethod
    def _non_empty_path(cls, value: str) -> str:
        cleaned = str(value or "").strip().replace("\\", "/")
        if not cleaned or not cleaned.startswith("/"):
            raise ValueError(f"image path must be a virtual workspace path: {value!r}")
        return cleaned

    @field_validator("sha256")
    @classmethod
    def _valid_sha256(cls, value: str) -> str:
        cleaned = str(value or "").strip().lower()
        if not _SHA256_RE.match(cleaned):
            raise ValueError(f"sha256 must be 64 lowercase hex chars: {value!r}")
        return cleaned

    @property
    def ref_key(self) -> str:
        """Stable identifier for dedup and outbound lookup."""
        return f"{self.path}#{self.sha256}"


MessagePart = Annotated[TextPart | ImagePart, Field(discriminator="type")]
_PART_ADAPTER = TypeAdapter(MessagePart)


def dump_content_parts(parts: list[MessagePart]) -> str:
    """JSON for the ``messages.content_parts`` column. Never contains bytes."""
    return json.dumps([part.model_dump(mode="json") for part in parts], ensure_ascii=False)


def parse_content_parts(raw: Any) -> list[MessagePart]:
    """Restore parts from a DB cell. Malformed or unmigrated legacy items are skipped."""
    if raw in (None, "", b"", "[]"):
        return []
    try:
        data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list) or not data:
        return []
    parsed: list[MessagePart] = []
    for item in data:
        try:
            parsed.append(_PART_ADAPTER.validate_python(item))
        except (TypeError, ValueError):
            # 坏行或尚未迁移的旧 asset_id 条目跳过，绝不拖垮整段历史加载与同行的 TextPart。
            continue
    return parsed


def parts_to_text(parts: list[MessagePart]) -> str:
    """Text projection of a part list — the value ``content`` must hold."""
    return "\n\n".join(part.text for part in parts if isinstance(part, TextPart) and part.text)


def image_parts(parts: list[MessagePart]) -> list[ImagePart]:
    return [part for part in parts if isinstance(part, ImagePart)]


def has_images(parts: list[MessagePart]) -> bool:
    return any(isinstance(part, ImagePart) for part in parts)
