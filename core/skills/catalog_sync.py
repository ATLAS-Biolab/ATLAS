"""Write-through synchronization and manual full reconcile between disk skills and DB catalog."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.providers.plugin_packs import get_pack_ownership_index
from core.skills.catalog_repo import (
    SkillCatalogRecord,
    SkillCatalogRepository,
    catalog_entry_key,
)
from core.skills.ids import is_valid_skill_id, normalize_skill_id
from core.skills.install import SkillNameConflictError, extract_skill_frontmatter_identity
from core.skills.loader import load_skill_summary
from core.skills.package_digest import inspect_skill_package
from core.skills.paths import (
    SYSTEM_TEMPLATE_SKILL_IDS,
    community_quarantine_root,
    community_skills_root,
    locate_community_skill_dir,
    locate_platform_skill_dir,
    platform_disabled_skills_root,
    platform_skills_root,
)
from core.skills.versioning import user_skill_dir
from core.tools.paths import storage_base

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReconcileReport:
    upserted: int = 0
    removed: int = 0
    platform: int = 0
    community: int = 0
    user: int = 0
    project: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "upserted": self.upserted,
            "removed": self.removed,
            "platform": self.platform,
            "community": self.community,
            "user": self.user,
            "project": self.project,
        }


def _record_from_skill_dir(
    skill_dir: Path,
    *,
    layer: str,
    owner_user_id: str | None = None,
    project_id: str | None = None,
    status: str = "active",
    status_reason: str | None = None,
    source_skill_id: str | None = None,
    promoted_from: str | None = None,
) -> SkillCatalogRecord | None:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    try:
        summary = load_skill_summary(skill_md)
    except Exception:  # noqa: BLE001 — skip malformed skill files during scan
        logger.warning("skip malformed SKILL.md during catalog sync: %s", skill_md, exc_info=True)
        return None
    skill_id = skill_dir.name
    if summary.visibility != "public":
        return None
    digest, has_companions, updated_at_opt = inspect_skill_package(skill_dir)
    updated_at = updated_at_opt or ""
    visibility = "public"
    entry_key = catalog_entry_key(
        layer,
        skill_id,
        owner_user_id=owner_user_id,
        project_id=project_id,
    )
    return SkillCatalogRecord(
        entry_key=entry_key,
        skill_id=skill_id,
        layer=layer,
        owner_user_id=owner_user_id,
        project_id=project_id,
        name=summary.name or skill_id,
        description=summary.description or "",
        tags=tuple(summary.tags),
        triggers=tuple(summary.triggers),
        requires=tuple(summary.requires),
        version=summary.version,
        priority=summary.priority,
        visibility=visibility,
        status=status,
        status_reason=status_reason,
        is_system_template=(layer == "platform" and skill_id in SYSTEM_TEMPLATE_SKILL_IDS),
        source_skill_id=source_skill_id,
        forked_from=summary.forked_from,
        promoted_from=promoted_from,
        package_digest=digest,
        has_companions=has_companions,
        created_at=updated_at,
        updated_at=updated_at,
    )


def _locate_skill_dir(
    storage_root: str,
    *,
    layer: str,
    skill_id: str,
    owner_user_id: str | None = None,
    project_id: str | None = None,
) -> Path | None:
    if layer == "platform":
        return locate_platform_skill_dir(storage_root, skill_id, include_disabled=True)
    if layer == "community":
        return locate_community_skill_dir(storage_root, skill_id, include_quarantine=True)
    if layer == "user":
        if not owner_user_id:
            return None
        candidate = user_skill_dir(storage_root, owner_user_id, skill_id)
        return candidate if (candidate / "SKILL.md").is_file() else None
    del project_id
    return None


async def resolve_skill_install_target(
    catalog_repo: SkillCatalogRepository | None,
    content: str,
    *,
    layer: str,
    owner_user_id: str | None = None,
    overwrite: bool = False,
    explicit_skill_id: str | None = None,
) -> tuple[str | None, bool]:
    """Resolve ``(target_skill_id, auto_generate_id)`` enforcing scope name uniqueness.

    Rules:
    - ``explicit_skill_id`` updates that exact skill in place (ID immutable) after
      verifying its readable ``name`` does not collide with another active skill
      in the same scope.
    - ``overwrite=True`` matches an existing active skill by frontmatter ``id``
      first, then by case-insensitive ``name`` in the same scope, reusing its
      immutable ``skill_id``; if none exists, mints a new ``sk_<12>``.
    - ``overwrite=False`` rejects duplicate active ``name`` in the same scope
      with ``SkillNameConflictError``, otherwise mints a new ``sk_<12>``.
    """
    raw_id, name = extract_skill_frontmatter_identity(content)
    scope_label = "平台技能库" if layer == "platform" else "个人技能库"

    if explicit_skill_id is not None:
        if catalog_repo is not None:
            conflict = await catalog_repo.find_by_name(
                name,
                layer=layer,
                owner_user_id=owner_user_id,
                exclude_skill_id=explicit_skill_id,
            )
            if conflict is not None:
                raise SkillNameConflictError(
                    f"{scope_label}已存在同名技能「{name}」（ID: {conflict.skill_id}），请修改名称"
                )
        return explicit_skill_id, False

    if catalog_repo is None:
        return None, False

    if overwrite:
        existing: SkillCatalogRecord | None = None
        if raw_id:
            norm = normalize_skill_id(raw_id)
            if is_valid_skill_id(norm):
                candidate = await catalog_repo.get(
                    catalog_entry_key(layer, norm, owner_user_id=owner_user_id)
                )
                if candidate is not None and candidate.status != "deleted":
                    existing = candidate
        if existing is None:
            existing = await catalog_repo.find_by_name(
                name,
                layer=layer,
                owner_user_id=owner_user_id,
            )
        if existing is not None:
            conflict = await catalog_repo.find_by_name(
                name,
                layer=layer,
                owner_user_id=owner_user_id,
                exclude_skill_id=existing.skill_id,
            )
            if conflict is not None:
                raise SkillNameConflictError(
                    f"{scope_label}已存在同名技能「{name}」（ID: {conflict.skill_id}），请修改名称"
                )
            return existing.skill_id, False
        return None, True

    conflict = await catalog_repo.find_by_name(
        name,
        layer=layer,
        owner_user_id=owner_user_id,
    )
    if conflict is not None:
        raise SkillNameConflictError(f"{scope_label}已存在同名技能「{name}」，请修改名称或勾选覆盖")
    return None, True


async def sync_disk_skill_to_catalog(
    storage_root: str,
    catalog_repo: SkillCatalogRepository | None,
    *,
    layer: str,
    skill_id: str,
    owner_user_id: str | None = None,
    project_id: str | None = None,
    status: str | None = None,
    status_reason: str | None = None,
    source_skill_id: str | None = None,
    promoted_from: str | None = None,
) -> SkillCatalogRecord | None:
    """Write-through sync of a single skill directory into ``skill_catalog``."""
    if catalog_repo is None:
        return None
    entry_key = catalog_entry_key(
        layer,
        skill_id,
        owner_user_id=owner_user_id,
        project_id=project_id,
    )
    existing = await catalog_repo.get(entry_key)
    effective_status = (
        status
        if status is not None
        else (
            existing.status
            if existing is not None
            else ("published" if layer == "community" else "active")
        )
    )
    effective_reason = (
        status_reason
        if status_reason is not None
        else (
            None
            if status in {"active", "published"}
            else (existing.status_reason if existing is not None else None)
        )
    )

    def _read_sync() -> SkillCatalogRecord | None:
        skill_dir = _locate_skill_dir(
            storage_root,
            layer=layer,
            skill_id=skill_id,
            owner_user_id=owner_user_id,
            project_id=project_id,
        )
        if skill_dir is None:
            return None
        return _record_from_skill_dir(
            skill_dir,
            layer=layer,
            owner_user_id=owner_user_id,
            project_id=project_id,
            status=effective_status,
            status_reason=effective_reason,
            source_skill_id=source_skill_id,
            promoted_from=promoted_from,
        )

    record = await asyncio.to_thread(_read_sync)
    if record is None:
        if existing is not None:
            fallback = "unpublished" if layer == "community" else "deleted"
            return await catalog_repo.set_status(entry_key, fallback)
        return None
    return await catalog_repo.upsert(record)


def scan_disk_skill_records(storage_root: str) -> list[SkillCatalogRecord]:
    """Scan all runtime skill directories on disk (pure sync; run in worker thread)."""
    base = storage_base(storage_root)
    pack_owned = get_pack_ownership_index().claimed_skill_ids
    records: dict[str, SkillCatalogRecord] = {}

    # 1. Platform skills: runtime platform/ + platform-disabled/.
    platform_roots: list[tuple[Path, str]] = [
        (platform_skills_root(storage_root), "active"),
        (platform_disabled_skills_root(storage_root), "disabled"),
    ]
    seen_platform_ids: set[str] = set()
    for root, default_status in platform_roots:
        if not root.is_dir():
            continue
        for skill_md in sorted(root.glob("*/SKILL.md")):
            skill_dir = skill_md.parent
            if skill_dir.name.startswith(".") or skill_dir.is_symlink():
                continue
            if skill_dir.name in pack_owned or skill_dir.name in seen_platform_ids:
                continue
            rec = _record_from_skill_dir(skill_dir, layer="platform", status=default_status)
            if rec is not None:
                seen_platform_ids.add(skill_dir.name)
                records[rec.entry_key] = rec

    # 2. Community skills: skills/community/<id>/ + skills/community-quarantine/<id>/
    seen_community_ids: set[str] = set()
    for comm_root, default_status in (
        (community_skills_root(storage_root), "published"),
        (community_quarantine_root(storage_root), "taken_down"),
    ):
        if not comm_root.is_dir():
            continue
        for skill_md in sorted(comm_root.glob("*/SKILL.md")):
            skill_dir = skill_md.parent
            if skill_dir.name.startswith(".") or skill_dir.is_symlink():
                continue
            if skill_dir.name in seen_community_ids:
                continue
            rec = _record_from_skill_dir(skill_dir, layer="community", status=default_status)
            if rec is not None:
                seen_community_ids.add(skill_dir.name)
                records[rec.entry_key] = rec

    # 3. User skills: users/<uid>/skills/<id>/
    users_root = base / "users"
    if users_root.is_dir():
        for user_dir in sorted(users_root.iterdir()):
            skills_dir = user_dir / "skills"
            if not user_dir.is_dir() or user_dir.name.startswith(".") or not skills_dir.is_dir():
                continue
            uid = user_dir.name
            for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
                skill_dir = skill_md.parent
                if skill_dir.name.startswith(".") or skill_dir.is_symlink():
                    continue
                if skill_dir.name in pack_owned:
                    continue
                rec = _record_from_skill_dir(
                    skill_dir,
                    layer="user",
                    owner_user_id=uid,
                    status="active",
                )
                if rec is not None:
                    records[rec.entry_key] = rec

    return list(records.values())


def _reconcile_physical_isolation(
    storage_root: str,
    actions: list[tuple[str, str, bool]],
) -> None:
    """Self-heal disk isolation mismatches (e.g. legacy disabled/taken-down packs)."""
    from core.skills.community import (
        CommunitySkillError,
        quarantine_community_skill,
        restore_quarantined_community_skill,
    )
    from core.skills.sync import SkillSyncError, set_platform_skill_physical_enabled

    for layer, skill_id, active in actions:
        try:
            if layer == "platform":
                set_platform_skill_physical_enabled(storage_root, skill_id, enabled=active)
            elif layer == "community":
                if active:
                    restore_quarantined_community_skill(storage_root, skill_id)
                else:
                    quarantine_community_skill(storage_root, skill_id)
        except (OSError, SkillSyncError, CommunitySkillError):
            logger.warning(
                "failed to reconcile physical isolation for %s/%s (active=%s)",
                layer,
                skill_id,
                active,
                exc_info=True,
            )


async def reconcile_skill_catalog(
    storage_root: str,
    catalog_repo: SkillCatalogRepository,
    *,
    community_repo: Any | None = None,
    scan_runner: Callable[..., Awaitable[Any]] | None = None,
) -> ReconcileReport:
    """Reconcile on-disk skill directories into ``skill_catalog`` (preserving admin statuses)."""
    runner = scan_runner or asyncio.to_thread
    disk_records = await runner(scan_disk_skill_records, storage_root)
    existing_rows = {
        row.entry_key: row for row in await catalog_repo.list_all(include_deleted=True)
    }

    community_meta: dict[str, Any] = {}
    if community_repo is not None:
        for listing in await community_repo.list_all(include_all_statuses=True):
            community_meta[listing.skill_id] = listing

    # Mark missing disk entries deleted/unpublished BEFORE upserts so replacing
    # an old skill directory with a new skill_id reusing the same name never hits
    # uq_skill_catalog_{platform,user}_name (never erase taken_down audit state).
    disk_keys = {rec.entry_key for rec in disk_records}
    removed = 0
    for key, old in existing_rows.items():
        if key in disk_keys:
            continue
        if old.layer == "community":
            if old.status == "published":
                await catalog_repo.set_status(key, "unpublished")
                removed += 1
        elif old.status != "deleted":
            await catalog_repo.set_status(key, "deleted")
            removed += 1

    counts = {"platform": 0, "community": 0, "user": 0, "project": 0}
    upserted = 0
    seen_platform_names: set[str] = set()
    seen_user_names: set[tuple[str, str]] = set()
    physical_actions: list[tuple[str, str, bool]] = []

    # Update existing rows first so migration stubs (temporary name == skill_id)
    # resolve to their real display names before new rows are inserted.
    ordered_disk_records = sorted(
        disk_records,
        key=lambda r: (0 if r.entry_key in existing_rows else 1, r.entry_key),
    )

    for rec in ordered_disk_records:
        existing = existing_rows.get(rec.entry_key)
        status = rec.status
        status_reason = existing.status_reason if existing is not None else None
        owner_user_id = rec.owner_user_id
        source_skill_id = existing.source_skill_id if existing is not None else rec.source_skill_id
        promoted_from = existing.promoted_from if existing is not None else rec.promoted_from

        if rec.layer == "platform":
            if existing is not None and existing.status == "deleted":
                status = "deleted"
            elif (existing is not None and existing.status == "disabled") or (
                existing is None and rec.status == "disabled"
            ):
                status = "disabled"
            else:
                status = "active"
            if rec.visibility == "public":
                if status in {"disabled", "deleted"} and rec.status == "active":
                    physical_actions.append(("platform", rec.skill_id, False))
                elif status == "active" and rec.status == "disabled":
                    physical_actions.append(("platform", rec.skill_id, True))
            if status != "deleted":
                lname = rec.name.strip().lower()
                if lname in seen_platform_names:
                    # Avoid unique-index crash if an external disk drop duplicated a platform name.
                    logger.warning(
                        "reconcile skipping duplicate platform skill name %r (%s)",
                        rec.name,
                        rec.skill_id,
                    )
                    continue
                seen_platform_names.add(lname)
        elif rec.layer == "community":
            listing = community_meta.get(rec.skill_id)
            if listing is not None:
                owner_user_id = listing.publisher_user_id
                source_skill_id = listing.source_skill_id or source_skill_id
                status = listing.status
                status_reason = listing.status_reason
            elif existing is not None:
                owner_user_id = existing.owner_user_id
                status = existing.status
            if status == "taken_down" and rec.status == "published":
                physical_actions.append(("community", rec.skill_id, False))
            elif status == "published" and rec.status == "taken_down":
                physical_actions.append(("community", rec.skill_id, True))
        elif rec.layer == "user" and status != "deleted":
            ukey = (owner_user_id or "", rec.name.strip().lower())
            if ukey in seen_user_names:
                logger.warning(
                    "reconcile skipping duplicate user skill name %r (%s/%s)",
                    rec.name,
                    owner_user_id,
                    rec.skill_id,
                )
                continue
            seen_user_names.add(ukey)

        merged = SkillCatalogRecord(
            entry_key=rec.entry_key,
            skill_id=rec.skill_id,
            layer=rec.layer,
            owner_user_id=owner_user_id,
            project_id=rec.project_id,
            name=rec.name,
            description=rec.description,
            tags=rec.tags,
            triggers=rec.triggers,
            requires=rec.requires,
            version=rec.version,
            priority=rec.priority,
            visibility=rec.visibility,
            status=status,
            status_reason=status_reason,
            is_system_template=rec.is_system_template,
            source_skill_id=source_skill_id,
            forked_from=rec.forked_from,
            promoted_from=promoted_from,
            package_digest=rec.package_digest,
            has_companions=rec.has_companions,
            created_at=(existing.created_at if existing is not None else rec.created_at),
            updated_at=rec.updated_at,
        )
        try:
            await catalog_repo.upsert(merged)
        except SkillNameConflictError:
            logger.warning(
                "reconcile skipping conflicting skill name %r (%s/%s)",
                rec.name,
                rec.layer,
                rec.skill_id,
            )
            continue
        upserted += 1
        if status != "deleted":
            counts[rec.layer] = counts.get(rec.layer, 0) + 1

    if physical_actions:
        await runner(_reconcile_physical_isolation, storage_root, physical_actions)

    return ReconcileReport(
        upserted=upserted,
        removed=removed,
        platform=counts["platform"],
        community=counts["community"],
        user=counts["user"],
        project=counts["project"],
    )
