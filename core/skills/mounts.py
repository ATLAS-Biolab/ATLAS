"""Skill package mount paths: host roots ↔ sandbox ``/skills/...`` virtual paths.

Platform and community skills live in physically separated directories under
``{skills_root}/platform`` and ``{skills_root}/community`` (never under
``{storage}/public``), while internal system skills (``{skills_root}/internal``),
revision archives, review snapshots, and temporary staging live outside every
sandbox mount. This keeps sandbox mounts O(1) with zero per-call scanning.
"""

from __future__ import annotations

import json
import os
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

from core.paths import project_root
from core.providers.container import SandboxWorkspace
from core.skills.models import SkillVisibilityScope
from core.skills.paths import (
    agent_skills_root,
    community_quarantine_root,
    community_review_queue_root,
    community_skills_root,
    internal_skills_root,
    is_under_root,
    platform_disabled_skills_root,
    platform_skills_root,
    sandbox_empty_dir_root,
    skill_revisions_root,
    skills_tmp_root,
)
from core.tools.paths import (
    PathEscapeError,
    WorkspaceScope,
    public_root,
    storage_base,
    workspace_root,
)

_SKILLS_VIRTUAL_LAYERS = frozenset({"user", "platform", "community", "plugins", "agents"})
# Exact-whitelist mount threshold for opt-out layers (/skills/user, /skills/platform):
# - <= 24 visible skills -> exact whitelist (disabled dirs disappear from ls/find)
# - > 24 visible skills  -> 1 base mount + k RO .empty overlays (O(1 + k_disabled))
_WHITELIST_MOUNT_THRESHOLD = 24


def owner_user_id(
    scope: WorkspaceScope | None,
    *,
    user_id: str | None = None,
) -> str | None:
    """Resolve the user whose ``users/<uid>/skills`` tree should be mounted."""
    if user_id:
        return user_id
    if scope is None:
        return None
    return _owner_from_ident(scope.kind, scope.id)


def sandbox_owner_user_id(workspace: SandboxWorkspace) -> str | None:
    if workspace.user_id:
        return workspace.user_id
    return _owner_from_ident(workspace.kind, workspace.id)


def _owner_from_ident(kind: str, ident: str) -> str | None:
    if kind == "user":
        return ident or None
    if kind == "session":
        user_id, sep, _session_id = ident.partition("/")
        return user_id if sep and user_id else None
    if kind == "member":
        _project_id, sep, user_id = ident.partition("/")
        if not sep or not user_id or "/" in user_id or user_id in {".", ".."}:
            return None
        return user_id
    return None


def is_skills_virtual_path(path: str) -> bool:
    normalized = str(path or "").replace("\\", "/").strip()
    return normalized == "/skills" or normalized.startswith("/skills/")


def validate_skills_virtual_path(path: str) -> str:
    """Normalize and validate a ``/skills/...`` virtual path (no host resolve)."""
    normalized = str(path or "").replace("\\", "/").strip()
    if not is_skills_virtual_path(normalized):
        raise PathEscapeError(f"path must be under /skills: {path}")
    parts = [part for part in normalized.split("/") if part]
    if ".." in parts or "." in parts:
        raise PathEscapeError(f"path escapes skills root: {path}")
    if len(parts) < 2 or parts[0] != "skills":
        raise PathEscapeError(f"path must be under /skills: {path}")
    layer = parts[1]
    if layer not in _SKILLS_VIRTUAL_LAYERS:
        raise PathEscapeError(f"unknown skills layer: {path}")
    if layer == "plugins" and len(parts) < 3:
        raise PathEscapeError(f"plugin skills path requires plugin name: {path}")
    if any(part.startswith(".") for part in parts[2:]):
        raise PathEscapeError(f"skill path is not available: {path}")
    return "/" + "/".join(parts)


def skill_virtual_root(
    skill_dir: Path,
    skill_id: str,
    *,
    storage_root: str,
    user_id: str | None,
) -> str | None:
    """Map a host skill package directory to its sandbox ``/skills/.../<id>`` root.

    Internal platform skills under ``skills/internal`` have no sandbox virtual root
    and return None.
    """
    resolved = skill_dir.expanduser().resolve()
    if user_id:
        user_skills = (
            workspace_root(storage_root, WorkspaceScope(kind="user", id=user_id)) / "skills"
        ).resolve()
        if is_under_root(resolved, user_skills):
            return f"/skills/user/{skill_id}"
    internal = internal_skills_root(storage_root).resolve()
    if is_under_root(resolved, internal):
        return None
    agents = agent_skills_root(storage_root).resolve()
    if is_under_root(resolved, agents):
        return f"/skills/agents/{skill_id}"
    platform = platform_skills_root(storage_root).resolve()
    if is_under_root(resolved, platform):
        return f"/skills/platform/{skill_id}"
    community = community_skills_root(storage_root).resolve()
    if is_under_root(resolved, community):
        return f"/skills/community/{skill_id}"
    bundled = (project_root() / "public" / "skills").resolve()
    if is_under_root(resolved, bundled):
        return f"/skills/platform/{skill_id}"
    cas_plugins = (storage_base(storage_root) / "plugins").resolve()
    if is_under_root(resolved, cas_plugins):
        rel = resolved.relative_to(cas_plugins)
        mapped = _plugin_skill_virtual(rel, skill_id)
        if mapped:
            return mapped
    plugins_root = (project_root() / "plugins").resolve()
    if is_under_root(resolved, plugins_root):
        rel = resolved.relative_to(plugins_root)
        mapped = _plugin_skill_virtual(rel, skill_id)
        if mapped:
            return mapped
    return None


