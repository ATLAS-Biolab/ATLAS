"""Vendor-neutral region documents and the encoding that a model can send.

Parsing, coordinate quantisation, encoding choice, and the region-prompt
templates live here. Rasterising and file IO stay outside this module.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any

from jsonschema import Draft202012Validator

_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "contracts" / "image" / "image_regions.schema.json"
)
_MAX_INSTRUCTION = 500
MAX_REGIONS_BYTES = 256 * 1024
IMAGE_REGIONS_DIR = "/workspace/.atlas/image-regions"
_SAFE_STEM = re.compile(r"[^a-zA-Z0-9._-]+")


class RegionEncoding(StrEnum):
    PROMPT_COORDINATES = "prompt_coordinates"
    SKETCH_REFERENCE = "sketch_reference"
    MASK = "mask"


class CoordinateFormat(StrEnum):
    BBOX_TAG_999 = "bbox_tag_999"


class MaskPolarity(StrEnum):
    WHITE_EDIT = "white_edit"
    BLACK_EDIT = "black_edit"
    TRANSPARENT_EDIT = "transparent_edit"


class RegionFileError(ValueError):
    """The regions document does not match the contract."""


@dataclass(frozen=True)
class RectRegion:
    id: int
    x: float
    y: float
    w: float
    h: float
    instruction: str

    @property
    def shape(self) -> str:
        return "rect"


@dataclass(frozen=True)
class BrushRegion:
    id: int
    points: tuple[tuple[float, float], ...]
    width: float
    instruction: str

    @property
    def shape(self) -> str:
        return "brush"


@dataclass(frozen=True)
class PointRegion:
    id: int
    x: float
    y: float
    instruction: str

    @property
    def shape(self) -> str:
        return "point"


Region = RectRegion | BrushRegion | PointRegion

_SHAPE_COVERAGE: dict[RegionEncoding, frozenset[str]] = {
    RegionEncoding.PROMPT_COORDINATES: frozenset({"rect", "point"}),
    RegionEncoding.SKETCH_REFERENCE: frozenset({"rect", "brush", "point"}),
    RegionEncoding.MASK: frozenset({"rect", "brush", "point"}),
}


@dataclass(frozen=True)
class RegionEditCapability:
    encodings: tuple[RegionEncoding, ...]
    coordinate_format: CoordinateFormat | None = None
    mask_polarity: MaskPolarity | None = None


@dataclass(frozen=True)
class RegionDocument:
    source: str
    width: int
    height: int
    regions: tuple[Region, ...]


class EncodingRejected(Exception):
    """No declared encoding can represent every region in the request."""

    def __init__(self, shapes: tuple[str, ...]) -> None:
        self.shapes = shapes
        super().__init__(", ".join(shapes))


@lru_cache(maxsize=1)
def _validator() -> Draft202012Validator:
    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def parse_region_document(payload: Any) -> RegionDocument:
    """Validate ``payload`` and return the regions in file order."""
    errors = sorted(_validator().iter_errors(payload), key=lambda item: list(item.path))
    if errors:
        raise RegionFileError(errors[0].message)
    if not isinstance(payload, dict):
        raise RegionFileError("regions document must be an object")
    regions = tuple(_region(raw) for raw in payload["regions"])
    ids = [region.id for region in regions]
    if len(ids) != len(set(ids)):
        raise RegionFileError("region ids must be unique")
    source = str(payload["source"]).strip()
    if not source:
        raise RegionFileError("source path is required")
    size = payload["source_size"]
    return RegionDocument(
        source=source,
        width=int(size["width"]),
        height=int(size["height"]),
        regions=regions,
    )


def select_regions(document: RegionDocument, region_ids: list[int] | None) -> tuple[Region, ...]:
    if region_ids is None:
        return document.regions
    wanted = set(region_ids)
    chosen = tuple(region for region in document.regions if region.id in wanted)
    known = {region.id for region in document.regions}
    missing = [str(region_id) for region_id in region_ids if region_id not in known]
    if missing or not chosen:
        listed = ", ".join(missing) if missing else "none selected"
        raise RegionFileError(f"unknown region ids: {listed}")
    return chosen


def select_encoding(
    encodings: tuple[RegionEncoding, ...],
    regions: tuple[Region, ...],
) -> RegionEncoding:
    """First declared encoding that can represent every region. One encoding per call."""
    needed = {region.shape for region in regions}
    for encoding in encodings:
        if needed <= _SHAPE_COVERAGE[encoding]:
            return encoding
    covered: set[str] = set()
    for encoding in encodings:
        covered.update(_SHAPE_COVERAGE[encoding])
    unsupported = tuple(sorted(needed - covered)) or tuple(sorted(needed))
    raise EncodingRejected(unsupported)


def quantize_bbox_999(x: float, y: float, w: float, h: float) -> tuple[int, int, int, int]:
    """Map a unit rectangle to Seedream's 0–999 grid, keeping a non-empty box."""
    x1, x2 = _separate(_quantize_unit(x), _quantize_unit(x + w))
    y1, y2 = _separate(_quantize_unit(y), _quantize_unit(y + h))
    return x1, y1, x2, y2


