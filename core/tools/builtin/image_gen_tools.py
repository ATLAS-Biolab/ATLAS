"""Capability-gated image generation tool (catalog in image.catalog.yaml)."""

from __future__ import annotations

import asyncio
import io
import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from core.filesystem.sandbox_owner import chown_sandbox, mkdir_sandbox
from core.image_gen.catalog import ImageGenModel
from core.image_gen.regions import (
    MAX_REGIONS_BYTES,
    EncodingRejected,
    Region,
    RegionDocument,
    RegionEncoding,
    RegionFileError,
    append_region_prompt,
    parse_region_document,
    parse_region_ids,
    select_encoding,
    select_regions,
)
from core.image_gen.resolve import ImageGenUnavailableError, resolve_image_model
from core.providers.image_gen import ImageGenClient, ImageGenError, ImageGenRequest
from core.providers.image_raster import ImageRasterPort
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput, ToolServices
from core.tools.paths import PathEscapeError, resolve_workspace_path
from core.tools.remark import REMARK_PROPERTY, apply_remark

_SAFE_NAME = re.compile(r"[^a-zA-Z0-9._/-]+")
_MAX_REFERENCE_BYTES = 30 * 1024 * 1024
_MAX_REGIONS_BYTES = MAX_REGIONS_BYTES