def plugin_pack_ids_from_ports(ports: Mapping[str, object] | None) -> tuple[str, ...]:
    """Official pack ids allowed for this turn (from ``ctx.ports``)."""
    raw = (ports or {}).get("plugin_pack_ids") or ()
    if isinstance(raw, str):
        raw = (raw,)
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        name = str(item or "").strip()
        if not name or name in seen or not _safe_segment(name):
            continue
        seen.add(name)
        out.append(name)
    return tuple(out)


def plugin_pack_digests_from_ports(
    ports: Mapping[str, object] | None,
) -> tuple[tuple[str, str], ...]:
    """Digest-pinned CAS plugin mounts ``((pack_id, digest), ...)`` from ``ctx.ports``."""
    raw = (ports or {}).get("plugin_pack_digests") or ()
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            continue
        pack_id = str(item[0] or "").strip()
        digest = str(item[1] or "").strip()
        if not pack_id or not digest or pack_id in seen:
            continue
        if not _safe_segment(pack_id) or not _safe_segment(digest):
            continue
        seen.add(pack_id)
        out.append((pack_id, digest))
    return tuple(out)


def skill_visibility_scope_from_ports(
    ports: Mapping[str, object] | None,
) -> SkillVisibilityScope | None:
    """Resolved per-turn skill visibility scope (from ``ctx.ports``), if available."""
    raw = (ports or {}).get("skill_visibility_scope")
    return raw if isinstance(raw, SkillVisibilityScope) else None


def agent_skill_ids_from_ports(ports: Mapping[str, object] | None) -> tuple[str, ...]:
    """Authorized private ``skills/agents/`` IDs from ``ctx.ports`` (empty for primary/unbound)."""
    vis = skill_visibility_scope_from_ports(ports)
    if vis is None or not vis.agent_skill_ids:
        return ()
    return tuple(sorted(vis.agent_skill_ids))


def _plugin_pack_from_skill(item: Any) -> str | None:
    """Extract the plugin pack name from a plugin-layer SkillMeta, if resolvable."""
    skill_path = getattr(item, "path", None)
    if not isinstance(skill_path, Path):
        return None
    resolved = skill_path.parent.expanduser().resolve()
    plugins_root = (project_root() / "plugins").resolve()
    if is_under_root(resolved, plugins_root):
        rel = resolved.relative_to(plugins_root)
        parts = rel.parts
        if len(parts) >= 3 and parts[1] == "skills" and _safe_segment(parts[0]):
            return parts[0]
        if (
            len(parts) >= 4
            and parts[0] == "official-connectors"
            and parts[2] == "skills"
            and _safe_segment(parts[1])
        ):
            return parts[1]
    # CAS layout: {storage_root}/plugins/<pack_id>/<digest>/skills/<skill_id>
    parts = resolved.parts
    for idx in range(len(parts) - 4):
        if (
            parts[idx] == "plugins"
            and parts[idx + 3] == "skills"
            and _valid_pack_id(parts[idx + 1])
            and _valid_digest(parts[idx + 2])
        ):
            return parts[idx + 1]
    return None


