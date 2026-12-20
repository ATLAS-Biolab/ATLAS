"""Persistence models for platform skill package revisions."""

from __future__ import annotations

import asyncio
import difflib
import logging
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.providers.storage import DatabaseAdapter
from core.skills.loader import load_skill_file, parse_skill_document
from core.skills.models import DEFAULT_SKILL_VERSION, SkillDocument
from core.skills.package_digest import build_package_manifest
from core.skills.package_write import (
    SkillPackageWriteError,
    SkillPackageWriteResult,
    atomic_replace_skill_package,
    extract_revision_archive,
    list_revision_file_digests,
    load_revision_skill_document,
    read_revision_skill_text,
)
from core.skills.paths import (
    locate_platform_skill_dir,
    platform_disabled_skills_root,
    platform_skill_lock_key,
    platform_skills_root,
    skill_revisions_root,
    skills_tmp_root,
)

PLATFORM_REVISION_SOURCES = frozenset(
    {
        "repo_reconcile",
        "admin_upload",
        "admin_edit",
        "change_request",
        "community_promote",
        "rollback",
        "system_reset",
    }
)
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PlatformSkillRevision:
    revision_id: str
    skill_id: str
    version: str
    package_digest: str
    archive_path: str
    source: str
    actor_user_id: str | None
    created_at: str


def _optional_text(value: object) -> str | None:
    return str(value) if value is not None and str(value) else None


def _revision_from_row(row: dict[str, Any]) -> PlatformSkillRevision:
    return PlatformSkillRevision(
        revision_id=str(row["revision_id"]),
        skill_id=str(row["skill_id"]),
        version=str(row["version"]),
        package_digest=str(row["package_digest"]),
        archive_path=str(row["archive_path"]),
        source=str(row["source"]),
        actor_user_id=_optional_text(row.get("actor_user_id")),
        created_at=str(row["created_at"]),
    )


