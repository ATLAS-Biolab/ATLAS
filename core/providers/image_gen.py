"""Image generation port (R3). Implementations live under image_gen_clients."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class ImageGenRequest:
    prompt: str
    model_id: str
    size: str | None = None
    output_format: str | None = None
    watermark: bool = False
    # (mime, bytes) in caller order. Seedream reads these as the `image` field.
    reference_images: tuple[tuple[str, bytes], ...] = ()
    # (mime, bytes). A separate mask channel; not one of reference_images.
    mask: tuple[str, bytes] | None = None


@dataclass(frozen=True)
class ImageGenResult:
    data: bytes
    mime_type: str
    model_id: str = ""
    width: int | None = None
    height: int | None = None


class ImageGenError(Exception):
    """Provider-level image generation failure."""

    def __init__(self, message: str, *, code: str = "image_gen_failed") -> None:
        super().__init__(message)
        self.code = code


@runtime_checkable
class ImageGenClient(Protocol):
    async def generate(self, request: ImageGenRequest) -> ImageGenResult: ...
