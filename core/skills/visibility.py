"""DB-backed effective skill visibility per user (zero disk scan on hot paths).

Implements skill visibility rules:
- ``user`` (personal): default ON; hidden if ``user_skill_preferences.enabled = 0``.
- ``platform``: default ON when ``status='active'`` and ``visibility='public'``;
  user can hide via ``user_skill_preferences.enabled = 0``; admin ``disabled``/``deleted``
  always wins.
- ``plugin``: only opted-in official MCP plugin pack skills.
- ``community``: default OFF; visible only when ``status='published'`` AND
  ``user_skill_preferences.enabled = 1``; admin ``taken_down`` or author ``unpublished``
  always hides it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from dataclasses import replace
from pathlib import Path
from typing import Any

from core.providers.plugin_packs import get_pack_ownership_index
from core.skills.catalog_repo import (
    SkillCatalogRepository,
    UserSkillPreferenceRepository,
    record_to_skill_summary,
)
from core.skills.loader import load_skill_summary
from core.skills.models import SkillSummary, SkillVisibilityScope
from core.skills.settings import (
    platform_setting_key,
    user_setting_key,
)
from core.tools.paths import WorkspaceScope


def _scan_plugin_skills_sync(
    extra_roots: Collection[Path | str],
    disabled_keys: frozenset[str],
) -> list[SkillSummary]:
    plugin_skills: list[SkillSummary] = []
    for raw in extra_roots:
        root = Path(raw)
        if not root.is_dir():
            continue
        for skill_md in sorted(root.glob("*/SKILL.md")):
            summary = load_skill_summary(skill_md)
            if summary.visibility != "public":
                continue
            if platform_setting_key(summary.skill_id) in disabled_keys:
                continue
            plugin_skills.append(replace(summary, layer="plugin"))
    return plugin_skills


async def resolve_user_visible_skills_with_scope(
    storage_root: str,
    *,
    catalog_repo: SkillCatalogRepository,
    prefs_repo: UserSkillPreferenceRepository | None = None,
    community_repo: Any | None = None,
    disabled_keys: Collection[str] | None = None,
    user_id: str | None = None,
    scope: WorkspaceScope | None = None,
    extra_roots: Collection[Path | str] = (),
    preloaded_plugin_skills: Collection[SkillSummary] | None = None,
) -> tuple[list[SkillSummary], SkillVisibilityScope]:
    """Return ``(visible_skills, visibility_scope)`` for one user+scope in precedence order.

    Precedence: ``user > platform > plugin > community``.
    Platform, personal, and community layers read exclusively from DB (0 NFS scan).
    When ``preloaded_plugin_skills`` is supplied (from ``PluginPackRegistry``),
    plugin pack skills also avoid per-turn disk scans.
    """
    disabled = frozenset(disabled_keys or ())
    prefs: dict[tuple[str, str], bool] = {}
    if user_id and prefs_repo is not None:
        prefs = await prefs_repo.list_all_for_user(user_id)

    pack_owned = get_pack_ownership_index().claimed_skill_ids
    seen_ids: set[str] = set()
    ordered: list[SkillSummary] = []
    enabled_user_ids: set[str] = set()
    disabled_user_ids: set[str] = set()
    visible_platform_ids: set[str] = set()
    disabled_platform_ids: set[str] = set()
    enabled_community_ids: set[str] = set()

    # 1. User (personal) skills — default ON
    if user_id:
        user_rows = await catalog_repo.list_by_layer(
            "user",
            owner_user_id=user_id,
            include_deleted=False,
        )
        for row in user_rows:
            if row.skill_id in pack_owned:
                continue
            if row.status != "active":
                disabled_user_ids.add(row.skill_id)
                continue
            if (
                user_setting_key(user_id, row.skill_id) in disabled
                or prefs.get(("user", row.skill_id), True) is False
            ):
                disabled_user_ids.add(row.skill_id)
                continue
            enabled_user_ids.add(row.skill_id)
            seen_ids.add(row.skill_id)
            ordered.append(record_to_skill_summary(row, storage_root))
        for (layer, sid), enabled in prefs.items():
            if layer == "user" and enabled is False and sid not in enabled_user_ids:
                disabled_user_ids.add(sid)

    # 2. Opted-in Plugin pack skills (project /shared/skills is plain files, not a skill layer)
    del scope
    plugin_skills: list[SkillSummary] = []
    if preloaded_plugin_skills is not None:
        plugin_skills = [
            replace(skill, layer="plugin")
            for skill in preloaded_plugin_skills
            if skill.visibility == "public" and platform_setting_key(skill.skill_id) not in disabled
        ]
    elif extra_roots:
        plugin_skills = await asyncio.to_thread(_scan_plugin_skills_sync, extra_roots, disabled)

    # 3. Platform skills — default ON, user-disableable, admin override highest
    platform_rows = await catalog_repo.list_by_layer(
        "platform",
        include_deleted=False,
    )
    for row in platform_rows:
        if row.visibility != "public" or row.skill_id in pack_owned:
            continue
        if (
            row.status != "active"
            or platform_setting_key(row.skill_id) in disabled
            or (user_id and prefs.get(("platform", row.skill_id), True) is False)
        ):
            disabled_platform_ids.add(row.skill_id)
            continue
        visible_platform_ids.add(row.skill_id)
        if row.skill_id not in seen_ids:
            seen_ids.add(row.skill_id)
            ordered.append(record_to_skill_summary(row, storage_root))
    for (layer, sid), enabled in prefs.items():
        if layer == "platform" and enabled is False and sid not in visible_platform_ids:
            disabled_platform_ids.add(sid)
    for key in disabled:
        if key.startswith("platform:"):
            sid = key.removeprefix("platform:")
            if sid and sid not in visible_platform_ids:
                disabled_platform_ids.add(sid)

    # 4. Opted-in official plugin pack skills
    for skill in plugin_skills:
        if skill.skill_id not in seen_ids:
            seen_ids.add(skill.skill_id)
            ordered.append(skill)

    # 5. Directly-enabled community skills — default OFF, opt-in via layer='community'
    if user_id:
        enabled_comm_ids = sorted(
            sid for (layer, sid), enabled in prefs.items() if layer == "community" and enabled
        )
        if enabled_comm_ids:
            if hasattr(catalog_repo, "list_by_ids"):
                comm_map = await catalog_repo.list_by_ids(
                    "community",
                    enabled_comm_ids,
                    include_deleted=False,
                )
                comm_rows = [comm_map[sid] for sid in enabled_comm_ids if sid in comm_map]
            else:
                comm_rows = await catalog_repo.list_by_layer(
                    "community",
                    include_deleted=False,
                )
            author_map: dict[str, str] = {}
            if community_repo is not None:
                if hasattr(community_repo, "list_by_ids"):
                    listings_map = await community_repo.list_by_ids(enabled_comm_ids)
                    author_map = {
                        sid: listing.publisher_username for sid, listing in listings_map.items()
                    }
                else:
                    for listing in await community_repo.list_all():
                        author_map[listing.skill_id] = listing.publisher_username
            enabled_set = set(enabled_comm_ids)
            for row in comm_rows:
                if row.status != "published" or row.skill_id not in enabled_set:
                    continue
                enabled_community_ids.add(row.skill_id)
                if row.skill_id in seen_ids:
                    continue
                seen_ids.add(row.skill_id)
                ordered.append(
                    record_to_skill_summary(
                        row,
                        storage_root,
                        author=author_map.get(row.skill_id, ""),
                    )
                )

    visibility_scope = SkillVisibilityScope(
        enabled_user_ids=frozenset(enabled_user_ids),
        disabled_user_ids=frozenset(disabled_user_ids),
        visible_platform_ids=frozenset(visible_platform_ids),
        disabled_platform_ids=frozenset(disabled_platform_ids),
        enabled_community_ids=frozenset(enabled_community_ids),
    )
    return ordered, visibility_scope


async def resolve_user_visible_skills(
    storage_root: str,
    *,
    catalog_repo: SkillCatalogRepository,
    prefs_repo: UserSkillPreferenceRepository | None = None,
    community_repo: Any | None = None,
    disabled_keys: Collection[str] | None = None,
    user_id: str | None = None,
    scope: WorkspaceScope | None = None,
    extra_roots: Collection[Path | str] = (),
) -> list[SkillSummary]:
    """Return active ``SkillSummary`` list for one user+scope in precedence order."""
    ordered, _scope = await resolve_user_visible_skills_with_scope(
        storage_root,
        catalog_repo=catalog_repo,
        prefs_repo=prefs_repo,
        community_repo=community_repo,
        disabled_keys=disabled_keys,
        user_id=user_id,
        scope=scope,
        extra_roots=extra_roots,
    )
    return ordered
