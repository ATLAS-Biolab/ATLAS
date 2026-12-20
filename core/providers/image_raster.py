"""Rasterise region geometry into a sketch or a mask (R3).

The implementation lives in the composition root. ``generate_image`` only
needs pixel size and the two rendered images.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from core.image_gen.regions import MaskPolarity, Region


@runtime_checkable
class ImageRasterPort(Protocol):
    def image_size(self, data: bytes) -> tuple[int, int]: ...

    def render_sketch(self, size: tuple[int, int], regions: tuple[Region, ...]) -> bytes: ...

    def render_mask(
        self,
        size: tuple[int, int],
        regions: tuple[Region, ...],
        polarity: MaskPolarity,
    ) -> tuple[str, bytes]: ...
