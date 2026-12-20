"""Pick an enabled image-gen model (catalog only; credentials checked at the pool)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from core.image_gen.catalog import ImageCatalog, ImageGenModel

if TYPE_CHECKING:
    from core.llm.catalog import ModelCatalog


class ImageGenUnavailableError(RuntimeError):
    """No enabled image-gen model is declared in the catalog."""


def resolve_image_model(
    catalog: ImageCatalog,
    model_id: str | None = None,
    *,
    enabled_ids: frozenset[str] | None = None,
) -> ImageGenModel:
    if model_id:
        model = catalog.get_model(model_id)
        if model is None or not model.enabled:
            raise ImageGenUnavailableError(f"unknown or disabled image model: {model_id}")
        if enabled_ids is not None and model.id not in enabled_ids:
            raise ImageGenUnavailableError(f"unknown or disabled image model: {model_id}")
        provider = catalog.get_provider(model.provider_id)
        if provider is None or not provider.enabled:
            raise ImageGenUnavailableError(f"disabled image provider: {model.provider_id}")
        return model
    for model in catalog.list_models(enabled_only=True):
        if enabled_ids is not None and model.id not in enabled_ids:
            continue
        provider = catalog.get_provider(model.provider_id)
        if provider is not None and provider.enabled:
            return model
    raise ImageGenUnavailableError("no enabled image-generation model")


def default_image_model(
    catalog: ImageCatalog,
    *,
    enabled_ids: frozenset[str] | None = None,
) -> ImageGenModel | None:
    try:
        return resolve_image_model(catalog, enabled_ids=enabled_ids)
    except ImageGenUnavailableError:
        return None


def registry_enabled_image_ids(catalog: ModelCatalog) -> frozenset[str]:
    """Unified catalog overlay: only ``kind=image_gen`` rows that stay on."""
    from core.llm.catalog import ModelKind

    return catalog.enabled_ids(kind=ModelKind.IMAGE_GEN)
