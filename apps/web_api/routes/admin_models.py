"""Admin unified model & provider catalog management backed by ModelCatalog."""

from __future__ import annotations

from typing import Any

from core.llm.catalog import ModelCatalog
from core.llm.catalog_overrides import CatalogOverrideRepository
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from apps.web_api.auth_deps import require_admin

router = APIRouter(prefix="/api/auth/admin", tags=["admin-models"])


class ModelRegistryPatch(BaseModel):
    enabled: bool | None = None
    display_name: str | None = None


class ProviderPatch(BaseModel):
    enabled: bool | None = None
    display_name: str | None = None


def get_catalog(request: Request) -> ModelCatalog:
    return request.app.state.container.model_catalog


def get_overrides_repo(request: Request) -> CatalogOverrideRepository:
    return request.app.state.container.catalog_overrides


def _clean_patch_fields(body: BaseModel) -> dict[str, Any]:
    fields = body.model_dump(exclude_none=True)
    if "display_name" in fields:
        cleaned = str(fields["display_name"]).strip()
        if not cleaned:
            raise HTTPException(status_code=400, detail="display_name must not be empty")
        fields["display_name"] = cleaned
    if not fields:
        raise HTTPException(status_code=400, detail="no fields to patch")
    return fields


async def _commit_catalog_override(
    container: Any,
    overrides: CatalogOverrideRepository,
    *,
    entity_type: str,
    entity_id: str,
    fields: dict[str, Any],
) -> ModelCatalog:
    """Validate candidate catalog inside the DB transaction, then publish after commit."""
    async with overrides.transaction():
        await overrides.upsert(entity_type, entity_id, fields)
        candidate: ModelCatalog = await container.reload_llm_catalog(publish=False)
        exists = (
            candidate.get_entry(entity_id) is not None
            if entity_type == "model"
            else candidate.get_provider(entity_id) is not None
        )
        if not exists:
            raise HTTPException(status_code=404, detail=f"{entity_type} not found")
    container.publish_llm_catalog(candidate)
    await container.retire_evicted_llm_clients()
    return candidate


@router.get("/models")
async def list_models(
    catalog: ModelCatalog = Depends(get_catalog),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    providers = sorted(catalog.list_providers(enabled_only=False), key=lambda item: item.id)
    provider_enabled_map = {provider.id: provider.enabled for provider in providers}
    return {
        "providers": [
            {
                "id": provider.id,
                "display_name": provider.display_name,
                "kind": provider.kind.value,
                "enabled": provider.enabled,
            }
            for provider in providers
        ],
        "models": [
            {
                "id": entry.id,
                "kind": entry.kind,
                "provider_id": entry.provider_id,
                "display_name": entry.display_name,
                "enabled": entry.enabled,
                "provider_enabled": provider_enabled_map.get(entry.provider_id, True),
                "dimensions": entry.dimensions,
                "tags": list(entry.tags),
            }
            for entry in catalog.list_entries(enabled_only=False)
        ],
    }


@router.patch("/models/{model_id}")
async def patch_model(
    model_id: str,
    body: ModelRegistryPatch,
    request: Request,
    overrides: CatalogOverrideRepository = Depends(get_overrides_repo),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    fields = _clean_patch_fields(body)
    container = request.app.state.container
    async with container.platform_config.write_lock():
        current_catalog: ModelCatalog = container.model_catalog
        if current_catalog.get_entry(model_id) is None:
            raise HTTPException(status_code=404, detail="model not found")
        if fields.get("enabled") is False:
            default_sel = str(
                await container.platform_config.get_current_unlocked(
                    "llm.default_selection", "auto"
                )
                or "auto"
            ).strip()
            if default_sel == model_id:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"cannot disable model '{model_id}' while it is the active platform "
                        "default; switch llm.default_selection to 'auto' or another enabled model first"
                    ),
                )
        refreshed_catalog = await _commit_catalog_override(
            container, overrides, entity_type="model", entity_id=model_id, fields=fields
        )
    refreshed = refreshed_catalog.get_entry(model_id)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="model not found")
    provider = refreshed_catalog.get_provider(refreshed.provider_id)
    return {
        "id": refreshed.id,
        "kind": refreshed.kind,
        "provider_id": refreshed.provider_id,
        "enabled": refreshed.enabled,
        "provider_enabled": provider.enabled if provider is not None else True,
        "display_name": refreshed.display_name,
    }


@router.patch("/providers/{provider_id}")
async def patch_provider(
    provider_id: str,
    body: ProviderPatch,
    request: Request,
    overrides: CatalogOverrideRepository = Depends(get_overrides_repo),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    fields = _clean_patch_fields(body)
    container = request.app.state.container
    async with container.platform_config.write_lock():
        current_catalog: ModelCatalog = container.model_catalog
        if current_catalog.get_provider(provider_id) is None:
            raise HTTPException(status_code=404, detail="provider not found")
        if fields.get("enabled") is False:
            default_sel = str(
                await container.platform_config.get_current_unlocked(
                    "llm.default_selection", "auto"
                )
                or "auto"
            ).strip()
            default_model = (
                current_catalog.get_model(default_sel) if default_sel != "auto" else None
            )
            if default_model is not None and default_model.provider_id == provider_id:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"cannot disable provider '{provider_id}' while its model '{default_sel}' "
                        "is the active platform default; switch llm.default_selection first"
                    ),
                )
        refreshed_catalog = await _commit_catalog_override(
            container, overrides, entity_type="provider", entity_id=provider_id, fields=fields
        )
    refreshed = refreshed_catalog.get_provider(provider_id)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="provider not found")
    return {
        "id": refreshed.id,
        "display_name": refreshed.display_name,
        "kind": refreshed.kind.value,
        "enabled": refreshed.enabled,
    }
