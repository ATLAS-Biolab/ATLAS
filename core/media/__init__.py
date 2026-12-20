"""Workspace attachment & vision image normalization primitives."""

from core.media.attachments import (
    AttachmentKind,
    WorkspaceAttachment,
    format_attachments_block,
    format_byte_size,
)
from core.media.normalize import (
    DEFAULT_CACHE_MAX_BYTES,
    DEFAULT_MAX_BASE64_BYTES,
    DEFAULT_MAX_DIMENSION_PX,
    DEFAULT_MAX_PIXELS,
    ImageNormalizeError,
    NormalizedImage,
    VisionImageCache,
    base64_encoded_size,
    default_vision_cache,
    normalize_image_for_vision,
    sha256_hex,
)
from core.media.sniff import (
    GIF_MIME,
    JPEG_MIME,
    PNG_MIME,
    SUPPORTED_IMAGE_MIME_TYPES,
    WEBP_MIME,
    is_supported_image,
    sniff_image_mime,
)

__all__ = [
    "AttachmentKind",
    "DEFAULT_CACHE_MAX_BYTES",
    "DEFAULT_MAX_BASE64_BYTES",
    "DEFAULT_MAX_DIMENSION_PX",
    "DEFAULT_MAX_PIXELS",
    "GIF_MIME",
    "ImageNormalizeError",
    "JPEG_MIME",
    "NormalizedImage",
    "PNG_MIME",
    "SUPPORTED_IMAGE_MIME_TYPES",
    "VisionImageCache",
    "WEBP_MIME",
    "WorkspaceAttachment",
    "base64_encoded_size",
    "default_vision_cache",
    "format_attachments_block",
    "format_byte_size",
    "is_supported_image",
    "normalize_image_for_vision",
    "sha256_hex",
    "sniff_image_mime",
]
