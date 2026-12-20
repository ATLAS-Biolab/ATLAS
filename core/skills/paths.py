"""Single source of truth for runtime skill storage paths.

Runtime skills live under ``{storage}/skills/``, physically separated from
``{storage}/public/`` (pure read-only public data) so sandbox mounts stay O(1)
with zero runtime scanning and zero internal-file leakage.
"""

from __future__ import annotations

from pathlib import Path

from core.tools.paths import storage_base

# User-facing built-in meta-skill templates.
# Platform internal prompts (e.g. community-reviewer) are code-owned in core/skills/.
SYSTEM_TEMPLATE_SKILL_IDS: frozenset[str] = frozenset({"skill-creator"})


def system_templates_root() -> Path:
    """Built-in system template directory shipped inside ``core/skills/system_templates``."""
    return Path(__file__).resolve().parent / "system_templates"


def skills_root(storage_root: str | Path) -> Path:
    """Base runtime skills directory (``{storage}/skills``)."""
    return storage_base(str(storage_root)) / "skills"


def platform_skills_root(storage_root: str | Path) -> Path:
    """Public platform skills directory (mounted RO as ``/skills/platform``)."""
    return skills_root(storage_root) / "platform"


def platform_disabled_skills_root(storage_root: str | Path) -> Path:
    """Admin-disabled public platform skills (physically isolated outside sandbox)."""
    return skills_root(storage_root) / "platform-disabled"


def internal_skills_root(storage_root: str | Path) -> Path:
    """Legacy retired internal-skills directory (kept for cleanup and sandbox deny-list only)."""
    return skills_root(storage_root) / "internal"


def agent_skills_root(storage_root: str | Path) -> Path:
    """Private agent-only skills directory (runtime storage only; never in main catalog)."""
    return skills_root(storage_root) / "agents"


def community_skills_root(storage_root: str | Path) -> Path:
    """Approved community skills directory (mounted RO as ``/skills/community``)."""
    return skills_root(storage_root) / "community"


def community_quarantine_root(storage_root: str | Path) -> Path:
    """Soft-taken-down community skills (kept for restore, never mounted in sandbox)."""
    return skills_root(storage_root) / "community-quarantine"


def sandbox_empty_dir_root(storage_root: str | Path) -> Path:
    """Guaranteed empty directory used as RO overlay mask inside sandbox containers."""
    return skills_root(storage_root) / ".empty"


def skill_revisions_root(storage_root: str | Path) -> Path:
    """Platform skill revision archives (``<skill_id>/<rev_id>.zip``; never in sandbox)."""
    return skills_root(storage_root) / "revisions"


def user_skill_revisions_root(storage_root: str | Path) -> Path:
    """Personal skill whole-package archives (``<uid>/<skill_id>/<rev_id>.zip``; never mounted)."""
    return skills_root(storage_root) / "user-revisions"


def community_review_queue_root(storage_root: str | Path) -> Path:
    """Immutable pending community review snapshots (never in sandbox)."""
    return skills_root(storage_root) / "review-queue"


def skills_tmp_root(storage_root: str | Path) -> Path:
    """Same-filesystem temporary staging directory for atomic ``os.replace`` writes."""
    return skills_root(storage_root) / ".tmp"


def locate_platform_skill_dir(
    storage_root: str | Path,
    skill_id: str,
    *,
    include_disabled: bool = False,
) -> Path | None:
    """Find a platform skill dir in ``platform/`` (optionally ``platform-disabled/``)."""
    public_dir = platform_skills_root(storage_root) / skill_id
    if (public_dir / "SKILL.md").is_file():
        return public_dir
    if include_disabled:
        disabled_dir = platform_disabled_skills_root(storage_root) / skill_id
        if (disabled_dir / "SKILL.md").is_file():
            return disabled_dir
    return None


def locate_community_skill_dir(
    storage_root: str | Path,
    skill_id: str,
    *,
    include_quarantine: bool = False,
) -> Path | None:
    """Find a community skill dir in ``community/`` (optionally quarantined)."""
    live_dir = community_skills_root(storage_root) / skill_id
    if (live_dir / "SKILL.md").is_file():
        return live_dir
    if include_quarantine:
        quarantined = community_quarantine_root(storage_root) / skill_id
        if (quarantined / "SKILL.md").is_file():
            return quarantined
    return None


def locate_agent_skill_dir(storage_root: str | Path, skill_id: str) -> Path | None:
    """Find a private agent skill dir under ``skills/agents/<skill_id>``."""
    from core.skills.ids import is_valid_skill_id

    if not is_valid_skill_id(skill_id):
        return None
    candidate = agent_skills_root(storage_root) / skill_id
    if candidate.is_symlink() or not (candidate / "SKILL.md").is_file():
        return None
    return candidate


def platform_skill_lock_key(storage_root: str | Path, skill_id: str) -> str:
    """In-process lock key shared across platform, internal, and disabled roots."""
    return f"platform:{skills_root(storage_root)}:{skill_id}"


def community_skill_lock_key(storage_root: str | Path, skill_id: str) -> str:
    """Logical in-process lock key shared across ``community/`` and ``community-quarantine/``."""
    return f"community:{skills_root(storage_root)}:{skill_id}"


def agent_skill_lock_key(storage_root: str | Path, skill_id: str) -> str:
    """In-process lock key for dedicated agent skills under ``skills/agents/``."""
    return f"agent:{skills_root(storage_root)}:{skill_id}"


def is_under_root(path: Path, root: Path) -> bool:
    """Return True if *path* equals or is inside *root*."""
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


__all__ = [
    "SYSTEM_TEMPLATE_SKILL_IDS",
    "agent_skill_lock_key",
    "agent_skills_root",
    "community_quarantine_root",
    "community_review_queue_root",
    "community_skill_lock_key",
    "community_skills_root",
    "internal_skills_root",
    "is_under_root",
    "locate_community_skill_dir",
    "locate_platform_skill_dir",
    "platform_disabled_skills_root",
    "platform_skill_lock_key",
    "platform_skills_root",
    "sandbox_empty_dir_root",
    "skill_revisions_root",
    "skills_root",
    "skills_tmp_root",
    "system_templates_root",
]
