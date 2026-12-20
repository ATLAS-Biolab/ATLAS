"""Immutable full-package snapshots for community publish review."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from core.skills.loader import load_skill_file
from core.skills.models import SkillDocument
from core.skills.package_digest import (
    SkillPackageManifest,
    build_package_manifest,
    is_ignored_package_path,
    iter_package_files,
)
from core.skills.package_write import (
    SkillPackageWriteError,
    atomic_replace_skill_package,
    skill_write_lock,
)
from core.skills.paths import (
    community_quarantine_root,
    community_review_queue_root,
    community_skill_lock_key,
    community_skills_root,
    skills_tmp_root,
)

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_METADATA_FILE = "manifest.json"


class CommunityReviewSnapshotError(RuntimeError):
    """The review snapshot is missing, malformed, or no longer trustworthy."""


class CommunityReviewSnapshotConflictError(CommunityReviewSnapshotError):
    """The submitted live package changed while its snapshot was being copied."""


@dataclass(frozen=True, slots=True)
class CommunityReviewSnapshot:
    request_id: str
    snapshot_relpath: str
    package_dir: Path
    manifest: SkillPackageManifest
    skill: SkillDocument


def community_review_snapshots_root(storage_root: str) -> Path:
    return community_review_queue_root(storage_root)


def snapshot_manifest_json(manifest: SkillPackageManifest) -> str:
    return json.dumps(
        [item.to_dict() for item in manifest.files],
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _validate_request_id(request_id: str) -> str:
    value = str(request_id or "").strip()
    if not _REQUEST_ID_RE.fullmatch(value):
        raise CommunityReviewSnapshotError("invalid community review request id")
    return value


def _assert_supported_entries(source_dir: Path) -> None:
    for candidate in source_dir.rglob("*"):
        relative = candidate.relative_to(source_dir)
        if is_ignored_package_path(relative.parts):
            continue
        if candidate.is_symlink():
            raise CommunityReviewSnapshotError(
                f"symbolic links are not allowed in review snapshots: {relative.as_posix()}"
            )
        if not candidate.is_dir() and not candidate.is_file():
            raise CommunityReviewSnapshotError(f"unsupported package entry: {relative.as_posix()}")
        if candidate.is_file() and candidate.stat().st_nlink > 1:
            raise CommunityReviewSnapshotError(
                f"hard links are not allowed in review snapshots: {relative.as_posix()}"
            )


def _copy_package(source_dir: Path, destination: Path) -> SkillPackageManifest:
    destination.mkdir(parents=True, exist_ok=False)
    for relative, source in iter_package_files(source_dir, exclude_ingestion_junk=True):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    return build_package_manifest(destination)


def _metadata_payload(manifest: SkillPackageManifest) -> dict[str, object]:
    return {
        "package_digest": manifest.package_digest,
        "files": [item.to_dict() for item in manifest.files],
    }


def _atomic_swap_snapshot(
    staging: Path,
    target: Path,
    *,
    staging_parent: Path,
) -> None:
    backup: Path | None = None
    with skill_write_lock(target):
        if target.is_symlink():
            raise CommunityReviewSnapshotError("review snapshot target cannot be a symlink")
        if target.exists() and not target.is_dir():
            raise CommunityReviewSnapshotError("review snapshot target must be a directory")
        if target.exists():
            backup = Path(tempfile.mkdtemp(prefix=f".{target.name}.backup-", dir=staging_parent))
            backup.rmdir()
            os.replace(target, backup)
        try:
            os.replace(staging, target)
        except Exception:
            if backup is not None and backup.exists() and not target.exists():
                os.replace(backup, target)
                backup = None
            raise
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)


def create_community_review_snapshot(
    storage_root: str,
    request_id: str,
    source_dir: Path,
    *,
    expected_skill_id: str,
    target_skill_id: str | None = None,
) -> CommunityReviewSnapshot:
    """Copy one stable user package into the immutable review area.

    When *target_skill_id* differs from *expected_skill_id* (first-time publish
    minting an independent community ``sk_...`` id), ``package/SKILL.md``'s
    frontmatter ``id`` is rewritten inside the staged snapshot before computing
    its immutable review manifest and digest.
    """
    from core.skills.install import MAX_PACKAGE_BYTES, MAX_ZIP_FILES
    from core.skills.versioning import set_frontmatter_fields

    request_id = _validate_request_id(request_id)
    source_dir = Path(source_dir)
    if source_dir.is_symlink() or not source_dir.is_dir():
        raise CommunityReviewSnapshotError("community review source package is unavailable")
    _assert_supported_entries(source_dir)
    before = build_package_manifest(source_dir, exclude_ingestion_junk=True)
    if len(before.files) > MAX_ZIP_FILES:
        raise CommunityReviewSnapshotError(
            f"技能包文件数超出限制：{len(before.files)}（上限 {MAX_ZIP_FILES}）"
        )
    total_bytes = sum(item.size for item in before.files)
    if total_bytes > MAX_PACKAGE_BYTES:
        raise CommunityReviewSnapshotError(
            f"技能包总大小超出限制：{total_bytes} 字节（上限 {MAX_PACKAGE_BYTES} 字节）"
        )
    final_skill_id = str(target_skill_id or expected_skill_id).strip()

    snapshots_root = community_review_snapshots_root(storage_root)
    snapshots_root.mkdir(parents=True, exist_ok=True)
    tmp_root = skills_tmp_root(storage_root)
    tmp_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{request_id}.staging-", dir=tmp_root))
    target = snapshots_root / request_id
    try:
        package_dir = staging / "package"
        copied = _copy_package(source_dir, package_dir)
        _assert_supported_entries(source_dir)
        after = build_package_manifest(source_dir, exclude_ingestion_junk=True)
        if before.package_digest != after.package_digest:
            raise CommunityReviewSnapshotConflictError(
                "skill package changed while creating review snapshot"
            )
        if copied.package_digest != before.package_digest:
            raise CommunityReviewSnapshotConflictError(
                "review snapshot digest differs from submitted package"
            )
        source_skill = load_skill_file(package_dir / "SKILL.md")
        if source_skill.skill_id != expected_skill_id:
            raise CommunityReviewSnapshotError(
                f"snapshot skill id mismatch: expected {expected_skill_id}, "
                f"found {source_skill.skill_id}"
            )
        if final_skill_id != expected_skill_id:
            skill_md = package_dir / "SKILL.md"
            updates: dict[str, object] = {"id": final_skill_id}
            raw_text = skill_md.read_text(encoding="utf-8")
            if source_skill.name and source_skill.name != final_skill_id:
                updates["name"] = source_skill.name
            rewritten = set_frontmatter_fields(raw_text, updates)
            skill_md.write_text(rewritten, encoding="utf-8")
            copied = build_package_manifest(package_dir)
        final_skill = load_skill_file(package_dir / "SKILL.md")
        if final_skill.skill_id != final_skill_id:
            raise CommunityReviewSnapshotError(
                f"snapshot skill id mismatch: expected {final_skill_id}, "
                f"found {final_skill.skill_id}"
            )
        (staging / _METADATA_FILE).write_text(
            json.dumps(
                _metadata_payload(copied),
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        _atomic_swap_snapshot(staging, target, staging_parent=tmp_root)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return load_community_review_snapshot(
        storage_root,
        f"review-queue/{request_id}/package",
        expected_digest=copied.package_digest,
        expected_skill_id=final_skill_id,
    )


def _resolve_snapshot_package(storage_root: str, snapshot_relpath: str) -> tuple[Path, Path]:
    root = community_review_snapshots_root(storage_root).resolve()
    relative = Path(str(snapshot_relpath or "").strip())
    if relative.is_absolute() or ".." in relative.parts:
        raise CommunityReviewSnapshotError("invalid community review snapshot path")
    parts = relative.parts
    if (
        len(parts) != 3
        or parts[0] not in {"review-queue", "review-snapshots"}
        or parts[2] != "package"
    ):
        raise CommunityReviewSnapshotError("invalid community review snapshot path")
    request_id = _validate_request_id(parts[1])
    unresolved_request = root / request_id
    unresolved_package = unresolved_request / "package"
    if unresolved_package.is_symlink() or unresolved_request.is_symlink():
        raise CommunityReviewSnapshotError("community review snapshot cannot be a symlink")
    package_dir = unresolved_package.resolve()
    if not package_dir.is_relative_to(root) or package_dir.name != "package":
        raise CommunityReviewSnapshotError("invalid community review snapshot path")
    request_dir = package_dir.parent
    if request_dir.parent != root or request_dir.name != request_id:
        raise CommunityReviewSnapshotError("invalid community review snapshot path")
    return request_dir, package_dir


def load_community_review_snapshot(
    storage_root: str,
    snapshot_relpath: str,
    *,
    expected_digest: str,
    expected_skill_id: str,
) -> CommunityReviewSnapshot:
    """Load and verify one snapshot against its DB-bound digest and metadata."""
    request_dir, package_dir = _resolve_snapshot_package(storage_root, snapshot_relpath)
    if not package_dir.is_dir():
        raise CommunityReviewSnapshotError("community review snapshot is unavailable")
    manifest = build_package_manifest(package_dir)
    if not expected_digest or manifest.package_digest != expected_digest:
        raise CommunityReviewSnapshotError("community review snapshot digest mismatch")
    metadata_file = request_dir / _METADATA_FILE
    if metadata_file.is_symlink():
        raise CommunityReviewSnapshotError("community review snapshot metadata is invalid")
    try:
        metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CommunityReviewSnapshotError("community review snapshot metadata is invalid") from exc
    if metadata != _metadata_payload(manifest):
        raise CommunityReviewSnapshotError("community review snapshot manifest mismatch")
    skill = load_skill_file(package_dir / "SKILL.md")
    if skill.skill_id != expected_skill_id:
        raise CommunityReviewSnapshotError("community review snapshot skill id mismatch")
    return CommunityReviewSnapshot(
        request_id=request_dir.name,
        snapshot_relpath=f"review-queue/{request_dir.name}/package",
        package_dir=package_dir,
        manifest=manifest,
        skill=skill,
    )


def publish_community_review_snapshot(
    storage_root: str,
    snapshot: CommunityReviewSnapshot,
) -> SkillDocument:
    """Atomically publish exactly the package that was reviewed."""
    destination = community_skills_root(storage_root) / snapshot.skill.skill_id
    quarantined = community_quarantine_root(storage_root) / snapshot.skill.skill_id
    lock_key = community_skill_lock_key(storage_root, snapshot.skill.skill_id)
    try:
        result = atomic_replace_skill_package(
            snapshot.package_dir,
            destination,
            overwrite=True,
            expected_source_digest=snapshot.manifest.package_digest,
            staging_dir=skills_tmp_root(storage_root),
            lock_key=lock_key,
        )
    except SkillPackageWriteError as exc:
        raise CommunityReviewSnapshotError(str(exc)) from exc
    if result.active_manifest.package_digest != snapshot.manifest.package_digest:
        raise CommunityReviewSnapshotError("published package digest differs from review snapshot")
    with skill_write_lock(lock_key):
        if quarantined.is_dir():
            shutil.rmtree(quarantined)
    return load_skill_file(destination / "SKILL.md")


def delete_community_review_snapshot(storage_root: str, snapshot_relpath: str) -> None:
    request_dir, _package_dir = _resolve_snapshot_package(storage_root, snapshot_relpath)
    with skill_write_lock(request_dir):
        if request_dir.is_dir():
            shutil.rmtree(request_dir)