class GenerateImageTool:
    name = "generate_image"
    description = (
        "Generate or edit a raster image to a new PNG under /workspace (never overwrites "
        "sources). For an image-edit fence (regions:): if origin: file has an editable "
        "script/SVG source, edit that source instead; else pass regions_path (auto-loads "
        "source/masks) with overall edit intent."
    )
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="auto",
        timeout_seconds=180.0,
    )

    def __init__(
        self,
        *,
        client: ImageGenClient | None = None,
        catalog: Any | None = None,
        raster: ImageRasterPort | None = None,
    ) -> None:
        self._client = client
        self._catalog = catalog
        self._raster = raster

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": (
                        "Visual description or overall edit intent; no coordinates/masks for "
                        "region edits (≤300 CJK chars or ~150 English words)"
                    ),
                },
                "filename": {
                    "type": "string",
                    "description": (
                        "Output path under /workspace (place per task needs; auto-named if omitted)"
                    ),
                },
                "reference_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Workspace images for whole-image edit or visual reference, in order "
                        "(omit for new image; mutually exclusive with regions_path)"
                    ),
                },
                "regions_path": {
                    "type": "string",
                    "description": (
                        "Image-regions JSON path from an image-edit fence (auto-loads "
                        "source/masks; mutually exclusive with reference_paths)"
                    ),
                },
                "region_ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": (
                        "Subset of region IDs from regions_path to edit separately "
                        "(omit to edit all)"
                    ),
                },
                **REMARK_PROPERTY,
            },
            "required": ["prompt", "remark"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        prompt = str(parameters.get("prompt") or "").strip()
        if not prompt:
            yield ToolOutput(
                summary="generate_image failed", details="prompt is required", is_error=True
            )
            return
        services = ctx.tool_services
        client = self._client if self._client is not None else services.image_gen
        catalog = self._catalog if self._catalog is not None else services.image_catalog
        raster = self._raster if self._raster is not None else services.image_raster
        if client is None or catalog is None:
            yield ToolOutput(
                summary="generate_image unavailable",
                details="No image-generation model is configured on this deployment.",
                is_error=True,
            )
            return
        try:
            model = resolve_image_model(catalog)
            prepared = await asyncio.to_thread(
                _prepare_generation, prompt, parameters, model, ctx, raster=raster
            )
            request = _build_request(prepared.prompt, model, prepared.references, prepared.mask)
            result = await client.generate(request)
            yield apply_remark(
                await _persist(
                    result,
                    model,
                    parameters,
                    ctx,
                    prepared.region_edit,
                    source_path=prepared.source_path,
                ),
                parameters,
            )
        except ImageGenUnavailableError as exc:
            yield ToolOutput(summary="generate_image unavailable", details=str(exc), is_error=True)
        except ImageGenError as exc:
            yield ToolOutput(summary="generate_image failed", details=str(exc), is_error=True)
        except Exception as exc:  # noqa: BLE001 — tool boundary
            yield ToolOutput(summary="generate_image failed", details=str(exc), is_error=True)


def register_image_gen_tools(registry, *, services: ToolServices | None = None) -> None:
    registry.register(
        GenerateImageTool(
            client=services.image_gen if services is not None else None,
            catalog=services.image_catalog if services is not None else None,
            raster=services.image_raster if services is not None else None,
        )
    )


def _build_request(
    prompt: str,
    model: ImageGenModel,
    references: tuple[tuple[str, bytes], ...],
    mask: tuple[str, bytes] | None = None,
) -> ImageGenRequest:
    return ImageGenRequest(
        prompt=prompt,
        model_id=model.api_model(),
        size=model.default_size,
        output_format=model.default_output_format,
        watermark=False,
        reference_images=references,
        mask=mask,
    )


def _resolve_image_path(ctx: ToolExecutionContext, path: str) -> Path:
    resolver = ctx.tool_services.workspace_resolver
    if resolver is not None:
        return resolver.resolve_path(ctx.workspace_scope, path, user_id=ctx.user_id)
    return resolve_workspace_path(ctx.storage_root, ctx.workspace_scope, path, user_id=ctx.user_id)


async def _persist(
    result,
    model: ImageGenModel,
    parameters: dict,
    ctx: ToolExecutionContext,
    region_edit: dict | None = None,
    *,
    source_path: Path | None = None,
) -> ToolOutput:
    display = _filename(parameters, result.mime_type)
    rel = display.removeprefix("/workspace/").lstrip("/")
    if source_path is not None:
        candidate = _resolve_image_path(ctx, rel)
        if candidate == source_path:
            raise ImageGenError("filename must not overwrite the source image")
    _write_workspace(ctx, rel, result.data)
    width, height = _image_dimensions(result.data, result.width, result.height)
    details = f"Generated {display} with {model.display_name} ({width}x{height})"
    if region_edit is not None:
        ids = ",".join(str(region_id) for region_id in region_edit["region_ids"])
        details = f"{details}; region_edit={region_edit['encoding']} regions={ids}"
    extra = {
        "model_id": model.id,
        "provider_id": model.provider_id,
        "path": display,
        "workspace_paths": [display],
        "width": width,
        "height": height,
        "prompt": str(parameters.get("prompt") or "").strip(),
    }
    if region_edit is not None:
        extra["region_edit"] = region_edit
    return ToolOutput(
        summary=f"generated {Path(rel).name}",
        details=details,
        details_format="text",
        artifacts=[display],
        extra_data=extra,
    )


class _Prepared:
    def __init__(
        self,
        prompt: str,
        references: tuple[tuple[str, bytes], ...],
        mask: tuple[str, bytes] | None = None,
        region_edit: dict | None = None,
        source_path: Path | None = None,
    ) -> None:
        self.prompt = prompt
        self.references = references
        self.mask = mask
        self.region_edit = region_edit
        self.source_path = source_path


def _prepare_generation(
    prompt: str,
    parameters: dict,
    model: ImageGenModel,
    ctx: ToolExecutionContext,
    *,
    raster: ImageRasterPort | None = None,
) -> _Prepared:
    regions_path = str(parameters.get("regions_path") or "").strip()
    if not regions_path:
        return _Prepared(prompt, _load_references(parameters, model, ctx))
    if parameters.get("reference_paths"):
        raise ImageGenError("regions_path and reference_paths are mutually exclusive")
    try:
        return _prepare_regions(prompt, regions_path, parameters, model, ctx, raster=raster)
    except RegionFileError as exc:
        message = str(exc)
        if message.startswith("unknown region ids:"):
            raise ImageGenError(message) from exc
        raise ImageGenError(f"invalid regions file: {message}") from exc


def _prepare_regions(
    prompt: str,
    regions_path: str,
    parameters: dict,
    model: ImageGenModel,
    ctx: ToolExecutionContext,
    *,
    raster: ImageRasterPort | None = None,
) -> _Prepared:
    resolved_raster = raster if raster is not None else ctx.tool_services.image_raster
    if not isinstance(resolved_raster, ImageRasterPort):
        raise ImageGenError("region edits are unavailable on this deployment")
    document = _read_regions(ctx, regions_path)
    regions = select_regions(document, parse_region_ids(parameters.get("region_ids")))
    source_path = _resolve_source_path(ctx, document.source)
    _reject_source_overwrite(ctx, parameters, document.source, source_path, model)
    if not model.supports_reference_images:
        raise ImageGenError("The configured image model cannot take reference images.")
    capability = model.region_edit
    if capability is None or not capability.encodings:
        raise ImageGenError(f"model {model.id} does not support region edits")
    try:
        encoding = select_encoding(capability.encodings, regions)
    except EncodingRejected as exc:
        supported = ", ".join(item.value for item in capability.encodings)
        shapes = " ".join(exc.shapes)
        raise ImageGenError(
            f"model {model.id} supports {supported}; cannot encode {shapes} regions"
        ) from exc
    source = _read_reference(ctx, document.source)
    width, height = resolved_raster.image_size(source[1])
    if (width, height) != (document.width, document.height):
        raise ImageGenError("source image changed since regions were drawn")
    references, mask = _encode_regions(
        resolved_raster, encoding, capability, (width, height), regions, source
    )
    _check_reference_limit(model, references)
    edited = append_region_prompt(
        prompt,
        encoding,
        regions,
        coordinate_format=capability.coordinate_format,
    )
    return _Prepared(
        edited,
        references,
        mask,
        {"encoding": encoding.value, "region_ids": [region.id for region in regions]},
        source_path=source_path,
    )


def _encode_regions(
    raster: ImageRasterPort,
    encoding: RegionEncoding,
    capability: Any,
    size: tuple[int, int],
    regions: tuple[Region, ...],
    source: tuple[str, bytes],
):
    if encoding is RegionEncoding.SKETCH_REFERENCE:
        sketch = raster.render_sketch(size, regions)
        return (source, ("image/png", sketch)), None
    if encoding is RegionEncoding.MASK:
        if capability.mask_polarity is None:
            raise ImageGenError("mask polarity is not configured")
        return (source,), raster.render_mask(size, regions, capability.mask_polarity)
    return (source,), None


def _read_regions(ctx: ToolExecutionContext, path: str) -> RegionDocument:
    try:
        target = _resolve_image_path(ctx, path)
    except PathEscapeError as exc:
        raise RegionFileError(f"path is outside the workspace: {path}") from exc
    if not target.is_file():
        raise RegionFileError("not found")
    if target.stat().st_size > _MAX_REGIONS_BYTES:
        raise RegionFileError("exceeds 256 KB")
    data = target.read_bytes()
    if len(data) > _MAX_REGIONS_BYTES:
        raise RegionFileError("exceeds 256 KB")
    try:
        payload = json.loads(data)
    except json.JSONDecodeError as exc:
        raise RegionFileError("not valid JSON") from exc
    return parse_region_document(payload)


def _resolve_source_path(ctx: ToolExecutionContext, source: str) -> Path:
    try:
        return _resolve_image_path(ctx, source)
    except PathEscapeError as exc:
        raise ImageGenError(f"reference path is outside the workspace: {source}") from exc


def _reject_source_overwrite(
    ctx: ToolExecutionContext,
    parameters: dict,
    source: str,
    source_path: Path,
    model: ImageGenModel,
) -> None:
    filename = str(parameters.get("filename") or "").strip()
    if not filename:
        return
    if filename == source:
        raise ImageGenError("filename must not overwrite the source image")
    default_mime = (
        "image/jpeg"
        if (model.default_output_format or "").lower() in {"jpg", "jpeg"}
        else "image/png"
    )
    for mime in {default_mime, "image/png", "image/jpeg"}:
        display = _filename(parameters, mime)
        rel = display.removeprefix("/workspace/").lstrip("/")
        try:
            candidate = _resolve_image_path(ctx, rel)
        except PathEscapeError:
            continue
        if candidate == source_path:
            raise ImageGenError("filename must not overwrite the source image")


def _check_reference_limit(model: ImageGenModel, references: tuple) -> None:
    limit = model.max_reference_images
    if limit and len(references) > limit:
        raise ImageGenError(f"At most {limit} reference images.")


def _load_references(
    parameters: dict,
    model: ImageGenModel,
    ctx: ToolExecutionContext,
) -> tuple[tuple[str, bytes], ...]:
    raw = parameters.get("reference_paths")
    if not raw:
        return ()
    if not isinstance(raw, list):
        raise ImageGenError("reference_paths must be a list of workspace paths")
    paths = [str(item).strip() for item in raw if str(item).strip()]
    if not paths:
        return ()
    if not model.supports_reference_images:
        raise ImageGenError("The configured image model cannot take reference images.")
    limit = model.max_reference_images
    if limit and len(paths) > limit:
        raise ImageGenError(f"At most {limit} reference images.")
    return tuple(_read_reference(ctx, path) for path in paths)


def _read_reference(ctx: ToolExecutionContext, path: str) -> tuple[str, bytes]:
    try:
        target = _resolve_image_path(ctx, path)
    except PathEscapeError as exc:
        raise ImageGenError(f"reference path is outside the workspace: {path}") from exc
    if not target.is_file():
        raise ImageGenError(f"reference image not found: {path}")
    if target.stat().st_size > _MAX_REFERENCE_BYTES:
        raise ImageGenError(f"reference image exceeds 30 MB: {path}")
    data = target.read_bytes()
    if len(data) > _MAX_REFERENCE_BYTES:
        raise ImageGenError(f"reference image exceeds 30 MB: {path}")
    mime = _image_mime(data)
    if mime is None:
        raise ImageGenError(f"reference is not a supported image: {path}")
    return mime, data


def _image_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


def _filename(parameters: dict, mime_type: str) -> str:
    raw = str(parameters.get("filename") or "").strip()
    ext = "jpg" if mime_type == "image/jpeg" else "png"
    if raw:
        cleaned = _SAFE_NAME.sub("-", raw).strip("/.-")
        if cleaned.startswith("workspace/"):
            cleaned = cleaned.removeprefix("workspace/").lstrip("/")
        if cleaned and ".." not in cleaned:
            if "." not in Path(cleaned).name:
                cleaned = f"{cleaned}.{ext}"
            return f"/workspace/{cleaned}"
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"/workspace/generated/seedream-{stamp}.{ext}"


def _write_workspace(ctx: ToolExecutionContext, rel: str, data: bytes) -> Path:
    target = _resolve_image_path(ctx, rel)
    mkdir_sandbox(target.parent)
    target.write_bytes(data)
    chown_sandbox(target)
    return target


def _image_dimensions(data: bytes, width: int | None, height: int | None) -> tuple[int, int]:
    if width and height:
        return int(width), int(height)
    try:
        with Image.open(io.BytesIO(data)) as probe:
            return probe.size
    except (UnidentifiedImageError, OSError, ValueError):
        return int(width or 0), int(height or 0)
