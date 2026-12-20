"""Atomic whole-package publishing from a workspace folder into a user's personal skills.

Workspace-first authoring model:
- Users and agents author & test multi-file skills under ``/workspace/skills/<slug>/``.
- ``/skills/**`` (including ``/skills/user``) is strictly read-only across all file tools
  and the sandbox container.
- ``publish_user_skill_directory`` is the single atomic publish path:
  - ``skill_id`` omitted  -> strict create (mints immutable ``sk_<12>``, rejects duplicate name).
  - ``skill_id`` provided -> strict in-place update (verifies ownership, allows safe rename,
    computes whole-package normalized digest ignoring ``SKILL.md``'s ``version`` field so
    identical republishes are no-ops with zero version churn).
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml

from core.filesystem.access import (
    is_public_virtual_path,
    is_shared_virtual_path,
    is_workspace_virtual_path,
)
from core.filesystem.service import INTERNAL_WORKSPACE_DIRS
from core.skills.ids import generate_skill_id, is_valid_skill_id
from core.skills.install import (
    MAX_PACKAGE_BYTES,
    MAX_ZIP_FILES,
    SkillInstallError,
    SkillNameConflictError,
    _ensure_id_frontmatter,
    _parse_install_payload,
    _validate_or_raise,
    assert_package_size,
    extract_skill_frontmatter_identity,
    normalize_companion_rel_path,
)
from core.skills.loader import _split_frontmatter, load_skill_file
from core.skills.models import DEFAULT_SKILL_VERSION, SkillDocument
from core.skills.mounts import is_skills_virtual_path
from core.skills.package_digest import (
    SkillPackageDigestError,
    build_package_manifest,
    build_package_manifest_from_bytes,
    is_ignored_package_path,
    iter_package_files,
)
from core.skills.package_write import ensure_sandbox_readable_tree, skill_write_lock
from core.skills.paths import skills_tmp_root
from core.skills.sync import valid_semver_core, version_from_skill_text
from core.skills.versioning import (
    bump_version,
    parse_semver,
    set_frontmatter_fields,
    user_skill_dir,
)
from core.tools.paths import PathEscapeError, is_data_virtual_path, workspace_root

VersionBump = Literal["patch", "minor", "major"]
_VALID_BUMPS = frozenset({"patch", "minor", "major"})
_SKIP_SUFFIXES = (".pyc", ".pyo", ".class")
_SKIP_DIR_LOWER = frozenset(
    {
        "versions",
        "__pycache__",
        "__macosx",
        "node_modules",
        ".git",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".venv",
    }
)


@dataclass(frozen=True, slots=True)
class UserSkillPublishResult:
    action: Literal["created", "updated", "unchanged"]
    skill: SkillDocument
    files: tuple[str, ...]
    previous_version: str | None
    unchanged: bool
    package_digest: str
    note: str = ""


def resolve_workspace_skill_dir(
    storage_root: str,
    workspace_scope: str,
    source_dir: str,
) -> Path:
    """Resolve *source_dir* strictly inside the session's ``/workspace`` (never root/symlinks)."""
    raw = str(source_dir or "").replace("\\", "/").strip()
    if not raw:
        raise SkillInstallError("source_dir 不能为空（示例：/workspace/skills/my-skill）")
    if (
        is_skills_virtual_path(raw)
        or is_shared_virtual_path(raw)
        or is_public_virtual_path(raw)
        or is_data_virtual_path(raw)
    ):
        raise SkillInstallError(
            f"source_dir 必须位于 /workspace 内（示例：/workspace/skills/<slug>），"
            f"收到：{source_dir}"
        )
    if is_workspace_virtual_path(raw):
        rel_str = raw[len("/workspace") :].lstrip("/")
    elif raw.startswith("/"):
        raise SkillInstallError(
            f"source_dir 必须位于 /workspace 内（示例：/workspace/skills/<slug>），"
            f"收到：{source_dir}"
        )
    else:
        rel_str = raw.lstrip("/")

    parts = [part for part in PurePosixPath(rel_str).parts if part not in {"", "."}]
    if not parts:
        raise SkillInstallError(
            "不能直接发布整个 /workspace 根目录，请指定子目录（如 /workspace/skills/<slug>）"
        )
    if any(
        part == ".." or part.startswith(".") or part in INTERNAL_WORKSPACE_DIRS for part in parts
    ):
        raise SkillInstallError(f"source_dir 路径非法或包含内部/隐藏目录：{source_dir}")

    ws_root = workspace_root(storage_root, workspace_scope).resolve()
    current = ws_root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise SkillInstallError(f"source_dir 不得包含符号链接：{source_dir}")
    resolved = current.resolve()
    if resolved == ws_root or not resolved.is_relative_to(ws_root):
        raise PathEscapeError(f"source_dir 超出 /workspace 范围：{source_dir}")
    if not resolved.exists():
        raise SkillInstallError(f"源目录不存在：{source_dir}")
    if not resolved.is_dir():
        raise SkillInstallError(f"source_dir 必须是目录：{source_dir}")
    return resolved


