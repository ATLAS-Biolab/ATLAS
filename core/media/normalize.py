"""In-memory vision image normalization and hot-session LRU cache.

Raw files stay untouched in ``/workspace`` (lossless for scientific scripts).
Before sending pixels to an external LLM provider, images are:
- sniffed by magic bytes (never trusting extensions),
- guarded against decompression bombs via ``max_pixels``,
- EXIF-transposed and re-encoded without metadata (stripping GPS/camera/local paths),
- downscaled to ``max_dimension_px`` and compressed until base64 size <= ``max_base64_bytes``.

An in-process LRU cache keyed by ``(sha256, max_dimension_px, max_base64_bytes)``
keeps hot-session replays deterministic and 0ms even when the agent iteratively
overwrites a workspace plot file (preserving provider prompt cache).
"""

from __future__ import annotations

import hashlib
import io
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from core.media.sniff import (
    GIF_MIME,
    JPEG_MIME,
    PNG_MIME,
    WEBP_MIME,
    is_supported_image,
    sniff_image_mime,
)

if TYPE_CHECKING:
    from PIL import Image as PILImage


def _require_pillow() -> tuple[Any, Any, type[Exception]]:
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as exc:
        raise ImageNormalizeError(
            "Pillow is required for vision image normalization "
            "(install the 'web-api' extra or Pillow>=10.0)",
            code="pillow_not_installed",
        ) from exc
    # Pillow 的解压炸弹告警阈值由配置 max_pixels 显式接管。
    Image.MAX_IMAGE_PIXELS = None
    return Image, ImageOps, UnidentifiedImageError


DEFAULT_MAX_DIMENSION_PX = 2000
DEFAULT_MAX_BASE64_BYTES = 4_718_592  # 4.5 MiB (headroom below Anthropic's 5 MiB limit)
DEFAULT_MAX_PIXELS = 100_000_000
DEFAULT_CACHE_MAX_BYTES = 256 * 1024 * 1024

_JPEG_QUALITIES = (88, 78, 68, 58)
_FALLBACK_DIMENSIONS = (1600, 1280, 1024, 768, 512)


