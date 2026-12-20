"""Per-turn Composer @ / slash / official plugin pack & sticky MCP preparer (RT-3.2)."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from core.llm.settings import LlmSettingsValidationError
from core.messages.models import DisplayMessage
from core.monitoring import get_logger
from core.orchestration.composer_injector import (
    ComposerContextInjector,
    ComposerInjectionResult,
)
from core.resources import (
    ComposerMention,
    ResolvedToolBinding,
    SlashCommandError,
    SlashCommandInvocation,
)
from core.resources.skill_requirements import SkillRequirementActivator, requirement_lines
from core.session.ids import ChatSessionId
from core.tools.paths import WorkspaceScope, session_scope

if TYPE_CHECKING:
    from core.orchestration.query_session import QuerySession

logger = get_logger(__name__)


@dataclass(frozen=True)
class _UserPackSecrets:
    opted: set[str]
    refs: dict[str, str]
    payloads: dict[str, dict[str, Any]]


class TurnPreparerMixin:
    """Composer @mention / slash command / plugin pack / MCP sticky mount preparation."""

    _sessions: Any
    _publisher: Any
    _resource_resolver: Any
    _slash_commands: Any
    _plugin_pack_registry: Any
    _plugin_pack_opt_ins: Any
    _resource_secrets: Any
    _max_sticky_mcp: int
    _preferences_sync_hook: Any

    async def _prepare_composer_context(
        self,
        composer_context: dict[str, Any] | None,
        *,
        query_session: QuerySession,
        chat_id: ChatSessionId,
        user_id: str,
        project_id: str | None,
        send: Any,
        content: str,
        user_context: dict[str, Any],
        pack_secrets: _UserPackSecrets | None = None,
    ) -> tuple[ComposerInjectionResult | None, bool]:
        """Parse the composer_context payload, apply slash side effects and
        resolve mentions into an injection result.

        Official plugin packs auto-mount only when the user opted in and the pack
        is ready. CC-1 still holds when no packs are subscribed.
        """
        if pack_secrets is None:
            pack_secrets = await self._user_pack_secrets(user_id)
        pack_injection = ComposerInjectionResult()
        pack_states = await self._auto_mount_official_plugin_packs(
            pack_injection,
            query_session=query_session,
            send=send,
            user_context=user_context,
            user_id=user_id,
            pack_secrets=pack_secrets,
            session_id=str(chat_id),
        )
        if not composer_context:
            return _with_pack_injection(pack_injection, None, False)
        slash_invocation = composer_context.get("slash_command")
        command_only = _is_command_only(slash_invocation, content)
        slash_mentions = await self._apply_slash_command(
            slash_invocation,
            query_session=query_session,
            chat_id=chat_id,
            user_id=user_id,
            user_context={**user_context, "_raw_content": content},
            send=send,
            pack_injection=pack_injection,
        )
        raw_mentions = composer_context.get("mentions") or []
        if not raw_mentions or self._resource_resolver is None:
            raw_mentions = []
        mentions: list[ComposerMention] = []
        for item in raw_mentions:
            if isinstance(item, ComposerMention):
                mentions.append(item)
            elif isinstance(item, dict):
                mentions.append(ComposerMention.model_validate(item))
        mentions.extend(slash_mentions)
        mentions = _dedupe_composer_mentions(mentions)
        mentions = await self._drop_unsubscribed_pack_mentions(mentions, pack_secrets)
        if not mentions:
            return _with_pack_injection(pack_injection, None, command_only)
        if self._resource_resolver is None:
            await send(
                self._publisher.notice(
                    level="warning",
                    code="composer_unavailable",
                    message="resource resolver unavailable",
                    session_id=str(chat_id),
                )
            )
            return _with_pack_injection(pack_injection, None, command_only)
        workspace_scope = user_context.get("workspace_scope")
        if not isinstance(workspace_scope, WorkspaceScope):
            if project_id:
                await send(
                    self._publisher.notice(
                        level="error",
                        code="forbidden",
                        message="project access denied",
                        session_id=str(chat_id),
                    )
                )
                return _with_pack_injection(pack_injection, None, command_only)
            workspace_scope = session_scope(user_id, str(chat_id))
        injector = ComposerContextInjector(self._resource_resolver)
        result = await injector.resolve_mentions(
            mentions,
            workspace_scope=workspace_scope,
            user_id=user_id,
            pack_credentials=pack_secrets.refs,
            session_id=str(chat_id),
        )
        for mention, reason in result.denied_mentions:
            await send(
                self._publisher.notice(
                    level="warning",
                    code="mention_denied",
                    message=f"mention '{mention.label}' denied: {reason}",
                    session_id=str(chat_id),
                )
            )
        await self._activate_skill_requirements(
            result,
            query_session=query_session,
            user_id=user_id,
            send=send,
            pack_secrets=pack_secrets,
            session_id=str(chat_id),
        )
        await self._gate_unsubscribed_pack_mentions(
            result, user_id=user_id, pack_secrets=pack_secrets, pack_states=pack_states
        )
        await self._sticky_mount_mentioned_mcp(
            result, query_session=query_session, send=send, session_id=str(chat_id)
        )
        return _with_pack_injection(pack_injection, result, command_only)

    def _skill_requirement_activator(
        self,
        query_session: QuerySession,
        *,
        user_id: str,
        opted_pack_ids: set[str] | None = None,
        pack_credential_refs: dict[str, str] | None = None,
        session_id: str | None = None,
    ) -> SkillRequirementActivator | None:
        if self._resource_resolver is None:
            return None
        return SkillRequirementActivator(
            resolver=self._resource_resolver,
            mount=query_session,
            user_id=user_id,
            max_sticky=self._max_sticky_mcp,
            opted_pack_ids=opted_pack_ids,
            pack_credential_refs=pack_credential_refs,
            session_id=session_id,
        )

    async def _release_query_mcp_session(self, chat_id: str) -> None:
        if self._resource_resolver is None:
            return
        with contextlib.suppress(Exception):
            await self._resource_resolver.release_mcp_session(chat_id)

    async def _user_opted_pack_ids(self, user_id: str) -> set[str]:
        secrets = await self._user_pack_secrets(user_id)
        return secrets.opted

    async def _user_pack_secrets(self, user_id: str) -> _UserPackSecrets:
        if self._plugin_pack_opt_ins is None:
            return _UserPackSecrets(opted=set(), refs={}, payloads={})
        records = await self._plugin_pack_opt_ins.list_for_user(user_id)
        opted = {record.pack_id for record in records if record.enabled}
        refs: dict[str, str] = {}
        enabled_refs: list[tuple[str, str]] = []
        for record in records:
            if not record.credentials_ref:
                continue
            refs[record.pack_id] = record.credentials_ref
            if record.enabled:
                enabled_refs.append((record.pack_id, record.credentials_ref))
        payloads: dict[str, dict[str, Any]] = {}
        store = self._resource_resolver.secret_store if self._resource_resolver else None
        if store is not None and enabled_refs:
            get_many = getattr(store, "get_many", None)
            if callable(get_many):
                fetched = await get_many([ref for _, ref in enabled_refs])
                for pack_id, ref in enabled_refs:
                    payloads[pack_id] = fetched.get(ref) or {}
            else:
                for pack_id, ref in enabled_refs:
                    payloads[pack_id] = await store.get(ref) or {}
        return _UserPackSecrets(opted=opted, refs=refs, payloads=payloads)

    async def _auto_mount_official_plugin_packs(
        self,
        injection: ComposerInjectionResult,
        *,
        query_session: QuerySession,
        send: Any,
        user_context: dict[str, Any],
        user_id: str,
        pack_secrets: _UserPackSecrets,
        session_id: str,
    ) -> list[Any]:
        if self._resources is None or self._resource_resolver is None:
            return []
        from core.plugins.credentials import PluginCredentialResolver
        from core.plugins.mcp_pack_runtime import (
            list_official_pack_states,
            plugin_pack_l1_fragment,
            ready_skill_roots,
            ready_skill_summaries,
        )

        del user_id
        opted = pack_secrets.opted
        states = await list_official_pack_states(
            self._resources,
            secret_store=self._resource_resolver.secret_store,
            registry=self._plugin_pack_registry,
            decrypt_platform_secrets_for=opted,
        )
        subscribed = [state for state in states if state.manifest.pack_id in opted]
        roots = ready_skill_roots(subscribed, user_payloads=pack_secrets.payloads)
        ready_ids = [
            state.manifest.pack_id
            for state in subscribed
            if state.ready_for(pack_secrets.payloads.get(state.manifest.pack_id))
        ]
        ready_digests = tuple(
            (state.manifest.pack_id, state.manifest.digest)
            for state in subscribed
            if state.manifest.pack_id in ready_ids and state.manifest.digest
        )
        ports = dict(user_context.get("_ports") or {})
        ports["plugin_pack_ids"] = list(ready_ids)
        if ready_digests:
            ports["plugin_pack_digests"] = ready_digests
        else:
            ports.pop("plugin_pack_digests", None)
        ports["plugin_skill_summaries"] = ready_skill_summaries(
            subscribed, user_payloads=pack_secrets.payloads
        )
        if self._plugin_pack_opt_ins is not None:
            ports["plugin_credential_resolver"] = PluginCredentialResolver(
                self._resources,
                self._resource_resolver.secret_store,
                self._plugin_pack_opt_ins,
                oauth_refresher=(
                    self._plugin_pack_oauth.ensure_fresh_access_token
                    if self._plugin_pack_oauth is not None
                    else None
                ),
                registry=self._plugin_pack_registry,
            )
        if roots:
            ports["plugin_skill_roots"] = [str(path) for path in roots]
        else:
            ports.pop("plugin_skill_roots", None)
        user_context["_ports"] = ports
        changed, unavailable = await self._mount_ready_plugin_packs(
            states,
            query_session=query_session,
            send=send,
            pack_secrets=pack_secrets,
            session_id=session_id,
        )
        fragment = plugin_pack_l1_fragment(
            subscribed,
            user_payloads=pack_secrets.payloads,
            unavailable=unavailable,
        )
        if fragment:
            injection.system_fragments.append(fragment)
        if changed:
            await send(
                self._publisher.session_updated(
                    session_id=session_id,
                    selection="mcp:plugin_pack",
                    route_reason="plugin_pack",
                    mounted_mcp=self._mounted_mcp_payload(query_session),
                )
            )
        return states

    async def _mount_ready_plugin_packs(
        self,
        states,
        *,
        query_session: QuerySession,
        send: Any,
        pack_secrets: _UserPackSecrets,
        session_id: str | None = None,
    ) -> tuple[bool, dict[str, str]]:
        allowed = {
            state.mcp.slug
            for state in states
            if state.mcp is not None
            and state.manifest.pack_id in pack_secrets.opted
            and state.ready_for(pack_secrets.payloads.get(state.manifest.pack_id))
        }
        pack_slugs = {state.mcp.slug for state in states if state.mcp is not None}
        dropped_any = False
        for slug in list(query_session.mounted_resource_slugs()):
            if slug not in pack_slugs or slug in allowed:
                continue
            if query_session.drop_resource_tools(slug):
                dropped_any = True
        truncated: list[str] = []
        unavailable: dict[str, str] = {}
        mounted_any = False
        for state in states:
            if state.mcp is None or state.mcp.slug not in allowed:
                continue
            slug = state.mcp.slug
            if query_session.is_sticky_suppressed(slug):
                continue
            already = query_session.mounted_resource_slugs()
            if slug in already:
                continue
            if len(already) >= self._max_sticky_mcp:
                truncated.append(state.manifest.pack_id)
                unavailable[state.manifest.pack_id] = (
                    f"skipped: at most {self._max_sticky_mcp} MCP servers can be mounted"
                )
                continue
            cred_ref = (
                pack_secrets.refs.get(state.manifest.pack_id)
                if state.manifest.auth_scope == "user"
                else None
            )
            bindings, error = await self._resource_resolver.mcp_tool_bindings(
                state.mcp, credentials_ref=cred_ref, session_id=session_id or None
            )
            if not bindings:
                unavailable[state.manifest.pack_id] = error or "discovery returned no tools"
                continue
            desc_parts = [
                part
                for part in (
                    state.manifest.description.strip(),
                    state.manifest.description_zh.strip(),
                )
                if part
            ]
            pack_desc = " / ".join(dict.fromkeys(desc_parts))
            query_session.mount_resource_tools(
                slug,
                bindings,
                name=state.mcp.name,
                description=pack_desc,
                error=error,
            )
            mounted_any = True
        if truncated:
            await send(
                self._publisher.notice(
                    level="warning",
                    code="plugin_pack_limit",
                    message=(
                        f"at most {self._max_sticky_mcp} MCP servers can be mounted; "
                        f"skipped plugin packs: {', '.join(truncated)}"
                    ),
                    session_id=session_id or "",
                )
            )
        return mounted_any or dropped_any, unavailable

    async def _drop_unsubscribed_pack_mentions(
        self,
        mentions: list[ComposerMention],
        pack_secrets: _UserPackSecrets,
    ) -> list[ComposerMention]:
        """Closed packs and pack playbooks must not resolve from leftover @ chips."""
        if self._resources is None:
            return mentions
        from core.plugins.mcp_pack_models import official_pack_skill_ids
        from core.plugins.mcp_pack_runtime import plugin_pack_id
        from core.resources.platform_skills import skill_id_of_binding

        pack_skill_ids = official_pack_skill_ids()
        kept: list[ComposerMention] = []
        for mention in mentions:
            if mention.kind != "resource":
                kept.append(mention)
                continue
            slug = str(mention.slug or "").strip()
            if slug in pack_skill_ids:
                continue
            binding = await self._resources.find_by_id(mention.id)
            pack_id = plugin_pack_id(binding) if binding is not None else None
            if pack_id is not None and pack_id not in pack_secrets.opted:
                continue
            if (
                binding is not None
                and binding.kind == "skill"
                and skill_id_of_binding(binding) in pack_skill_ids
            ):
                continue
            kept.append(mention)
        return kept

    async def _gate_unsubscribed_pack_mentions(
        self,
        result: ComposerInjectionResult,
        *,
        user_id: str,
        pack_secrets: _UserPackSecrets,
        pack_states: list[Any] | None = None,
    ) -> None:
        """Tools attach only when the user opted in; closed packs stay unmounted."""
        if self._resources is None or self._resource_resolver is None:
            return
        from core.plugins.mcp_pack_runtime import list_official_pack_states

        del user_id
        states = (
            pack_states
            if pack_states is not None
            else await list_official_pack_states(
                self._resources,
                secret_store=self._resource_resolver.secret_store,
                registry=self._plugin_pack_registry,
            )
        )
        allowed = {
            state.mcp.slug
            for state in states
            if state.mcp is not None
            and state.manifest.pack_id in pack_secrets.opted
            and state.ready_for(pack_secrets.payloads.get(state.manifest.pack_id))
        }
        pack_slugs = {state.mcp.slug for state in states if state.mcp is not None}
        gated = pack_slugs - allowed
        if not gated:
            return
        result.tool_bindings = [
            binding
            for binding in result.tool_bindings
            if str(binding.metadata.get("slug") or "") not in gated
        ]
        result.extra_tools = [
            name
            for name in result.extra_tools
            if not any(
                name == f"mcp__{slug}__*" or name.startswith(f"mcp__{slug}__") for slug in gated
            )
        ]

    async def _activate_skill_requirements(
        self,
        result: ComposerInjectionResult,
        *,
        query_session: QuerySession,
        user_id: str,
        send: Any,
        pack_secrets: _UserPackSecrets,
        session_id: str,
    ) -> None:
        """Mount every invoked skill's ``requires.resources[]`` (MCP-10).

        Outcomes become cite lines so the model knows which declared tools are
        really there; unmet *required* entries also surface as a structured
        warning, and any successful mount is announced via ``mounted_mcp``.
        """
        if not result.skill_requirements:
            return
        activator = self._skill_requirement_activator(
            query_session,
            user_id=user_id,
            opted_pack_ids=pack_secrets.opted,
            pack_credential_refs=pack_secrets.refs,
            session_id=session_id,
        )
        if activator is None:
            return
        mounted_any = False
        for skill_id, requires in result.skill_requirements.items():
            outcomes = await activator.activate(requires)
            result.add_hint_lines(requirement_lines(skill_id, outcomes))
            for outcome in outcomes:
                if outcome.status == "mounted":
                    mounted_any = True
                elif not outcome.satisfied and not outcome.requirement.optional:
                    await send(
                        self._publisher.notice(
                            level="warning",
                            code="skill_requirement_unmet",
                            message=(
                                f"skill '{skill_id}' requires {outcome.requirement.spec} "
                                f"({outcome.status}): {outcome.error or 'unavailable'}"
                            ),
                            session_id=session_id,
                        )
                    )
        if mounted_any:
            await send(
                self._publisher.session_updated(
                    session_id=session_id,
                    selection="mcp:skill_requires",
                    route_reason="skill_requires",
                    mounted_mcp=self._mounted_mcp_payload(query_session),
                )
            )

    async def _sticky_mount_mentioned_mcp(
        self,
        result: ComposerInjectionResult,
        *,
        query_session: QuerySession,
        send: Any,
        session_id: str = "",
    ) -> None:
        """``@`` an ``mcp_server`` mounts the same sticky tools as the hidden ``/mcp``."""
        by_slug: dict[str, list[ResolvedToolBinding]] = {}
        names: dict[str, str] = {}
        for binding in result.tool_bindings:
            if binding.kind != "mcp_server":
                continue
            slug = str(binding.metadata.get("slug") or "").strip()
            if not slug:
                continue
            by_slug.setdefault(slug, []).append(binding)
            names[slug] = str(binding.metadata.get("resource_name") or slug)
        if not by_slug:
            return
        mounted_any = False
        for slug, bindings in by_slug.items():
            already = query_session.mounted_resource_slugs()
            if slug in already:
                continue
            if len(already) >= self._max_sticky_mcp:
                await send(
                    self._publisher.notice(
                        level="warning",
                        code="mcp_sticky_limit",
                        message=(
                            f"at most {self._max_sticky_mcp} MCP servers can be mounted per session"
                        ),
                        session_id=session_id,
                    )
                )
                continue
            query_session.mount_resource_tools(slug, bindings, name=names[slug])
            mounted_any = True
        if mounted_any:
            await send(
                self._publisher.session_updated(
                    session_id=session_id,
                    selection="mcp:mention",
                    route_reason="mention:@mcp",
                    mounted_mcp=self._mounted_mcp_payload(query_session),
                )
            )

    async def _apply_mcp_command(
        self,
        parsed: SlashCommandInvocation,
        *,
        query_session: QuerySession,
        user_id: str,
        send: Any,
        session_id: str | None = None,
    ) -> list[ComposerMention]:
        """``/mcp <slug>`` mounts for the session; ``off <slug>`` unmounts; ``list`` reports."""
        if self._resource_resolver is None:
            raise SlashCommandError("resource resolver unavailable", code="slash_unavailable")
        target = parsed.arg_values["target"].strip().lower()

        async def _announce(selection: str) -> None:
            await send(
                self._publisher.session_updated(
                    session_id=session_id or "",
                    selection=selection,
                    route_reason="slash_command:/mcp",
                    mounted_mcp=self._mounted_mcp_payload(query_session),
                )
            )

        if target == "list":
            await _announce("mcp:list")
            return []
        if target == "off":
            slug = parsed.args[1].strip() if len(parsed.args) > 1 else ""
            if not slug:
                raise SlashCommandError(
                    "/mcp off requires a slug", code="invalid_slash_command_args"
                )
            if not query_session.unmount_resource_tools(slug):
                raise SlashCommandError(f"MCP not mounted: {slug}", code="mcp_not_mounted")
            await _announce(f"mcp:off:{slug}")
            return []

        slug = parsed.arg_values["target"].strip()
        binding = await self._resource_resolver.find_accessible_by_slug(
            slug, user_id=user_id, kind="mcp_server"
        )
        if binding is None or binding.kind != "mcp_server":
            raise SlashCommandError(
                f"MCP resource not found: {slug}", code="mcp_resource_not_found"
            )
        mounted = query_session.mounted_resource_slugs()
        if binding.slug not in mounted and len(mounted) >= self._max_sticky_mcp:
            raise SlashCommandError(
                f"at most {self._max_sticky_mcp} MCP servers can be mounted per session; "
                f"run /mcp off <slug> first",
                code="mcp_sticky_limit",
            )
        pack_secrets = await self._user_pack_secrets(user_id)
        if binding.pack_ref and binding.pack_ref not in pack_secrets.opted:
            raise SlashCommandError(
                f"MCP resource not found: {slug}", code="mcp_resource_not_found"
            )
        tool_bindings, error = await self._resource_resolver.mcp_tool_bindings(
            binding,
            credentials_ref=pack_secrets.refs.get(binding.pack_ref or ""),
            session_id=session_id,
        )
        if not tool_bindings:
            raise SlashCommandError(
                f"MCP {binding.slug} exposes no tools" + (f": {error}" if error else ""),
                code="mcp_no_tools",
            )
        query_session.mount_resource_tools(
            binding.slug,
            tool_bindings,
            name=binding.name,
            description=str(binding.description or "").strip(),
            error=error,
        )
        await _announce(f"mcp:{binding.slug}")
        return [
            ComposerMention(
                kind="resource",
                id=binding.id,
                label=binding.name,
                slug=binding.slug,
                intent="invoke",
            )
        ]

    @staticmethod
    def _mounted_mcp_payload(query_session: QuerySession) -> list[dict[str, Any]]:
        return [
            {
                "slug": mounted.slug,
                "name": mounted.name,
                "tool_count": len(mounted.bindings),
                "tools": [tool.name for tool in mounted.bindings],
                "error": mounted.error,
            }
            for mounted in query_session.mounted_resources()
        ]

    async def _apply_slash_command(
        self,
        invocation: dict[str, Any] | None,
        *,
        query_session: QuerySession,
        chat_id: ChatSessionId,
        user_id: str,
        user_context: dict[str, Any],
        send: Any,
        pack_injection: ComposerInjectionResult | None = None,
    ) -> list[ComposerMention]:
        """Apply session-scoped slash command side effects before processing.

        - query scope (skill): handled via mention resolution, no-op here.
        - session scope (model/mcp/agent): apply immediate side effects.
        - ui scope (help/clear): client-side only, ignored server-side.
        """
        if not invocation:
            return []
        if self._slash_commands is None:
            raise SlashCommandError("slash command registry unavailable", code="slash_unavailable")
        parsed: SlashCommandInvocation = self._slash_commands.validate_invocation(invocation)
        if parsed.spec.scope == "ui":
            return []
        if parsed.name == "skill":
            skill_id = parsed.arg_values["skill_id"]
            if self._resource_resolver is None:
                raise SlashCommandError("resource resolver unavailable", code="slash_unavailable")
            scope = user_context.get("workspace_scope")
            binding = await self._resource_resolver.find_accessible_by_slug(
                skill_id,
                user_id=user_id,
                workspace_scope=scope if isinstance(scope, WorkspaceScope) else None,
            )
            if binding is None or binding.kind != "skill":
                raise SlashCommandError(
                    f"Skill resource not found: {skill_id}",
                    code="skill_resource_not_found",
                )
            await send(
                self._publisher.session_updated(
                    session_id=str(chat_id),
                    selection=f"skill:{binding.slug}",
                    route_reason="slash_command:/skill",
                )
            )
            return [
                ComposerMention(
                    kind="resource",
                    id=binding.id,
                    label=binding.name,
                    slug=binding.slug,
                    intent="invoke",
                )
            ]
        if parsed.name == "model":
            selection = str(parsed.arg_values["model_id"]).strip()
            if not selection:
                raise SlashCommandError("model selection must not be empty", code="invalid_request")
            try:
                await query_session.validate_model_selection(selection, user_id)
            except LlmSettingsValidationError as exc:
                raise SlashCommandError(str(exc), code="invalid_request") from exc
            query_session.set_model_override(selection)
            if self._sessions is not None and hasattr(self._sessions, "update_preferences"):
                # SessionRepository atomically drops mismatched thinking_payload inside the tx.
                merged = await self._sessions.update_preferences(
                    str(chat_id), {"model_override": selection}
                )
                sync_hook = getattr(self, "_preferences_sync_hook", None)
                if callable(sync_hook):
                    sync_hook(str(chat_id), merged)
            await send(
                self._publisher.session_updated(
                    session_id=str(chat_id),
                    selection=selection,
                    route_reason="slash_command:/model",
                )
            )
            return []
        if parsed.name == "mcp":
            return await self._apply_mcp_command(
                parsed,
                query_session=query_session,
                user_id=user_id,
                send=send,
                session_id=str(chat_id),
            )
        if parsed.name == "agent":
            profile_id = parsed.arg_values["profile_id"]
            if self._agent_manager is None:
                raise SlashCommandError("agent manager unavailable", code="slash_unavailable")
            if self._agent_manager.catalog is not None:
                agent = await self._agent_manager.catalog.resolve(profile_id, user_id=user_id)
            else:
                agent = await self._agent_manager.registry.resolve_agent_async(
                    profile_id, user_id=user_id
                )
            if agent is None or not agent.is_directly_delegatable:
                raise SlashCommandError(
                    f"Agent not found or not callable: {profile_id}. "
                    "Usage: /agent <agent_id> <task>",
                    code="agent_not_found",
                )
            if len(parsed.args) < 2 and _is_command_only(
                invocation, str(user_context.get("_raw_content") or "")
            ):
                raise SlashCommandError(
                    f"Usage: /agent {agent.agent_id} <task>",
                    code="invalid_slash_command_args",
                )
            return [
                ComposerMention(
                    kind="agent_profile",
                    id=agent.agent_id,
                    label=agent.name,
                    slug=agent.agent_id,
                    intent="invoke",
                )
            ]
        if parsed.name == "compact":
            result = await query_session.compact_context(
                session_id=str(chat_id),
                user_context=user_context,
                language=user_context.get("language")
                if isinstance(user_context.get("language"), str)
                else None,
                composer_context=(
                    pack_injection
                    if (pack_injection is not None and not pack_injection.is_empty)
                    else None
                ),
            )
            if not result.compacted or result.summary_message is None:
                raise SlashCommandError(
                    f"/compact failed: {result.reason}",
                    code="compaction_failed",
                )
            await send(
                self._publisher.full_message(
                    DisplayMessage.from_unified(result.summary_message),
                    session_id=str(chat_id),
                )
            )
            await send(
                self._publisher.session_updated(
                    session_id=str(chat_id),
                    selection="context:compacted",
                    route_reason="slash_command:/compact",
                )
            )
            return []
        return []


def _with_pack_injection(
    pack: ComposerInjectionResult,
    result: ComposerInjectionResult | None,
    command_only: bool,
) -> tuple[ComposerInjectionResult | None, bool]:
    if result is None:
        return (None if pack.is_empty else pack), command_only
    if pack.system_fragments:
        result.system_fragments = [*pack.system_fragments, *result.system_fragments]
    return result, command_only


def _dedupe_composer_mentions(mentions: list[ComposerMention]) -> list[ComposerMention]:
    """``/mcp`` picker sends both an @ mention and a slash command; the slash
    handler synthesizes the same resource again. Keep one chip, prefer invoke."""
    by_key: dict[str, ComposerMention] = {}
    order: list[str] = []
    for mention in mentions:
        key = mention.id or f"{mention.kind}:{mention.slug or mention.label}"
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = mention
            order.append(key)
            continue
        if existing.intent != "invoke" and mention.intent == "invoke":
            by_key[key] = mention
    return [by_key[key] for key in order]


def _is_command_only(invocation: dict[str, Any] | None, content: str) -> bool:
    if not invocation:
        return False
    name = str(invocation.get("name") or "").strip().lower()
    args = invocation.get("args") if isinstance(invocation.get("args"), list) else []
    # Query-scoped commands carry a task right after their target id; never swallow the turn.
    if name == "agent":
        if len(args) >= 2:
            return False
        raw = str(invocation.get("raw") or "").strip()
        return bool(raw) and content.strip() == raw
    raw = str(invocation.get("raw") or "").strip()
    return bool(raw) and content.strip() == raw


def _strip_query_slash_prefix(invocation: dict[str, Any] | None, content: str) -> str:
    """Strip `/agent <profile_id>` prefix so the model sees the clean user task."""
    if not invocation:
        return content
    name = str(invocation.get("name") or "").strip().lower()
    if name != "agent":
        return content
    args = invocation.get("args") if isinstance(invocation.get("args"), list) else []
    if len(args) < 2:
        return content
    parts = content.strip().split(None, 2)
    if len(parts) == 3 and parts[0].lower() == "/agent":
        return parts[2].strip()
    return content
