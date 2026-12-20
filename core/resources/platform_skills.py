"""Expose filesystem platform/user skills as synthetic public ResourceBindings.

Composer ``@`` suggest and mention resolution historically only saw skills that were
also registered in ``resources.catalog.yaml``. Runtime platform skills under
``skills/platform/`` are indexed in ``skill_catalog`` and projected as bindings.

Stable ids use the same ``official_resource_id(ref)`` scheme as the YAML catalog
with refs ``atlas-platform/skill:<skill_id>``.
"""

from __future__ import annotations

from collections.abc import Iterable

from core.providers.plugin_packs import get_pack_ownership_index
from core.resources.models import ResourceBinding, ResourceScope, ResourceScopeType
from core.resources.official_catalog import (
    OfficialResourceTemplate,
    official_resource_id,
    official_template_to_binding,
)
from core.skills.loader import load_skill_summary, load_skills
from core.skills.models import SkillMeta
from core.skills.settings import platform_setting_key, user_setting_key
from core.skills.versioning import user_skill_dir
from core.tools.paths import (
    WorkspaceScope,
    user_scope,
    workspace_root,
)

PLATFORM_SKILL_REF_PREFIX = "atlas-platform/skill:"
COMMUNITY_SKILL_REF_PREFIX = "atlas-community/skill:"
USER_SKILL_REF_PREFIX = "atlas-user/"


def platform_skill_ref(skill_id: str) -> str:
    return f"{PLATFORM_SKILL_REF_PREFIX}{skill_id}"


def community_skill_ref(skill_id: str) -> str:
    return f"{COMMUNITY_SKILL_REF_PREFIX}{skill_id}"


def user_skill_ref(user_id: str, skill_id: str) -> str:
    return f"{USER_SKILL_REF_PREFIX}{user_id}/skill:{skill_id}"


def skill_ids_of_binding(binding: ResourceBinding) -> set[str]:
    """Ids a skill binding may be disabled / loaded under.

    Catalog stubs may use distinct ``slug`` and ``config.skill_id`` values.
    Admin disable writes one of those keys; ``@`` must honor both.
    """
    ids: set[str] = set()
    skill_id = str(binding.config.get("skill_id") or "").strip()
    if skill_id:
        ids.add(skill_id)
    slug = str(binding.slug or "").strip()
    if slug:
        ids.add(slug)
    return ids


def skill_id_of_binding(binding: ResourceBinding) -> str:
    return str(binding.config.get("skill_id") or binding.slug or "").strip()


def is_unresolved_skill_binding(
    binding: ResourceBinding, loadable_ids: set[str] | frozenset[str]
) -> bool:
    """True when a skill binding has no SKILL.md the loader can serve."""
    if binding.kind != "skill":
        return False
    candidates = skill_ids_of_binding(binding)
    return not candidates or candidates.isdisjoint(loadable_ids)


def should_hide_skill_binding(
    binding: ResourceBinding,
    disabled_keys: frozenset[str] | set[str] | None,
    *,
    user_id: str | None = None,
    loadable_ids: set[str] | frozenset[str] | None = None,
) -> bool:
    if binding.kind != "skill":
        return False
    if is_disabled_skill_binding(binding, disabled_keys, user_id=user_id):
        return True
    if loadable_ids is None:
        return False
    return is_unresolved_skill_binding(binding, loadable_ids)


def is_disabled_skill_binding(
    binding: ResourceBinding,
    disabled_keys: frozenset[str] | set[str] | None,
    *,
    user_id: str | None = None,
) -> bool:
    """Hide a skill resource when skill_settings has unpublished / paused it.

    Official / public catalog rows use ``platform:<id>``. User-scope bindings
    (installed or forked packs) use ``user:<user_id>:<id>``. Disk loaders
    already honor these keys; YAML catalog rows must be filtered the same way
    or ``@`` suggest re-exposes disabled builders.
    """
    if binding.kind != "skill" or not disabled_keys:
        return False
    candidates = skill_ids_of_binding(binding)
    if not candidates:
        return False
    if binding.scope.type == ResourceScopeType.USER:
        return bool(user_id) and any(
            user_setting_key(user_id, skill_id) in disabled_keys for skill_id in candidates
        )
    return any(platform_setting_key(skill_id) in disabled_keys for skill_id in candidates)