class ImageNormalizeError(Exception):
    """Image could not be safely prepared for a vision provider."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class NormalizedImage:
    data: bytes
    mime_type: str
    width: int
    height: int
    original_width: int
    original_height: int
    resized: bool

    @property
    def byte_size(self) -> int:
        return len(self.data)


def base64_encoded_size(raw_bytes: int) -> int:
    return -(-raw_bytes * 4 // 3)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_image_for_vision(
    raw: bytes,
    *,
    max_dimension_px: int = DEFAULT_MAX_DIMENSION_PX,
    max_base64_bytes: int = DEFAULT_MAX_BASE64_BYTES,
    max_pixels: int = DEFAULT_MAX_PIXELS,
) -> NormalizedImage:
    """Validate, EXIF-strip, and resize ``raw`` to fit upstream vision caps."""
    if not raw:
        raise ImageNormalizeError("empty image file", code="image_decode_failed")
    sniffed = sniff_image_mime(raw)
    if sniffed is None or not is_supported_image(raw):
        raise ImageNormalizeError(
            "file is not a supported image (png/jpeg/webp/gif)",
            code="unsupported_image_type",
        )
    image_mod, image_ops, unidentified_err = _require_pillow()
    try:
        with image_mod.open(io.BytesIO(raw)) as probe:
            orig_w, orig_h = probe.size
            if orig_w <= 0 or orig_h <= 0:
                raise ImageNormalizeError(
                    "image has invalid dimensions", code="image_decode_failed"
                )
            if orig_w * orig_h > max_pixels:
                raise ImageNormalizeError(
                    f"image is {orig_w}x{orig_h} px ({orig_w * orig_h} px), "
                    f"exceeds pixel limit of {max_pixels}",
                    code="image_too_large",
                )
            if sniffed == GIF_MIME:
                probe.seek(0)
                probe.load()
                working = probe.convert("RGBA")
                preferred_mime = PNG_MIME
            else:
                probe.load()
                working = image_ops.exif_transpose(probe)
                preferred_mime = sniffed
            orig_w, orig_h = working.size
            data, mime, out_w, out_h = _fit_payload(
                working,
                preferred_mime=preferred_mime,
                max_dimension_px=max(64, max_dimension_px),
                max_base64_bytes=max(1024, max_base64_bytes),
            )
    except ImageNormalizeError:
        raise
    except (unidentified_err, OSError, ValueError) as exc:
        raise ImageNormalizeError(
            f"image could not be decoded: {exc}", code="image_decode_failed"
        ) from exc
    return NormalizedImage(
        data=data,
        mime_type=mime,
        width=out_w,
        height=out_h,
        original_width=orig_w,
        original_height=orig_h,
        resized=(out_w != orig_w or out_h != orig_h),
    )


def _fit_payload(
    image: PILImage.Image,
    *,
    preferred_mime: str,
    max_dimension_px: int,
    max_base64_bytes: int,
) -> tuple[bytes, str, int, int]:
    current = _downscale(image, max_dimension_px)
    # 1. 首选保留原格式（无 EXIF/ICC）；满足 base64 上限就直接返回。
    encoded, mime = _encode_native(current, preferred_mime)
    if base64_encoded_size(len(encoded)) <= max_base64_bytes:
        return encoded, mime, current.width, current.height

    # 2. 原格式超限：转 JPEG 渐进降质，尽量维持当前分辨率。
    rgb = _flatten_rgb(current)
    for quality in _JPEG_QUALITIES:
        encoded = _encode_jpeg(rgb, quality)
        if base64_encoded_size(len(encoded)) <= max_base64_bytes:
            return encoded, JPEG_MIME, current.width, current.height

    # 3. 仍超限：阶梯降分辨率 + 降质（防超高复杂度噪点图打爆 5 MiB 硬限）。
    for dim in _FALLBACK_DIMENSIONS:
        if dim >= max(current.width, current.height):
            continue
        smaller = _downscale(image, dim)
        rgb = _flatten_rgb(smaller)
        for quality in (82, 70, 58, 45):
            encoded = _encode_jpeg(rgb, quality)
            if base64_encoded_size(len(encoded)) <= max_base64_bytes:
                return encoded, JPEG_MIME, smaller.width, smaller.height

    raise ImageNormalizeError(
        "image still exceeds vision payload limit after resizing",
        code="image_too_large",
    )


def _downscale(image: PILImage.Image, max_dim: int) -> PILImage.Image:
    w, h = image.size
    longest = max(w, h)
    if longest <= max_dim:
        return image
    scale = max_dim / float(longest)
    new_w = max(1, round(w * scale))
    new_h = max(1, round(h * scale))
    image_mod, _, _ = _require_pillow()
    return image.resize((new_w, new_h), image_mod.Resampling.LANCZOS)


def _encode_native(image: PILImage.Image, preferred_mime: str) -> tuple[bytes, str]:
    buf = io.BytesIO()
    if preferred_mime == JPEG_MIME:
        _flatten_rgb(image).save(buf, format="JPEG", quality=90)
        return buf.getvalue(), JPEG_MIME
    if preferred_mime == WEBP_MIME:
        frame = image if image.mode in ("RGB", "RGBA") else image.convert("RGBA")
        frame.save(buf, format="WEBP", quality=90)
        return buf.getvalue(), WEBP_MIME
    frame = image if image.mode in ("RGB", "RGBA", "L", "LA") else image.convert("RGBA")
    frame.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), PNG_MIME


def _flatten_rgb(image: PILImage.Image) -> PILImage.Image:
    if image.mode == "RGB":
        return image
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        image_mod, _, _ = _require_pillow()
        bg = image_mod.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return image.convert("RGB")


def _encode_jpeg(rgb: PILImage.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


class VisionImageCache:
    """Thread-safe byte-bounded LRU cache for normalized vision images.

    Keyed by ``(raw_sha256, max_dimension_px, max_base64_bytes)`` so hot-session
    replays avoid repeated Pillow work and keep provider prompt cache intact
    even if a workspace chart is overwritten mid-conversation.
    """

    def __init__(self, max_bytes: int = DEFAULT_CACHE_MAX_BYTES) -> None:
        self._max_bytes = max(0, int(max_bytes))
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, int, int], NormalizedImage] = OrderedDict()
        self._used_bytes = 0

    @property
    def used_bytes(self) -> int:
        with self._lock:
            return self._used_bytes

    def get(
        self, sha256: str, *, max_dimension_px: int, max_base64_bytes: int
    ) -> NormalizedImage | None:
        if self._max_bytes <= 0:
            return None
        key = (sha256, max_dimension_px, max_base64_bytes)
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                return None
            self._entries.move_to_end(key)
            return item

    def put(
        self,
        sha256: str,
        image: NormalizedImage,
        *,
        max_dimension_px: int,
        max_base64_bytes: int,
    ) -> None:
        size = image.byte_size
        if self._max_bytes <= 0 or size > self._max_bytes:
            return
        key = (sha256, max_dimension_px, max_base64_bytes)
        with self._lock:
            existing = self._entries.pop(key, None)
            if existing is not None:
                self._used_bytes -= existing.byte_size
            while self._entries and self._used_bytes + size > self._max_bytes:
                _, evicted = self._entries.popitem(last=False)
                self._used_bytes -= evicted.byte_size
            self._entries[key] = image
            self._used_bytes += size

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._used_bytes = 0


_DEFAULT_CACHE = VisionImageCache()


def default_vision_cache() -> VisionImageCache:
    return _DEFAULT_CACHE
