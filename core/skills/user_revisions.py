"""Whole-package immutable `.zip` revision archive, diff, and rollback for personal skills.

Storage layout:
- Archives live at ``{storage}/skills/user-revisions/<user_id>/<skill_id>/<revision_id>.zip``
  physically outside ``users/<user_id>/skills/`` so they are never mounted into the sandbox
  and never pollute package digests or companion listings.
- Every write path (``skill_publish``, REST ``.md``/``.zip`` upload, ``fork``, ``rollback``)
  records one immutable whole-package revision row in ``user_skill_revisions`` and prunes
  older snapshots beyond the retention cap.
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.providers.storage import DatabaseAdapter
from core.skills.ids import is_valid_skill_id
from core.skills.install import (
    SkillInstallError,
    _validate_or_raise,
    extract_skill_frontmatter_identity,
)
from core.skills.loader import load_skill_file, parse_skill_document
from core.skills.models import DEFAULT_SKILL_VERSION, SkillDocument
from core.skills.package_digest import build_package_manifest
from core.skills.package_write import (
    SkillPackageWriteError,
    atomic_replace_skill_package,
    extract_revision_archive,
    list_revision_file_digests,
    read_revision_skill_text,
    snapshot_package_to_zip,
)
from core.skills.paths import skills_tmp_root, user_skill_revisions_root
from core.skills.platform_revisions import diff_skill_packages
from core.skills.sync import valid_semver_core
from core.skills.versioning import (
    SkillVersionError,
    bump_version,
    set_frontmatter_fields,
    user_skill_dir,
)

USER_REVISION_SOURCES = frozenset({"skill_publish", "upload_zip", "upload_md", "fork", "rollback"})
DEFAULT_USER_REVISION_RETENTION = 10
_MAX_COMPANION_DIFF_FILES = 20
_MAX_COMPANION_DIFF_BYTES = 256 * 1024
_MAX_COMPANION_DIFF_CHARS = 32_000
_BINARY_SNIFF_BYTES = 8192

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class UserSkillRevision:
    revision_id: str
    owner_user_id: str
    skill_id: str
    version: str
    package_digest: str
    archive_path: str
    source: str
    note: str
    created_at: str

    def to_dict(self, *, is_current: bool = False) -> dict[str, Any]:
        return {
            "revision_id": self.revision_id,
            "skill_id": self.skill_id,
            "version": self.version,
            "package_digest": self.package_digest,
            "source": self.source,
            "note": self.note,
            "created_at": self.created_at,
            "is_current": is_current,
        }


@dataclass(frozen=True, slots=True)
class CompanionTextDiff:
    path: str
    diff_text: str
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "diff_text": self.diff_text,
            "truncated": self.truncated,
        }


@dataclass(frozen=True, slots=True)
class UserRevisionDiffResult:
    revision: UserSkillRevision
    from_version: str
    to_version: str
    from_content: str
    to_content: str
    diff_text: str
    companions_added: tuple[str, ...]
    companions_removed: tuple[str, ...]
    companions_modified: tuple[str, ...]
    companion_diffs: tuple[CompanionTextDiff, ...]

    def to_dict(self, *, is_current: bool = False) -> dict[str, Any]:
        return {
            "revision": self.revision.to_dict(is_current=is_current),
            "from_version": self.from_version,
            "to_version": self.to_version,
            "from_content": self.from_content,
            "to_content": self.to_content,
            "diff_text": self.diff_text,
            "companions_added": list(self.companions_added),
            "companions_removed": list(self.companions_removed),
            "companions_modified": list(self.companions_modified),
            "companion_diffs": [item.to_dict() for item in self.companion_diffs],
        }


def _row_to_revision(row: dict[str, Any]) -> UserSkillRevision:
    return UserSkillRevision(
        revision_id=str(row["revision_id"]),
        owner_user_id=str(row["owner_user_id"]),
        skill_id=str(row["skill_id"]),
        version=str(row["version"]),
        package_digest=str(row["package_digest"]),
        archive_path=str(row["archive_path"]),
        source=str(row["source"]),
        note=str(row.get("note") or ""),
        created_at=str(row["created_at"]),
    )


class UserSkillRevisionRepository:
    def __init__(self, adapter: DatabaseAdapter) -> None:
        self._db = adapter

    async def create_revision(
        self,
        *,
        owner_user_id: str,
        skill_id: str,
        version: str,
        package_digest: str,
        archive_path: str,
        source: str,
        note: str = "",
        revision_id: str | None = None,
        created_at: str | None = None,
    ) -> UserSkillRevision:
        if source not in USER_REVISION_SOURCES:
            raise ValueError(f"invalid user skill revision source: {source}")
        revision = UserSkillRevision(
            revision_id=revision_id or uuid4().hex,
            owner_user_id=owner_user_id,
            skill_id=skill_id,
            version=version,
            package_digest=package_digest,
            archive_path=archive_path,
            source=source,
            note=str(note or "").strip()[:500],
            created_at=created_at or datetime.now(UTC).isoformat(),
        )
        await self._db.execute(
            """
            INSERT INTO user_skill_revisions (
                revision_id, owner_user_id, skill_id, version, package_digest,
                archive_path, source, note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            {
                "revision_id": revision.revision_id,
                "owner_user_id": revision.owner_user_id,
                "skill_id": revision.skill_id,
                "version": revision.version,
                "package_digest": revision.package_digest,
                "archive_path": revision.archive_path,
                "source": revision.source,
                "note": revision.note,
                "created_at": revision.created_at,
            },
        )
        return revision

    async def list_revisions(
        self,
        owner_user_id: str,
        skill_id: str,
        *,
        limit: int | None = None,
    ) -> list[UserSkillRevision]:
        params: dict[str, Any] = {"owner_user_id": owner_user_id, "skill_id": skill_id}
        limit_sql = ""
        if limit is not None:
            if limit < 0:
                raise ValueError("limit must be non-negative")
            limit_sql = " LIMIT ?"
            params["limit"] = limit
        rows = await self._db.fetch_all(
            """
            SELECT * FROM user_skill_revisions
            WHERE owner_user_id = ? AND skill_id = ?
            ORDER BY created_at DESC, revision_id DESC
            """
            + limit_sql,
            params,
        )
        return [_row_to_revision(row) for row in rows]

    async def count_for_skill(self, owner_user_id: str, skill_id: str) -> int:
        row = await self._db.fetch_one(
            """
            SELECT COUNT(*) AS cnt FROM user_skill_revisions
            WHERE owner_user_id = ? AND skill_id = ?
            """,
            {"owner_user_id": owner_user_id, "skill_id": skill_id},
        )
        return int(row["cnt"]) if row else 0

    async def get_revision(
        self,
        owner_user_id: str,
        skill_id: str,
        revision_id: str,
    ) -> UserSkillRevision | None:
        row = await self._db.fetch_one(
            """
            SELECT * FROM user_skill_revisions
            WHERE owner_user_id = ? AND skill_id = ? AND revision_id = ?
            """,
            {
                "owner_user_id": owner_user_id,
                "skill_id": skill_id,
                "revision_id": revision_id,
            },
        )
        return _row_to_revision(row) if row else None

    async def delete_revision(self, revision_id: str) -> None:
        await self._db.execute(
            "DELETE FROM user_skill_revisions WHERE revision_id = ?",
            {"revision_id": revision_id},
        )

    async def delete_all_for_skill(self, owner_user_id: str, skill_id: str) -> None:
        await self._db.execute(
            "DELETE FROM user_skill_revisions WHERE owner_user_id = ? AND skill_id = ?",
            {"owner_user_id": owner_user_id, "skill_id": skill_id},
        )


