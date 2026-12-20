"""Image-generation catalog — vendors and protocols, not chat LLMs."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml

from core.image_gen.regions import (
    CoordinateFormat,
    MaskPolarity,
    RegionEditCapability,
    RegionEncoding,
)


class ImageGenProviderKind(StrEnum):
    """How to call the vendor. Same kind can be shared across vendors."""

    OPENAI_IMAGES = "openai_images"


@dataclass(frozen=True)
class ImageGenProvider:
    id: str
    display_name: str
    kind: ImageGenProviderKind
    base_url: str | None = None
    enabled: bool = True


@dataclass(frozen=True)
class ImageGenModel:
    id: str
    provider_id: str
    display_name: str
    sizes: tuple[str, ...] = ()
    default_size: str | None = None
    output_formats: tuple[str, ...] = ()
    default_output_format: str = "png"
    supports_reference_images: bool = False
    max_reference_images: int = 0
    enabled: bool = True
    wire_model: str | None = None
    region_edit: RegionEditCapability | None = None

    def api_model(self) -> str:
        return self.wire_model or self.id


class ImageCatalog:
    def __init__(
        self,
        *,
        providers: dict[str, ImageGenProvider],
        models: dict[str, ImageGenModel],
    ) -> None:
        self._providers = providers
        self._models = models

    @classmethod
    def load(cls, path: Path | str) -> ImageCatalog:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        providers = {
            item.id: item
            for item in (_parse_provider(raw) for raw in data.get("providers") or [])
            if item is not None
        }
        models = {
            item.id: item
            for item in (_parse_model(raw) for raw in data.get("models") or [])
            if item is not None
        }
        catalog = cls(providers=providers, models=models)
        catalog._validate_region_edit()
        return catalog

    def get_provider(self, provider_id: str) -> ImageGenProvider | None:
        return self._providers.get(provider_id)

    def get_model(self, model_id: str) -> ImageGenModel | None:
        return self._models.get(model_id)

    def list_providers(self, *, enabled_only: bool = False) -> list[ImageGenProvider]:
        items = list(self._providers.values())
        if enabled_only:
            items = [item for item in items if item.enabled]
        return sorted(items, key=lambda item: item.id)

    def list_models(
        self,
        *,
        provider_id: str | None = None,
        enabled_only: bool = False,
    ) -> list[ImageGenModel]:
        items = list(self._models.values())
        if provider_id is not None:
            items = [item for item in items if item.provider_id == provider_id]
        if enabled_only:
            items = [item for item in items if item.enabled]
        return items

    def _validate_region_edit(self) -> None:
        for model in self._models.values():
            capability = model.region_edit
            if capability is None:
                continue
            provider = self._providers.get(model.provider_id)
            if provider is None:
                raise ValueError(
                    f"image model {model.id} references unknown provider {model.provider_id}"
                )
            if not model.supports_reference_images:
                raise ValueError(
                    f"image model {model.id} region_edit requires supports_reference_images"
                )
            for encoding in capability.encodings:
                if encoding is RegionEncoding.SKETCH_REFERENCE and (model.max_reference_images < 2):
                    raise ValueError(
                        f"image model {model.id} sketch_reference requires "
                        "supports_reference_images and max_reference_images >= 2"
                    )
                if encoding is RegionEncoding.MASK and not _kind_supports_mask(provider.kind):
                    raise ValueError(
                        f"image model {model.id} mask encoding is not supported "
                        f"by provider kind {provider.kind.value}"
                    )


def _kind_supports_mask(kind: ImageGenProviderKind) -> bool:
    if kind is ImageGenProviderKind.OPENAI_IMAGES:
        from core.providers.image_gen_clients.openai_images import OpenAiImagesClient

        return OpenAiImagesClient.supports_region_mask
    return False


def _parse_provider(raw: Any) -> ImageGenProvider | None:
    if not isinstance(raw, dict) or not raw.get("id"):
        return None
    kind_raw = str(raw.get("kind") or ImageGenProviderKind.OPENAI_IMAGES)
    try:
        kind = ImageGenProviderKind(kind_raw)
    except ValueError:
        return None
    return ImageGenProvider(
        id=str(raw["id"]),
        display_name=str(raw.get("display_name") or raw["id"]),
        kind=kind,
        base_url=str(raw["base_url"]) if raw.get("base_url") else None,
        enabled=bool(raw.get("enabled", True)),
    )


def unified_image_entries(catalog: ImageCatalog) -> list[Any]:
    """Project image models into the unified catalog governance view."""
    from core.llm.catalog import ModelEntry, ModelKind

    return [
        ModelEntry(
            id=model.id,
            kind=ModelKind.IMAGE_GEN,
            provider_id=model.provider_id,
            display_name=model.display_name,
            enabled=model.enabled,
            tags=("image_gen", model.provider_id),
        )
        for model in catalog.list_models(enabled_only=False)
    ]


def _parse_model(raw: Any) -> ImageGenModel | None:
    if not isinstance(raw, dict) or not raw.get("id") or not raw.get("provider_id"):
        return None
    sizes = tuple(str(item) for item in raw.get("sizes") or [] if item)
    formats = tuple(str(item) for item in raw.get("output_formats") or [] if item)
    if raw.get("default_size"):
        default_size = str(raw["default_size"])
    else:
        default_size = sizes[0] if sizes else None
    return ImageGenModel(
        id=str(raw["id"]),
        provider_id=str(raw["provider_id"]),
        display_name=str(raw.get("display_name") or raw["id"]),
        sizes=sizes,
        default_size=default_size,
        output_formats=formats,
        default_output_format=str(raw.get("default_output_format") or "png"),
        supports_reference_images=bool(raw.get("supports_reference_images", False)),
        max_reference_images=int(raw.get("max_reference_images") or 0),
        enabled=bool(raw.get("enabled", True)),
        wire_model=str(raw["wire_model"]) if raw.get("wire_model") else None,
        region_edit=_parse_region_edit(raw),
    )


def _parse_region_edit(raw: dict[str, Any]) -> RegionEditCapability | None:
    block = raw.get("region_edit")
    if block is None:
        return None
    if not isinstance(block, dict):
        raise ValueError(f"image model {raw.get('id')} region_edit must be a mapping")
    names = block.get("encodings") or []
    if not isinstance(names, list):
        raise ValueError(f"image model {raw.get('id')} region_edit.encodings must be a list")
    if not names:
        return None
    encodings: list[RegionEncoding] = []
    for name in names:
        try:
            encodings.append(RegionEncoding(str(name)))
        except ValueError as exc:
            raise ValueError(
                f"image model {raw.get('id')} has unknown region encoding {name}"
            ) from exc
    if len(set(encodings)) != len(encodings):
        raise ValueError(f"image model {raw.get('id')} repeats a region encoding")
    coordinate_format = _optional_enum(
        raw,
        block,
        "coordinate_format",
        CoordinateFormat,
        RegionEncoding.PROMPT_COORDINATES,
        encodings,
    )
    mask_polarity = _optional_enum(
        raw, block, "mask_polarity", MaskPolarity, RegionEncoding.MASK, encodings
    )
    return RegionEditCapability(tuple(encodings), coordinate_format, mask_polarity)


def _optional_enum(raw, block, field, enum_type, required_for, encodings):
    present = required_for in encodings
    value = block.get(field)
    if present and not value:
        raise ValueError(f"image model {raw.get('id')} region_edit.{field} is required")
    if not present:
        if value:
            raise ValueError(
                f"image model {raw.get('id')} region_edit.{field} "
                f"is set without {required_for.value}"
            )
        return None
    try:
        return enum_type(str(value))
    except ValueError as exc:
        raise ValueError(
            f"image model {raw.get('id')} has unknown region_edit.{field} {value}"
        ) from exc