def collect_workspace_skill_package(source_dir: Path) -> tuple[str, list[tuple[str, bytes]]]:
    """Read ``SKILL.md`` and companions from *source_dir*, skipping junk and symlinks."""
    skill_md_bytes: bytes | None = None
    companions: list[tuple[str, bytes]] = []
    seen_paths: set[str] = set()
    total_files = 0
    total_bytes = 0

    for dirpath, dirnames, filenames in os.walk(source_dir, followlinks=False):
        current_dir = Path(dirpath)
        rel_dir = current_dir.relative_to(source_dir)
        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            if dirname.startswith(".") or dirname.lower() in _SKIP_DIR_LOWER:
                continue
            child = current_dir / dirname
            if child.is_symlink():
                rel_posix = (rel_dir / dirname).as_posix()
                raise SkillInstallError(f"技能目录不得包含符号链接：{rel_posix}")
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            rel_path = (rel_dir / filename).as_posix()
            parts = PurePosixPath(rel_path).parts
            if is_ignored_package_path(parts):
                continue
            if filename.lower().endswith(_SKIP_SUFFIXES):
                continue
            file_path = current_dir / filename
            if file_path.is_symlink():
                raise SkillInstallError(f"技能目录不得包含符号链接：{rel_path}")
            if not file_path.is_file():
                continue

            total_files += 1
            if total_files > MAX_ZIP_FILES:
                raise SkillInstallError(
                    f"技能包文件数超出上限：{total_files}（上限 {MAX_ZIP_FILES}）"
                )
            payload = file_path.read_bytes()
            total_bytes += len(payload)
            assert_package_size(total_bytes, limit=MAX_PACKAGE_BYTES)

            if rel_path == "SKILL.md":
                skill_md_bytes = payload
                continue
            safe_rel = normalize_companion_rel_path(rel_path)
            if safe_rel in seen_paths:
                raise SkillInstallError(f"伴生文件路径重复：{safe_rel}")
            seen_paths.add(safe_rel)
            companions.append((safe_rel, payload))

    if skill_md_bytes is None:
        raise SkillInstallError("源目录缺少顶层 SKILL.md")
    try:
        skill_md_text = skill_md_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillInstallError(f"SKILL.md 必须是 UTF-8 编码：{exc}") from exc
    companions.sort(key=lambda item: item[0])
    return skill_md_text, companions


def _normalized_compare_digest(
    skill_md_text: str,
    companions: list[tuple[str, bytes]],
    *,
    skill_id: str,
    pinned_version: str,
) -> str:
    """Digest a skill package with canonical ``id``, pinned ``version``, and sorted YAML keys."""
    canonical_md = set_frontmatter_fields(
        _ensure_id_frontmatter(skill_md_text.strip(), skill_id),
        {"id": skill_id, "version": pinned_version},
    )
    fm, body = _split_frontmatter(canonical_md)
    sorted_fm = yaml.safe_dump(
        fm,
        allow_unicode=True,
        sort_keys=True,
        default_flow_style=False,
    ).strip()
    canonical_bytes = f"---\n{sorted_fm}\n---\n\n{body.strip()}\n".encode()
    entries = [("SKILL.md", canonical_bytes), *companions]
    try:
        return build_package_manifest_from_bytes(entries).package_digest
    except SkillPackageDigestError as exc:
        raise SkillInstallError(str(exc)) from exc


