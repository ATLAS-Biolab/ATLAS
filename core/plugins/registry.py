"""In-memory cached registry of validated plugin packs (0 disk scans on hot paths)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from core.plugins.mcp_pack_loader import load_official_mcp_packs
from core.plugins.mcp_pack_models import (
    McpSkillPackManifest,
    PluginLoadDiagnostic,
    official_connectors_root,
)
from core.plugins.store import IngestedPluginPack, PluginIngestService, PluginPackStore
from core.providers.plugin_packs import PackOwnershipIndex, set_pack_ownership_index
from core.skills.loader import load_skill_summary
from core.skills.models import SkillSummary


@dataclass(frozen=True)
class LoadedPluginPack:
    """Immutable in-memory snapshot for one installed plugin pack."""

    manifest: McpSkillPackManifest
    digest: str
    root_path: Path
    skill_summaries: tuple[SkillSummary, ...] = ()

    def icon_path(self, *, dark: bool = False) -> Path | None:
        return self.manifest.icon_path(dark=dark)


def _load_skill_summaries(manifest: McpSkillPackManifest) -> tuple[SkillSummary, ...]:
    directory = manifest.skills_dir()
    if directory is None:
        return ()
    return tuple(load_skill_summary(path) for path in sorted(directory.glob("*/SKILL.md")))


class PluginPackRegistry:
    """Memory-cached catalog of loaded plugin packs, backed by ``PluginPackStore``."""

    def __init__(self, *, store: PluginPackStore | None = None) -> None:
        self._store = store
        self._packs: dict[str, LoadedPluginPack] = {}
        self._diagnostics: tuple[PluginLoadDiagnostic, ...] = ()
        self._loaded: bool = False

    @property
    def is_loaded(self) -> bool:
        """True once the registry has explicitly loaded (even if 0 packs are installed)."""
        return self._loaded

    @property
    def store(self) -> PluginPackStore | None:
        return self._store

    @property
    def diagnostics(self) -> tuple[PluginLoadDiagnostic, ...]:
        return self._diagnostics

    def ingest_and_load(
        self,
        seed_dir: Path | str,
        *,
        prune_missing: bool = False,
        publish_ownership: bool = False,
    ) -> tuple[list[LoadedPluginPack], list[PluginLoadDiagnostic]]:
        """Ingest ``seed_dir`` into CAS (when store is set) and refresh memory cache."""
        if self._store is None:
            return self.load_from_dir(seed_dir, publish_ownership=publish_ownership)
        ingest = PluginIngestService(self._store)
        _ingested, ingest_diags = ingest.ingest_from_dir(seed_dir, prune_missing=prune_missing)
        loaded, load_diags = self.reload_from_store(publish_ownership=publish_ownership)
        all_diags = [*ingest_diags, *load_diags]
        self._diagnostics = tuple(all_diags)
        return loaded, all_diags

    def reload_from_store(
        self, *, publish_ownership: bool = False
    ) -> tuple[list[LoadedPluginPack], list[PluginLoadDiagnostic]]:
        if self._store is None:
            return list(self._packs.values()), []
        items, diagnostics = self._store.load_all()
        packs = {item.pack_id: self._wrap_ingested(item) for item in items}
        self._packs = dict(sorted(packs.items()))
        self._diagnostics = tuple(diagnostics)
        self._loaded = True
        if publish_ownership:
            set_pack_ownership_index(self.ownership_index())
        return list(self._packs.values()), diagnostics

    def load_from_dir(
        self,
        root: Path | str | None = None,
        *,
        publish_ownership: bool = False,
    ) -> tuple[list[LoadedPluginPack], list[PluginLoadDiagnostic]]:
        """Direct directory load (primarily for tests without a CAS store)."""
        manifests, diagnostics = load_official_mcp_packs(root or official_connectors_root())
        packs: dict[str, LoadedPluginPack] = {}
        for manifest in manifests:
            packs[manifest.pack_id] = LoadedPluginPack(
                manifest=manifest,
                digest=manifest.digest,
                root_path=manifest.path,
                skill_summaries=_load_skill_summaries(manifest),
            )
        self._packs = dict(sorted(packs.items()))
        self._diagnostics = tuple(diagnostics)
        self._loaded = True
        if publish_ownership:
            set_pack_ownership_index(self.ownership_index())
        return list(self._packs.values()), diagnostics

    def upsert_ingested(
        self, item: IngestedPluginPack, *, publish_ownership: bool = False
    ) -> LoadedPluginPack:
        wrapped = self._wrap_ingested(item)
        self._packs[item.pack_id] = wrapped
        self._packs = dict(sorted(self._packs.items()))
        self._loaded = True
        if publish_ownership:
            set_pack_ownership_index(self.ownership_index())
        return wrapped

    def get(self, pack_id: str) -> LoadedPluginPack | None:
        return self._packs.get(pack_id)

    def list_all(self) -> list[LoadedPluginPack]:
        return list(self._packs.values())

    def manifests(self) -> list[McpSkillPackManifest]:
        return [item.manifest for item in self._packs.values()]

    def pack_ids(self) -> frozenset[str]:
        return frozenset(self._packs)

    def digest_for(self, pack_id: str) -> str:
        item = self._packs.get(pack_id)
        return item.digest if item is not None else ""

    def digests_for(self, pack_ids: list[str] | tuple[str, ...]) -> tuple[tuple[str, str], ...]:
        pairs: list[tuple[str, str]] = []
        for pack_id in pack_ids:
            digest = self.digest_for(pack_id)
            if digest:
                pairs.append((pack_id, digest))
        return tuple(pairs)

    def icon_path(self, pack_id: str, *, dark: bool = False) -> Path | None:
        item = self._packs.get(pack_id)
        return item.icon_path(dark=dark) if item is not None else None

    def skill_summaries(self, pack_id: str) -> tuple[SkillSummary, ...]:
        item = self._packs.get(pack_id)
        return item.skill_summaries if item is not None else ()

    def skill_summaries_for_packs(
        self, pack_ids: list[str] | tuple[str, ...]
    ) -> list[SkillSummary]:
        out: list[SkillSummary] = []
        for pack_id in pack_ids:
            out.extend(self.skill_summaries(pack_id))
        return out

    def ownership_index(self) -> PackOwnershipIndex:
        live: set[str] = set()
        retired: set[str] = set()
        for item in self._packs.values():
            live.update(item.manifest.skill_ids)
            retired.update(item.manifest.retired_skill_ids)
        return PackOwnershipIndex(
            pack_ids=frozenset(self._packs),
            claimed_skill_ids=frozenset(live | retired),
            retired_skill_ids=frozenset(retired),
        )

    @staticmethod
    def _wrap_ingested(item: IngestedPluginPack) -> LoadedPluginPack:
        return LoadedPluginPack(
            manifest=item.manifest,
            digest=item.digest,
            root_path=item.root_path,
            skill_summaries=_load_skill_summaries(item.manifest),
        )


_DEFAULT_REGISTRY: PluginPackRegistry | None = None


def set_default_plugin_pack_registry(registry: PluginPackRegistry | None) -> None:
    global _DEFAULT_REGISTRY
    _DEFAULT_REGISTRY = registry
    if registry is not None:
        set_pack_ownership_index(registry.ownership_index())
    else:
        set_pack_ownership_index(None)


def get_default_plugin_pack_registry() -> PluginPackRegistry | None:
    return _DEFAULT_REGISTRY