def _separate(start: int, end: int) -> tuple[int, int]:
    if start == end:
        if end < 999:
            end += 1
        else:
            start -= 1
    return start, end


def quantize_point_999(x: float, y: float) -> tuple[int, int]:
    """Map a unit point onto Seedream's 0–999 grid."""
    return _quantize_unit(x), _quantize_unit(y)


def _quantize_unit(value: float) -> int:
    return max(0, min(999, round(value * 1000)))


def append_region_prompt(
    prompt: str,
    encoding: RegionEncoding,
    regions: tuple[Region, ...],
    *,
    coordinate_format: CoordinateFormat | None,
) -> str:
    lines = _region_lines(encoding, regions, coordinate_format)
    body = prompt.rstrip()
    return f"{body}\n\n" + "\n".join(lines)


def _region_lines(
    encoding: RegionEncoding,
    regions: tuple[Region, ...],
    coordinate_format: CoordinateFormat | None,
) -> list[str]:
    if encoding is RegionEncoding.PROMPT_COORDINATES:
        if coordinate_format is not CoordinateFormat.BBOX_TAG_999:
            raise RegionFileError(f"unsupported coordinate format: {coordinate_format}")
        lines = [_coordinate_line(region) for region in regions]
    elif encoding is RegionEncoding.SKETCH_REFERENCE:
        lines = [
            "Image 1 is the picture to edit. Image 2 is a blank sketch of the same size; "
            "red outline N marks region N. Do not draw the outlines into the result.",
            *[_numbered_line(region) for region in regions],
        ]
    else:
        lines = [_numbered_line(region) for region in regions]
    lines.append("Keep the rest of the picture unchanged.")
    return lines


def _coordinate_line(region: Region) -> str:
    if isinstance(region, RectRegion):
        return _bbox_line(region)
    if isinstance(region, PointRegion):
        return _point_line(region)
    raise RegionFileError(f"cannot express {region.shape} as coordinates")


def _bbox_line(region: RectRegion) -> str:
    x1, y1, x2, y2 = quantize_bbox_999(region.x, region.y, region.w, region.h)
    return f"Image 1<bbox>{x1} {y1} {x2} {y2}</bbox>: {region.instruction}"


def _point_line(region: PointRegion) -> str:
    x, y = quantize_point_999(region.x, region.y)
    return f"Image 1<point>{x} {y}</point>: {region.instruction}"


def _numbered_line(region: Region) -> str:
    return f"Region {region.id}: {region.instruction}"


def _region(raw: dict[str, Any]) -> Region:
    instruction = str(raw["instruction"]).strip()
    if not instruction or len(instruction) > _MAX_INSTRUCTION:
        raise RegionFileError("region instruction must be 1-500 characters")
    region_id = int(raw["id"])
    if raw["shape"] == "rect":
        x, y, w, h = (float(raw[key]) for key in ("x", "y", "w", "h"))
        if w <= 0 or h <= 0 or x + w > 1.0000001 or y + h > 1.0000001:
            raise RegionFileError(f"rectangle {region_id} does not fit the image")
        return RectRegion(region_id, x, y, w, h, instruction)
    if raw["shape"] == "point":
        x, y = float(raw["x"]), float(raw["y"])
        return PointRegion(region_id, x, y, instruction)
    points = tuple((float(point[0]), float(point[1])) for point in raw["points"])
    return BrushRegion(region_id, points, float(raw["width"]), instruction)


def parse_region_ids(raw: Any) -> list[int] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise RegionFileError("region_ids must be a list of integers")
    ids: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            raise RegionFileError("region_ids must be a list of integers")
        ids.append(item)
    return ids


def region_filename(source: str, hash8: str) -> str:
    name = PurePosixPath(source.replace("\\", "/")).name
    raw_stem = PurePosixPath(name).stem if name else ""
    cleaned = _SAFE_STEM.sub("-", raw_stem).strip(".-")[:64] or "image"
    return f"{cleaned}.regions.{hash8}.json"


def serialize_region_document(payload: Any) -> tuple[RegionDocument, bytes, str]:
    """Validate a regions payload and compute its internal content-addressed path."""
    document = parse_region_document(payload)
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_REGIONS_BYTES:
        raise RegionFileError("exceeds 256 KB")
    hash8 = hashlib.sha256(encoded).hexdigest()[:8]
    virtual_path = f"{IMAGE_REGIONS_DIR}/{region_filename(document.source, hash8)}"
    return document, encoded, virtual_path