def resolve_user_revision_archive_path(storage_root: str, revision: UserSkillRevision) -> Path:
    revision_root = user_skill_revisions_root(storage_root).resolve()
    archive = (revision_root / Path(revision.archive_path)).resolve()
    if not archive.is_relative_to(revision_root):
        raise SkillPackageWriteError(f"revision archive path escapes root: {revision.archive_path}")
    if not archive.exists():
        raise FileNotFoundError(f"revision archive missing: {revision.archive_path}")
    return archive


def snapshot_user_skill_revision_sync(
    storage_root: str,
    owner_user_id: str,
    skill_id: str,
    *,
    revision_id: str | None = None,
) -> tuple[str, str, str, str] | None:
    """Snapshot the live user skill directory into an immutable `.zip` archive."""
    if not owner_user_id or not is_valid_skill_id(skill_id):
        return None
    active_dir = user_skill_dir(storage_root, owner_user_id, skill_id)
    if not (active_dir / "SKILL.md").is_file():
        return None
    doc = load_skill_file(active_dir / "SKILL.md")
    version = valid_semver_core(doc.version) or doc.version or DEFAULT_SKILL_VERSION
    rev_id = revision_id or uuid4().hex
    rev_root = user_skill_revisions_root(storage_root)
    archive_path = rev_root / owner_user_id / skill_id / f"{rev_id}.zip"
    manifest = snapshot_package_to_zip(active_dir, archive_path)
    rel_path = archive_path.relative_to(rev_root).as_posix()
    return rev_id, version, manifest.package_digest, rel_path