def narrow_skill_visibility_scope(
    parent_scope: SkillVisibilityScope | None,
    *,
    skills_mode: str,
    allowed_skill_ids: Collection[str] = (),
    resolved_skills: Collection[Any] | None = None,
) -> SkillVisibilityScope | None:
    """Narrow a parent turn's skill visibility scope for a child agent.

    - ``catalog``: inherits *parent_scope* unchanged.
    - ``none``: strict empty allowlist (zero skills visible in sandbox or host tools).
    - ``explicit``: strict per-layer allowlist partitioned from *resolved_skills*
      when provided, else intersected with *parent_scope* (or *allowed_skill_ids*
      directly when no parent scope is present).
    """
    if skills_mode == "catalog":
        return parent_scope
    allowed = (
        frozenset(
            sid for raw in allowed_skill_ids if (sid := str(raw).strip()) and _safe_segment(sid)
        )
        if skills_mode == "explicit"
        else frozenset()
    )
    if not allowed:
        return SkillVisibilityScope(strict_allowlist=True)
    if resolved_skills is not None:
        agent_ids: set[str] = set()
        user_ids: set[str] = set()
        platform_ids: set[str] = set()
        community_ids: set[str] = set()
        plugin_packs: set[str] = set()
        for item in resolved_skills:
            sid = str(getattr(item, "skill_id", "") or "").strip()
            if not sid or sid not in allowed:
                continue
            layer = str(getattr(item, "layer", "") or "").strip().lower()
            if layer == "agent":
                agent_ids.add(sid)
            elif layer in {"user", "personal"}:
                user_ids.add(sid)
            elif layer == "community":
                community_ids.add(sid)
            elif layer == "platform":
                platform_ids.add(sid)
            elif layer == "plugin":
                pack = _plugin_pack_from_skill(item)
                if pack:
                    plugin_packs.add(pack)
        return SkillVisibilityScope(
            enabled_user_ids=frozenset(user_ids),
            visible_platform_ids=frozenset(platform_ids),
            enabled_community_ids=frozenset(community_ids),
            agent_skill_ids=frozenset(agent_ids),
            allowed_plugin_packs=frozenset(plugin_packs),
            strict_allowlist=True,
        )
    if parent_scope is None:
        return SkillVisibilityScope(
            enabled_user_ids=allowed,
            visible_platform_ids=allowed,
            enabled_community_ids=allowed,
            strict_allowlist=True,
        )
    return SkillVisibilityScope(
        enabled_user_ids=parent_scope.enabled_user_ids & allowed,
        visible_platform_ids=parent_scope.visible_platform_ids & allowed,
        enabled_community_ids=parent_scope.enabled_community_ids & allowed,
        strict_allowlist=True,
    )


def _is_layer_skill_allowed(
    skill_id: str,
    *,
    allowed_ids: frozenset[str],
    disabled_ids: frozenset[str],
    strict: bool,
) -> bool:
    return skill_id in allowed_ids if strict else skill_id not in disabled_ids


def effective_plugin_pack_ids_from_ports(ports: dict[str, Any] | None) -> tuple[str, ...]:
    """Return effective plugin pack IDs after applying ``skill_visibility_scope``."""
    plugin_pack_ids = plugin_pack_ids_from_ports(ports)
    vis = skill_visibility_scope_from_ports(ports)
    if vis is None or not vis.strict_allowlist:
        return plugin_pack_ids
    allowed = vis.allowed_plugin_packs
    if not plugin_pack_ids:
        return tuple(sorted(allowed))
    return tuple(pid for pid in plugin_pack_ids if pid in allowed)


def sandbox_workspace_from_ctx(ctx: Any) -> SandboxWorkspace:
    """Construct ``SandboxWorkspace`` from a ``ToolExecutionContext`` with visibility scope."""
    ports = getattr(ctx, "ports", None)
    scope = ctx.workspace_scope
    user_id = getattr(ctx, "user_id", None)
    plugin_pack_ids = plugin_pack_ids_from_ports(ports)
    plugin_pack_digests = plugin_pack_digests_from_ports(ports)
    vis = skill_visibility_scope_from_ports(ports)
    if vis is None:
        return SandboxWorkspace(
            kind=scope.kind,
            id=scope.id,
            user_id=user_id,
            plugin_pack_ids=plugin_pack_ids,
            plugin_pack_digests=plugin_pack_digests,
        )
    effective_plugins = effective_plugin_pack_ids_from_ports(ports)
    allowed_set = set(effective_plugins)
    effective_digests = tuple(
        (pack_id, digest) for pack_id, digest in plugin_pack_digests if pack_id in allowed_set
    )
    return SandboxWorkspace(
        kind=scope.kind,
        id=scope.id,
        user_id=user_id,
        plugin_pack_ids=effective_plugins,
        plugin_pack_digests=effective_digests,
        skill_filter_active=True,
        community_skill_ids=tuple(sorted(vis.enabled_community_ids)),
        disabled_platform_skill_ids=(
            () if vis.strict_allowlist else tuple(sorted(vis.disabled_platform_ids))
        ),
        visible_platform_skill_ids=tuple(sorted(vis.visible_platform_ids)),
        user_skill_ids=tuple(sorted(vis.enabled_user_ids)),
        disabled_user_skill_ids=(
            () if vis.strict_allowlist else tuple(sorted(vis.disabled_user_ids))
        ),
        agent_skill_ids=tuple(sorted(vis.agent_skill_ids)),
        skill_strict_allowlist=vis.strict_allowlist,
    )


