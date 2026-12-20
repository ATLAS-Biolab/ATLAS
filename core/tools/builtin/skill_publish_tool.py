"""Atomic personal skill publishing tool.

Publishes a complete skill folder from ``/workspace`` (e.g. ``/workspace/skills/<slug>``)
into the current user's personal skill library (``/skills/user/<skill_id>``).
"""

from __future__ import annotations

import asyncio
import json
import shutil
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

from core.resources import ResourceScope, ResourceScopeType
from core.resources.repository import DuplicateResourceSlugError, ResourceRepository
from core.skills.catalog_repo import (
    SkillCatalogRecord,
    SkillCatalogRepository,
    catalog_entry_key,
    record_to_skill_summary,
)
from core.skills.catalog_sync import sync_disk_skill_to_catalog
from core.skills.models import SkillVisibilityScope, as_skill_summary
from core.skills.user_publish import (
    SkillInstallError,
    SkillNameConflictError,
    UserSkillPublishResult,
    VersionBump,
    inspect_source_identity,
    publish_user_skill_directory_sync,
    resolve_workspace_skill_dir,
)
from core.skills.user_revisions import (
    UserSkillRevisionRepository,
    ensure_baseline_user_revision,
    record_user_skill_revision,
)
from core.skills.versioning import user_skill_dir
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.paths import PathEscapeError, user_scope

_VALID_BUMPS = frozenset({"patch", "minor", "major"})


def _error(summary: str, details: str) -> ToolOutput:
    return ToolOutput(summary=summary, details=details, details_format="text", is_error=True)


