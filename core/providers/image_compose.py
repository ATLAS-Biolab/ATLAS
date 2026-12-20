"""Paste exact layers onto a base image without generating any pixels (R3).

Geometry is decided in ``core/image_gen``. The implementation lives in the
composition root and only resizes each layer to its rectangle and pastes it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class PixelRect:
    left: int
    top: int
    width: int
    height: int


@dataclass(frozen=True)
class PlatePlacement:
    rect: PixelRect
    color: tuple[int, int, int]
    radius: int


@dataclass(frozen=True)
class LayerPlacement:
    # PNG bytes; alpha is honoured.
    data: bytes
    # Final pixel rectangle. Its aspect ratio already matches the layer, and it is
    # never larger than the layer, so resizing only ever shrinks.
    rect: PixelRect
    plate: PlatePlacement | None = None


class ImageComposeError(Exception):
    """The base or a layer could not be decoded or pasted."""


@runtime_checkable
class ImageComposePort(Protocol):
    def compose(
        self,
        base: bytes,
        layers: tuple[LayerPlacement, ...],
        *,
        marker: str,
    ) -> bytes:
        """Return a PNG the size of ``base`` with ``marker`` in its ``atlas:layout`` text chunk."""
        ...

    def read_marker(self, data: bytes) -> str | None:
        """The ``atlas:layout`` value of a PNG, or ``None`` for any other image."""
        ...