def resolve_skills_virtual_path(
    storage_root: str,
    path: str,
    *,
    user_id: str | None,
    repo_root: Path | None = None,
    allowed_plugin_ids: Collection[str] | None = None,
    skill_scope: SkillVisibilityScope | None = None,
) -> Path:
    """Resolve ``/skills/...`` to a host Path, enforcing per-turn visibility when present."""
    virtual = validate_skills_virtual_path(path)
    parts = [part for part in virtual.split("/") if part]
    layer = parts[1]
    root = repo_root or project_root()
    if layer == "user":
        if not user_id:
            raise PathEscapeError("user skills path requires user_id")
        base = storage_base(storage_root) / "users" / user_id / "skills"
        rel_parts = parts[2:]
        if (
            skill_scope is not None
            and rel_parts
            and not _is_layer_skill_allowed(
                rel_parts[0],
                allowed_ids=skill_scope.enabled_user_ids,
                disabled_ids=skill_scope.disabled_user_ids,
                strict=skill_scope.strict_allowlist,
            )
        ):
            raise PathEscapeError(f"skill path is not available: {path}")
    elif layer == "platform":
        base = platform_skills_root(storage_root)
        rel_parts = parts[2:]
        if rel_parts and (
            rel_parts[0].startswith(".")
            or _is_internal_platform_skill(base / rel_parts[0])
            or (
                skill_scope is not None
                and not _is_layer_skill_allowed(
                    rel_parts[0],
                    allowed_ids=skill_scope.visible_platform_ids,
                    disabled_ids=skill_scope.disabled_platform_ids,
                    strict=skill_scope.strict_allowlist,
                )
            )
        ):
            raise PathEscapeError(f"skill path is not available: {path}")
    elif layer == "community":
        base = community_skills_root(storage_root)
        rel_parts = parts[2:]
        if rel_parts and (
            rel_parts[0].startswith(".")
            or (skill_scope is not None and rel_parts[0] not in skill_scope.enabled_community_ids)
        ):
            raise PathEscapeError(f"skill path is not available: {path}")
    elif layer == "agents":
        # Private agent-only skills always fail closed; never expose the parent dir listing.
        if skill_scope is None or not skill_scope.agent_skill_ids:
            raise PathEscapeError(f"skill path is not available: {path}")
        base = agent_skills_root(storage_root)
        rel_parts = parts[2:]
        if (
            not rel_parts
            or rel_parts[0].startswith(".")
            or rel_parts[0] not in skill_scope.agent_skill_ids
        ):
            raise PathEscapeError(f"skill path is not available: {path}")
    else:  # plugins
        plugin_name = parts[2]
        if not _safe_segment(plugin_name) or plugin_name.startswith("."):
            raise PathEscapeError(f"invalid plugin name: {plugin_name}")
        if skill_scope is not None and skill_scope.strict_allowlist:
            if plugin_name not in skill_scope.allowed_plugin_packs:
                raise PathEscapeError(f"plugin skills path is not available: {path}")
            effective_plugins: Collection[str] = skill_scope.allowed_plugin_packs
        else:
            effective_plugins = allowed_plugin_ids or ()
        base = _plugin_skills_host_root(
            root,
            plugin_name,
            allowed_plugin_ids=effective_plugins,
            storage_root=storage_base(storage_root),
        )
        if base is None:
            raise PathEscapeError(f"plugin skills path is not available: {path}")
        rel_parts = parts[3:]
    for segment in rel_parts:
        if not _safe_segment(segment) or segment.startswith("."):
            raise PathEscapeError(f"path escapes skills root: {path}")
    target = (base.joinpath(*rel_parts)).resolve()
    base_resolved = base.resolve()
    if not is_under_root(target, base_resolved) and target != base_resolved:
        raise PathEscapeError(f"path escapes skills root: {path}")
    return target


def _scan_child_dir_names(local_dir: Path) -> set[str]:
    """List immediate subdirectory names via one ``os.scandir`` (1 NFS READDIRPLUS RPC)."""
    try:
        with os.scandir(local_dir) as it:
            return {entry.name for entry in it if entry.is_dir()}
    except OSError:
        return set()


def _existing_subdirs(
    local_dir: Path,
    names: list[str],
    *,
    scanned: set[str] | None = None,
) -> tuple[list[str], set[str] | None]:
    """Filter *names* to existing subdirectories with minimal NFS RTTs."""
    if not names:
        return [], scanned
    if scanned is not None:
        return [sid for sid in names if sid in scanned], scanned
    if len(names) <= 4:
        return [sid for sid in names if (local_dir / sid).is_dir()], None
    disk_dirs = _scan_child_dir_names(local_dir)
    return [sid for sid in names if sid in disk_dirs], disk_dirs