class SkillPublishTool:
    name = "skill_publish"
    description = (
        "Publish a /workspace skill folder atomically to /skills/user/<skill_id> "
        "(requires confirmation; leaves source intact). Syncs full package on update."
    )
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="confirm",
        timeout_seconds=120.0,
    )

    def __init__(
        self,
        *,
        skill_catalog: Any | None = None,
        user_skill_revisions: Any | None = None,
        resource_repository: Any | None = None,
    ) -> None:
        self._skill_catalog = skill_catalog
        self._user_skill_revisions = user_skill_revisions
        self._resource_repository = resource_repository

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "source_dir": {
                    "type": "string",
                    "description": (
                        "Skill folder under /workspace with SKILL.md and optional companions "
                        "(e.g. /workspace/skills/<slug>)"
                    ),
                },
                "skill_id": {
                    "type": "string",
                    "description": "Existing personal skill_id to update; omit to create new",
                },
                "version_bump": {
                    "type": "string",
                    "enum": ["patch", "minor", "major"],
                    "description": (
                        "Update semver bump (default patch; ignored if SKILL.md sets higher)"
                    ),
                },
                "note": {
                    "type": "string",
                    "description": "Short changelog summary",
                },
            },
            "required": ["source_dir"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return True

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        user_id = str(ctx.user_id or "").strip()
        if not user_id:
            yield _error("skill_publish rejected", "需要登录用户才能发布个人技能。")
            return

        source_raw = str(parameters.get("source_dir") or "").strip()
        raw_skill_id = parameters.get("skill_id")
        target_skill_id = str(raw_skill_id).strip() if raw_skill_id not in (None, "") else None
        raw_bump = str(parameters.get("version_bump") or "patch").strip().lower() or "patch"
        if raw_bump not in _VALID_BUMPS:
            yield _error(
                "invalid version_bump",
                f"version_bump 必须为 patch / minor / major，收到：{raw_bump}",
            )
            return
        version_bump: VersionBump = raw_bump  # type: ignore[assignment]
        note = str(parameters.get("note") or "").strip()

        workspace_scope = ctx.workspace_scope or user_scope(user_id)
        try:
            source_dir = await asyncio.to_thread(
                resolve_workspace_skill_dir,
                ctx.storage_root,
                workspace_scope,
                source_raw,
            )
            _, skill_name = await asyncio.to_thread(inspect_source_identity, source_dir)
        except (SkillInstallError, PathEscapeError) as exc:
            yield _error("invalid skill source_dir", str(exc))
            return

        services = ctx.tool_services
        skill_catalog = (
            self._skill_catalog if self._skill_catalog is not None else services.skill_catalog
        )
        catalog_repo = skill_catalog if isinstance(skill_catalog, SkillCatalogRepository) else None

        try:
            await _preflight_catalog_check(
                catalog_repo,
                user_id=user_id,
                skill_name=skill_name,
                target_skill_id=target_skill_id,
            )
        except SkillNameConflictError as exc:
            yield _error("skill name conflict", str(exc))
            return
        except SkillInstallError as exc:
            yield _error("skill_publish rejected", str(exc))
            return

        rev_port = (
            self._user_skill_revisions
            if self._user_skill_revisions is not None
            else services.user_skill_revisions
        )
        rev_repo = rev_port if isinstance(rev_port, UserSkillRevisionRepository) else None
        if target_skill_id is not None and rev_repo is not None:
            await ensure_baseline_user_revision(
                ctx.storage_root,
                rev_repo,
                owner_user_id=user_id,
                skill_id=target_skill_id,
                source="skill_publish",
            )

        try:
            result = await asyncio.to_thread(
                publish_user_skill_directory_sync,
                ctx.storage_root,
                user_id,
                source_dir,
                target_skill_id=target_skill_id,
                version_bump=version_bump,
                note=note,
            )
        except SkillInstallError as exc:
            yield _error("skill_publish failed", str(exc))
            return

        record: SkillCatalogRecord | None = None
        if catalog_repo is not None:
            try:
                record = await sync_disk_skill_to_catalog(
                    ctx.storage_root,
                    catalog_repo,
                    layer="user",
                    skill_id=result.skill.skill_id,
                    owner_user_id=user_id,
                    status="active",
                )
            except SkillNameConflictError as exc:
                if result.action == "created":
                    await asyncio.to_thread(
                        shutil.rmtree,
                        user_skill_dir(ctx.storage_root, user_id, result.skill.skill_id),
                        True,
                    )
                yield _error("skill name conflict", str(exc))
                return

        revision_id: str | None = None
        if rev_repo is not None and not result.unchanged:
            created_rev = await record_user_skill_revision(
                ctx.storage_root,
                rev_repo,
                owner_user_id=user_id,
                skill_id=result.skill.skill_id,
                source="skill_publish",
                note=note,
            )
            revision_id = created_rev.revision_id if created_rev is not None else None

        _refresh_session_skill_ports(ctx, result, record)
        await _sync_resource_binding(
            ctx,
            user_id,
            result,
            resource_repository=self._resource_repository,
        )
        yield _format_output(result, source_raw, revision_id=revision_id)


async def _preflight_catalog_check(
    catalog_repo: SkillCatalogRepository | None,
    *,
    user_id: str,
    skill_name: str,
    target_skill_id: str | None,
) -> None:
    if catalog_repo is None:
        return
    if target_skill_id is not None:
        existing = await catalog_repo.get(
            catalog_entry_key("user", target_skill_id, owner_user_id=user_id)
        )
        if existing is not None and existing.status == "deleted":
            raise SkillInstallError(
                f"个人技能 {target_skill_id} 已被删除，无法更新（如需新建请省略 skill_id）"
            )
        conflict = await catalog_repo.find_by_name(
            skill_name,
            layer="user",
            owner_user_id=user_id,
            exclude_skill_id=target_skill_id,
        )
        if conflict is not None:
            raise SkillNameConflictError(
                f"个人技能库已存在同名技能「{skill_name}」（ID: {conflict.skill_id}），请修改名称"
            )
        return

    conflict = await catalog_repo.find_by_name(
        skill_name,
        layer="user",
        owner_user_id=user_id,
    )
    if conflict is not None:
        raise SkillNameConflictError(
            f"个人技能库已存在同名技能「{skill_name}」（ID: {conflict.skill_id}）；"
            f'如需更新该技能请传入 skill_id="{conflict.skill_id}"，如需新建请修改 name。'
        )


def _refresh_session_skill_ports(
    ctx: ToolExecutionContext,
    result: UserSkillPublishResult,
    record: SkillCatalogRecord | None,
) -> None:
    """Update turn catalog so same-turn skill_get/skill_search/sandbox see the skill immediately."""
    skill_id = result.skill.skill_id
    catalog = ctx.turn_capabilities.catalog
    preloaded = catalog.user_skill_summaries
    updated_summaries: Any = ...
    if isinstance(preloaded, list):
        new_summary = (
            record_to_skill_summary(record, ctx.storage_root)
            if record is not None
            else replace(as_skill_summary(result.skill), layer="user")
        )
        updated = [
            item
            for item in preloaded
            if not (
                getattr(item, "skill_id", "") == skill_id and getattr(item, "layer", "") == "user"
            )
        ]
        updated.insert(0, new_summary)
        updated_summaries = updated

    vis_scope = catalog.skill_visibility_scope
    updated_vis: Any = ...
    if isinstance(vis_scope, SkillVisibilityScope):
        updated_vis = replace(
            vis_scope,
            enabled_user_ids=vis_scope.enabled_user_ids | {skill_id},
            disabled_user_ids=vis_scope.disabled_user_ids - {skill_id},
        )
    if updated_summaries is not ... or updated_vis is not ...:
        ctx.update_catalog_snapshot(
            user_skill_summaries=updated_summaries,
            skill_visibility_scope=updated_vis,
        )


async def _sync_resource_binding(
    ctx: ToolExecutionContext,
    user_id: str,
    result: UserSkillPublishResult,
    *,
    resource_repository: Any | None = None,
) -> None:
    """Keep user-layer ``resource_bindings`` in sync for Composer ``@`` mentions & renames."""
    repo = (
        resource_repository
        if resource_repository is not None
        else ctx.tool_services.resource_repository
    )
    if not isinstance(repo, ResourceRepository):
        return
    scope = ResourceScope(type=ResourceScopeType.USER, user_id=user_id)
    slug = result.skill.skill_id
    display_name = result.skill.name or slug
    try:
        await repo.create_binding(
            kind="skill",
            name=display_name,
            slug=slug,
            scope=scope,
            config={"skill_id": slug},
        )
    except DuplicateResourceSlugError:
        existing = await repo.find_by_slug(scope, slug, kind="skill")
        if existing is None:
            return
        updates: dict[str, Any] = {}
        if existing.name != display_name:
            updates["name"] = display_name
        if not existing.enabled:
            updates["enabled"] = 1
        if updates:
            await repo.update(existing.id, **updates)


def _format_output(
    result: UserSkillPublishResult,
    source_raw: str,
    *,
    revision_id: str | None = None,
) -> ToolOutput:
    skill = result.skill
    skill_root = f"/skills/user/{skill.skill_id}"
    payload: dict[str, Any] = {
        "action": result.action,
        "skill_id": skill.skill_id,
        "name": skill.name,
        "version": skill.version,
        "unchanged": result.unchanged,
        "skill_root": skill_root,
        "source_dir": source_raw,
        "files": list(result.files),
        "file_count": len(result.files),
        "package_digest": result.package_digest,
    }
    if revision_id is not None:
        payload["revision_id"] = revision_id
    if result.previous_version is not None:
        payload["previous_version"] = result.previous_version
    if result.note:
        payload["note"] = result.note

    if result.action == "unchanged":
        summary = f"skill unchanged: {skill.name} ({skill.skill_id} @ {skill.version})"
    elif result.action == "created":
        summary = f"published new skill: {skill.name} ({skill.skill_id} @ {skill.version})"
    else:
        summary = (
            f"updated skill: {skill.name} ({skill.skill_id} "
            f"{result.previous_version} → {skill.version})"
        )
    return ToolOutput(
        summary=summary,
        details=json.dumps(payload, ensure_ascii=False, indent=2),
        details_format="json",
        extra_data={
            "skill_id": skill.skill_id,
            "name": skill.name,
            "version": skill.version,
            "action": result.action,
            "unchanged": result.unchanged,
        },
    )
