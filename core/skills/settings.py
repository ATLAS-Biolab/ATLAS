"""Canonical skill scope key formatters.

Runtime skill status & per-user enable/disable live exclusively in
``skill_catalog`` and ``user_skill_preferences`` (DB single source of truth).
This module provides pure key helpers used by disk loaders and API payloads:

- ``platform:<skill_id>`` — platform / plugin skills
- ``user:<user_id>:<skill_id>`` — user-layer skills
"""

from __future__ import annotations

from pathlib import Path

from core.skills.paths import (
    platform_disabled_skills_root,
    platform_skills_root,
)
from core.tools.paths import WorkspaceScope, workspace_root


def platform_setting_key(skill_id: str) -> str:
    return f"platform:{skill_id}"


def user_setting_key(user_id: str, skill_id: str) -> str:
    return f"user:{user_id}:{skill_id}"


def setting_key_for_skill_root(
    root: Path,
    skill_id: str,
    *,
    storage_root: str,
    user_id: str | None = None,
) -> str:
    """Map a discovered skill root + id to a scoped setting key."""
    resolved = root.resolve()
    if user_id:
        user_root = workspace_root(storage_root, WorkspaceScope(kind="user", id=user_id))
        user_skills = (user_root / "skills").resolve()
        if resolved == user_skills or user_skills in resolved.parents:
            return user_setting_key(user_id, skill_id)
    for platform_dir in (
        platform_skills_root(storage_root).resolve(),
        platform_disabled_skills_root(storage_root).resolve(),
    ):
        if resolved == platform_dir or platform_dir in resolved.parents:
            return platform_setting_key(skill_id)
    # Plugin and fallback roots → platform key.
    return platform_setting_key(skill_id)