async def prune_user_skill_revisions(
    storage_root: str,
    repository: UserSkillRevisionRepository,
    owner_user_id: str,
    skill_id: str,
    *,
    keep: int = DEFAULT_USER_REVISION_RETENTION,
) -> list[str]:
    """Best-effort removal of archived revisions older than *keep*."""
    if keep < 0:
        raise ValueError("keep must be non-negative")
    revisions = await repository.list_revisions(owner_user_id, skill_id)
    revision_root = user_skill_revisions_root(storage_root).resolve()
    removed: list[str] = []
    for revision in revisions[keep:]:
        archive = (revision_root / Path(revision.archive_path)).resolve()
        if not archive.is_relative_to(revision_root):
            logger.warning(
                "refuse to prune user skill revision outside root: %s",
                revision.archive_path,
            )
            continue
        try:
            await asyncio.to_thread(archive.unlink, True)
        except OSError as exc:
            logger.warning("failed to prune user skill revision %s: %s", revision.revision_id, exc)
            continue
        await repository.delete_revision(revision.revision_id)
        removed.append(revision.revision_id)
    return removed


async def record_user_skill_revision(
    storage_root: str,
    repository: UserSkillRevisionRepository | None,
    *,
    owner_user_id: str,
    skill_id: str,
    source: str,
    note: str = "",
    keep: int = DEFAULT_USER_REVISION_RETENTION,
) -> UserSkillRevision | None:
    """Snapshot live personal skill package, persist revision row, and prune old snapshots."""
    if repository is None:
        return None
    snapped = await asyncio.to_thread(
        snapshot_user_skill_revision_sync,
        storage_root,
        owner_user_id,
        skill_id,
    )
    if snapped is None:
        return None
    rev_id, version, digest, rel_path = snapped
    try:
        created = await repository.create_revision(
            owner_user_id=owner_user_id,
            skill_id=skill_id,
            version=version,
            package_digest=digest,
            archive_path=rel_path,
            source=source,
            note=note,
            revision_id=rev_id,
        )
    except Exception:
        archive = user_skill_revisions_root(storage_root) / rel_path
        await asyncio.to_thread(archive.unlink, True)
        raise
    await prune_user_skill_revisions(
        storage_root,
        repository,
        owner_user_id,
        skill_id,
        keep=keep,
    )
    return created


async def ensure_baseline_user_revision(
    storage_root: str,
    repository: UserSkillRevisionRepository | None,
    *,
    owner_user_id: str,
    skill_id: str,
    source: str = "skill_publish",
) -> UserSkillRevision | None:
    """Archive an existing pre-update skill if it has zero revision rows yet."""
    if repository is None:
        return None
    if await repository.count_for_skill(owner_user_id, skill_id) > 0:
        return None
    return await record_user_skill_revision(
        storage_root,
        repository,
        owner_user_id=owner_user_id,
        skill_id=skill_id,
        source=source,
        note="变更前基线快照",
    )


def purge_user_skill_revisions_disk(
    storage_root: str,
    owner_user_id: str,
    skill_id: str | None = None,
) -> None:
    """Delete archived `.zip` revisions for one personal skill or an entire user."""
    if not owner_user_id:
        return
    rev_root = user_skill_revisions_root(storage_root).resolve()
    target = (
        rev_root / owner_user_id / skill_id if skill_id is not None else rev_root / owner_user_id
    ).resolve()
    if not target.is_relative_to(rev_root) or target == rev_root:
        return
    shutil.rmtree(target, ignore_errors=True)


def _decode_text_preview(raw: bytes) -> str | None:
    if len(raw) > _MAX_COMPANION_DIFF_BYTES:
        return None
    if b"\x00" in raw[:_BINARY_SNIFF_BYTES]:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _compute_companion_text_diffs(
    archive: Path,
    active_dir: Path,
    modified_paths: tuple[str, ...],
    *,
    from_version: str,
    to_version: str,
) -> tuple[CompanionTextDiff, ...]:
    if not modified_paths or not active_dir.is_dir():
        return ()
    diffs: list[CompanionTextDiff] = []
    with zipfile.ZipFile(archive, "r") as zf:
        for rel in modified_paths[:_MAX_COMPANION_DIFF_FILES]:
            active_file = (active_dir / rel).resolve()
            if not active_file.is_relative_to(active_dir.resolve()) or not active_file.is_file():
                continue
            try:
                old_bytes = zf.read(rel)
                new_bytes = active_file.read_bytes()
            except (KeyError, OSError):
                continue
            old_text = _decode_text_preview(old_bytes)
            new_text = _decode_text_preview(new_bytes)
            if old_text is None or new_text is None:
                continue
            diff_text = "".join(
                difflib.unified_diff(
                    old_text.splitlines(keepends=True),
                    new_text.splitlines(keepends=True),
                    fromfile=f"{rel}@v{from_version or 'revision'}",
                    tofile=f"{rel}@v{to_version or 'current'}",
                )
            )
            truncated = False
            if len(diff_text) > _MAX_COMPANION_DIFF_CHARS:
                diff_text = diff_text[:_MAX_COMPANION_DIFF_CHARS] + "\n... (diff truncated)\n"
                truncated = True
            diffs.append(CompanionTextDiff(path=rel, diff_text=diff_text, truncated=truncated))
    return tuple(diffs)


