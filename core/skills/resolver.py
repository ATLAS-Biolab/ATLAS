"""Internal skill_id / external readable name resolution engine.

Precedence when multiple enabled layers share the same readable ``name``:
``user (personal) > platform > plugin > community``.
Exact ``skill_id`` always takes priority over ``name`` matching.
Same-layer collisions (only possible in ``community``) return ``ambiguous`` with
the candidate list so the caller / LLM can retry with an exact ``skill_id``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from core.skills.models import SkillMeta

LAYER_PRIORITY: dict[str, int] = {
    "agent": -1,
    "user": 0,
    "personal": 0,
    "platform": 1,
    "plugin": 2,
    "community": 3,
}

LAYER_DISPLAY_LABEL: dict[str, str] = {
    "agent": "agent",
    "user": "personal",
    "personal": "personal",
    "platform": "platform",
    "plugin": "plugin",
    "community": "community",
}


@dataclass(frozen=True)
class SkillResolution:
    status: Literal["found", "not_found", "ambiguous"]
    skill: SkillMeta | None = None
    candidates: tuple[SkillMeta, ...] = ()


def layer_priority(layer: str | None) -> int:
    return LAYER_PRIORITY.get(str(layer or "").strip().lower(), 99)


def layer_display_label(layer: str | None) -> str:
    return LAYER_DISPLAY_LABEL.get(str(layer or "").strip().lower(), "")


def ambiguous_skill_names(skills: Sequence[SkillMeta]) -> set[str]:
    """Return normalized lowercase names shared by 2+ skills in *skills*."""
    counts = Counter(
        (skill.name or "").strip().lower() for skill in skills if (skill.name or "").strip()
    )
    return {name for name, count in counts.items() if count > 1}


def resolve_skill_reference(
    identifier: str,
    skills: Sequence[SkillMeta],
) -> SkillResolution:
    """Resolve an Agent/user reference by exact ``skill_id`` or readable ``name``."""
    needle = str(identifier or "").strip()
    if not needle:
        return SkillResolution(status="not_found")

    # 1. Exact skill_id match (highest-priority layer wins if legacy ids collide).
    id_matches = [skill for skill in skills if skill.skill_id == needle]
    if id_matches:
        id_matches.sort(key=lambda s: (layer_priority(getattr(s, "layer", "")), s.skill_id))
        return SkillResolution(status="found", skill=id_matches[0], candidates=(id_matches[0],))

    # 2. Readable name match (exact case first, then case-insensitive).
    exact_name = [skill for skill in skills if (skill.name or "").strip() == needle]
    matches = exact_name or [
        skill for skill in skills if (skill.name or "").strip().lower() == needle.lower()
    ]
    if not matches:
        return SkillResolution(status="not_found")

    best_rank = min(layer_priority(getattr(skill, "layer", "")) for skill in matches)
    winning = [
        skill for skill in matches if layer_priority(getattr(skill, "layer", "")) == best_rank
    ]
    if len(winning) == 1:
        return SkillResolution(status="found", skill=winning[0], candidates=(winning[0],))

    ordered = tuple(sorted(winning, key=lambda s: (s.skill_id, getattr(s, "author", ""))))
    return SkillResolution(status="ambiguous", skill=None, candidates=ordered)


def _policy_allows_skill(policy: Any, skill_id: str) -> bool:
    if hasattr(policy, "is_skill_allowed"):
        return bool(policy.is_skill_allowed(skill_id))
    return str(policy.evaluate("skill", skill_id)) != "deny"


def resolve_active_skill_pool(ports: dict[str, Any] | None) -> Sequence[SkillMeta] | None:
    """Return the preloaded skill pool for the active agent run, or ``None`` if unset.

    ``active_skill_summaries`` carries a subagent's scoped explicit/none pool without
    clobbering the parent user's ``user_skill_summaries``.
    """
    if not ports:
        return None
    active = ports.get("active_skill_summaries")
    if active is not None:
        return active
    return ports.get("user_skill_summaries")


def resolve_skill_for_policy(
    identifier: str,
    skills: Sequence[SkillMeta],
    policy: Any,
) -> tuple[SkillResolution, str | None]:
    """Resolve *identifier* under *policy* without shadowing or existence leaks.

    Returns ``(resolution, denied_target)`` where ``denied_target`` is non-None
    when policy denies the call. Allowed skills are searched first so unbound
    higher-priority layers cannot shadow an authorized skill sharing the same
    readable ``name``, and unbound same-name skills cannot leak via ambiguity.
    """
    needle = str(identifier or "").strip()
    if policy is None:
        return resolve_skill_reference(needle, skills), None
    if getattr(policy, "skills_mode", None) == "none":
        return SkillResolution(status="not_found"), needle

    allowed_pool = [skill for skill in skills if _policy_allows_skill(policy, skill.skill_id)]
    resolution = resolve_skill_reference(needle, allowed_pool)
    if resolution.status != "not_found":
        return resolution, None

    # In explicit mode (or when a deny rule matches the raw needle), refuse without
    # probing the full pool so existing-unbound and nonexistent targets stay identical.
    if needle and not _policy_allows_skill(policy, needle):
        return SkillResolution(status="not_found"), needle

    # Catalog mode: no allowed skill matched above, so any hit in the full pool is
    # guaranteed to be denied by skill_id.
    full_resolution = resolve_skill_reference(needle, skills)
    if full_resolution.status == "found" and full_resolution.skill is not None:
        return SkillResolution(status="not_found"), full_resolution.skill.skill_id
    if full_resolution.status == "ambiguous" and full_resolution.candidates:
        return SkillResolution(status="not_found"), full_resolution.candidates[0].skill_id
    return SkillResolution(status="not_found"), None
