"""Official resource catalog loader for the resource center.

``config/resources.catalog.yaml``（或 ``ATLAS_RESOURCES_CATALOG``）是官方资源目录的声明式入口；
本机/部署可叠加 ``config/resources.local.yaml``（gitignore）或 ``ATLAS_RESOURCES_LOCAL``，
同 ref/slug 覆盖基础条目；密钥仍只写 ``${VAR}``，禁止明文。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from hashlib import blake2s
from pathlib import Path
from typing import Any, get_args

import yaml

from core.resources.models import ResourceBinding, ResourceKind, ResourceScope, ResourceScopeType

DEFAULT_CATALOG_PATH = Path(__file__).resolve().parents[2] / "config" / "resources.catalog.yaml"
DEFAULT_LOCAL_CATALOG_PATH = DEFAULT_CATALOG_PATH.with_name("resources.local.yaml")

_CATALOG_REQUIRED_FIELDS = ("ref", "kind", "name", "slug", "version", "description", "config")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OfficialResourceTemplate:
    """Official public resource template exposed directly in the resource center."""

    ref: str
    kind: ResourceKind
    name: str
    slug: str
    version: str
    description: str
    config: dict[str, Any]
    capabilities: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    license: dict[str, Any] | None = None
    category: str | None = None
    doc_url: str | None = None
    # 工具来源展示元数据（namespace/plugin/path），不触发任何加载
    tool_source: dict[str, Any] | None = None


def official_resource_id(ref: str) -> str:
    return f"res_{blake2s(ref.encode('utf-8'), digest_size=6).hexdigest()}"


def official_template_to_binding(template: OfficialResourceTemplate) -> ResourceBinding:
    now = datetime(1970, 1, 1, tzinfo=UTC)
    return ResourceBinding(
        id=official_resource_id(template.ref),
        kind=template.kind,
        name=template.name,
        slug=template.slug,
        scope=ResourceScope(type=ResourceScopeType.PUBLIC),
        enabled=True,
        config=dict(template.config),
        origin="system",
        source_ref=template.ref,
        version=template.version,
        latest_version=template.version,
        update_status="current",
        capabilities=template.capabilities,
        tags=template.tags,
        license=template.license,
        description=template.description,
        category=template.category,
        doc_url=template.doc_url,
        tool_source=template.tool_source,
        created_at=now,
        updated_at=now,
    )


# Domain-neutral open-source distribution ships no hardcoded vertical resource templates.
# Deployments supply their own templates via ATLAS_RESOURCES_CATALOG / ATLAS_RESOURCES_LOCAL.
OFFICIAL_RESOURCE_TEMPLATES: tuple[OfficialResourceTemplate, ...] = ()


def _template_from_entry(entry: Any) -> OfficialResourceTemplate:
    ref = entry.get("ref") if isinstance(entry, dict) else None
    for field_name in _CATALOG_REQUIRED_FIELDS:
        if not isinstance(entry, dict) or entry.get(field_name) in (None, ""):
            raise ValueError(f"resource catalog entry {ref or '<unknown>'}: missing '{field_name}'")
    kind = str(entry["kind"])
    if kind not in get_args(ResourceKind):
        raise ValueError(f"resource catalog entry {ref}: invalid kind '{kind}'")
    return OfficialResourceTemplate(
        ref=str(entry["ref"]),
        kind=kind,  # type: ignore[arg-type]
        name=str(entry["name"]),
        slug=str(entry["slug"]),
        version=str(entry["version"]),
        description=str(entry["description"]),
        config=dict(entry["config"]),
        capabilities=[str(item) for item in entry.get("capabilities") or []],
        tags=[str(item) for item in entry.get("tags") or []],
        license=dict(entry["license"]) if isinstance(entry.get("license"), dict) else None,
        category=str(entry["category"]) if entry.get("category") else None,
        doc_url=str(entry["doc_url"]) if entry.get("doc_url") else None,
        tool_source=dict(entry["tool_source"])
        if isinstance(entry.get("tool_source"), dict)
        else None,
    )


@lru_cache(maxsize=8)
def _load_catalog_templates(path: str, mtime_ns: int) -> tuple[OfficialResourceTemplate, ...]:
    """Parse the YAML catalog; ``mtime_ns`` is part of the cache key."""
    del mtime_ns
    with Path(path).open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    entries = data.get("resources") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError(f"resource catalog {path}: 'resources' must be a list")
    return tuple(_template_from_entry(entry) for entry in entries)


DISABLED_CATALOG_VALUES = frozenset({"", "none"})


def is_disabled_catalog_path(value: str | Path | None) -> bool:
    """Return True when ``value`` explicitly opts out of built-in resource templates."""
    if value is None:
        return False
    if isinstance(value, Path):
        return str(value).strip().lower() == "none"
    return value.strip().lower() in DISABLED_CATALOG_VALUES


def _resolve_catalog_path(path: str | Path | None) -> Path | None:
    if path is not None:
        if is_disabled_catalog_path(path):
            return None
        return Path(path)
    if (raw := os.getenv("ATLAS_RESOURCES_CATALOG")) is not None:
        if is_disabled_catalog_path(raw):
            return None
        return Path(raw)
    return DEFAULT_CATALOG_PATH


def _merge_catalog_templates(
    base: tuple[OfficialResourceTemplate, ...],
    extra: tuple[OfficialResourceTemplate, ...],
) -> tuple[OfficialResourceTemplate, ...]:
    """Append local entries; same ``ref`` or ``slug`` replaces the official row."""
    merged = list(base)
    by_ref = {template.ref: i for i, template in enumerate(merged)}
    by_slug = {template.slug: i for i, template in enumerate(merged)}
    for template in extra:
        if template.ref in by_ref:
            index = by_ref[template.ref]
            old = merged[index]
            merged[index] = template
            if old.slug != template.slug:
                by_slug.pop(old.slug, None)
            by_slug[template.slug] = index
            continue
        if template.slug in by_slug:
            index = by_slug[template.slug]
            old = merged[index]
            merged[index] = template
            by_ref.pop(old.ref, None)
            by_ref[template.ref] = index
            by_slug[template.slug] = index
            continue
        by_ref[template.ref] = len(merged)
        by_slug[template.slug] = len(merged)
        merged.append(template)
    return tuple(merged)


def _resolve_local_catalog_path(
    *,
    path_arg: str | Path | None,
    local_path: str | Path | None,
) -> Path | None:
    """Local overlay: ``local_path`` arg → ``ATLAS_RESOURCES_LOCAL`` → default file.

    Auto-load of ``config/resources.local.yaml`` only happens when the caller did
    not pick a catalog explicitly (constructor path / ``ATLAS_RESOURCES_CATALOG``).
    Missing default file is a no-op; an explicit env/arg path must exist.
    """
    if local_path is not None:
        resolved = Path(local_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"resource local catalog not found: {resolved}")
        return resolved
    if raw := os.getenv("ATLAS_RESOURCES_LOCAL"):
        resolved = Path(raw)
        if not resolved.is_file():
            raise FileNotFoundError(f"ATLAS_RESOURCES_LOCAL={raw} is not a file")
        return resolved
    if path_arg is not None or os.getenv("ATLAS_RESOURCES_CATALOG") is not None:
        return None
    if DEFAULT_LOCAL_CATALOG_PATH.is_file():
        return DEFAULT_LOCAL_CATALOG_PATH
    return None


class OfficialResourceCatalog:
    def __init__(
        self,
        path: str | Path | None = None,
        *,
        local_path: str | Path | None = None,
        fallback_to_builtin: bool = True,
    ) -> None:
        catalog_path = _resolve_catalog_path(path)
        if catalog_path is None:
            self._templates = ()
        elif catalog_path.is_file():
            self._templates = _load_catalog_templates(
                str(catalog_path), catalog_path.stat().st_mtime_ns
            )
        elif fallback_to_builtin:
            self._templates = OFFICIAL_RESOURCE_TEMPLATES
        else:
            logger.warning(
                "resource catalog not found and builtin fallback disabled: %s", catalog_path
            )
            self._templates = ()
        overlay = _resolve_local_catalog_path(path_arg=path, local_path=local_path)
        if overlay is not None:
            extra = _load_catalog_templates(str(overlay), overlay.stat().st_mtime_ns)
            self._templates = _merge_catalog_templates(self._templates, extra)
        self._by_ref = {template.ref: template for template in self._templates}
        self._by_resource_id = {
            official_resource_id(template.ref): template for template in self._templates
        }

    def list(self, *, tag: str | None = None) -> list[OfficialResourceTemplate]:
        if tag is None:
            return list(self._templates)
        return [template for template in self._templates if tag in template.tags]

    def get(self, ref: str) -> OfficialResourceTemplate | None:
        return self._by_ref.get(ref)

    def get_by_resource_id(self, resource_id: str) -> OfficialResourceTemplate | None:
        return self._by_resource_id.get(resource_id)