def _filtered_opt_out_mounts(
    *,
    local_dir: Path,
    host_dir: Path,
    container_root: str,
    local_empty: Path,
    host_empty: Path,
    visible_ids: Collection[str],
    disabled_ids: Collection[str],
    ensure_dirs: bool,
) -> list[tuple[Path, str]]:
    """Build minimal RO bind mounts for an opt-out skill layer (platform or user).

    - 0 disabled dirs present on disk → 1 O(1) whole-directory mount (0 syscalls).
    - 0 visible dirs present on disk → 1 empty RO mount.
    - ``<= _WHITELIST_MOUNT_THRESHOLD`` visible dirs OR ``visible < 1 + disabled`` →
      exact whitelist mounts (fewer mounts & disabled dirs disappear from ``ls``/``find``).
    - Otherwise → 1 base mount + k RO ``.empty`` overlays (short-circuits visible check
      on the first hit so NFS never stats N visible skills).
    """
    disabled = sorted(
        sid for sid in set(disabled_ids) if _safe_segment(sid) and not sid.startswith(".")
    )
    if not disabled:
        return [(host_dir, container_root)]
    existing_disabled, scanned = _existing_subdirs(local_dir, disabled)
    if not existing_disabled:
        return [(host_dir, container_root)]
    disabled_set = set(existing_disabled)
    visible = sorted(
        sid
        for sid in set(visible_ids)
        if _safe_segment(sid) and not sid.startswith(".") and sid not in disabled_set
    )
    if not visible:
        if ensure_dirs and not local_empty.is_dir():
            local_empty.mkdir(parents=True, exist_ok=True)
        return [(host_empty, container_root)]

    # Fast path for large opt-out layers: overlay beats whitelist; short-circuit on 1st visible hit.
    if len(visible) > _WHITELIST_MOUNT_THRESHOLD and len(visible) >= 1 + len(existing_disabled):
        has_visible = (
            any(sid in scanned for sid in visible)
            if scanned is not None
            else any((local_dir / sid).is_dir() for sid in visible)
        )
        if not has_visible:
            if ensure_dirs and not local_empty.is_dir():
                local_empty.mkdir(parents=True, exist_ok=True)
            return [(host_empty, container_root)]
        if ensure_dirs and not local_empty.is_dir():
            local_empty.mkdir(parents=True, exist_ok=True)
        mounts: list[tuple[Path, str]] = [(host_dir, container_root)]
        for sid in existing_disabled:
            mounts.append((host_empty, f"{container_root}/{sid}"))
        return mounts

    existing_visible, _ = _existing_subdirs(local_dir, visible, scanned=scanned)
    if not existing_visible:
        if ensure_dirs and not local_empty.is_dir():
            local_empty.mkdir(parents=True, exist_ok=True)
        return [(host_empty, container_root)]
    if len(existing_visible) <= _WHITELIST_MOUNT_THRESHOLD or len(existing_visible) < 1 + len(
        existing_disabled
    ):
        return [(host_dir / sid, f"{container_root}/{sid}") for sid in existing_visible]
    if ensure_dirs and not local_empty.is_dir():
        local_empty.mkdir(parents=True, exist_ok=True)
    mounts = [(host_dir, container_root)]
    for sid in existing_disabled:
        mounts.append((host_empty, f"{container_root}/{sid}"))
    return mounts


def _filtered_strict_mounts(
    *,
    local_dir: Path,
    host_dir: Path,
    container_root: str,
    local_empty: Path,
    host_empty: Path,
    allowed_ids: Collection[str],
    ensure_dirs: bool,
    skip_internal: bool = False,
    mount_empty: bool = True,
) -> list[tuple[Path, str]]:
    """Strict opt-in whitelist mounts for a skill layer (optionally empty RO mask if none)."""
    allowed = sorted(
        sid for sid in set(allowed_ids) if _safe_segment(sid) and not sid.startswith(".")
    )
    existing, _ = _existing_subdirs(local_dir, allowed)
    if skip_internal and existing:
        existing = [sid for sid in existing if not _is_internal_platform_skill(local_dir / sid)]
    if not existing:
        if not mount_empty:
            return []
        if ensure_dirs and not local_empty.is_dir():
            local_empty.mkdir(parents=True, exist_ok=True)
        return [(host_empty, container_root)]
    return [(host_dir / sid, f"{container_root}/{sid}") for sid in existing]