class PlatformSkillRevisionRepository:
    def __init__(self, adapter: DatabaseAdapter) -> None:
        self._db = adapter

    async def create_revision(
        self,
        *,
        skill_id: str,
        version: str,
        package_digest: str,
        archive_path: str,
        source: str,
        actor_user_id: str | None = None,
        revision_id: str | None = None,
        created_at: str | None = None,
    ) -> PlatformSkillRevision:
        if source not in PLATFORM_REVISION_SOURCES:
            raise ValueError(f"invalid platform skill revision source: {source}")
        revision = PlatformSkillRevision(
            revision_id=revision_id or uuid4().hex,
            skill_id=skill_id,
            version=version,
            package_digest=package_digest,
            archive_path=archive_path,
            source=source,
            actor_user_id=actor_user_id,
            created_at=created_at or datetime.now(UTC).isoformat(),
        )
        await self._db.execute(
            """
            INSERT INTO platform_skill_revisions (
                revision_id, skill_id, version, package_digest, archive_path,
                source, actor_user_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            {
                "revision_id": revision.revision_id,
                "skill_id": revision.skill_id,
                "version": revision.version,
                "package_digest": revision.package_digest,
                "archive_path": revision.archive_path,
                "source": revision.source,
                "actor_user_id": revision.actor_user_id,
                "created_at": revision.created_at,
            },
        )
        return revision

    async def list_revisions(
        self, skill_id: str, *, limit: int | None = None
    ) -> list[PlatformSkillRevision]:
        params: dict[str, Any] = {"skill_id": skill_id}
        limit_sql = ""
        if limit is not None:
            if limit < 0:
                raise ValueError("limit must be non-negative")
            limit_sql = " LIMIT ?"
            params["limit"] = limit
        rows = await self._db.fetch_all(
            """
            SELECT * FROM platform_skill_revisions
            WHERE skill_id = ?
            ORDER BY created_at DESC, revision_id DESC
            """
            + limit_sql,
            params,
        )
        return [_revision_from_row(row) for row in rows]

    async def get_revision(self, skill_id: str, revision_id: str) -> PlatformSkillRevision | None:
        row = await self._db.fetch_one(
            """
            SELECT * FROM platform_skill_revisions
            WHERE skill_id = ? AND revision_id = ?
            """,
            {"skill_id": skill_id, "revision_id": revision_id},
        )
        return _revision_from_row(row) if row else None

    async def delete_revision(self, revision_id: str) -> None:
        await self._db.execute(
            "DELETE FROM platform_skill_revisions WHERE revision_id = ?",
            {"revision_id": revision_id},
        )


def _remove_revision_archive(archive: Path) -> None:
    if archive.is_dir():
        shutil.rmtree(archive)
    elif archive.exists():
        archive.unlink()


async def prune_platform_skill_revisions(
    storage_root: str,
    repository: PlatformSkillRevisionRepository,
    skill_id: str,
    *,
    keep: int = 5,
) -> list[str]:
    """Best-effort removal of revisions older than the retained package history."""
    if keep < 0:
        raise ValueError("keep must be non-negative")
    revisions = await repository.list_revisions(skill_id)
    revision_root = skill_revisions_root(storage_root).resolve()
    removed: list[str] = []
    for revision in revisions[keep:]:
        archive = (revision_root / Path(revision.archive_path)).resolve()
        if not archive.is_relative_to(revision_root):
            logger.warning(
                "refuse to prune platform skill revision outside root: %s",
                revision.archive_path,
            )
            continue
        try:
            await asyncio.to_thread(_remove_revision_archive, archive)
        except OSError as exc:
            logger.warning(
                "failed to prune platform skill revision %s: %s",
                revision.revision_id,
                exc,
            )
            continue
        await repository.delete_revision(revision.revision_id)
        removed.append(revision.revision_id)
    return removed


@dataclass(frozen=True, slots=True)
class PackageDiffResult:
    """Unified diff of ``SKILL.md`` plus companion-file change summary."""

    from_version: str
    to_version: str
    from_content: str
    to_content: str
    diff_text: str
    companions_added: tuple[str, ...]
    companions_removed: tuple[str, ...]
    companions_modified: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_version": self.from_version,
            "to_version": self.to_version,
            "from_content": self.from_content,
            "to_content": self.to_content,
            "diff_text": self.diff_text,
            "companions_added": list(self.companions_added),
            "companions_removed": list(self.companions_removed),
            "companions_modified": list(self.companions_modified),
        }


def diff_skill_packages(
    from_text: str,
    to_text: str,
    from_files: dict[str, str],
    to_files: dict[str, str],
    *,
    from_label: str,
    to_label: str,
    from_version: str = "",
    to_version: str = "",
) -> PackageDiffResult:
    """Compute unified diff of ``SKILL.md`` plus companion path additions/removals/edits."""
    diff_text = "".join(
        difflib.unified_diff(
            from_text.splitlines(keepends=True),
            to_text.splitlines(keepends=True),
            fromfile=from_label,
            tofile=to_label,
        )
    )
    from_comp = {k: v for k, v in from_files.items() if k != "SKILL.md"}
    to_comp = {k: v for k, v in to_files.items() if k != "SKILL.md"}
    added = tuple(sorted(set(to_comp) - set(from_comp)))
    removed = tuple(sorted(set(from_comp) - set(to_comp)))
    modified = tuple(
        sorted(path for path in set(from_comp) & set(to_comp) if from_comp[path] != to_comp[path])
    )
    return PackageDiffResult(
        from_version=from_version,
        to_version=to_version,
        from_content=from_text,
        to_content=to_text,
        diff_text=diff_text,
        companions_added=added,
        companions_removed=removed,
        companions_modified=modified,
    )


def resolve_revision_archive_path(storage_root: str, revision: PlatformSkillRevision) -> Path:
    revision_root = skill_revisions_root(storage_root).resolve()
    archive = (revision_root / Path(revision.archive_path)).resolve()
    if not archive.is_relative_to(revision_root):
        raise SkillPackageWriteError(f"revision archive path escapes root: {revision.archive_path}")
    if not archive.exists():
        raise FileNotFoundError(f"revision archive missing: {revision.archive_path}")
    return archive


def compute_platform_revision_diff(
    storage_root: str,
    revision: PlatformSkillRevision,
) -> PackageDiffResult:
    """Diff a stored platform skill revision against the currently active package."""
    archive = resolve_revision_archive_path(storage_root, revision)
    rev_text = read_revision_skill_text(archive)
    rev_files = list_revision_file_digests(archive)

    active_dir = locate_platform_skill_dir(storage_root, revision.skill_id, include_disabled=True)
    if active_dir is not None and (active_dir / "SKILL.md").is_file():
        cur_text = (active_dir / "SKILL.md").read_text(encoding="utf-8", errors="replace")
        try:
            cur_doc = parse_skill_document(cur_text, path=active_dir / "SKILL.md")
            cur_version = cur_doc.version
        except Exception:  # noqa: BLE001 — broken active YAML must not block diff/rollback recovery
            cur_version = ""
        cur_files = {item.path: item.sha256 for item in build_package_manifest(active_dir).files}
    else:
        cur_text = ""
        cur_version = ""
        cur_files = {}

    return diff_skill_packages(
        rev_text,
        cur_text,
        rev_files,
        cur_files,
        from_label=f"{revision.skill_id}@v{revision.version or 'revision'}",
        to_label=f"{revision.skill_id}@v{cur_version or 'current'}",
        from_version=revision.version,
        to_version=cur_version,
    )


@dataclass(frozen=True, slots=True)
class PlatformRollbackResult:
    skill: SkillDocument
    write_result: SkillPackageWriteResult
    new_revision_id: str | None = None
    new_revision_version: str | None = None
    new_revision_digest: str | None = None
    new_revision_archive_path: str | None = None


def rollback_platform_skill_revision(
    storage_root: str,
    revision: PlatformSkillRevision,
) -> PlatformRollbackResult:
    """Atomically restore a historical platform skill revision as the new active version."""
    from core.skills.sync import resolve_platform_publish_version, valid_semver_core
    from core.skills.versioning import set_frontmatter_fields

    archive = resolve_revision_archive_path(storage_root, revision)
    staging_parent = skills_tmp_root(storage_root)
    staging_parent.mkdir(parents=True, exist_ok=True)
    existing_dir = locate_platform_skill_dir(storage_root, revision.skill_id, include_disabled=True)

    with tempfile.TemporaryDirectory(prefix=f"{revision.skill_id}-rb-", dir=staging_parent) as tmp:
        staged_src = Path(tmp) / revision.skill_id
        extract_revision_archive(archive, staged_src)
        restored_md = staged_src / "SKILL.md"
        restored_text = restored_md.read_text(encoding="utf-8", errors="replace")
        try:
            restored_doc = parse_skill_document(restored_text, path=restored_md)
            updates: dict[str, Any] = {"id": revision.skill_id}
            if existing_dir is not None and (existing_dir / "SKILL.md").is_file():
                try:
                    current_version = load_skill_file(existing_dir / "SKILL.md").version
                except Exception:  # noqa: BLE001
                    current_version = DEFAULT_SKILL_VERSION
                updates["version"] = resolve_platform_publish_version(
                    restored_doc.version, current_version
                )
            normalized = set_frontmatter_fields(restored_text, updates)
            restored_md.write_text(normalized, encoding="utf-8")
            parse_skill_document(normalized, path=restored_md)
        except SkillPackageWriteError:
            raise
        except Exception as exc:  # noqa: BLE001 — malformed YAML in revision archive
            raise SkillPackageWriteError(f"invalid revision SKILL.md: {exc}") from exc
        disabled_root = platform_disabled_skills_root(storage_root).resolve()
        if existing_dir is not None and existing_dir.resolve().parent == disabled_root:
            target_dir = platform_disabled_skills_root(storage_root) / revision.skill_id
        else:
            target_dir = platform_skills_root(storage_root) / revision.skill_id

        new_rev_id = uuid4().hex if existing_dir is not None else None
        new_rev_path = (
            skill_revisions_root(storage_root) / revision.skill_id / f"{new_rev_id}.zip"
            if new_rev_id is not None
            else None
        )
        write_result = atomic_replace_skill_package(
            staged_src,
            target_dir,
            overwrite=True,
            revision_path=new_rev_path,
            staging_dir=staging_parent,
            lock_key=platform_skill_lock_key(storage_root, revision.skill_id),
            previous_active=existing_dir,
        )

    new_rev_version: str | None = None
    new_rev_digest: str | None = None
    new_rev_archive: str | None = None
    if new_rev_path is not None and write_result.previous_manifest is not None:
        try:
            new_rev_version = (
                valid_semver_core(load_revision_skill_document(new_rev_path).version)
                or DEFAULT_SKILL_VERSION
            )
        except Exception:  # noqa: BLE001
            new_rev_version = DEFAULT_SKILL_VERSION
        new_rev_digest = write_result.previous_manifest.package_digest
        new_rev_archive = new_rev_path.relative_to(skill_revisions_root(storage_root)).as_posix()
    else:
        new_rev_id = None

    return PlatformRollbackResult(
        skill=load_skill_file(target_dir / "SKILL.md"),
        write_result=write_result,
        new_revision_id=new_rev_id,
        new_revision_version=new_rev_version,
        new_revision_digest=new_rev_digest,
        new_revision_archive_path=new_rev_archive,
    )
