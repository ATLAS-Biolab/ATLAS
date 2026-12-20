"""Plugin pack wiring: CAS store, memory-cached registry, OAuth service, startup sync."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from core.config.models import AtlasSettings
from core.distributed.coordinator import DistributedCoordinator, DistributedLockError
from core.paths import project_root
from core.plugins.mcp_pack_sync import purge_relocated_pack_skills, sync_official_mcp_packs
from core.plugins.oauth_service import PluginPackOAuthService
from core.plugins.registry import (
    PluginPackRegistry,
    get_default_plugin_pack_registry,
    set_default_plugin_pack_registry,
)
from core.plugins.store import PluginPackStore
from core.providers.container import SandboxRuntime
from core.providers.plugin_packs import reset_pack_ownership_index
from core.resources.models import ResourceScope, ResourceScopeType
from core.resources.plugin_pack_opt_ins import PluginPackOptInStore
from core.resources.repository import ResourceRepository
from core.resources.secrets import ResourceSecretStore

from apps.web_api.adapters.oauth_client import OAuthHttpClient

log = logging.getLogger(__name__)
_PUBLIC = ResourceScope(type=ResourceScopeType.PUBLIC)


@dataclass(frozen=True)
class PluginPackStack:
    store: PluginPackStore
    registry: PluginPackRegistry
    oauth: PluginPackOAuthService


def build_plugin_pack_stack(
    *,
    storage_root: str,
    resources: ResourceRepository,
    resource_secrets: ResourceSecretStore,
    opt_ins: PluginPackOptInStore,
) -> PluginPackStack:
    store = PluginPackStore(storage_root)
    registry = PluginPackRegistry(store=store)
    oauth = PluginPackOAuthService(
        resources=resources,
        secret_store=resource_secrets,
        opt_ins=opt_ins,
        oauth_client=OAuthHttpClient(),
        registry=registry,
    )
    return PluginPackStack(store=store, registry=registry, oauth=oauth)


_DISABLED_SEED_VALUES = frozenset({"", "none"})


def resolve_plugin_seed_dir(settings: AtlasSettings) -> Path | None:
    seed_raw = str(settings.plugins.seed_dir).strip()
    if seed_raw.lower() in _DISABLED_SEED_VALUES:
        return None
    seed_dir = Path(seed_raw)
    if not seed_dir.is_absolute():
        seed_dir = project_root() / seed_dir
    return seed_dir


async def sync_plugin_packs_on_startup(
    *,
    settings: AtlasSettings,
    storage_root: str,
    resources: ResourceRepository,
    registry: PluginPackRegistry | None,
    container_runtime: SandboxRuntime | None,
    distributed: DistributedCoordinator | None = None,
    mcp_discovery: object | None = None,
) -> None:
    seed_dir = resolve_plugin_seed_dir(settings)
    if seed_dir is None:
        if registry is not None:
            await asyncio.to_thread(registry.reload_from_store, publish_ownership=True)
            set_default_plugin_pack_registry(registry)
        return

    async def _on_pack_hosts_changed(
        pack_id: str, _old_hosts: tuple[str, ...], _new_hosts: tuple[str, ...]
    ) -> None:
        if container_runtime is not None:
            try:
                await container_runtime.revoke_plugin_credentials("", pack_id)
            except Exception:
                log.warning(
                    "failed to revoke sandbox credentials on host expansion pack=%s",
                    pack_id,
                    exc_info=True,
                )
        if mcp_discovery is not None and hasattr(mcp_discovery, "invalidate"):
            try:
                binding = await resources.find_by_pack_ref(pack_id, kind="plugin", scope=_PUBLIC)
                if binding is not None:
                    await mcp_discovery.invalidate(binding.id)
            except Exception:
                log.warning(
                    "failed to invalidate MCP discovery on host expansion pack=%s",
                    pack_id,
                    exc_info=True,
                )

    async def _run_sync() -> None:
        await sync_official_mcp_packs(
            resources,
            root=seed_dir,
            registry=registry,
            on_hosts_changed=_on_pack_hosts_changed,
            prune_missing=True,
        )

    if distributed is not None and distributed.mode == "redis":
        synced = False
        deadline = asyncio.get_running_loop().time() + 30.0
        while True:
            try:
                async with distributed.lock("plugin-packs:startup-sync", ttl=60.0):
                    await _run_sync()
                synced = True
                break
            except DistributedLockError:
                if asyncio.get_running_loop().time() >= deadline:
                    log.warning(
                        "timed out waiting for plugin-packs startup sync lock; reloading CAS"
                    )
                    break
                await asyncio.sleep(0.2)
            except Exception:
                log.warning(
                    "distributed startup sync lock failed; falling back to local sync",
                    exc_info=True,
                )
                await _run_sync()
                synced = True
                break
        if not synced and registry is not None:
            await asyncio.to_thread(registry.reload_from_store)
    else:
        await _run_sync()

    if registry is not None:
        set_default_plugin_pack_registry(registry)
        claimed_skill_ids = registry.ownership_index().claimed_skill_ids
    else:
        claimed_skill_ids = None
    await asyncio.to_thread(
        purge_relocated_pack_skills,
        storage_root,
        skill_ids=claimed_skill_ids,
    )


def teardown_plugin_packs(registry: PluginPackRegistry | None) -> None:
    if registry is not None and get_default_plugin_pack_registry() is registry:
        set_default_plugin_pack_registry(None)
        reset_pack_ownership_index()
