"""Shared plugin pack ownership contracts (zero dependency on core.plugins/resources/skills)."""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from core.paths import project_root


@dataclass(frozen=True)
class PackOwnershipIndex:
    """Immutable snapshot of plugin pack ids and their claimed/retired skill ids."""

    pack_ids: frozenset[str] = frozenset()
    claimed_skill_ids: frozenset[str] = frozenset()
    retired_skill_ids: frozenset[str] = frozenset()


_ACTIVE_INDEX: PackOwnershipIndex | None = None


def default_plugin_seed_root() -> Path:
    return project_root() / "plugins" / "official-connectors"


def set_pack_ownership_index(index: PackOwnershipIndex) -> None:
    """Publish the active in-memory pack ownership index from ``PluginPackRegistry``."""
    global _ACTIVE_INDEX
    _ACTIVE_INDEX = index


def reset_pack_ownership_index() -> None:
    """Clear any active ownership index and fallback cache (primarily for tests)."""
    global _ACTIVE_INDEX
    _ACTIVE_INDEX = None
    _scan_seed_ownership_cached.cache_clear()


def scan_pack_ownership_dir(root: Path | str) -> PackOwnershipIndex:
    """Lightweight stdlib scan of ``<root>/*/plugin.json`` for pack/skill ownership."""
    base = Path(root)
    if not base.is_dir():
        return PackOwnershipIndex()
    pack_ids: set[str] = set()
    live: set[str] = set()
    retired: set[str] = set()
    for plugin_json in sorted(base.glob("*/plugin.json")):
        try:
            data = json.loads(plugin_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        pack_id = str(data.get("id") or "").strip()
        if not pack_id or plugin_json.parent.name != pack_id:
            continue
        pack_ids.add(pack_id)
        skills_rel = str(data.get("skills") or "").strip()
        if skills_rel.startswith("./") and ".." not in Path(skills_rel).parts:
            skills_dir = (plugin_json.parent / skills_rel).resolve()
            if skills_dir.is_dir() and skills_dir.is_relative_to(plugin_json.parent.resolve()):
                for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
                    live.add(skill_md.parent.name)
        raw_retired = data.get("retired_skill_ids") or []
        if isinstance(raw_retired, list):
            for item in raw_retired:
                sid = str(item or "").strip()
                if sid:
                    retired.add(sid)
    return PackOwnershipIndex(
        pack_ids=frozenset(pack_ids),
        claimed_skill_ids=frozenset(live | retired),
        retired_skill_ids=frozenset(retired),
    )


@lru_cache(maxsize=4)
def _scan_seed_ownership_cached(root_str: str) -> PackOwnershipIndex:
    return scan_pack_ownership_dir(Path(root_str))


def get_pack_ownership_index(root: Path | str | None = None) -> PackOwnershipIndex:
    """Return the active ownership index (0 disk scans after registry startup)."""
    if root is not None:
        return scan_pack_ownership_dir(root)
    if _ACTIVE_INDEX is not None:
        return _ACTIVE_INDEX
    return _scan_seed_ownership_cached(str(default_plugin_seed_root().resolve()))


def resolved_extra_roots(extra_roots: Collection[Path | str] | None) -> frozenset[Path]:
    return frozenset(Path(item).resolve() for item in extra_roots or ())


def allow_pack_skill_from_root(
    skill_id: str,
    root: Path | str,
    extra_roots: Collection[Path | str] | None = None,
    *,
    owned: Collection[str] | None = None,
    retired: Collection[str] | None = None,
) -> bool:
    """Pack-owned ids are visible only from an explicitly allowed extra root.

    Leftover copies under ``public/skills`` or a user layer must not leak into
    Composer ``@`` or ``skill_get`` when the user has not opted in. Retired ids
    stay hidden even when ``extra_roots`` is non-empty.
    """
    if owned is None or retired is None:
        index = get_pack_ownership_index()
        owned = index.claimed_skill_ids if owned is None else owned
        retired = index.retired_skill_ids if retired is None else retired
    if skill_id not in owned:
        return True
    if skill_id in retired:
        return False
    return Path(root).resolve() in resolved_extra_roots(extra_roots)