def skill_document_to_template(skill: SkillMeta) -> OfficialResourceTemplate:
    tags = list(skill.tags) if skill.tags else []
    if "skill" not in tags:
        tags.append("skill")
    return OfficialResourceTemplate(
        ref=platform_skill_ref(skill.skill_id),
        kind="skill",
        name=skill.name,
        slug=skill.skill_id,
        version=skill.version,
        description=skill.description,
        config={
            "skill_id": skill.skill_id,
            "body_mode": "full",
            "description": skill.description,
        },
        capabilities=["skill.get", "skill.search"],
        tags=tags,
        category="skill",
    )


def skill_document_to_binding(skill: SkillMeta) -> ResourceBinding:
    return official_template_to_binding(skill_document_to_template(skill))


def _layer_skill_binding(
    skill: SkillMeta, *, ref: str, scope: ResourceScope, layer_config: dict[str, str]
) -> ResourceBinding:
    template = OfficialResourceTemplate(
        ref=ref,
        kind="skill",
        name=skill.name,
        slug=skill.skill_id,
        version=skill.version,
        description=skill.description,
        config={
            "skill_id": skill.skill_id,
            "body_mode": "full",
            "description": skill.description,
            **layer_config,
        },
        capabilities=["skill.get", "skill.search"],
        tags=list(skill.tags) if skill.tags else [],
        category="skill",
    )
    binding = official_template_to_binding(template)
    return binding.model_copy(update={"scope": scope, "origin": "local"})


def skill_document_to_user_binding(skill: SkillMeta, user_id: str) -> ResourceBinding:
    return _layer_skill_binding(
        skill,
        ref=user_skill_ref(user_id, skill.skill_id),
        scope=ResourceScope(type=ResourceScopeType.USER, user_id=user_id),
        layer_config={"layer": "user"},
    )


def skill_document_to_community_binding(skill: SkillMeta) -> ResourceBinding:
    return _layer_skill_binding(
        skill,
        ref=community_skill_ref(skill.skill_id),
        scope=ResourceScope(type=ResourceScopeType.PUBLIC),
        layer_config={"layer": "community"},
    )


def bindings_from_skill_summaries(
    skills: Iterable[SkillMeta],
    *,
    user_id: str | None = None,
    project_id: str | None = None,
) -> list[ResourceBinding]:
    """Project DB-backed ``SkillSummary`` rows into Composer ``@`` bindings (0 disk scan)."""
    del project_id
    bindings: list[ResourceBinding] = []
    for skill in skills:
        layer = str(getattr(skill, "layer", "") or "platform")
        if layer == "user" and user_id:
            bindings.append(skill_document_to_user_binding(skill, user_id))
        elif layer == "community":
            bindings.append(skill_document_to_community_binding(skill))
        elif layer == "platform":
            bindings.append(skill_document_to_binding(skill))
    return bindings


def list_user_layer_skill_bindings(
    storage_root: str,
    user_id: str,
    *,
    disabled_keys: frozenset[str] | set[str] | None = None,
) -> list[ResourceBinding]:
    """Current user-layer packs only (same membership as the portal user map).

    Scans ``users/<uid>/skills/<id>/SKILL.md`` — not ``versions/``, not merged
    platform overlays. Paused keys ``user:<uid>:<id>`` are omitted so ``@``
    matches conversation visibility, not the portal's re-enable list.
    """
    disabled = frozenset(disabled_keys or ())
    skills_root = workspace_root(storage_root, user_scope(user_id)) / "skills"
    if not skills_root.is_dir():
        return []
    bindings: list[ResourceBinding] = []
    owned = get_pack_ownership_index().claimed_skill_ids
    for path in sorted(skills_root.glob("*/SKILL.md")):
        skill = load_skill_summary(path)
        if skill.skill_id in owned or path.parent.name in owned:
            continue
        current_root = user_skill_dir(storage_root, user_id, skill.skill_id).resolve()
        if path.parent.resolve() != current_root:
            continue
        if user_setting_key(user_id, skill.skill_id) in disabled:
            continue
        bindings.append(skill_document_to_user_binding(skill, user_id))
    return bindings


