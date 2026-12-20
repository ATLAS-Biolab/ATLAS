"""Image upload preprocessing — avatar (512×512) & notification cover (max 1600px) WebP.

重编码即 EXIF 剥离（不传 exif 参数，Pillow 只写显式元数据），符合图片隐私要求：GPS 等信息不随图片外流。
"""

from __future__ import annotations

import io

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_AVATAR_BYTES = 5 * 1024 * 1024
# Explicit ceiling because core.media.normalize clears Image.MAX_IMAGE_PIXELS globally.
MAX_AVATAR_PIXELS = 40_000_000
AVATAR_SIZE = 512
NOTIFICATION_IMAGE_MAX_EDGE = 1600
_ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP", "GIF"}


class AvatarError(ValueError):
    """带稳定 ``code`` 的校验失败，路由层据 code 映射 HTTP 错误。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _decode_image(data: bytes) -> Image.Image:
    if len(data) > MAX_AVATAR_BYTES:
        raise AvatarError("too_large")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format not in _ALLOWED_FORMATS:
                raise AvatarError("invalid_image")
            width, height = probe.size
            if width <= 0 or height <= 0 or width * height > MAX_AVATAR_PIXELS:
                raise AvatarError("invalid_image")
            # GIF 只取第一帧（默认位置即帧 0）；load() 在此刻完整解码，
            # 头合法但载荷坏掉的图必须在准入期挡下。
            probe.load()
            return ImageOps.exif_transpose(probe)
    except AvatarError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise AvatarError("invalid_image") from exc


def process_avatar(data: bytes) -> bytes:
    """校验并规整头像字节，返回 512×512 WebP。"""
    rgb = _decode_image(data).convert("RGB")
    width, height = rgb.size
    side = min(width, height)
    left = (width - side) // 2
    top = (height - side) // 2
    square = rgb.crop((left, top, left + side, top + side))
    resized = square.resize((AVATAR_SIZE, AVATAR_SIZE), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    resized.save(buffer, format="WEBP", quality=88)
    return buffer.getvalue()


def process_notification_image(data: bytes) -> bytes:
    """校验并规整公告配图：保留宽高比与透明通道，长边缩至 ≤1600px 并转 WebP。"""
    decoded = _decode_image(data)
    has_alpha = decoded.mode in {"RGBA", "LA"} or (
        decoded.mode == "P" and "transparency" in decoded.info
    )
    image = decoded.convert("RGBA" if has_alpha else "RGB")
    if max(image.size) > NOTIFICATION_IMAGE_MAX_EDGE:
        image.thumbnail(
            (NOTIFICATION_IMAGE_MAX_EDGE, NOTIFICATION_IMAGE_MAX_EDGE), Image.Resampling.LANCZOS
        )
    buffer = io.BytesIO()
    image.save(buffer, format="WEBP", quality=88)
    return buffer.getvalue()


def trusted_avatar_key(user, prefix: str) -> str | None:
    """Only the upload-owned URL/key pair may authorize deleting an avatar object."""
    import re
    from urllib.parse import unquote, urlsplit

    key = user.settings.get("avatar_object_key")
    if not isinstance(key, str) or not key.startswith(prefix.strip("/") + "/"):
        return None
    if not re.fullmatch(r"[0-9a-f]{16}\.webp", key[len(prefix.strip("/")) + 1 :]):
        return None
    path = unquote(urlsplit(user.avatar_url or "").path)
    return key if path.endswith("/" + key) else None
