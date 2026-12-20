"""Platform skill runtime packaging, versioning, and system-template initialization.

Runtime SSOT is ``{skills_root}/platform/`` (default ``{storage}/skills/``).
Business platform skills are managed strictly on runtime storage via Admin upload /
CR approve / bundle import. Only user-facing meta-skill templates in
``core/skills/system_templates/`` are initialized once on an empty disk (and can be
explicitly reset per template). Internal platform prompts such as community review
are code-owned in ``core/skills/``.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import zipfile
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from core.skills.ids import is_valid_skill_id
from core.skills.loader import load_skill_file, parse_skill_document
from core.skills.models import DEFAULT_SKILL_VERSION
from core.skills.package_write import (
    SkillPackageWriteError,
    atomic_replace_skill_package,
    load_revision_skill_document,
    skill_write_lock,
)
from core.skills.paths import (
    locate_platform_skill_dir,
    platform_disabled_skills_root,
    platform_skill_lock_key,
    platform_skills_root,
    skill_revisions_root,
    skills_tmp_root,
    system_templates_root,
)
from core.skills.versioning import (
    SkillVersionError,
    bump_version,
    parse_semver,
)

logger = logging.getLogger(__name__)

_SKIP_DIR_NAMES = frozenset({"versions", "__pycache__", ".git", ".memory"})
_SKIP_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db"})


class SkillSyncError(Exception):
    """Platform package packaging or system-template operation failure."""


class SkillPackageNotFoundError(SkillSyncError):
    """Runtime platform skill or system template does not exist."""


def is_skill_dir(path: Path) -> bool:
    return path.is_dir() and (path / "SKILL.md").is_file()


def iter_skill_files(root: Path) -> list[Path]:
    """Files that belong in a platform pack (skip snapshots / junk)."""
    if not root.is_dir():
        return []
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in _SKIP_DIR_NAMES for part in rel_parts[:-1]):
            continue
        if path.name in _SKIP_FILE_NAMES:
            continue
        files.append(path)
    return files


def valid_semver_core(raw: str | None) -> str | None:
    core = str(raw or "").strip().split("+", 1)[0].split("-", 1)[0]
    try:
        major, minor, patch = parse_semver(core)
    except SkillVersionError:
        return None
    return f"{major}.{minor}.{patch}"


def skill_md_version(skill_md: Path) -> str | None:
    if not skill_md.is_file():
        return None
    try:
        return valid_semver_core(load_skill_file(skill_md).version)
    except Exception:
        return None


def version_from_skill_text(text: str) -> str | None:
    try:
        doc = parse_skill_document(text, path=Path("SKILL.md"))
    except Exception:
        return None
    return valid_semver_core(doc.version)


def resolve_platform_publish_version(uploaded: str | None, current: str | None) -> str:
    """``max(content version, bump_minor(storage))``; invalid content → bump only."""
    current_core = valid_semver_core(current) or DEFAULT_SKILL_VERSION
    bumped = bump_version(current_core, "minor")
    uploaded_core = valid_semver_core(uploaded)
    if uploaded_core is None:
        return bumped
    if parse_semver(uploaded_core) >= parse_semver(bumped):
        return uploaded_core
    return bumped


def list_system_template_ids() -> tuple[str, ...]:
    """Return sorted skill IDs available under ``core/skills/system_templates/``."""
    root = system_templates_root()
    if not root.is_dir():
        return ()
    return tuple(child.name for child in sorted(root.iterdir()) if is_skill_dir(child))


def is_system_template(skill_id: str) -> bool:
    if not is_valid_skill_id(skill_id):
        return False
    return is_skill_dir(system_templates_root() / skill_id)


def remove_storage_platform_package(storage_root: str, skill_id: str) -> bool:
    removed = False
    with skill_write_lock(platform_skill_lock_key(storage_root, skill_id)):
        for root in (
            platform_skills_root(storage_root),
            platform_disabled_skills_root(storage_root),
        ):
            dest = root / skill_id
            if dest.exists():
                shutil.rmtree(dest)
                removed = True
    return removed


def _atomic_move_dir(src: Path, dst: Path) -> bool:
    """Atomically move *src* to *dst* on the same filesystem (metadata rename, O(1))."""
    if not src.is_dir():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        # Clean stale destination dir before renaming (under caller's skill_write_lock).
        shutil.rmtree(dst)
    os.replace(src, dst)
    return True


def set_platform_skill_physical_enabled(
    storage_root: str,
    skill_id: str,
    *,
    enabled: bool,
) -> bool:
    """Physically isolate or restore a platform skill outside/inside ``skills/platform/``.

    Returns True if a directory move occurred.
    """
    if not is_valid_skill_id(skill_id):
        raise SkillSyncError(f"无效的技能 ID：{skill_id}")
    with skill_write_lock(platform_skill_lock_key(storage_root, skill_id)):
        active_dir = platform_skills_root(storage_root) / skill_id
        disabled_dir = platform_disabled_skills_root(storage_root) / skill_id
        if enabled:
            if (active_dir / "SKILL.md").is_file():
                if disabled_dir.exists():
                    shutil.rmtree(disabled_dir)
                return False
            return _atomic_move_dir(disabled_dir, active_dir)
        if (disabled_dir / "SKILL.md").is_file():
            if active_dir.exists():
                shutil.rmtree(active_dir)
            return False
        return _atomic_move_dir(active_dir, disabled_dir)


def ensure_system_template_skills(
    storage_root: str,
    *,
    skip_ids: Collection[str] = (),
) -> list[str]:
    """Initialize missing built-in system templates once; never overwrite runtime edits.

    Templates already present on disk OR listed in *skip_ids* (for instance,
    recorded in ``skill_catalog`` even as ``deleted``) are untouched.
    """
    source_root = system_templates_root()
    if not source_root.is_dir():
        return []
    platform_skills_root(storage_root).mkdir(parents=True, exist_ok=True)
    skipped = frozenset(skip_ids)
    initialized: list[str] = []
    for child in sorted(source_root.iterdir()):
        if not is_skill_dir(child):
            continue
        skill_id = child.name
        if skill_id in skipped:
            continue
        if locate_platform_skill_dir(storage_root, skill_id, include_disabled=True) is not None:
            continue
        dest = platform_skills_root(storage_root) / skill_id
        try:
            atomic_replace_skill_package(
                child,
                dest,
                staging_dir=skills_tmp_root(storage_root),
                lock_key=platform_skill_lock_key(storage_root, skill_id),
            )
        except (OSError, SkillPackageWriteError) as exc:
            logger.warning("skip system template init %s: %s", skill_id, exc)
            continue
        initialized.append(skill_id)
    return initialized


@dataclass(frozen=True)
class SystemTemplateResetResult:
    skill_id: str
    name: str
    description: str
    version: str
    visibility: str
    path: Path
    revision_id: str | None = None
    revision_version: str | None = None
    revision_digest: str | None = None
    revision_archive_path: str | None = None


def reset_system_template_skill(storage_root: str, skill_id: str) -> SystemTemplateResetResult:
    """Reset one built-in system template back to its factory default package."""
    if not is_valid_skill_id(skill_id):
        raise SkillPackageNotFoundError(f"无效的技能 ID：{skill_id}")
    src = system_templates_root() / skill_id
    if not is_skill_dir(src):
        raise SkillPackageNotFoundError(f"不是内置系统模板技能：{skill_id}")
    existing_dest = locate_platform_skill_dir(storage_root, skill_id, include_disabled=True)
    target_dest = platform_skills_root(storage_root) / skill_id
    revision_id = uuid4().hex if existing_dest is not None else None
    revision_path = (
        skill_revisions_root(storage_root) / skill_id / f"{revision_id}.zip"
        if revision_id is not None
        else None
    )
    write_result = atomic_replace_skill_package(
        src,
        target_dest,
        revision_path=revision_path,
        staging_dir=skills_tmp_root(storage_root),
        lock_key=platform_skill_lock_key(storage_root, skill_id),
        previous_active=existing_dest,
    )
    revision_version: str | None = None
    revision_digest: str | None = None
    revision_archive_path: str | None = None
    if revision_path is not None and write_result.previous_manifest is not None:
        try:
            revision_version = (
                valid_semver_core(load_revision_skill_document(revision_path).version)
                or DEFAULT_SKILL_VERSION
            )
        except Exception:  # noqa: BLE001 — corrupted runtime SKILL.md must still recover cleanly
            revision_version = DEFAULT_SKILL_VERSION
        revision_digest = write_result.previous_manifest.package_digest
        revision_archive_path = revision_path.relative_to(
            skill_revisions_root(storage_root)
        ).as_posix()
    else:
        revision_id = None
    doc = load_skill_file(target_dest / "SKILL.md")
    return SystemTemplateResetResult(
        skill_id=skill_id,
        name=doc.name,
        description=doc.description,
        version=doc.version,
        visibility=doc.visibility,
        path=doc.path,
        revision_id=revision_id,
        revision_version=revision_version,
        revision_digest=revision_digest,
        revision_archive_path=revision_archive_path,
    )


def pack_skill_dir_zip(skill_dir: Path, skill_id: str) -> tuple[bytes, str, str]:
    """Zip one runtime skill directory as ``{skill_id}/…`` with a versioned filename."""
    version = skill_md_version(skill_dir / "SKILL.md") or DEFAULT_SKILL_VERSION
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in iter_skill_files(skill_dir):
            rel = path.relative_to(skill_dir).as_posix()
            archive.write(path, f"{skill_id}/{rel}")
    filename = f"{skill_id}-{version}.zip"
    return buf.getvalue(), filename, version


def pack_platform_skill_zip(storage_root: str, skill_id: str) -> tuple[bytes, str, str]:
    """Zip the runtime storage package as ``{skill_id}/…``. Does not bump version."""
    if not is_valid_skill_id(skill_id):
        raise SkillPackageNotFoundError(f"无效的技能 ID：{skill_id}")
    dest = locate_platform_skill_dir(storage_root, skill_id, include_disabled=True)
    if dest is None:
        raise SkillPackageNotFoundError(f"平台技能不存在：{skill_id}")
    return pack_skill_dir_zip(dest, skill_id)
