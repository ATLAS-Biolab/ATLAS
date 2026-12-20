"""Resolve Composer mentions into injectable context."""

from __future__ import annotations

import asyncio
from typing import Any

from core.providers.plugin_packs import get_pack_ownership_index
from core.resources.mcp_discovery import (
    McpDiscoveryService,
    McpToolSnapshot,
    snapshot_to_bindings,
    static_descriptors,
)
from core.resources.mcp_spec import resolve_mcp_binding
from core.resources.models import (
    ComposerMention,
    ResolvedMention,
    ResolvedToolBinding,
    ResourceBinding,
    ResourceKind,
    ResourceScope,
    ResourceScopeType,
)
from core.resources.official_catalog import OfficialResourceCatalog, official_template_to_binding
from core.resources.platform_skills import (
    bindings_from_skill_summaries,
    get_loadable_skill_binding_by_resource_id,
    get_loadable_skill_binding_by_slug,
)
from core.resources.repository import ResourceRepository
from core.skills.loader import discover_skill_roots, load_skill_file, load_skill_summary
from core.skills.mention_inject import format_skill_mention_injection
from core.skills.paths import community_skills_root
from core.tools.paths import (
    PathEscapeError,
    WorkspaceScope,
    resolve_workspace_path,
)


class ResourceResolver:
    def __init__(
        self,
        *,
        repository: ResourceRepository,
        storage_root: str,
        secret_store: Any | None = None,
        mcp_discovery: McpDiscoveryService | None = None,
        agent_catalog: Any | None = None,
        skill_catalog: Any | None = None,
        user_skill_prefs: Any | None = None,
        community_skills: Any | None = None,
        official_catalog: OfficialResourceCatalog | None = None,
    ) -> None:
        self._repository = repository
        self._storage_root = storage_root
        self._secret_store = secret_store
        self._mcp_discovery = mcp_discovery
        self._agent_catalog = agent_catalog
        self._skill_catalog = skill_catalog
        self._user_skill_prefs = user_skill_prefs
        self._community_skills = community_skills
        self._official_catalog = official_catalog

    def _catalog(self) -> OfficialResourceCatalog:
        if self._official_catalog is not None:
            return self._official_catalog
        return OfficialResourceCatalog()

    @property
    def secret_store(self) -> Any | None:
        return self._secret_store

    async def mcp_tool_bindings(
        self,
        binding: ResourceBinding,
        *,
        credentials_ref: str | None = None,
        session_id: str | None = None,
    ) -> tuple[list[ResolvedToolBinding], str | None]:
        """Tools for an ``mcp_server`` binding plus a user-facing error, if any.

        Without a discovery service only the operator-declared ``config.tools``
        are exposed; no placeholder tool is invented.
        ``credentials_ref`` overrides the platform vault for this call (user tokens).
        """
        if self._mcp_discovery is not None:
            bindings, snap = await self._mcp_discovery.tool_bindings(
                binding, credentials_ref=credentials_ref, session_id=session_id
            )
            error = snap.error if not bindings else None
            return bindings, error
        effective = resolve_mcp_binding(binding) or binding
        snap = McpToolSnapshot(
            resource_id=effective.id,
            slug=effective.slug,
            tools=tuple(static_descriptors(effective)),
            source="static",
        )
        return (
            snapshot_to_bindings(snap, effective, max_tools=None, credentials_ref=credentials_ref),
            None,
        )

    async def release_mcp_session(self, session_id: str) -> None:
        if self._mcp_discovery is not None:
            await self._mcp_discovery.release_session(session_id)

    async def resolve(
        self,
        mention: ComposerMention,
        *,
        workspace_scope: WorkspaceScope,
        user_id: str,
        pack_credentials: dict[str, str] | None = None,
        session_id: str | None = None,
    ) -> ResolvedMention:
        if mention.kind == "workspace_path":
            return self._resolve_workspace_path(mention, workspace_scope=workspace_scope)
        if mention.kind == "resource":
            return await self._resolve_resource(
                mention,
                workspace_scope=workspace_scope,
                user_id=user_id,
                pack_credentials=pack_credentials or {},
                session_id=session_id,
            )
        if mention.kind == "team_profile":
            return ResolvedMention(
                mention=mention,
                inject_user=f"[team_profile] {mention.label} ({mention.id})",
            )
        return await self._resolve_agent_profile(mention, user_id=user_id)

    async def _resolve_agent_profile(
        self, mention: ComposerMention, *, user_id: str
    ) -> ResolvedMention:
        if self._agent_catalog is None:
            return ResolvedMention(
                mention=mention,
                inject_user=f"[agent_profile] {mention.label} ({mention.id})",
            )
        candidate_id = (mention.slug or mention.id or "").strip()
        agent = await self._agent_catalog.resolve(candidate_id, user_id=user_id)
        if agent is None and mention.id and mention.id != candidate_id:
            agent = await self._agent_catalog.resolve(mention.id, user_id=user_id)
        if agent is None or not agent.is_directly_delegatable:
            return ResolvedMention(
                mention=mention,
                denied=True,
                deny_reason=f"agent not found or not callable: {candidate_id}",
            )
        if mention.intent == "invoke":
            return ResolvedMention(
                mention=mention,
                inject_user=(
                    f"[agent_profile] {agent.name} ({agent.agent_id})\n"
                    f"Directive: The user explicitly directed this turn to sub-agent "
                    f"'{agent.name}' (agent_id='{agent.agent_id}'). Delegate this task "
                    f"to '{agent.agent_id}' using the `delegate` tool."
                ),
            )
        return ResolvedMention(
            mention=mention,
            inject_user=f"[agent_profile] {agent.name} ({agent.agent_id})",
        )

    async def find_accessible_by_slug(
        self,
        slug: str,
        *,
        user_id: str,
        kind: ResourceKind | None = None,
        workspace_scope: WorkspaceScope | None = None,
    ) -> ResourceBinding | None:
        pack_ids = get_pack_ownership_index().pack_ids
        for template in self._catalog().list():
            if template.slug in pack_ids:
                continue
            if template.slug == slug and (kind is None or template.kind == kind):
                candidate = official_template_to_binding(template)
                if candidate.kind == "skill":
                    validated = await self._validate_skill_binding(
                        candidate, user_id=user_id, workspace_scope=workspace_scope
                    )
                    if validated is not None:
                        return validated
                    continue
                return candidate
        scopes = [ResourceScope(type=ResourceScopeType.USER, user_id=user_id)]
        scopes.append(ResourceScope(type=ResourceScopeType.PUBLIC))
        for scope in scopes:
            binding = await self._repository.find_by_slug(scope, slug, kind=kind)
            if binding is None and kind == "mcp_server":
                plugin_row = await self._repository.find_by_slug(scope, slug, kind="plugin")
                if plugin_row is not None and plugin_row.enabled:
                    binding = resolve_mcp_binding(plugin_row)
            if (
                binding is not None
                and binding.enabled
                and self._can_access(binding, user_id=user_id)
            ):
                if binding.kind == "skill":
                    validated = await self._validate_skill_binding(
                        binding, user_id=user_id, workspace_scope=workspace_scope
                    )
                    if validated is not None:
                        return validated
                    continue
                return binding
        if kind not in (None, "skill"):
            return None
        if self._skill_catalog is not None:
            return await self._find_db_skill_binding(
                slug=slug, user_id=user_id, workspace_scope=workspace_scope
            )
        return await asyncio.to_thread(
            get_loadable_skill_binding_by_slug,
            slug,
            self._storage_root,
            user_id=user_id,
            workspace_scope=workspace_scope,
        )

    async def _db_skill_bindings_for_user(
        self,
        *,
        user_id: str,
        workspace_scope: WorkspaceScope | None = None,
    ) -> list[ResourceBinding]:
        if self._skill_catalog is None:
            return []
        from core.skills.visibility import resolve_user_visible_skills

        summaries = await resolve_user_visible_skills(
            self._storage_root,
            catalog_repo=self._skill_catalog,
            prefs_repo=self._user_skill_prefs,
            community_repo=self._community_skills,
            user_id=user_id,
            scope=workspace_scope,
        )
        return bindings_from_skill_summaries(summaries, user_id=user_id)

    async def _validate_skill_binding(
        self,
        binding: ResourceBinding,
        *,
        user_id: str,
        workspace_scope: WorkspaceScope | None = None,
    ) -> ResourceBinding | None:
        """Ensure a ``kind='skill'`` binding is still active/enabled for *user_id*."""
        if binding.kind != "skill":
            return binding
        if self._skill_catalog is None:
            return binding
        visible = await self._db_skill_bindings_for_user(
            user_id=user_id, workspace_scope=workspace_scope
        )
        target_id = str(binding.config.get("skill_id") or binding.slug or "").strip()
        explicit_layer = str(binding.config.get("layer") or "").strip().lower()
        if not explicit_layer:
            explicit_layer = "user" if binding.scope.type == ResourceScopeType.USER else "platform"
        for item in visible:
            if item.id == binding.id:
                return item
        for item in visible:
            item_sid = str(item.config.get("skill_id") or item.slug or "").strip()
            item_layer = str(item.config.get("layer") or "platform").strip().lower()
            if item_sid == target_id and item_layer == explicit_layer:
                return item
        return None

    async def _find_db_skill_binding(
        self,
        *,
        resource_id: str | None = None,
        slug: str | None = None,
        user_id: str,
        workspace_scope: WorkspaceScope | None = None,
    ) -> ResourceBinding | None:
        bindings = await self._db_skill_bindings_for_user(
            user_id=user_id, workspace_scope=workspace_scope
        )
        if resource_id is not None:
            for item in bindings:
                if item.id == resource_id:
                    return item
        if slug is not None:
            needle = slug.strip()
            for item in bindings:
                if item.slug == needle or str(item.config.get("skill_id") or "") == needle:
                    return item
            lower = needle.lower()
            for item in bindings:
                if (item.name or "").strip().lower() == lower:
                    return item
        return None

    def _resolve_workspace_path(
        self,
        mention: ComposerMention,
        *,
        workspace_scope: WorkspaceScope,
    ) -> ResolvedMention:
        try:
            resolve_workspace_path(self._storage_root, workspace_scope, mention.id)
        except PathEscapeError as exc:
            return ResolvedMention(
                mention=mention,
                denied=True,
                deny_reason=str(exc),
            )
        return ResolvedMention(
            mention=mention,
            inject_user=f"[workspace_path] {mention.id}",
        )

    async def _resolve_resource(
        self,
        mention: ComposerMention,
        *,
        workspace_scope: WorkspaceScope,
        user_id: str,
        pack_credentials: dict[str, str],
        session_id: str | None = None,
    ) -> ResolvedMention:
        template = self._catalog().get_by_resource_id(mention.id)
        if template is not None and template.slug in get_pack_ownership_index().pack_ids:
            template = None
        binding = official_template_to_binding(template) if template is not None else None
        if binding is None:
            binding = await self._repository.find_by_id(mention.id)
        if binding is None:
            if self._skill_catalog is not None:
                binding = await self._find_db_skill_binding(
                    resource_id=mention.id,
                    user_id=user_id,
                    workspace_scope=workspace_scope,
                )
            else:
                binding = await asyncio.to_thread(
                    get_loadable_skill_binding_by_resource_id,
                    mention.id,
                    self._storage_root,
                    user_id=user_id,
                    workspace_scope=workspace_scope,
                )
        if binding is None or not binding.enabled:
            return ResolvedMention(
                mention=mention,
                denied=True,
                deny_reason="resource not found or disabled",
            )
        if not self._can_access(binding, user_id=user_id, workspace_scope=workspace_scope):
            return ResolvedMention(
                mention=mention,
                denied=True,
                deny_reason="resource access denied",
            )
        if binding.kind == "skill":
            binding = await self._validate_skill_binding(
                binding, user_id=user_id, workspace_scope=workspace_scope
            )
            if binding is None:
                return ResolvedMention(
                    mention=mention,
                    denied=True,
                    deny_reason="resource not found or disabled",
                )
            return await asyncio.to_thread(
                _resolve_skill_binding,
                mention,
                binding,
                storage_root=self._storage_root,
                workspace_scope=workspace_scope,
                user_id=user_id,
            )
        if binding.kind == "mcp_server":
            # Composer `@` 选 MCP 即挂载工具（不再要求 /mcp）。cite/invoke 同路径。
            cred_ref = pack_credentials.get(binding.pack_ref or "")
            tool_bindings, error = await self.mcp_tool_bindings(
                binding, credentials_ref=cred_ref, session_id=session_id
            )
            line = f"[resource:{binding.slug}] {binding.name}"
            if error:
                line = f"{line} (MCP unavailable: {error})"
            return ResolvedMention(
                mention=mention,
                inject_user=line,
                extra_tools=[f"mcp__{binding.slug}__*"] if tool_bindings else [],
                tool_bindings=tool_bindings,
            )
        if binding.kind == "plugin":
            pack = await self._resolve_mcp_skill_pack(
                mention,
                binding,
                pack_credentials=pack_credentials,
                session_id=session_id,
            )
            if pack is not None:
                return pack
        return ResolvedMention(
            mention=mention,
            inject_user=_cite_line(binding, mention),
        )

    @staticmethod
    def _can_access(
        binding: ResourceBinding,
        *,
        user_id: str,
        workspace_scope: WorkspaceScope | None = None,
    ) -> bool:
        scope = binding.scope
        if scope.type == ResourceScopeType.PUBLIC:
            return True
        if scope.type == ResourceScopeType.USER:
            return scope.user_id == user_id
        del workspace_scope
        return False

    async def _resolve_mcp_skill_pack(
        self,
        mention: ComposerMention,
        binding: ResourceBinding,
        *,
        pack_credentials: dict[str, str],
        session_id: str | None = None,
    ) -> ResolvedMention | None:
        if binding.kind != "plugin" or not binding.pack_ref:
            return None
        pack_id = binding.pack_ref or binding.slug
        mcp = resolve_mcp_binding(binding)
        if mcp is None:
            if not binding.enabled:
                return ResolvedMention(
                    mention=mention,
                    inject_user=f"[plugin] {binding.name} (disabled)",
                )
            if (binding.config or {}).get("has_egress_credentials"):
                return ResolvedMention(
                    mention=mention,
                    inject_user=(
                        f"[plugin] {binding.name} (Skill scripts; "
                        f'use bash/python plugin_ids=["{pack_id}"])'
                    ),
                )
            return ResolvedMention(
                mention=mention,
                inject_user=f"[plugin] {binding.name} (Skills)",
            )
        if not mcp.enabled:
            return ResolvedMention(
                mention=mention,
                inject_user=f"[plugin] {binding.name} (MCP not available)",
            )
        cred_ref = pack_credentials.get(pack_id)
        tool_bindings, error = await self.mcp_tool_bindings(
            mcp, credentials_ref=cred_ref, session_id=session_id
        )
        line = f"[plugin] {binding.name}"
        if error:
            line = f"{line} (MCP unavailable: {error})"
        return ResolvedMention(
            mention=mention,
            inject_user=line,
            extra_tools=[f"mcp__{mcp.slug}__*"] if tool_bindings else [],
            tool_bindings=tool_bindings,
        )