def _existing_package_compare_digest(
    existing_dir: Path,
    *,
    skill_id: str,
    pinned_version: str,
) -> str | None:
    skill_md = existing_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    raw_text = skill_md.read_text(encoding="utf-8", errors="replace")
    companions: list[tuple[str, bytes]] = []
    try:
        for rel, disk_path in iter_package_files(existing_dir):
            if rel == "SKILL.md":
                continue
            companions.append((rel, disk_path.read_bytes()))
    except SkillPackageDigestError:
        return None
    return _normalized_compare_digest(
        raw_text,
        companions,
        skill_id=skill_id,
        pinned_version=pinned_version,
    )


def _resolve_next_version(
    *,
    current_version: str,
    incoming_text: str,
    version_bump: VersionBump,
) -> str:
    current_core = valid_semver_core(current_version) or DEFAULT_SKILL_VERSION
    bumped = bump_version(current_core, version_bump)
    incoming_core = valid_semver_core(version_from_skill_text(incoming_text))
    if incoming_core is not None and parse_semver(incoming_core) > parse_semver(bumped):
        return incoming_core
    return bumped


def _atomic_swap_user_skill_dir(
    target_dir: Path,
    *,
    skill_md_text: str,
    companions: list[tuple[str, bytes]],
    staging_parent: Path,
    lock_key: str,
    overwrite: bool,
) -> tuple[SkillDocument, str]:
    """Atomically install/replace *target_dir* (revisions live in ``user_skill_revisions``)."""
    staging_parent.mkdir(parents=True, exist_ok=True)
    target_dir.parent.mkdir(parents=True, exist_ok=True)

    staged = Path(tempfile.mkdtemp(prefix=f".{target_dir.name}.staging-", dir=staging_parent))
    backup: Path | None = None
    try:
        (staged / "SKILL.md").write_text(skill_md_text, encoding="utf-8")
        for rel, payload in companions:
            dest = staged / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload)
        ensure_sandbox_readable_tree(staged)

        with skill_write_lock(lock_key):
            if target_dir.is_symlink():
                raise SkillInstallError(f"目标技能路径不得为符号链接：{target_dir.name}")
            exists = target_dir.exists()
            if exists and not overwrite:
                raise SkillInstallError(f"技能已存在：{target_dir.name}")
            if exists and not target_dir.is_dir():
                raise SkillInstallError(f"目标技能路径不是目录：{target_dir.name}")

            if exists:
                backup = Path(
                    tempfile.mkdtemp(prefix=f".{target_dir.name}.backup-", dir=staging_parent)
                )
                backup.rmdir()
                os.replace(target_dir, backup)
            try:
                os.replace(staged, target_dir)
            except Exception:
                if backup is not None and backup.exists() and not target_dir.exists():
                    os.replace(backup, target_dir)
                    backup = None
                raise
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
                backup = None

            manifest = build_package_manifest(target_dir)
            doc = load_skill_file(target_dir / "SKILL.md")
            return doc, manifest.package_digest
    finally:
        shutil.rmtree(staged, ignore_errors=True)
        if backup is not None and backup.exists() and not target_dir.exists():
            os.replace(backup, target_dir)