def compute_user_revision_diff(
    storage_root: str,
    revision: UserSkillRevision,
) -> UserRevisionDiffResult:
    """Compute unified diff of ``SKILL.md`` plus companion changes and modified script diffs."""
    archive = resolve_user_revision_archive_path(storage_root, revision)
    rev_text = read_revision_skill_text(archive)
    rev_files = list_revision_file_digests(archive)

    active_dir = user_skill_dir(storage_root, revision.owner_user_id, revision.skill_id)
    if (active_dir / "SKILL.md").is_file():
        cur_text = (active_dir / "SKILL.md").read_text(encoding="utf-8", errors="replace")
        try:
            cur_version = parse_skill_document(cur_text, path=active_dir / "SKILL.md").version
        except Exception:  # noqa: BLE001
            cur_version = ""
        cur_files = {item.path: item.sha256 for item in build_package_manifest(active_dir).files}
    else:
        cur_text = ""
        cur_version = ""
        cur_files = {}

    pkg_diff = diff_skill_packages(
        rev_text,
        cur_text,
        rev_files,
        cur_files,
        from_label=f"{revision.skill_id}@v{revision.version or 'revision'}",
        to_label=f"{revision.skill_id}@v{cur_version or 'current'}",
        from_version=revision.version,
        to_version=cur_version,
    )
    comp_diffs = _compute_companion_text_diffs(
        archive,
        active_dir,
        pkg_diff.companions_modified,
        from_version=revision.version,
        to_version=cur_version,
    )
    return UserRevisionDiffResult(
        revision=revision,
        from_version=pkg_diff.from_version,
        to_version=pkg_diff.to_version,
        from_content=pkg_diff.from_content,
        to_content=pkg_diff.to_content,
        diff_text=pkg_diff.diff_text,
        companions_added=pkg_diff.companions_added,
        companions_removed=pkg_diff.companions_removed,
        companions_modified=pkg_diff.companions_modified,
        companion_diffs=comp_diffs,
    )


def read_user_revision_identity(
    storage_root: str,
    revision: UserSkillRevision,
) -> tuple[str | None, str]:
    """Read ``(raw_id, display_name)`` from a stored user revision archive."""
    archive = resolve_user_revision_archive_path(storage_root, revision)
    return extract_skill_frontmatter_identity(read_revision_skill_text(archive))


def rollback_user_skill_revision_sync(
    storage_root: str,
    revision: UserSkillRevision,
) -> SkillDocument:
    """Atomically restore a historical personal skill revision as a new bumped patch version."""
    archive = resolve_user_revision_archive_path(storage_root, revision)
    staging_parent = skills_tmp_root(storage_root)
    staging_parent.mkdir(parents=True, exist_ok=True)
    target_dir = user_skill_dir(storage_root, revision.owner_user_id, revision.skill_id)
    if not (target_dir / "SKILL.md").is_file():
        raise SkillInstallError(f"个人技能不存在：{revision.skill_id}")

    try:
        current_version = load_skill_file(target_dir / "SKILL.md").version
    except Exception:  # noqa: BLE001
        current_version = DEFAULT_SKILL_VERSION
    try:
        next_version = bump_version(
            valid_semver_core(current_version) or DEFAULT_SKILL_VERSION, "patch"
        )
    except SkillVersionError:
        next_version = bump_version(DEFAULT_SKILL_VERSION, "patch")

    with tempfile.TemporaryDirectory(prefix=f"{revision.skill_id}-urb-", dir=staging_parent) as tmp:
        staged_src = Path(tmp) / revision.skill_id
        extract_revision_archive(archive, staged_src)
        restored_md = staged_src / "SKILL.md"
        restored_text = restored_md.read_text(encoding="utf-8", errors="replace")
        normalized = set_frontmatter_fields(
            restored_text,
            {"id": revision.skill_id, "version": next_version},
        )
        _validate_or_raise(normalized, target_dir / "SKILL.md", require_description=True)
        restored_md.write_text(normalized, encoding="utf-8")
        atomic_replace_skill_package(
            staged_src,
            target_dir,
            overwrite=True,
            staging_dir=staging_parent,
            lock_key=f"user:{revision.owner_user_id}:{revision.skill_id}",
        )
    return load_skill_file(target_dir / "SKILL.md")
