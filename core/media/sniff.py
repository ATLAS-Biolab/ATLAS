"""Magic-byte image type detection.

Extension-only detection is wrong in two directions: a renamed ``.png`` would be
sent to the provider as a lie, and a screenshot saved without an extension would
be refused for no reason. This module is dependency-free so both the media
adapter and ``file_read`` can share it.
"""

from __future__ import annotations

PNG_MIME = "image/png"
JPEG_MIME = "image/jpeg"
WEBP_MIME = "image/webp"
GIF_MIME = "image/gif"

# 第一期送模的格式。GIF 只取第一帧后按 PNG 存储，SVG 拒收（可含脚本，且各家
# provider 支持度不一致，需要安全栅格化才谈得上送模）。
SUPPORTED_IMAGE_MIME_TYPES: frozenset[str] = frozenset({PNG_MIME, JPEG_MIME, WEBP_MIME})

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SIGNATURE = b"\xff\xd8\xff"
_GIF_SIGNATURES = (b"GIF87a", b"GIF89a")


def sniff_image_mime(data: bytes) -> str | None:
    """Image MIME implied by the leading bytes, or ``None`` when not an image."""
    if data.startswith(_PNG_SIGNATURE):
        return PNG_MIME
    if data.startswith(_JPEG_SIGNATURE):
        return JPEG_MIME
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return WEBP_MIME
    if data.startswith(_GIF_SIGNATURES):
        return GIF_MIME
    return None


def is_supported_image(data: bytes) -> bool:
    """Whether the bytes are an image type this milestone can send to a model.

    GIF counts: the adapter converts it to a PNG first frame on ingest.
    """
    sniffed = sniff_image_mime(data)
    return sniffed in SUPPORTED_IMAGE_MIME_TYPES or sniffed == GIF_MIME
