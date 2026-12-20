"""Local images referenced by a Markdown file copied between ``/workspace`` and ``/shared``.

The source file is never rewritten. Only the destination copy's image links
change, and only for refs that resolve to a regular file under ``source_root``.
Fenced and inline code are not references.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath

from core.filesystem.service import INTERNAL_WORKSPACE_DIRS

MARKDOWN_SUFFIXES = {".md", ".markdown", ".mdx"}
DEFAULT_ASSET_MAX_FILES = 100
DEFAULT_ASSET_MAX_TOTAL_BYTES = 200 * 1024 * 1024
MAX_MARKDOWN_PLAN_BYTES = 8 * 1024 * 1024

_INLINE_IMAGE = re.compile(r"!\[(?:\\.|[^\]])*\]\(\s*(<[^>\n]+>|[^)\s]+)")
_HTML_IMAGE = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*([\"'])([^\"']*)\1", re.IGNORECASE)
_REF_IMAGE = re.compile(r"!\[((?:\\.|[^\]])*)\]\[([^\]\n]*)\]")
_SHORTCUT_IMAGE = re.compile(r"!\[((?:\\.|[^\]])+)\](?![(\[])")
_DEFINITION = re.compile(r"^[ ]{0,3}\[([^\]\n]+)\]:[ \t]*(<[^>\n]+>|[^ \t\n]+)", re.MULTILINE)
_LINK_REF = re.compile(r"(?<!!)\[[^\]\n]+\]\[([^\]\n]*)\]")


class MarkdownAssetCollision(Exception):
    """Two different files would be copied to the same shared path."""

    def __init__(self, target: str, first: str, second: str) -> None:
        self.target = target
        self.first = first
        self.second = second
        super().__init__(f"{target} would receive different files {first} and {second}")


@dataclass(frozen=True)
class ImageLookup:
    status: str
    sha256: str = ""
    size: int = 0


@dataclass(frozen=True)
class PlannedAsset:
    source: str
    target: str
    rewrite_to: str
    sha256: str
    size: int


@dataclass(frozen=True)
class AssetWarning:
    ref: str
    reason: str


@dataclass(frozen=True)
class MarkdownAssetPlan:
    rewritten: str
    assets: tuple[PlannedAsset, ...]
    warnings: tuple[AssetWarning, ...]
    changed: bool


@dataclass(frozen=True)
class _Hit:
    start: int
    end: int
    url: str
    ref_id: str | None = None


def is_markdown_name(path: str) -> bool:
    return PurePosixPath(str(path or "")).suffix.lower() in MARKDOWN_SUFFIXES


def plan_markdown_assets(
    text: str,
    *,
    source_virtual: str,
    target_virtual: str,
    lookup: Callable[[str], ImageLookup],
    source_root: str = "/workspace",
    target_root: str = "/shared",
) -> MarkdownAssetPlan:
    """Return the destination-copy text and the local images it needs."""
    masked = _masked_ranges(text)
    hits, definitions, image_ids, link_ids = _collect(text, masked)
    warnings: list[AssetWarning] = []
    placed: list[tuple[_Hit, str, ImageLookup]] = []
    for hit in hits:
        if hit.ref_id is None:
            _consider(hit.url, hit, source_virtual, lookup, warnings, placed, source_root)
    for ref_id in image_ids:
        if ref_id not in definitions:
            warnings.append(AssetWarning(ref=ref_id, reason="unresolved"))
    for ref_id, hit in definitions.items():
        if ref_id not in image_ids:
            continue
        if ref_id in link_ids:
            warnings.append(AssetWarning(ref=hit.url, reason="shared_ref"))
            continue
        _consider(hit.url, hit, source_virtual, lookup, warnings, placed, source_root)
    assets, replacements = _place_all(placed, source_virtual, target_virtual, target_root)
    rewritten = _apply(text, replacements)
    return MarkdownAssetPlan(rewritten, tuple(assets), tuple(warnings), rewritten != text)


def merge_assets(groups: list[tuple[PlannedAsset, ...]]) -> list[PlannedAsset]:
    """One target path keeps a single copy; different bytes on that path fail."""
    merged: dict[str, PlannedAsset] = {}
    for asset in (item for group in groups for item in group):
        previous = merged.get(asset.target)
        if previous is None:
            merged[asset.target] = asset
            continue
        if previous.sha256 != asset.sha256 or previous.size != asset.size:
            raise MarkdownAssetCollision(asset.target, previous.source, asset.source)
    return list(merged.values())


def _consider(
    url: str,
    hit: _Hit,
    source_virtual: str,
    lookup: Callable[[str], ImageLookup],
    warnings: list[AssetWarning],
    placed: list[tuple[_Hit, str, ImageLookup]],
    source_root: str,
) -> None:
    kind, detail = classify_image_ref(url, source_virtual, source_root=source_root)
    if kind != "local":
        warnings.append(AssetWarning(ref=url, reason=detail))
        return
    found = lookup(detail)
    if found.status != "ok":
        warnings.append(AssetWarning(ref=url, reason=found.status))
        return
    placed.append((hit, detail, found))


def _place_all(
    placed: list[tuple[_Hit, str, ImageLookup]],
    source_virtual: str,
    target_virtual: str,
    target_root: str = "/shared",
) -> tuple[list[PlannedAsset], list[tuple[int, int, str]]]:
    by_source: dict[str, PlannedAsset] = {}
    replacements: list[tuple[int, int, str]] = []
    for hit, virtual, found in placed:
        asset = by_source.get(virtual)
        if asset is None:
            asset = _asset_for(
                virtual, found, source_virtual, target_virtual, by_source, target_root
            )
            by_source[virtual] = asset
        replacements.append((hit.start, hit.end, _format_dest(asset.rewrite_to)))
    return _dedupe_targets(list(by_source.values())), replacements


def _asset_for(
    virtual: str,
    found: ImageLookup,
    source_virtual: str,
    target_virtual: str,
    existing: dict[str, PlannedAsset],
    target_root: str = "/shared",
) -> PlannedAsset:
    link = _relative_link(source_virtual, virtual)
    placed = _place_under_root(target_virtual, link, target_root)
    if placed is None:
        link = f"_assets/{PurePosixPath(virtual).name or 'image'}"
        placed = _place_under_root(target_virtual, link, target_root)
    if placed is None:
        raise MarkdownAssetCollision(target_virtual, virtual, virtual)
    for item in existing.values():
        if item.target != placed:
            continue
        if item.sha256 != found.sha256:
            raise MarkdownAssetCollision(placed, item.source, virtual)
        return item
    return PlannedAsset(
        source=virtual,
        target=placed,
        rewrite_to=link,
        sha256=found.sha256,
        size=found.size,
    )


def _dedupe_targets(assets: list[PlannedAsset]) -> list[PlannedAsset]:
    merged: dict[str, PlannedAsset] = {}
    for asset in assets:
        previous = merged.get(asset.target)
        if previous is None:
            merged[asset.target] = asset
            continue
        if previous.sha256 != asset.sha256:
            raise MarkdownAssetCollision(asset.target, previous.source, asset.source)
    return list(merged.values())


def classify_image_ref(
    url: str, source_virtual: str, *, source_root: str = "/workspace"
) -> tuple[str, str]:
    """Return ``("local", virtual_path)`` or ``("warn", reason)``."""
    raw = _unwrap_dest(url)
    if not raw or raw.startswith("#") or "?" in raw.split("#", 1)[0]:
        return "warn", "unsupported"
    lowered = raw.lower()
    if lowered.startswith(("data:", "blob:")):
        return "warn", "data"
    if lowered.startswith(("http://", "https://")) or raw.startswith("//"):
        return "warn", "remote"
    path = raw.split("#", 1)[0]
    if path == "/public" or path.startswith("/public/"):
        return "warn", "public"
    root = source_root.rstrip("/")
    prefix = f"{root}/"
    if path == root:
        return "warn", "not_file"
    if path.startswith("/") and not path.startswith(prefix):
        outside = "outside_workspace" if root == "/workspace" else "outside_shared"
        return "warn", outside
    virtual = _join_workspace(source_virtual, path)
    if virtual is None or not virtual.startswith(prefix):
        return "warn", "escape"
    if any(part in INTERNAL_WORKSPACE_DIRS for part in virtual.split("/")):
        return "warn", "internal"
    return "local", virtual


def _unwrap_dest(url: str) -> str:
    raw = str(url or "").strip().rstrip("\r")
    if len(raw) >= 2 and raw[0] == "<" and raw[-1] == ">":
        return raw[1:-1].strip()
    return raw


def _join_workspace(source_virtual: str, ref: str) -> str | None:
    if ref.startswith("/"):
        return _normalize(ref)
    parent = source_virtual.rsplit("/", 1)[0]
    return _normalize(f"{parent}/{ref}")


def _normalize(path: str) -> str | None:
    stack: list[str] = []
    for part in str(path or "").replace("\\", "/").split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if not stack:
                return None
            stack.pop()
            continue
        stack.append(part)
    if not stack:
        return None
    return "/" + "/".join(stack)


def _relative_link(source_virtual: str, image_virtual: str) -> str:
    base = [part for part in source_virtual.rsplit("/", 1)[0].split("/") if part]
    dest = [part for part in image_virtual.split("/") if part]
    common = 0
    while common < len(base) and common < len(dest) and base[common] == dest[common]:
        common += 1
    parts = [".."] * (len(base) - common) + dest[common:]
    return "/".join(parts) or PurePosixPath(image_virtual).name


def _place_under_root(target_virtual: str, link: str, target_root: str = "/shared") -> str | None:
    root = target_root.rstrip("/")
    relative = target_virtual.removeprefix(root).lstrip("/")
    parent = PurePosixPath(relative).parent
    stack = [] if str(parent) == "." else list(parent.parts)
    for part in link.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if not stack:
                return None
            stack.pop()
            continue
        if part in INTERNAL_WORKSPACE_DIRS:
            return None
        stack.append(part)
    if not stack:
        return None
    return f"{root}/" + "/".join(stack)


def _format_dest(link: str) -> str:
    if any(char in link for char in " \t()"):
        return f"<{link}>"
    return link


def _apply(text: str, replacements: list[tuple[int, int, str]]) -> str:
    updated = text
    for start, end, dest in sorted(replacements, key=lambda item: item[0], reverse=True):
        updated = updated[:start] + dest + updated[end:]
    return updated


def _collect(
    text: str, masked: list[tuple[int, int]]
) -> tuple[list[_Hit], dict[str, _Hit], set[str], set[str]]:
    hits = [hit for hit in _pattern_hits(text, masked) if _visible(hit.start, hit.end, masked)]
    definitions: dict[str, _Hit] = {}
    for match in _DEFINITION.finditer(text):
        if not _visible(match.start(), match.end(), masked):
            continue
        key = _ref_key(match.group(1))
        if key not in definitions:
            definitions[key] = _Hit(match.start(2), match.end(2), match.group(2), key)
    image_ids = {_ref_key(hit.ref_id) for hit in hits if hit.ref_id}
    image_ids.discard("")
    link_ids = {
        _ref_key(match.group(1) or "")
        for match in _LINK_REF.finditer(text)
        if _visible(match.start(), match.end(), masked)
    }
    return hits, definitions, image_ids, link_ids


def _pattern_hits(text: str, masked: list[tuple[int, int]]) -> list[_Hit]:
    hits: list[_Hit] = []
    for match in _INLINE_IMAGE.finditer(text):
        hits.append(_Hit(match.start(1), match.end(1), match.group(1)))
    for match in _HTML_IMAGE.finditer(text):
        hits.append(_Hit(match.start(2), match.end(2), match.group(2)))
    for match in _REF_IMAGE.finditer(text):
        if not _visible(match.start(), match.end(), masked):
            continue
        ref_id = match.group(2).strip() or match.group(1)
        hits.append(_Hit(match.start(), match.end(), "", _ref_key(ref_id)))
    for match in _SHORTCUT_IMAGE.finditer(text):
        if not _visible(match.start(), match.end(), masked):
            continue
        hits.append(_Hit(match.start(), match.end(), "", _ref_key(match.group(1))))
    return hits


def _ref_key(value: str) -> str:
    return " ".join(str(value or "").split()).casefold()


def _visible(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    return not any(left < end and start < right for left, right in ranges)


def _masked_ranges(text: str) -> list[tuple[int, int]]:
    fences = _fence_ranges(text)
    return fences + _inline_code_ranges(text, fences)


def _fence_ranges(text: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    offset = 0
    opener: tuple[str, int] | None = None
    start = 0
    for line in text.splitlines(keepends=True):
        found = _fence_mark(line)
        if opener is None and found is not None and not _fence_info_has_marker(line, found):
            opener = found
            start = offset
        elif opener is not None and _fence_closes(line, opener):
            ranges.append((start, offset + len(line)))
            opener = None
        offset += len(line)
    if opener is not None:
        ranges.append((start, len(text)))
    return ranges


def _fence_mark(line: str) -> tuple[str, int] | None:
    raw = line.rstrip("\r\n")
    stripped = raw.lstrip(" ")
    if len(raw) - len(stripped) > 3 or not stripped:
        return None
    marker = stripped[0]
    if marker not in "`~":
        return None
    length = len(stripped) - len(stripped.lstrip(marker))
    if length < 3:
        return None
    return marker, length


def _fence_info_has_marker(line: str, opener: tuple[str, int]) -> bool:
    marker, length = opener
    if marker != "`":
        return False
    raw = line.rstrip("\r\n").lstrip(" ")
    return "`" in raw[length:]


def _fence_closes(line: str, opener: tuple[str, int]) -> bool:
    marker, length = opener
    raw = line.rstrip("\r\n")
    stripped = raw.lstrip(" ")
    if len(raw) - len(stripped) > 3 or not stripped.startswith(marker * length):
        return False
    return stripped[length:].strip() == ""


def _inline_code_ranges(text: str, fences: list[tuple[int, int]]) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    index = 0
    size = len(text)
    while index < size:
        if text[index] != "`" or not _visible(index, index + 1, fences):
            index += 1
            continue
        run = 0
        while index + run < size and text[index + run] == "`":
            run += 1
        close = _matching_backticks(text, index + run, run)
        if close < 0:
            index += run
            continue
        ranges.append((index, close + run))
        index = close + run
    return ranges


def _matching_backticks(text: str, start: int, run: int) -> int:
    index = start
    while index < len(text):
        if text[index] != "`":
            index += 1
            continue
        length = 0
        while index + length < len(text) and text[index + length] == "`":
            length += 1
        if length == run:
            return index
        index += length
    return -1