def _cite_line(binding: ResourceBinding, mention: ComposerMention) -> str:
    if binding.kind == "agent_profile":
        return f"[agent_profile] {binding.name} ({binding.slug})"
    if binding.kind == "team_profile":
        return f"[team_profile] {binding.name} ({binding.slug})"
    if binding.kind == "plugin":
        return f"[plugin] {binding.name}"
    if binding.kind == "workspace_path":
        return f"[workspace_path] {mention.id}"
    if binding.kind == "compute_host":
        from core.remote_compute.spec import format_compute_host_summary

        return format_compute_host_summary(binding)
    return f"[resource:{binding.slug}] {binding.name}"


def _resolve_skill_binding(
    mention: ComposerMention,
    binding: ResourceBinding,
    *,
    storage_root: str,
    workspace_scope: WorkspaceScope,
    user_id: str,
) -> ResolvedMention:
    skill_id = str(binding.config.get("skill_id") or binding.slug)
    invoke = mention.intent == "invoke"
    explicit_layer = str(binding.config.get("layer") or "").strip().lower()
    if explicit_layer in {"user", "platform", "community"}:
        layer = explicit_layer
    else:
        layer = "user" if binding.scope.type == ResourceScopeType.USER else "platform"
    skill = _load_skill_by_id(
        storage_root,
        workspace_scope,
        skill_id,
        user_id,
        full=invoke,
        layer=layer,
    )
    if skill is None:
        return ResolvedMention(
            mention=mention,
            denied=True,
            deny_reason=f"skill not found: {skill_id}",
        )
    if invoke:
        inject_system, inject_user = format_skill_mention_injection(skill, mode="full")
        return ResolvedMention(
            mention=mention,
            inject_system=inject_system,
            inject_user=inject_user,
            skill_requirements=list(skill.requires),
            skill_id=skill.skill_id,
        )
    line = f"[skill:{skill.skill_id}] {skill.name}"
    description = (skill.description or "").strip()
    if description:
        line = f"{line} — {description}"
    return ResolvedMention(mention=mention, inject_user=line)