def _covered_skill_ids(bindings: Iterable[ResourceBinding]) -> set[str]:
    covered: set[str] = set()
    for binding in bindings:
        if binding.kind != "skill":
            continue
        skill_id = str(binding.config.get("skill_id") or "").strip()
        if skill_id:
            covered.add(skill_id)
        if binding.slug:
            covered.add(binding.slug)
    return covered


def list_loadable_skill_bindings(
    storage_root: str,
    *,
    user_id: str | None = None,
    disabled_keys: frozenset[str] | set[str] | None = None,
    exclude_skill_ids: Iterable[str] | None = None,
) -> list[ResourceBinding]:
    """Return bindings for skills visible via ``load_skills``, minus duplicates."""
    excluded = set(exclude_skill_ids or ())
    skills = load_skills(
        storage_root,
        user_id=user_id,
        disabled_keys=frozenset(disabled_keys or ()),
    )
    bindings: list[ResourceBinding] = []
    for skill in skills:
        if skill.skill_id in excluded:
            continue
        bindings.append(skill_document_to_binding(skill))
        excluded.add(skill.skill_id)
    return bindings


def merge_skill_bindings(
    existing: list[ResourceBinding],
    storage_root: str,
    *,
    user_id: str | None = None,
    disabled_keys: frozenset[str] | set[str] | None = None,
) -> list[ResourceBinding]:
    """Append loadable skills not already represented (by ``config.skill_id`` / slug)."""
    covered = _covered_skill_ids(existing)
    extra = list_loadable_skill_bindings(
        storage_root,
        user_id=None,
        disabled_keys=disabled_keys,
        exclude_skill_ids=covered,
    )
    return [*existing, *extra]


def get_loadable_skill_binding_by_resource_id(
    resource_id: str,
    storage_root: str,
    *,
    user_id: str | None = None,
    disabled_keys: frozenset[str] | set[str] | None = None,
    workspace_scope: WorkspaceScope | None = None,
) -> ResourceBinding | None:
    from core.skills.loader import discover_skill_roots
    from core.skills.settings import setting_key_for_skill_root

    disabled = frozenset(disabled_keys or ())
    owned = get_pack_ownership_index().claimed_skill_ids
    if user_id:
        for binding in list_user_layer_skill_bindings(
            storage_root, user_id, disabled_keys=disabled
        ):
            if binding.id == resource_id:
                return binding
    del workspace_scope
    for root in discover_skill_roots(storage_root, user_id=None):
        if not root.is_dir():
            continue
        for path in sorted(root.glob("*/SKILL.md")):
            skill_id = path.parent.name
            if skill_id in owned:
                continue
            if official_resource_id(platform_skill_ref(skill_id)) != resource_id:
                continue
            if disabled:
                key = setting_key_for_skill_root(
                    root, skill_id, storage_root=storage_root, user_id=None
                )
                if key in disabled:
                    return None
            skill = load_skill_summary(path)
            if skill.visibility != "public":
                return None
            return skill_document_to_binding(skill)
    return None


def get_loadable_skill_binding_by_slug(
    slug: str,
    storage_root: str,
    *,
    user_id: str | None = None,
    disabled_keys: frozenset[str] | set[str] | None = None,
    workspace_scope: WorkspaceScope | None = None,
) -> ResourceBinding | None:
    needle = slug.strip()
    if not needle:
        return None
    if user_id:
        for binding in list_user_layer_skill_bindings(
            storage_root, user_id, disabled_keys=disabled_keys
        ):
            if binding.slug == needle:
                return binding
    del workspace_scope
    skills = load_skills(
        storage_root,
        user_id=None,
        disabled_keys=frozenset(disabled_keys or ()),
    )
    for skill in skills:
        if skill.skill_id == needle:
            return skill_document_to_binding(skill)
    return None
