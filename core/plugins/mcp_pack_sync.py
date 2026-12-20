"""Idempotent startup sync of plugin packs into single-row ``resource_bindings``."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import shutil
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from core.plugins.mcp_pack_loader import load_official_mcp_packs
from core.plugins.mcp_pack_models import (
    McpSkillPackManifest,
    official_connectors_root,
    official_pack_skill_ids,
)
from core.plugins.registry import PluginPackRegistry
from core.plugins.store import PluginPackStore
from core.resources.models import ResourceBinding, ResourceScope, ResourceScopeType
from core.resources.official_catalog import official_resource_id
from core.resources.repository import ResourceRepository
from core.skills.paths import platform_skills_root
from core.tools.paths import public_root

log = logging.getLogger(__name__)

_PUBLIC = ResourceScope(type=ResourceScopeType.PUBLIC)

HostChangeHook = Callable[[str, tuple[str, ...], tuple[str, ...]], Awaitable[None] | None]


def purge_relocated_pack_skills(
    storage_root: str,
    *,
    skill_ids: frozenset[str] | None = None,
) -> list[str]:
    """Remove platform-layer copies of plugin pack playbooks."""
    owned = skill_ids if skill_ids is not None else official_pack_skill_ids()
    removed: list[str] = []
    seen: set[str] = set()
    for dest in (platform_skills_root(storage_root), public_root(storage_root) / "skills"):
        if not dest.is_dir():
            continue
        for skill_id in owned:
            path = dest / skill_id
            if not path.is_dir():
                continue
            shutil.rmtree(path)
            if skill_id not in seen:
                seen.add(skill_id)
                removed.append(skill_id)
            log.info("purged relocated plugin pack skill %s from %s", skill_id, dest)
    return removed


def pack_source_ref(pack_id: str) -> str:
    return f"official-connectors/{pack_id}"


async def sync_official_mcp_packs(
    repo: ResourceRepository,
    root: Path | str | None = None,
    *,
    registry: PluginPackRegistry | None = None,
    store: PluginPackStore | None = None,
    on_hosts_changed: HostChangeHook | None = None,
    prune_missing: bool = False,
) -> list[McpSkillPackManifest]:
    """Ingest (if store/registry provided) and sync 1 ``kind='plugin'`` row per pack.

    Never overwrites ``credentials_ref``. Automatically collapses legacy duplicate
    ``kind='mcp_server'`` pack rows and guards against supply-chain host expansion.
    When ``prune_missing=True``, seed-sourced packs removed from ``root`` are pruned
    from CAS and disabled in ``resource_bindings`` (uploaded packs are untouched).
    """
    manifests: list[McpSkillPackManifest]
    if registry is not None:
        seed = Path(root) if root is not None else official_connectors_root()
        loaded, diagnostics = await asyncio.to_thread(
            registry.ingest_and_load,
            seed,
            prune_missing=prune_missing,
        )
        for diag in diagnostics:
            log.warning("plugin pack load error: %s — %s", diag.path, diag.error)
        manifests = [item.manifest for item in loaded]
    elif store is not None:
        from core.plugins.store import PluginIngestService

        seed = Path(root) if root is not None else official_connectors_root()
        ingested, diagnostics = await asyncio.to_thread(
            PluginIngestService(store).ingest_from_dir,
            seed,
            prune_missing=prune_missing,
        )
        for diag in diagnostics:
            log.warning("plugin pack load error: %s — %s", diag.path, diag.error)
        manifests = [item.manifest for item in ingested]
    else:
        base = Path(root) if root is not None else official_connectors_root()
        manifests, diagnostics = await asyncio.to_thread(load_official_mcp_packs, base)
        for diag in diagnostics:
            log.warning("plugin pack load error: %s — %s", diag.path, diag.error)

    for manifest in manifests:
        await sync_single_pack(repo, manifest, on_hosts_changed=on_hosts_changed)

    if prune_missing:
        active_ids = {m.pack_id for m in manifests}
        now_iso = datetime.now(UTC).isoformat()
        for row in await repo.list_pack_bindings(scope=_PUBLIC, kind="plugin"):
            pack_id = row.pack_ref or row.slug
            if row.origin != "system" or pack_id in active_ids:
                continue
            if row.enabled:
                await repo.update(row.id, enabled=0, updated_at=now_iso)
                log.info("disabled removed seed plugin pack %s", pack_id)
                if on_hosts_changed is not None:
                    outcome = on_hosts_changed(pack_id, _stored_hosts(row.config), ())
                    if inspect.isawaitable(outcome):
                        await outcome
    return manifests


async def sync_single_pack(
    repo: ResourceRepository,
    manifest: McpSkillPackManifest,
    *,
    on_hosts_changed: HostChangeHook | None = None,
) -> ResourceBinding:
    """Upsert the single canonical ``kind='plugin'`` row for ``manifest``."""
    source_ref = pack_source_ref(manifest.pack_id)
    existing = await repo.find_by_pack_ref(manifest.pack_id, kind="plugin", scope=_PUBLIC)
    if existing is None:
        existing = await repo.find_by_slug(_PUBLIC, manifest.pack_id, kind="plugin")
    if existing is None:
        existing = await repo.find_by_id(official_resource_id(source_ref))

    # Collapse any legacy duplicate mcp_server row AFTER persisting canonical plugin row.
    legacy_mcp = await repo.find_by_pack_ref(manifest.pack_id, kind="mcp_server", scope=_PUBLIC)
    migrated_cred_ref: str | None = None
    if (
        legacy_mcp is not None
        and legacy_mcp.credentials_ref
        and (existing is None or not existing.credentials_ref)
    ):
        migrated_cred_ref = legacy_mcp.credentials_ref

    config: dict[str, object] = {
        "plugin_name": manifest.pack_id,
        "has_mcp": manifest.has_mcp,
        "has_skills": manifest.has_skills,
        "has_egress_credentials": manifest.has_egress_credentials,
        "description": manifest.description,
        "description_zh": manifest.description_zh,
        "name_zh": manifest.name_zh,
        "credential_hosts": list(manifest.credential_hosts),
        "mcp_hosts": list(manifest.mcp_hosts),
        "oauth_hosts": list(manifest.oauth_hosts),
        "unconstrained_mcp_url": manifest.has_unconstrained_mcp_url,
    }
    if manifest.digest:
        config["digest"] = manifest.digest
    if manifest.has_mcp:
        config["mcp"] = dict(manifest.mcp_config)

    capabilities = _capabilities(manifest)
    tags = _tags(manifest)
    now = datetime.now(UTC)

    if existing is None:
        initial_enabled = legacy_mcp.enabled if legacy_mcp is not None else True
        binding = ResourceBinding(
            id=official_resource_id(source_ref),
            kind="plugin",
            name=manifest.name,
            slug=manifest.pack_id,
            scope=_PUBLIC,
            enabled=initial_enabled,
            config=config,
            credentials_ref=migrated_cred_ref,
            origin="system",
            source_ref=source_ref,
            pack_ref=manifest.pack_id,
            version=manifest.version,
            latest_version=manifest.version,
            update_status="current",
            capabilities=capabilities,
            tags=tags,
            created_at=now,
            updated_at=now,
        )
        await repo.create(binding)
        if legacy_mcp is not None:
            await repo.delete(legacy_mcp.id)
            log.info("collapsed legacy duplicate mcp_server row for pack %s", manifest.pack_id)
        log.info("synced plugin pack %s", manifest.pack_id)
        return binding

    # Supply-chain host-expansion guard: detect newly added egress/MCP/OAuth hosts on upgrade.
    # Distinguish pre-Stage-3 rows lacking any host baseline keys from v2 packs starting at [].
    existing_cfg = existing.config or {}
    has_baseline = any(
        key in existing_cfg for key in ("credential_hosts", "mcp_hosts", "oauth_hosts")
    )
    old_hosts = _stored_hosts(existing_cfg)
    new_hosts = _manifest_hosts(manifest)
    added_hosts = set(new_hosts) - set(old_hosts)
    became_unconstrained = manifest.has_unconstrained_mcp_url and not bool(
        existing_cfg.get("unconstrained_mcp_url")
    )
    hosts_expanded = bool(has_baseline and (added_hosts or became_unconstrained))

    updates: dict[str, object] = {
        "name": manifest.name,
        "config": json.dumps(config),
        "source_ref": source_ref,
        "pack_ref": manifest.pack_id,
        "version": manifest.version,
        "latest_version": manifest.version,
        "origin": "system",
        "update_status": "current",
        "capabilities": json.dumps(capabilities),
        "tags": json.dumps(tags),
        "updated_at": now.isoformat(),
    }
    if migrated_cred_ref and not existing.credentials_ref:
        updates["credentials_ref"] = migrated_cred_ref

    if hosts_expanded:
        if on_hosts_changed is not None:
            log.warning(
                "plugin pack %s expanded hosts (%s -> %s); revoking credentials and disabling",
                manifest.pack_id,
                sorted(old_hosts),
                sorted(new_hosts),
            )
            outcome = on_hosts_changed(manifest.pack_id, old_hosts, new_hosts)
            if inspect.isawaitable(outcome):
                await outcome
        else:
            log.warning(
                "plugin pack %s expanded hosts (%s -> %s); disabling pack pending admin review",
                manifest.pack_id,
                sorted(old_hosts),
                sorted(new_hosts),
            )
        updates["enabled"] = 0

    updated = await repo.update(existing.id, **updates)
    if legacy_mcp is not None:
        await repo.delete(legacy_mcp.id)
        log.info("collapsed legacy duplicate mcp_server row for pack %s", manifest.pack_id)
    return updated


def _capabilities(manifest: McpSkillPackManifest) -> list[str]:
    caps: list[str] = ["plugin.pack"]
    if manifest.has_mcp:
        caps.append("mcp.tools")
    if manifest.has_skills:
        caps.append("plugin.skills")
    if manifest.has_egress_credentials:
        caps.append("plugin.egress_credentials")
    return caps


def _tags(manifest: McpSkillPackManifest) -> list[str]:
    tags: list[str] = ["plugin"]
    if manifest.has_mcp:
        tags.append("mcp")
    if manifest.has_skills:
        tags.append("skill")
    return tags


def _stored_hosts(config: dict | None) -> tuple[str, ...]:
    cfg = config or {}
    hosts: set[str] = set()
    for key in ("credential_hosts", "mcp_hosts", "oauth_hosts"):
        raw = cfg.get(key)
        if isinstance(raw, list):
            for item in raw:
                text = str(item or "").strip().lower()
                if text:
                    hosts.add(text)
    return tuple(sorted(hosts))


def _manifest_hosts(manifest: McpSkillPackManifest) -> tuple[str, ...]:
    return tuple(
        sorted(set(manifest.credential_hosts) | set(manifest.mcp_hosts) | set(manifest.oauth_hosts))
    )