def _layer_mounts(
    *,
    local_dir: Path,
    host_dir: Path,
    container_root: str,
    local_empty: Path,
    host_empty: Path,
    workspace: SandboxWorkspace,
    visible_ids: Collection[str],
    disabled_ids: Collection[str],
    ensure_dirs: bool,
    skip_internal: bool = False,
) -> list[tuple[Path, str]]:
    """Dispatch unfiltered / strict-allowlist / opt-out mounts for one skill layer."""
    if not workspace.skill_filter_active:
        return [(host_dir, container_root)]
    if workspace.skill_strict_allowlist:
        return _filtered_strict_mounts(
            local_dir=local_dir,
            host_dir=host_dir,
            container_root=container_root,
            local_empty=local_empty,
            host_empty=host_empty,
            allowed_ids=visible_ids,
            ensure_dirs=ensure_dirs,
            skip_internal=skip_internal,
        )
    return _filtered_opt_out_mounts(
        local_dir=local_dir,
        host_dir=host_dir,
        container_root=container_root,
        local_empty=local_empty,
        host_empty=host_empty,
        visible_ids=visible_ids,
        disabled_ids=disabled_ids,
        ensure_dirs=ensure_dirs,
    )


def skill_bind_mounts(
    *,
    storage_root: Path,
    host_storage_root: Path,
    workspace: SandboxWorkspace,
    repo_root: Path | None = None,
    host_repo_root: Path | None = None,
    ensure_dirs: bool = True,
    ensure_static_dirs: bool = True,
) -> list[tuple[Path, str]]:
    """Return low-overhead ``(host_path, container_path)`` RO skill mounts for Docker ``-v``."""
    mounts: list[tuple[Path, str]] = []
    local_skills = storage_root / "skills"
    host_skills = host_storage_root / "skills"
    local_empty = local_skills / ".empty"
    host_empty = host_skills / ".empty"
    if ensure_dirs and ensure_static_dirs:
        (local_skills / "platform").mkdir(parents=True, exist_ok=True)
        (local_skills / "community").mkdir(parents=True, exist_ok=True)
        local_empty.mkdir(parents=True, exist_ok=True)

    owner = sandbox_owner_user_id(workspace)
    if owner and _safe_segment(owner) and not owner.startswith("."):
        local_user = storage_root / "users" / owner / "skills"
        if ensure_dirs:
            local_user.mkdir(parents=True, exist_ok=True)
        mounts.extend(
            _layer_mounts(
                local_dir=local_user,
                host_dir=host_storage_root / "users" / owner / "skills",
                container_root="/skills/user",
                local_empty=local_empty,
                host_empty=host_empty,
                workspace=workspace,
                visible_ids=workspace.user_skill_ids,
                disabled_ids=workspace.disabled_user_skill_ids,
                ensure_dirs=ensure_dirs,
            )
        )

    mounts.extend(
        _layer_mounts(
            local_dir=local_skills / "platform",
            host_dir=host_skills / "platform",
            container_root="/skills/platform",
            local_empty=local_empty,
            host_empty=host_empty,
            workspace=workspace,
            visible_ids=workspace.visible_platform_skill_ids,
            disabled_ids=workspace.disabled_platform_skill_ids,
            ensure_dirs=ensure_dirs,
            skip_internal=True,
        )
    )
    if workspace.skill_filter_active:
        mounts.extend(
            _filtered_strict_mounts(
                local_dir=local_skills / "community",
                host_dir=host_skills / "community",
                container_root="/skills/community",
                local_empty=local_empty,
                host_empty=host_empty,
                allowed_ids=workspace.community_skill_ids,
                ensure_dirs=ensure_dirs,
            )
        )
        if workspace.agent_skill_ids:
            mounts.extend(
                _filtered_strict_mounts(
                    local_dir=local_skills / "agents",
                    host_dir=host_skills / "agents",
                    container_root="/skills/agents",
                    local_empty=local_empty,
                    host_empty=host_empty,
                    allowed_ids=workspace.agent_skill_ids,
                    ensure_dirs=ensure_dirs,
                    mount_empty=False,
                )
            )
    else:
        mounts.append((host_skills / "community", "/skills/community"))

    mounts.extend(
        _official_connector_skill_mounts(
            repo_root=repo_root or project_root(),
            host_repo_root=host_repo_root,
            storage_root=storage_root,
            host_storage_root=host_storage_root,
            allowed_plugin_ids=workspace.plugin_pack_ids,
            pinned_digests=dict(workspace.plugin_pack_digests),
        )
    )
    return mounts


def _cas_active_digests(storage_root: Path | None) -> dict[str, str]:
    """Read ``{storage_root}/plugins/index.json`` without importing ``core.plugins``."""
    if storage_root is None:
        return {}
    index_path = storage_root / "plugins" / "index.json"
    if not index_path.is_file():
        return {}
    try:
        raw = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    packs = raw.get("packs") if isinstance(raw, dict) else None
    if not isinstance(packs, dict):
        return {}
    return {
        str(k): str(v) for k, v in packs.items() if _valid_pack_id(str(k)) and _valid_digest(str(v))
    }


