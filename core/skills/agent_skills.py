"""Dedicated runtime-only agent skills under ``{storage}/skills/agents/``.

Agent skills are private to Admin-configured platform subagents (``scope="public"``,
non-primary) and are NEVER synced into the public skill marketplace, main-agent L1
catalog, ``skill_search``, Composer ``@``, or personal user preferences. They run
through the exact same L1 → ``skill_get`` → ``/skills/agents/<id>`` progressive
disclosure pipeline as public skills, reusing the shared package install/pack
primitives in ``core.skills.install`` and ``core.skills.sync``.
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from core.skills.ids import assert_valid_skill_id, generate_skill_id, is_valid_skill_id
from core.skills.install import (
    SkillInstallError,
    SkillNameConflictError,
    extract_skill_frontmatter_identity,
    normalize_skill_companions,
    stage_and_replace_skill_package,
    validate_skill_or_raise,
)
from core.skills.loader import load_skill_file, load_skill_summary
from core.skills.models import SkillDocument, SkillSummary
from core.skills.package_digest import iter_package_files
from core.skills.package_write import skill_write_lock
from core.skills.paths import (
    agent_skill_lock_key,
    agent_skills_root,
    locate_agent_skill_dir,
    skills_tmp_root,
)
from core.skills.sync import pack_skill_dir_zip
from core.skills.versioning import set_frontmatter_fields


@dataclass(frozen=True)
class AgentSkillInstallResult:
    skill: SkillDocument
    created: bool
    companion_count: int


def _load_agent_summary(skill_dir: Path, folder_id: str) -> SkillSummary | None:
    """Load one validated agent-layer ``SkillSummary`` or return ``None`` if invalid/hidden."""
    skill_md = skill_dir / "SKILL.md"
    if skill_dir.is_symlink() or not is_valid_skill_id(folder_id) or not skill_md.is_file():
        return None
    try:
        summary = load_skill_summary(skill_md)
    except Exception:  # noqa: BLE001 — skip corrupted directory without breaking list
        return None
    if summary.visibility != "public":
        return None
    return replace(summary, skill_id=folder_id, layer="agent")


def list_agent_skills(storage_root: str | Path) -> list[SkillSummary]:
    """List all valid agent-only skills under ``{storage}/skills/agents/``."""
    root = agent_skills_root(storage_root)
    if not root.is_dir():
        return []
    items: list[SkillSummary] = []
    for skill_md in sorted(root.glob("*/SKILL.md")):
        summary = _load_agent_summary(skill_md.parent, skill_md.parent.name)
        if summary is not None:
            items.append(summary)
    items.sort(key=lambda s: ((s.name or s.skill_id).strip().casefold(), s.skill_id))
    return items


def load_agent_skills_by_ids(
    storage_root: str | Path,
    skill_ids: Sequence[str],
) -> dict[str, SkillSummary]:
    """Direct O(k) lookup of dedicated agent skills by exact ``skill_id`` (zero dir scan)."""
    out: dict[str, SkillSummary] = {}
    root = agent_skills_root(storage_root)
    for raw in skill_ids:
        sid = str(raw or "").strip()
        if not sid or sid in out:
            continue
        summary = _load_agent_summary(root / sid, sid)
        if summary is not None:
            out[sid] = summary
    return out


def list_agent_skill_companions(storage_root: str | Path, skill_id: str) -> list[str]:
    """Return sorted relative companion paths for one agent skill (excluding SKILL.md)."""
    skill_dir = locate_agent_skill_dir(storage_root, skill_id)
    if skill_dir is None:
        return []
    return [rel for rel, _path in iter_package_files(skill_dir) if rel != "SKILL.md"]


def _resolve_agent_install_target(
    storage_root: str | Path,
    *,
    raw_id: str | None,
    readable_name: str,
    explicit_skill_id: str | None,
    overwrite: bool,
) -> tuple[str, bool, bool]:
    """Determine ``(skill_id, created, effective_overwrite)`` enforcing unique names."""
    existing_list = list_agent_skills(storage_root)
    by_id = {s.skill_id: s for s in existing_list}
    by_name = {
        (s.name or "").strip().casefold(): s for s in existing_list if (s.name or "").strip()
    }
    name_key = readable_name.casefold()

    if explicit_skill_id is not None:
        skill_id = assert_valid_skill_id(explicit_skill_id)
        if skill_id not in by_id:
            raise SkillInstallError(f"专属技能不存在：{skill_id}")
        conflict = by_name.get(name_key)
        if conflict is not None and conflict.skill_id != skill_id:
            raise SkillNameConflictError(
                f"专属技能池中已存在同名技能「{readable_name}」（{conflict.skill_id}）"
            )
        return skill_id, False, True

    # Prefer matching an existing frontmatter id on overwrite, then fall back to readable name.
    id_hit = by_id.get(raw_id) if raw_id and is_valid_skill_id(raw_id) else None
    name_hit = by_name.get(name_key)
    if id_hit is not None:
        if not overwrite:
            raise SkillNameConflictError(
                f"专属技能池中已存在技能「{id_hit.name}」（{id_hit.skill_id}，勾选覆盖可原地更新）"
            )
        if name_hit is not None and name_hit.skill_id != id_hit.skill_id:
            raise SkillNameConflictError(
                f"专属技能池中已存在同名技能「{readable_name}」（{name_hit.skill_id}）"
            )
        return id_hit.skill_id, False, True

    if name_hit is not None:
        if not overwrite:
            raise SkillNameConflictError(
                f"专属技能池中已存在同名技能「{readable_name}」（勾选覆盖可原地更新）"
            )
        return name_hit.skill_id, False, True

    skill_id = generate_skill_id()
    root = agent_skills_root(storage_root)
    while skill_id in by_id or (root / skill_id).exists():
        skill_id = generate_skill_id()
    return skill_id, True, False


def install_agent_skill_package(
    storage_root: str | Path,
    content: str,
    *,
    companions: Sequence[tuple[str, bytes]] = (),
    explicit_skill_id: str | None = None,
    overwrite: bool = False,
) -> AgentSkillInstallResult:
    """Install or atomically overwrite one agent-only skill package on runtime storage."""
    raw_id, readable_name = extract_skill_frontmatter_identity(content)
    if not readable_name:
        raise SkillInstallError("SKILL.md frontmatter 缺少 name 字段")

    skill_id, created, effective_overwrite = _resolve_agent_install_target(
        storage_root,
        raw_id=raw_id,
        readable_name=readable_name,
        explicit_skill_id=explicit_skill_id,
        overwrite=overwrite,
    )
    normalized = set_frontmatter_fields(content, {"id": skill_id})
    target_root = agent_skills_root(storage_root)
    target_dir = target_root / skill_id
    validate_skill_or_raise(normalized, target_dir / "SKILL.md", require_description=True)
    normalized_companions = normalize_skill_companions(normalized, companions)

    target_root.mkdir(parents=True, exist_ok=True)
    stage_and_replace_skill_package(
        skill_id=skill_id,
        normalized_skill_md=normalized,
        companions=normalized_companions,
        target_dir=target_dir,
        staging_parent=skills_tmp_root(storage_root),
        overwrite=effective_overwrite,
        lock_key=agent_skill_lock_key(storage_root, skill_id),
    )
    loaded = load_skill_file(target_dir / "SKILL.md")
    return AgentSkillInstallResult(
        skill=replace(loaded, skill_id=skill_id, layer="agent"),
        created=created,
        companion_count=len(normalized_companions),
    )


def pack_agent_skill_zip(storage_root: str | Path, skill_id: str) -> tuple[bytes, str, str]:
    """Export an agent-only skill package as a versioned zip archive."""
    skill_dir = locate_agent_skill_dir(storage_root, skill_id)
    if skill_dir is None:
        raise FileNotFoundError(f"agent skill not found: {skill_id}")
    return pack_skill_dir_zip(skill_dir, skill_id)


def remove_agent_skill_package(storage_root: str | Path, skill_id: str) -> bool:
    """Delete one agent-only skill directory from runtime storage."""
    assert_valid_skill_id(skill_id)
    with skill_write_lock(agent_skill_lock_key(storage_root, skill_id)):
        target = locate_agent_skill_dir(storage_root, skill_id)
        if target is None:
            return False
        shutil.rmtree(target)
        return True