def _load_skill_by_id(
    storage_root: str,
    workspace_scope: WorkspaceScope,
    skill_id: str,
    user_id: str | None = None,
    *,
    full: bool = True,
    layer: str = "auto",
):
    """Resolve a skill by id. ``full=False`` loads frontmatter only (metadata @)."""
    from core.providers.plugin_packs import get_pack_ownership_index
    from core.skills.versioning import user_skill_dir

    # Pack playbooks are not Composer @ skills; leftover chips must not inject.
    if skill_id in get_pack_ownership_index().claimed_skill_ids:
        return None

    if layer == "user":
        if not user_id:
            return None
        path = user_skill_dir(storage_root, user_id, skill_id) / "SKILL.md"
        if path.is_file():
            skill = load_skill_file(path) if full else load_skill_summary(path)
            return skill if skill.visibility == "public" else None
        layer = "auto"
    if layer == "community":
        path = community_skills_root(storage_root) / skill_id / "SKILL.md"
        if not path.is_file():
            return None
        skill = load_skill_file(path) if full else load_skill_summary(path)
        return skill if skill.visibility == "public" else None
    roots_user_id = None if layer == "platform" else user_id
    scope = None if layer == "platform" else workspace_scope
    for root in discover_skill_roots(storage_root, scope, user_id=roots_user_id):
        path = root / skill_id / "SKILL.md"
        if path.exists():
            skill = load_skill_file(path) if full else load_skill_summary(path)
            return skill if skill.visibility == "public" else None
    return None
