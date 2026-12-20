"""Admin catalog overrides — single DB persistence and env disable contract."""

from __future__ import annotations

import json
import logging
import os
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from core.llm.catalog import (
    ENTRY_OVERRIDE_FIELDS,
    MODEL_OVERRIDE_FIELDS,
    PROVIDER_OVERRIDE_FIELDS,
    ModelCatalog,
    ModelEntry,
)
from core.providers.storage import DatabaseAdapter

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CatalogOverride:
    entity_type: str
    entity_id: str
    patch: dict[str, Any]


class CatalogOverrideRepository:
    table = "llm_catalog_overrides"

    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    def transaction(self) -> AbstractAsyncContextManager[None]:
        """Expose the underlying DB transaction so override writes and reload share one commit."""
        return self._db.transaction()

    async def list_all(self) -> list[CatalogOverride]:
        rows = await self._db.fetch_all(f"SELECT * FROM {self.table}")
        return [self._row_to_entity(row) for row in rows]

    async def upsert(self, entity_type: str, entity_id: str, patch: dict[str, Any]) -> None:
        """Merge ``patch`` into any existing override for ``(entity_type, entity_id)``."""
        now = datetime.now(UTC).isoformat()
        async with self._db.transaction():
            existing_row = await self._db.fetch_one(
                f"SELECT patch_json FROM {self.table} WHERE entity_type = ? AND entity_id = ?",
                {"entity_type": entity_type, "entity_id": entity_id},
            )
            merged: dict[str, Any] = {}
            if existing_row is not None:
                try:
                    raw_existing = json.loads(existing_row.get("patch_json") or "{}")
                except ValueError:
                    raw_existing = {}
                if isinstance(raw_existing, dict):
                    merged.update(raw_existing)
            merged.update(patch)
            payload = json.dumps(merged)
            await self._db.execute(
                f"""
                INSERT INTO {self.table} (entity_type, entity_id, patch_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(entity_type, entity_id) DO UPDATE SET
                    patch_json = excluded.patch_json,
                    updated_at = excluded.updated_at
                """,
                {
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "patch_json": payload,
                    "updated_at": now,
                },
            )

    def _row_to_entity(self, row: dict[str, Any]) -> CatalogOverride:
        try:
            patch = json.loads(row.get("patch_json") or "{}")
        except ValueError:
            patch = {}
        if not isinstance(patch, dict):
            patch = {}
        return CatalogOverride(
            entity_type=str(row["entity_type"]),
            entity_id=str(row["entity_id"]),
            patch=patch,
        )


def load_disabled_models_from_env() -> frozenset[str]:
    if os.getenv("ATLAS_DISABLED_MODELS", "").strip():
        logger.warning(
            "ATLAS_DISABLED_MODELS is deprecated and ignored; use ATLAS_LLM_DISABLED_MODELS"
        )
    raw = os.getenv("ATLAS_LLM_DISABLED_MODELS", "")
    if not raw.strip():
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def apply_disabled_models(catalog: ModelCatalog, disabled: frozenset[str]) -> None:
    for model_id in disabled:
        if catalog.get_entry(model_id) is not None:
            catalog.patch_entry(model_id, enabled=False)


def apply_db_overrides(catalog: ModelCatalog, overrides: list[CatalogOverride]) -> None:
    model_fields = MODEL_OVERRIDE_FIELDS | ENTRY_OVERRIDE_FIELDS
    for override in overrides:
        if override.entity_type == "model":
            safe = {k: v for k, v in override.patch.items() if k in model_fields}
            if safe:
                catalog.patch_entry(override.entity_id, **safe)
        elif override.entity_type == "provider":
            safe = {k: v for k, v in override.patch.items() if k in PROVIDER_OVERRIDE_FIELDS}
            if safe:
                catalog.patch_provider(override.entity_id, **safe)


def prepare_catalog(
    path: str,
    *,
    extra_entries: list[ModelEntry] | None = None,
    db_overrides: list[CatalogOverride] | None = None,
    disabled_models: frozenset[str] | None = None,
) -> ModelCatalog:
    """Load catalog: yaml → extra entries (e.g. image_gen) → DB overrides → env disables."""
    catalog = ModelCatalog.load(path)
    if extra_entries:
        catalog.merge_auxiliary(extra_entries)
    if db_overrides:
        apply_db_overrides(catalog, db_overrides)
    disabled = disabled_models if disabled_models is not None else load_disabled_models_from_env()
    apply_disabled_models(catalog, disabled)
    return catalog