def _cas_index_present(storage_root: Path | None) -> bool:
    return storage_root is not None and (storage_root / "plugins" / "index.json").is_file()


def _cas_skills_dir(storage_root: Path, pack_id: str, digest: str) -> Path | None:
    if not _valid_pack_id(pack_id) or not _valid_digest(digest):
        return None
    cas_root = (storage_root / "plugins").resolve()
    candidate = (cas_root / pack_id / digest / "skills").resolve()
    if not candidate.is_relative_to(cas_root) or not candidate.is_dir():
        return None
    return candidate


def _plugin_skills_host_root(
    repo_root: Path,
    plugin_name: str,
    *,
    allowed_plugin_ids: Collection[str],
    storage_root: Path | None = None,
) -> Path | None:
    """Host ``skills/`` directory for a sandbox ``/skills/plugins/<name>`` path.

    When the CAS store index exists under ``{storage_root}/plugins/index.json``,
    resolves strictly from CAS (no raw repo fallback). Falls back to
    ``{repo_root}/plugins/official-connectors/<name>/skills`` only in tests/dev
    environments without a CAS index.
    """
    if plugin_name not in allowed_plugin_ids or not _valid_pack_id(plugin_name):
        return None
    if storage_root is not None and _cas_index_present(storage_root):
        digest = _cas_active_digests(storage_root).get(plugin_name)
        if not digest:
            return None
        return _cas_skills_dir(storage_root, plugin_name, digest)
    connectors = repo_root / "plugins" / "official-connectors" / plugin_name / "skills"
    return connectors if connectors.is_dir() else None


def _official_connector_skill_mounts(
    *,
    repo_root: Path | None,
    host_repo_root: Path | None,
    allowed_plugin_ids: Collection[str],
    storage_root: Path | None = None,
    host_storage_root: Path | None = None,
    pinned_digests: Mapping[str, str] | None = None,
) -> list[tuple[Path, str]]:
    if not allowed_plugin_ids:
        return []
    host_repo = host_repo_root or repo_root
    host_storage = host_storage_root or storage_root
    active_digests = _cas_active_digests(storage_root)
    cas_authoritative = _cas_index_present(storage_root)
    allowed = {name for name in allowed_plugin_ids if _valid_pack_id(name)}
    mounts: list[tuple[Path, str]] = []
    for pack_id in sorted(allowed):
        if storage_root is not None and host_storage is not None:
            # Prefer turn-pinned digest; fall back to current active CAS digest if pinned was GC'd.
            candidate_digests: list[str] = []
            if pinned_digests and pack_id in pinned_digests:
                cand = str(pinned_digests[pack_id])
                if _valid_digest(cand):
                    candidate_digests.append(cand)
            active_d = active_digests.get(pack_id)
            if active_d and active_d not in candidate_digests:
                candidate_digests.append(active_d)
            mounted_cas = False
            for digest in candidate_digests:
                if _cas_skills_dir(storage_root, pack_id, digest) is not None:
                    cas_host = host_storage / "plugins" / pack_id / digest / "skills"
                    mounts.append((cas_host, f"/skills/plugins/{pack_id}"))
                    mounted_cas = True
                    break
            if mounted_cas or cas_authoritative:
                continue
        if repo_root is None or host_repo is None:
            continue
        skills = repo_root / "plugins" / "official-connectors" / pack_id / "skills"
        if not skills.is_dir():
            continue
        rel = Path("plugins") / "official-connectors" / pack_id / "skills"
        mounts.append((host_repo / rel, f"/skills/plugins/{pack_id}"))
    return mounts


def _plugin_skill_virtual(rel: Path, skill_id: str) -> str | None:
    parts = rel.parts
    if len(parts) >= 3 and parts[1] == "skills":
        return f"/skills/plugins/{parts[0]}/{skill_id}"
    if len(parts) >= 4 and parts[0] == "official-connectors" and parts[2] == "skills":
        return f"/skills/plugins/{parts[1]}/{skill_id}"
    # CAS layout under {storage_root}/plugins/<pack_id>/<digest>/skills/<skill_id>
    if len(parts) >= 4 and parts[2] == "skills" and _safe_segment(parts[0]):
        return f"/skills/plugins/{parts[0]}/{skill_id}"
    return None


