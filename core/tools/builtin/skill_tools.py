"""Skill get tool — load one SKILL.md (L2) and disclose companions (L3)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Collection, Sequence
from pathlib import Path
from typing import Any

from core.resources.skill_requirements import (
    RequirementOutcome,
    SkillRequirementActivator,
    requirement_hint,
    unavailable_outcomes,
)
from core.skills.loader import load_skill_file, load_skills
from core.skills.models import SkillDocument, SkillMeta
from core.skills.mounts import skill_virtual_root
from core.skills.package_digest import build_package_manifest
from core.skills.resolver import (
    layer_display_label,
    resolve_active_skill_pool,
    resolve_skill_for_policy,
)
from core.skills.user_revisions import (
    UserSkillRevisionRepository,
    compute_user_revision_diff,
)
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput

_COMPANION_SKIP_DIRS = frozenset({"versions", "__pycache__", ".git", ".memory"})
_COMPANION_SKIP_FILES = frozenset({".DS_Store", "Thumbs.db"})

_COMPANION_HINT = (
    "Companions live under skill_root (read-only: /skills/...). "
    "cd to skill_root then use relative scripts/... paths, or pass companions[].workspace_path "
    "to file_read / bash. Do not rewrite companion scripts into /workspace."
)


class SkillGetTool:
    name = "skill_get"
    description = (
        "Load a skill's SKILL.md and /skills/... companion paths (read-only; works even if "
        "absent from a truncated [Available skills] catalog)."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=False,
        permission_tier="auto",
        timeout_seconds=60.0,
    )

    def __init__(self, *, user_skill_revisions: Any | None = None) -> None:
        self._user_skill_revisions = user_skill_revisions

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "skill_id": {
                    "type": "string",
                    "description": "Readable skill name or exact skill_id",
                },
                "body_mode": {
                    "type": "string",
                    "enum": ["full", "summary"],
                    "default": "full",
                },
                "include_revisions": {
                    "type": "boolean",
                    "description": "Personal skills only: list archived revisions",
                },
                "revision_id": {
                    "type": "string",
                    "description": "Personal skills only: diff archived revision vs current",
                },
            },
            "required": ["skill_id"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        # Backward-compat: reject removed list action with a pointer to catalog/search.
        if str(parameters.get("action") or "").strip().lower() == "list":
            yield ToolOutput(
                summary="skill_get list removed",
                details=(
                    "skill_get no longer lists skills. Use the [Available skills] "
                    "catalog in the system prompt, or skill_search(query=...), then "
                    "call skill_get(skill_id=...)."
                ),
                details_format="text",
                is_error=True,
                extra_data={"skip_usage": True},
            )
            return

        body_mode = str(parameters.get("body_mode") or "full")
        identifier = str(parameters.get("skill_id") or parameters.get("skill") or "").strip()
        if not identifier:
            yield ToolOutput(
                summary="skill_id required",
                details="Pass a skill name or exact skill_id from the catalog or skill_search.",
                details_format="text",
                is_error=True,
                extra_data={"skip_usage": True},
            )
            return

        caps = ctx.turn_capabilities
        policy = caps.policy_evaluator
        if policy is not None and getattr(policy, "skills_mode", None) == "none":
            yield ToolOutput(
                summary="skill denied",
                details=f"skill {identifier} is not allowed for this agent",
                is_error=True,
            )
            return

        extra_roots = _plugin_skill_roots(caps.catalog.plugin_skill_roots)
        preloaded_skills = resolve_active_skill_pool(ctx.ports)
        status, skill, payload = await asyncio.to_thread(
            _load_skill_payload_sync,
            ctx.storage_root,
            ctx.workspace_scope,
            identifier,
            ctx.user_id,
            body_mode=body_mode,
            disabled_keys=caps.catalog.skill_disabled_keys,
            extra_roots=extra_roots,
            preloaded_skills=preloaded_skills,
            policy=policy,
        )
        if status == "denied":
            denied_id = str(payload.get("denied_id") or identifier)
            yield ToolOutput(
                summary="skill denied",
                details=f"skill {denied_id} is not allowed for this agent",
                is_error=True,
            )
            return
        if status == "ambiguous":
            yield ToolOutput(
                summary="ambiguous skill name",
                details=json.dumps(payload, ensure_ascii=False, indent=2),
                details_format="json",
                is_error=True,
                extra_data={"skip_usage": True},
            )
            return
        if status != "found" or skill is None:
            yield ToolOutput(
                summary="skill not found",
                details=(
                    f"Error: skill '{identifier}' was not found or is currently disabled. "
                    "Check the [Available skills] catalog or call skill_search to see enabled skills."
                ),
                details_format="text",
                is_error=True,
                extra_data={"skip_usage": True},
            )
            return
        if skill.requires:
            # Skill × MCP (5.7f): mount declared resources on the live session so
            # the model can call mcp__<slug>__* from the next iteration.
            outcomes = await _activate_requirements(skill, ctx)
            payload["requirements"] = [outcome.to_payload() for outcome in outcomes]
            payload["requirement_hint"] = requirement_hint(outcomes)
        include_revisions = bool(parameters.get("include_revisions"))
        raw_rev_id = str(parameters.get("revision_id") or "").strip()
        await _attach_user_skill_revisions(
            payload,
            skill,
            ctx,
            include_revisions=include_revisions,
            revision_id=raw_rev_id or None,
            bound_revisions=self._user_skill_revisions,
        )
        display_name = (skill.name or "").strip() or skill.skill_id
        yield ToolOutput(
            summary=display_name,
            details=json.dumps(payload, ensure_ascii=False, indent=2),
            details_format="json",
            extra_data={
                "skill_id": skill.skill_id,
                "skill_name": display_name,
                "skill_version": skill.version,
            },
        )

    async def resolve_policy_targets(
        self,
        params: dict[str, Any],
        *,
        policy: Any,
        ports: dict[str, Any],
        user_context: dict[str, Any],
    ) -> tuple[str, ...] | None:
        """Resolve readable skill names to canonical skill_ids for RbacPermissionHook."""
        identifier = str(params.get("skill_id") or params.get("skill") or "").strip()
        if not identifier:
            return ()
        if getattr(policy, "skills_mode", None) == "none":
            return (identifier,)

        pool = resolve_active_skill_pool(ports)
        if pool is None:
            storage_root = str(
                user_context.get("storage_root") or ports.get("_storage_root") or ""
            ).strip()
            if not storage_root:
                return None
            scope = ports.get("workspace_scope") or user_context.get("workspace_scope")
            user_id_raw = user_context.get("user_id")
            user_id = str(user_id_raw).strip() if user_id_raw else None
            disabled_keys = ports.get("skill_disabled_keys")
            extra_roots = _plugin_skill_roots(ports)
            pool = await asyncio.to_thread(
                load_skills,
                storage_root,
                scope,
                user_id=user_id,
                disabled_keys=disabled_keys,
                extra_roots=extra_roots,
            )

        resolution, denied_target = resolve_skill_for_policy(identifier, pool, policy)
        if denied_target is not None:
            return (denied_target,)
        if resolution.status == "found" and resolution.skill is not None:
            return (resolution.skill.skill_id,)
        # Ambiguous allowed names fail validation in SkillGetTool; skip spurious ask prompts.
        if resolution.status == "ambiguous":
            return ()
        return (identifier,)


def list_skill_companions(
    skill_dir: Path,
    *,
    skill_root: str | None = None,
    storage_root: str | None = None,
    scope=None,
) -> list[dict[str, str | int]]:
    """List non-SKILL.md files under a skill directory (L3 progressive disclosure).

    When ``skill_root`` is set (sandbox virtual root), ``workspace_path`` uses that
    prefix. Legacy ``storage_root``/``scope`` args are accepted but ignored for path
    mapping — host paths must not leak to the model.
    """
    del storage_root, scope
    if not skill_dir.is_dir():
        return []
    out: list[dict[str, str | int]] = []
    for path in sorted(skill_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(skill_dir)
        if any(part in _COMPANION_SKIP_DIRS for part in rel.parts):
            continue
        if path.name in _COMPANION_SKIP_FILES:
            continue
        if rel.as_posix() == "SKILL.md":
            continue
        entry: dict[str, str | int] = {
            "path": rel.as_posix(),
            "size": path.stat().st_size,
        }
        if skill_root:
            entry["workspace_path"] = f"{skill_root.rstrip('/')}/{rel.as_posix()}"
        out.append(entry)
    return out


def _load_skill_payload_sync(
    storage_root: str,
    scope,
    identifier: str,
    user_id: str | None,
    *,
    body_mode: str,
    disabled_keys: Collection[str] | None,
    extra_roots: Collection[Path] | None,
    preloaded_skills: Sequence[SkillMeta] | None = None,
    policy=None,
) -> tuple[str, SkillDocument | None, dict]:
    if preloaded_skills is not None:
        pool: Sequence[SkillMeta] = preloaded_skills
    else:
        pool = load_skills(
            storage_root,
            scope,
            user_id=user_id,
            disabled_keys=disabled_keys,
            extra_roots=extra_roots,
        )
    resolution, denied_target = resolve_skill_for_policy(identifier, pool, policy)
    if denied_target is not None:
        return "denied", None, {"denied_id": denied_target}
    if resolution.status == "ambiguous":
        return (
            "ambiguous",
            None,
            {
                "error": (
                    f"Multiple enabled skills share the name '{identifier}'. "
                    "Call skill_get(skill_id=...) with one of the exact skill_id values below."
                ),
                "candidates": [
                    {
                        "skill_id": cand.skill_id,
                        "name": cand.name,
                        "layer": layer_display_label(getattr(cand, "layer", ""))
                        or getattr(cand, "layer", ""),
                        "author": getattr(cand, "author", ""),
                        "description": cand.description,
                    }
                    for cand in resolution.candidates
                ],
            },
        )
    if resolution.status != "found" or resolution.skill is None:
        return "not_found", None, {}

    matched = resolution.skill
    skill_path = _resolve_live_skill_path(matched, storage_root)
    if skill_path is None or not skill_path.is_file():
        return "not_found", None, {}
    skill = load_skill_file(skill_path)
    if skill.visibility != "public":
        return "not_found", None, {}

    skill_dir = skill.path.parent
    skill_root = skill_virtual_root(
        skill_dir,
        skill.skill_id,
        storage_root=storage_root,
        user_id=user_id,
    )
    body = skill.body if body_mode == "full" else _summarize_body(skill.body)
    companions = list_skill_companions(skill_dir, skill_root=skill_root)
    layer = layer_display_label(getattr(matched, "layer", "")) or getattr(matched, "layer", "")
    payload: dict = {
        "skill_id": skill.skill_id,
        "name": skill.name,
        "version": skill.version,
        "description": skill.description,
        "tags": skill.tags,
        "body": body,
        "companions": companions,
        "companion_hint": _COMPANION_HINT if companions else "No companion files beside SKILL.md.",
    }
    if layer:
        payload["layer"] = layer
    if skill_root:
        payload["skill_root"] = skill_root
    return "found", skill, payload


def _resolve_live_skill_path(skill: SkillMeta, storage_root: str) -> Path | None:
    """Resolve the on-disk SKILL.md path (falling back to bundled repo for platform skills)."""
    del storage_root
    if skill.path.is_file():
        return skill.path
    if getattr(skill, "layer", "") == "platform":
        from core.paths import project_root

        bundled = project_root() / "public" / "skills" / skill.skill_id / "SKILL.md"
        if bundled.is_file():
            return bundled
    return None


async def _activate_requirements(
    skill: SkillDocument, ctx: ToolExecutionContext
) -> list[RequirementOutcome]:
    activator = ctx.turn_capabilities.skill_requirement_activator
    if not isinstance(activator, SkillRequirementActivator):
        return unavailable_outcomes(skill.requires)
    return await activator.activate(skill.requires)


def _summarize_body(body: str, *, max_chars: int = 400) -> str:
    text = body.strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3] + "..."


async def _attach_user_skill_revisions(
    payload: dict,
    skill: SkillDocument,
    ctx: ToolExecutionContext,
    *,
    include_revisions: bool,
    revision_id: str | None,
    bound_revisions: Any | None = None,
) -> None:
    """Attach whole-package revision metadata/diffs for the owner's personal skill."""
    skill_root = str(payload.get("skill_root") or "")
    if not ctx.user_id or not skill_root.startswith("/skills/user/"):
        return
    rev_repo = (
        bound_revisions if bound_revisions is not None else ctx.tool_services.user_skill_revisions
    )
    if not isinstance(rev_repo, UserSkillRevisionRepository):
        return
    if not include_revisions and not revision_id:
        count = await rev_repo.count_for_skill(ctx.user_id, skill.skill_id)
        if count > 0:
            payload["revision_count"] = count
        return

    revs = await rev_repo.list_revisions(ctx.user_id, skill.skill_id)
    payload["revision_count"] = len(revs)
    current_digest = await asyncio.to_thread(
        lambda: build_package_manifest(skill.path.parent).package_digest
    )
    current_rev_id: str | None = None
    for rev in revs:
        if rev.package_digest == current_digest and (
            not skill.version or rev.version == skill.version
        ):
            current_rev_id = rev.revision_id
            break
    if include_revisions:
        payload["revisions"] = [
            rev.to_dict(is_current=(rev.revision_id == current_rev_id)) for rev in revs
        ]
    if revision_id:
        found = next((rev for rev in revs if rev.revision_id == revision_id), None)
        if found is None:
            payload["revision_diff_error"] = f"revision '{revision_id}' not found"
            return
        try:
            diff = await asyncio.to_thread(
                compute_user_revision_diff,
                ctx.storage_root,
                found,
            )
        except Exception as exc:  # noqa: BLE001
            payload["revision_diff_error"] = str(exc)
            return
        payload["revision_diff"] = {
            "revision": diff.revision.to_dict(is_current=(found.revision_id == current_rev_id)),
            "from_version": diff.from_version,
            "to_version": diff.to_version,
            "diff_text": diff.diff_text,
            "companions_added": list(diff.companions_added),
            "companions_removed": list(diff.companions_removed),
            "companions_modified": list(diff.companions_modified),
            "companion_diffs": [item.to_dict() for item in diff.companion_diffs],
        }


def _plugin_skill_roots(source: object) -> list[Path]:
    raw_items = source.get("plugin_skill_roots") if isinstance(source, dict) else source
    roots: list[Path] = []
    for item in raw_items or ():
        path = Path(item)
        if path.is_dir():
            roots.append(path)
    return roots
