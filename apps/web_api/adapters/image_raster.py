"""Pillow rasteriser for region sketches and masks."""

from __future__ import annotations

import io

from core.image_gen.regions import BrushRegion, MaskPolarity, PointRegion, RectRegion, Region
from core.providers.image_gen import ImageGenError
from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

_RED = (255, 45, 45)
_DEFAULT_MAX_PIXELS = 50_000_000
_EXIF_ORIENTATION_TAG = 274
_EXIF_TRANSPOSE_ROTATIONS = frozenset({5, 6, 7, 8})


class PillowImageRaster:
    def __init__(self, *, max_pixels: int = _DEFAULT_MAX_PIXELS) -> None:
        self._max_pixels = max_pixels

    def _check_pixel_budget(self, size: tuple[int, int]) -> None:
        width, height = size
        if width <= 0 or height <= 0:
            raise ImageGenError("source is not a supported image")
        if width * height > self._max_pixels:
            raise ImageGenError(
                f"source image is {width}x{height} px, exceeds limit of {self._max_pixels} px"
            )

    def image_size(self, data: bytes) -> tuple[int, int]:
        try:
            with Image.open(io.BytesIO(data)) as image:
                width, height = image.size
                # media_assets.py 会将 Image.MAX_IMAGE_PIXELS 置空，此处必须在 load() 前按像素数拦截。
                self._check_pixel_budget((width, height))
                orientation = image.getexif().get(_EXIF_ORIENTATION_TAG)
                image.load()
                if orientation in _EXIF_TRANSPOSE_ROTATIONS:
                    return height, width
                return width, height
        except ImageGenError:
            raise
        except (UnidentifiedImageError, OSError) as exc:
            raise ImageGenError("source is not a supported image") from exc

    def render_sketch(self, size: tuple[int, int], regions: tuple[Region, ...]) -> bytes:
        self._check_pixel_budget(size)
        marks = _binary_marks(size, regions, fill_rects=False)
        canvas = Image.new("RGB", size, (255, 255, 255))
        red = Image.new("RGB", size, _RED)
        canvas.paste(red, mask=marks)
        _draw_labels(canvas, size, regions)
        return _png(canvas)

    def render_mask(
        self,
        size: tuple[int, int],
        regions: tuple[Region, ...],
        polarity: MaskPolarity,
    ) -> tuple[str, bytes]:
        self._check_pixel_budget(size)
        marks = _binary_marks(size, regions, fill_rects=True)
        if polarity is MaskPolarity.BLACK_EDIT:
            marks = _invert(marks)
            return "image/png", _png(marks)
        if polarity is MaskPolarity.TRANSPARENT_EDIT:
            return "image/png", _png(_transparent(marks))
        return "image/png", _png(marks)


def _binary_marks(
    size: tuple[int, int], regions: tuple[Region, ...], *, fill_rects: bool
) -> Image.Image:
    image = Image.new("L", size, 0)
    draw = ImageDraw.Draw(image)
    short = min(size)
    width_px, height_px = size
    for region in regions:
        if isinstance(region, RectRegion):
            box = _rect_box(region, width_px, height_px)
            if fill_rects:
                draw.rectangle(box, fill=255)
            else:
                draw.rectangle(box, outline=255, width=_stroke(0.006, short))
        elif isinstance(region, PointRegion):
            box = _point_disk(region, width_px, height_px, short)
            if fill_rects:
                draw.ellipse(box, fill=255)
            else:
                draw.ellipse(box, outline=255, width=_stroke(0.004, short))
        else:
            points = _brush_points(region, width_px, height_px)
            stroke = _stroke(region.width, short)
            draw.line(points, fill=255, width=stroke, joint="curve")
            _draw_round_caps(draw, points, stroke)
    return image.point(lambda value: 255 if value >= 128 else 0)


def _draw_round_caps(draw: ImageDraw.ImageDraw, points: list[tuple[int, int]], stroke: int) -> None:
    radius = stroke // 2
    if radius <= 0 or not points:
        return
    for cx, cy in (points[0], points[-1]):
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=255)


def _stroke(fraction: float, short_side: int) -> int:
    return max(4, round(fraction * short_side))


def _rect_box(region: RectRegion, width: int, height: int) -> tuple[int, int, int, int]:
    left = min(width - 1, max(0, round(region.x * width)))
    top = min(height - 1, max(0, round(region.y * height)))
    right = min(width - 1, max(left, round((region.x + region.w) * width) - 1))
    bottom = min(height - 1, max(top, round((region.y + region.h) * height) - 1))
    return left, top, right, bottom


def _brush_points(region: BrushRegion, width: int, height: int) -> list[tuple[int, int]]:
    return [(round(x * width), round(y * height)) for x, y in region.points]


def _point_disk(
    region: PointRegion, width: int, height: int, short_side: int
) -> tuple[int, int, int, int]:
    cx = round(region.x * width)
    cy = round(region.y * height)
    radius = max(6, round(0.012 * short_side))
    return cx - radius, cy - radius, cx + radius, cy + radius


def _draw_labels(canvas: Image.Image, size: tuple[int, int], regions: tuple[Region, ...]) -> None:
    draw = ImageDraw.Draw(canvas)
    font_size = max(16, round(0.03 * min(size)))
    try:
        font = ImageFont.load_default(size=font_size)
    except TypeError:
        font = ImageFont.load_default()
    width, height = size
    for region in regions:
        left, top, _, _ = _bounds(region, width, height)
        x = min(max(0, width - 1), max(0, left))
        y = max(0, top - font_size)
        draw.text((x, y), str(region.id), fill=_RED, font=font)


def _bounds(region: Region, width: int, height: int) -> tuple[int, int, int, int]:
    if isinstance(region, RectRegion):
        return _rect_box(region, width, height)
    if isinstance(region, PointRegion):
        return _point_disk(region, width, height, min(width, height))
    points = _brush_points(region, width, height)
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def _invert(image: Image.Image) -> Image.Image:
    return image.point(lambda value: 0 if value else 255)


def _transparent(marks: Image.Image) -> Image.Image:
    """Editable (white) pixels become transparent. Kept pixels stay opaque."""
    alpha = marks.point(lambda value: 0 if value else 255)
    canvas = Image.new("RGBA", marks.size, (0, 0, 0, 255))
    canvas.putalpha(alpha)
    return canvas


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