def is_internal_platform_skill_target(storage_root: str, target: Path) -> bool:
    """Return whether a host path belongs to an internal/hidden/quarantined skill area.

    Blocks ``skills/internal``, ``skills/platform-disabled``, ``skills/community-quarantine``,
    ``skills/.empty``, ``skills/revisions``, ``skills/review-queue``, ``skills/.tmp``,
    any dot-prefixed entries under skill roots, and legacy staging/internal areas.
    """
    resolved = target.resolve()
    hidden_roots = (
        internal_skills_root(storage_root).resolve(),
        platform_disabled_skills_root(storage_root).resolve(),
        community_quarantine_root(storage_root).resolve(),
        sandbox_empty_dir_root(storage_root).resolve(),
        skill_revisions_root(storage_root).resolve(),
        community_review_queue_root(storage_root).resolve(),
        skills_tmp_root(storage_root).resolve(),
        (public_root(storage_root) / "skill-revisions").resolve(),
        (public_root(storage_root) / ".skill-upload-staging").resolve(),
        (public_root(storage_root) / ".skill-change-staging").resolve(),
    )
    for hidden_root in hidden_roots:
        if is_under_root(resolved, hidden_root):
            return True

    for skill_root in (
        platform_skills_root(storage_root).resolve(),
        community_skills_root(storage_root).resolve(),
        (public_root(storage_root) / "skills").resolve(),
    ):
        if not is_under_root(resolved, skill_root):
            continue
        relative = resolved.relative_to(skill_root)
        if not relative.parts:
            return False
        if any(part.startswith(".") for part in relative.parts):
            return True
        if _is_internal_platform_skill(skill_root / relative.parts[0]):
            return True
    return False


def is_skill_target_visible(
    storage_root: str,
    target: Path,
    *,
    user_id: str | None = None,
    skill_scope: SkillVisibilityScope | None = None,
) -> bool:
    """Return whether a host path is visible to tools under the active skill scope."""
    if is_internal_platform_skill_target(storage_root, target):
        return False
    resolved = target.resolve()
    agents_root = agent_skills_root(storage_root).resolve()
    if is_under_root(resolved, agents_root):
        if skill_scope is None or not skill_scope.agent_skill_ids:
            return False
        rel = resolved.relative_to(agents_root)
        # Never expose the agents_root listing itself; only authorized skill_id subtrees.
        return bool(rel.parts) and rel.parts[0] in skill_scope.agent_skill_ids
    if skill_scope is None:
        return True
    platform_root = platform_skills_root(storage_root).resolve()
    if is_under_root(resolved, platform_root):
        rel = resolved.relative_to(platform_root)
        if rel.parts and not _is_layer_skill_allowed(
            rel.parts[0],
            allowed_ids=skill_scope.visible_platform_ids,
            disabled_ids=skill_scope.disabled_platform_ids,
            strict=skill_scope.strict_allowlist,
        ):
            return False
    comm_root = community_skills_root(storage_root).resolve()
    if is_under_root(resolved, comm_root):
        rel = resolved.relative_to(comm_root)
        if rel.parts and rel.parts[0] not in skill_scope.enabled_community_ids:
            return False
    if user_id:
        user_root = (storage_base(storage_root) / "users" / user_id / "skills").resolve()
        if is_under_root(resolved, user_root):
            rel = resolved.relative_to(user_root)
            if rel.parts and not _is_layer_skill_allowed(
                rel.parts[0],
                allowed_ids=skill_scope.enabled_user_ids,
                disabled_ids=skill_scope.disabled_user_ids,
                strict=skill_scope.strict_allowlist,
            ):
                return False
    cas_plugins_root = (storage_base(storage_root) / "plugins").resolve()
    if skill_scope.strict_allowlist and is_under_root(resolved, cas_plugins_root):
        rel = resolved.relative_to(cas_plugins_root)
        pack = rel.parts[0] if rel.parts else ""
        return pack in skill_scope.allowed_plugin_packs
    plugins_root = (project_root() / "plugins").resolve()
    if skill_scope.strict_allowlist and is_under_root(resolved, plugins_root):
        rel = resolved.relative_to(plugins_root)
        pack = (
            rel.parts[1]
            if len(rel.parts) >= 2 and rel.parts[0] == "official-connectors"
            else (rel.parts[0] if rel.parts else "")
        )
        return pack in skill_scope.allowed_plugin_packs
    return True


def _safe_segment(segment: str) -> bool:
    return (
        bool(segment) and segment not in {".", ".."} and "/" not in segment and "\\" not in segment
    )


def _valid_pack_id(segment: str) -> bool:
    return (
        bool(segment)
        and len(segment) <= 63
        and segment[0].isascii()
        and segment[0].islower()
        and all((ch.isascii() and (ch.islower() or ch.isdigit())) or ch == "-" for ch in segment)
    )


def _valid_digest(segment: str) -> bool:
    return 20 <= len(segment) <= 64 and all(ch in "0123456789abcdef" for ch in segment)


def _is_internal_platform_skill(skill_dir: Path) -> bool:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return False
    try:
        from core.skills.loader import load_skill_summary

        return load_skill_summary(skill_md).visibility == "internal"
    except Exception:  # noqa: BLE001 — malformed packages must fail closed
        return True