def publish_user_skill_directory_sync(
    storage_root: str,
    user_id: str,
    source_dir: Path,
    *,
    target_skill_id: str | None = None,
    version_bump: VersionBump = "patch",
    note: str = "",
) -> UserSkillPublishResult:
    """Validate and atomically publish *source_dir* to ``users/<user_id>/skills/<id>/``."""
    if not user_id:
        raise SkillInstallError("需要登录用户才能发布个人技能")
    if version_bump not in _VALID_BUMPS:
        raise SkillInstallError(f"version_bump 必须为 patch / minor / major，收到：{version_bump}")

    raw_skill_md, companions = collect_workspace_skill_package(source_dir)
    is_update = target_skill_id is not None

    if is_update:
        skill_id = target_skill_id.strip()
        if not is_valid_skill_id(skill_id):
            raise SkillInstallError(f"无效的技能 ID：{target_skill_id}")
        target_dir = user_skill_dir(storage_root, user_id, skill_id)
        if not (target_dir / "SKILL.md").is_file():
            raise SkillInstallError(f"未找到个人技能：{skill_id}（如需新建请省略 skill_id）")
        _, normalized = _parse_install_payload(
            raw_skill_md,
            target_skill_id=skill_id,
            auto_generate_id=False,
        )
        current = load_skill_file(target_dir / "SKILL.md")
        existing_cmp = _existing_package_compare_digest(
            target_dir,
            skill_id=skill_id,
            pinned_version=current.version,
        )
        incoming_cmp = _normalized_compare_digest(
            normalized,
            companions,
            skill_id=skill_id,
            pinned_version=current.version,
        )
        if existing_cmp is not None and existing_cmp == incoming_cmp:
            live_manifest = build_package_manifest(target_dir)
            return UserSkillPublishResult(
                action="unchanged",
                skill=current,
                files=tuple(item.path for item in live_manifest.files),
                previous_version=current.version,
                unchanged=True,
                package_digest=live_manifest.package_digest,
                note=note,
            )

        next_version = _resolve_next_version(
            current_version=current.version,
            incoming_text=normalized,
            version_bump=version_bump,
        )
        final_md = set_frontmatter_fields(normalized, {"id": skill_id, "version": next_version})
        _validate_or_raise(final_md, target_dir / "SKILL.md", require_description=True)
        doc, digest = _atomic_swap_user_skill_dir(
            target_dir,
            skill_md_text=final_md,
            companions=companions,
            staging_parent=skills_tmp_root(storage_root),
            lock_key=f"user:{user_id}:{skill_id}",
            overwrite=True,
        )
        all_files = ("SKILL.md", *(rel for rel, _ in companions))
        return UserSkillPublishResult(
            action="updated",
            skill=doc,
            files=all_files,
            previous_version=current.version,
            unchanged=False,
            package_digest=digest,
            note=note,
        )

    # Strict create: mint immutable sk_<12> and preserve valid explicit semver or default 0.1.0.
    skill_id, normalized = _parse_install_payload(
        raw_skill_md,
        target_skill_id=None,
        auto_generate_id=True,
    )
    if not is_valid_skill_id(skill_id):
        skill_id = generate_skill_id()
    initial_version = (
        valid_semver_core(version_from_skill_text(normalized)) or DEFAULT_SKILL_VERSION
    )
    final_md = set_frontmatter_fields(normalized, {"id": skill_id, "version": initial_version})
    target_dir = user_skill_dir(storage_root, user_id, skill_id)
    _validate_or_raise(final_md, target_dir / "SKILL.md", require_description=True)
    doc, digest = _atomic_swap_user_skill_dir(
        target_dir,
        skill_md_text=final_md,
        companions=companions,
        staging_parent=skills_tmp_root(storage_root),
        lock_key=f"user:{user_id}:{skill_id}",
        overwrite=False,
    )
    all_files = ("SKILL.md", *(rel for rel, _ in companions))
    return UserSkillPublishResult(
        action="created",
        skill=doc,
        files=all_files,
        previous_version=None,
        unchanged=False,
        package_digest=digest,
        note=note,
    )


def doc_version_or(version: str) -> str:
    return valid_semver_core(version) or DEFAULT_SKILL_VERSION


def install_user_skill_package_sync(
    storage_root: str,
    user_id: str,
    content: str,
    companions: list[tuple[str, bytes]],
    *,
    overwrite: bool = False,
    target_skill_id: str | None = None,
    auto_generate_id: bool = False,
) -> tuple[SkillDocument, bool]:
    """Atomically install or overwrite a user skill package (SKILL.md + companions).

    Returns ``(skill_doc, changed)``. When *overwrite* targets an existing skill whose
    normalized whole-package digest (ignoring ``version``) matches the incoming archive,
    returns ``(current_doc, False)`` with zero version churn; otherwise bumps patch (or
    accepts a higher incoming semver) and replaces the directory atomically.
    """
    if not user_id:
        raise SkillInstallError("需要登录用户才能安装个人技能")
    clean_companions: list[tuple[str, bytes]] = []
    seen_paths: set[str] = set()
    total_bytes = len((content or "").encode("utf-8"))
    for rel, payload in companions:
        safe_rel = normalize_companion_rel_path(rel)
        if safe_rel in seen_paths:
            continue
        seen_paths.add(safe_rel)
        total_bytes += len(payload)
        assert_package_size(total_bytes, limit=MAX_PACKAGE_BYTES)
        clean_companions.append((safe_rel, payload))
    clean_companions.sort(key=lambda item: item[0])

    skill_id, normalized = _parse_install_payload(
        content,
        target_skill_id=target_skill_id,
        auto_generate_id=auto_generate_id,
    )
    if not is_valid_skill_id(skill_id):
        if auto_generate_id:
            skill_id = generate_skill_id()
            normalized = set_frontmatter_fields(normalized, {"id": skill_id})
        else:
            raise SkillInstallError(f"无效的技能 ID：{skill_id}")

    target_dir = user_skill_dir(storage_root, user_id, skill_id)
    exists = (target_dir / "SKILL.md").is_file()
    if exists and not overwrite:
        raise SkillInstallError(f"技能已存在：{skill_id}")

    if exists:
        current = load_skill_file(target_dir / "SKILL.md")
        existing_cmp = _existing_package_compare_digest(
            target_dir,
            skill_id=skill_id,
            pinned_version=current.version,
        )
        incoming_cmp = _normalized_compare_digest(
            normalized,
            clean_companions,
            skill_id=skill_id,
            pinned_version=current.version,
        )
        if existing_cmp is not None and existing_cmp == incoming_cmp:
            return current, False
        next_version = _resolve_next_version(
            current_version=current.version,
            incoming_text=normalized,
            version_bump="patch",
        )
    else:
        next_version = (
            valid_semver_core(version_from_skill_text(normalized)) or DEFAULT_SKILL_VERSION
        )

    final_md = set_frontmatter_fields(normalized, {"id": skill_id, "version": next_version})
    _validate_or_raise(final_md, target_dir / "SKILL.md", require_description=True)
    doc, _digest = _atomic_swap_user_skill_dir(
        target_dir,
        skill_md_text=final_md,
        companions=clean_companions,
        staging_parent=skills_tmp_root(storage_root),
        lock_key=f"user:{user_id}:{skill_id}",
        overwrite=exists,
    )
    return doc, True


def inspect_source_identity(source_dir: Path) -> tuple[str | None, str]:
    """Read ``(raw_id, readable_name)`` from ``source_dir/SKILL.md`` for preflight name checks."""
    skill_md = source_dir / "SKILL.md"
    if not skill_md.is_file():
        raise SkillInstallError("源目录缺少顶层 SKILL.md")
    try:
        text = skill_md.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise SkillInstallError(f"SKILL.md 必须是 UTF-8 编码：{exc}") from exc
    return extract_skill_frontmatter_identity(text)


__all__ = [
    "SkillInstallError",
    "SkillNameConflictError",
    "UserSkillPublishResult",
    "VersionBump",
    "collect_workspace_skill_package",
    "inspect_source_identity",
    "install_user_skill_package_sync",
    "publish_user_skill_directory_sync",
    "resolve_workspace_skill_dir",
]
