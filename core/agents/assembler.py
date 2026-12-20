"""Unified 3-layer AgentRuntimeAssembler (Platform → AgentProfile → InvocationOverlay).

Compiles any AgentProfile (primary, specialist, generic, team_member, internal)
into an immutable ``AgentExecutionSpec`` so ``QuerySession`` runs one unified
harness with zero ``if subagent:`` branching.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from core.agents.models import (
    AgentExecutionSpec,
    AgentProfile,
    ApprovalPolicy,
    InvocationOverlay,
    MemoryAccess,
    PermissionRule,
    SkillBindingSpec,
    can_bind_private_agent_skills,
    resolve_effective_memory_access,
)
from core.agents.policy import PolicyEvaluator, tighten_approval_policy
from core.agents.prompt import PromptComposer, prompt_spec_for_profile
from core.agents.tool_groups import TOOL_GROUPS, expand_tool_specs
from core.assistant.access import ASSISTANT_ACCESS_PORT
from core.config.models import OrchestrationConfig
from core.orchestration.composer_tools import build_composer_tool
from core.prompts import derive_capabilities
from core.resources.models import ResolvedToolBinding
from core.skills.agent_skills import load_agent_skills_by_ids
from core.skills.catalog import render_skills_catalog
from core.skills.loader import load_skill_file, load_skills
from core.skills.models import SkillRef, SkillSummary
from core.tools.base import (
    PORT_MEMORY,
    InvalidToolRequiresError,
    Tool,
    ToolServices,
    derive_available_capabilities,
    parse_tool_requires,
)
from core.tools.builtin.deferred_tools import ToolCallTool, ToolSearchTool
from core.tools.manifest_loader import list_builtin_tool_names

logger = logging.getLogger(__name__)
McpSlugResolver = Callable[[str, str, str | None], Awaitable[list[ResolvedToolBinding]]]


@dataclass
class AgentRuntimeAssembler:
    """Compiles Platform + AgentProfile + InvocationOverlay → AgentExecutionSpec."""

    prompt_composer: PromptComposer
    orchestration_config: OrchestrationConfig
    storage_root: str
    mcp_slug_resolver: McpSlugResolver | None = None
    mcp_invoker: Any | None = None
    platform_must_get_skills: bool = False

    def compile_sync(
        self,
        profile: AgentProfile,
        *,
        available_tools: Sequence[Tool],
        overlay: InvocationOverlay | None = None,
        parent_tools: Sequence[Tool] | None = None,
        user_id: str = "",
        username: str = "",
        session_id: str = "",
        project_id: str | None = None,
        language: str = "zh-CN",
        depth: int = 0,
        worker_catalog: str = "",
        ports: dict[str, Any] | None = None,
        services: ToolServices | None = None,
        available_capabilities: frozenset[str] | None = None,
    ) -> AgentExecutionSpec:
        """Synchronous compilation path for surface roles with no async MCP/explicit skill I/O."""
        ov = overlay or InvocationOverlay()
        effective_ports = dict(ports or {})
        effective_ports.update(ov.extra_ports)
        resolved_caps = (
            available_capabilities
            if available_capabilities is not None
            else derive_available_capabilities(
                services=services,
                ports=effective_ports,
                storage_root=self.storage_root,
            )
        )
        (
            approval_policy,
            skills_mode,
            allowed_skill_ids,
            policy,
            extra_allowed,
            source_pool,
        ) = self._prepare_policy_and_pool(
            profile,
            overlay=ov,
            available_tools=available_tools,
            parent_tools=parent_tools,
            depth=depth,
            effective_ports=effective_ports,
        )
        final_tools, deferred_tools, policy, unavailable_tools = self._finalize_tools(
            profile,
            available_tools=available_tools,
            source_pool=source_pool,
            extra_allowed=extra_allowed,
            policy=policy,
            mcp_tools=[],
            available_capabilities=resolved_caps,
        )
        visible_skill_ids = tuple(
            sid for sid in sorted(allowed_skill_ids) if policy.is_visible("skill", sid)
        )
        return self._build_execution_spec(
            profile,
            overlay=ov,
            final_tools=final_tools,
            deferred_tools=deferred_tools,
            policy=policy,
            approval_policy=approval_policy,
            skills_mode=skills_mode,
            visible_skill_ids=visible_skill_ids,
            skills_digest="",
            preloaded_skill_prompt="",
            resolved_explicit_skills=(),
            user_id=user_id,
            username=username,
            project_id=project_id,
            language=language,
            worker_catalog=worker_catalog,
            effective_ports=effective_ports,
            unavailable_tools=unavailable_tools,
        )

    def _prepare_policy_and_pool(
        self,
        profile: AgentProfile,
        *,
        overlay: InvocationOverlay,
        available_tools: Sequence[Tool],
        parent_tools: Sequence[Tool] | None,
        depth: int,
        effective_ports: dict[str, Any],
    ) -> tuple[
        ApprovalPolicy,
        Any,
        frozenset[str],
        PolicyEvaluator,
        set[str],
        list[Tool],
    ]:
        # 1. Monotonic approval_policy
        parent_approval_raw = effective_ports.get("parent_approval_policy")
        parent_approval: ApprovalPolicy | None = (
            parent_approval_raw if parent_approval_raw in {"bubble", "auto_deny"} else None
        )
        approval_policy: ApprovalPolicy = tighten_approval_policy(
            profile.approval_policy,
            overlay.approval_policy_override,
            parent=parent_approval,
        )

        # 2. Skills mode & whitelist (overlay may only add authorized skill IDs when not catalog)
        skill_spec = profile.skill_binding or SkillBindingSpec()
        skills_mode = skill_spec.mode
        profile_skill_ids: frozenset[str] = frozenset(
            rid for raw in skill_spec.ids if (rid := SkillRef.parse(str(raw)).resource_id)
        )
        allowed_skill_set: set[str] = set(profile_skill_ids)
        if overlay.extra_skills:
            for raw in overlay.extra_skills:
                rid = SkillRef.parse(str(raw)).resource_id
                if rid:
                    allowed_skill_set.add(rid)
            if skills_mode == "none" and allowed_skill_set:
                skills_mode = "explicit"
        allowed_skill_ids = frozenset(allowed_skill_set)

        # 3. Expand tool specs (composed = explicit only; empty = ZERO tools for non-primary!)
        extra_allowed: set[str] = set()
        if effective_ports.get(ASSISTANT_ACCESS_PORT) is not None:
            extra_allowed.update(TOOL_GROUPS["group:assistant_read"])

        parent_policy = effective_ports.get("parent_policy_evaluator")
        parent_rules: tuple[PermissionRule, ...] = ()
        if isinstance(parent_policy, PolicyEvaluator):
            parent_rules = tuple(r for r in parent_policy.rules if r.effect in {"deny", "ask"})

        explicit_tool_names: frozenset[str] | None
        if profile.is_primary:
            source_pool = list(available_tools)
            tool_names = expand_tool_specs(profile.tools)
            extra_allowed.update(list_builtin_tool_names())
            extra_allowed.add("expand_tool_result")
            explicit_tool_names = frozenset(tool_names) if tool_names else None
            if explicit_tool_names is not None:
                extra_allowed.update(explicit_tool_names)
                explicit_tool_names = None
        elif profile.inherits_parent_tools:
            source_pool = list(parent_tools) if parent_tools is not None else list(available_tools)
            explicit_tool_names = None
        else:
            source_pool = list(available_tools)
            tool_names = expand_tool_specs(profile.tools)
            explicit_tool_names = frozenset(tool_names)

        # 4. Merge permission rules monotonically (parent/overlay only add deny/ask)
        overlay_rules = tuple(r for r in overlay.extra_rules if r.effect in {"deny", "ask"})
        merged_rules: tuple[PermissionRule, ...] = (
            *parent_rules,
            *profile.permission_rules,
            *overlay_rules,
        )

        # 5. Build PolicyEvaluator (single-level delegation is hardcoded in PolicyEvaluator)
        in_team_run = bool(
            effective_ports.get("team_run_id")
            or effective_ports.get("team_kb")
            or effective_ports.get("team_report_hook")
            or effective_ports.get("team_run_repo")
        )
        parent_mem_raw = effective_ports.get("memory_access")
        parent_mem: MemoryAccess | None = (
            parent_mem_raw if parent_mem_raw in {"none", "read_only", "read_write"} else None
        )
        effective_memory_access = resolve_effective_memory_access(
            profile.memory_access,
            role_kind=profile.role_kind or "specialist",
            is_review=(profile.agent_id == "atlas_review"),
            parent_memory_access=parent_mem,
        )
        policy = PolicyEvaluator(
            role_kind=profile.role_kind or "specialist",
            rules=merged_rules,
            skills_mode=skills_mode,
            allowed_skill_ids=allowed_skill_ids,
            depth=depth,
            in_team_run=in_team_run,
            explicit_tool_names=explicit_tool_names,
            extra_allowed_tools=frozenset(extra_allowed),
            memory_access=effective_memory_access,
        )
        return approval_policy, skills_mode, allowed_skill_ids, policy, extra_allowed, source_pool

    def _finalize_tools(
        self,
        profile: AgentProfile,
        *,
        available_tools: Sequence[Tool],
        source_pool: list[Tool],
        extra_allowed: set[str],
        policy: PolicyEvaluator,
        mcp_tools: list[Tool],
        available_capabilities: frozenset[str] | None = None,
    ) -> tuple[
        tuple[Tool, ...],
        tuple[Tool, ...],
        PolicyEvaluator,
        tuple[tuple[str, tuple[str, ...]], ...],
    ]:
        has_any_tool_capability = (
            profile.is_primary
            or profile.inherits_parent_tools
            or bool(policy.explicit_tool_names)
            or bool(mcp_tools)
            or bool(extra_allowed)
        )
        need_policy_refresh = False
        if has_any_tool_capability and "expand_tool_result" not in policy.extra_allowed_tools:
            extra_allowed.add("expand_tool_result")
            need_policy_refresh = True
        if mcp_tools:
            for meta_name in ("tool_search", "tool_call"):
                if meta_name not in policy.extra_allowed_tools:
                    extra_allowed.add(meta_name)
                    need_policy_refresh = True
        if need_policy_refresh:
            policy = PolicyEvaluator(
                role_kind=policy.role_kind,
                rules=policy.rules,
                skills_mode=policy.skills_mode,
                allowed_skill_ids=policy.allowed_skill_ids,
                depth=policy.depth,
                in_team_run=policy.in_team_run,
                explicit_tool_names=policy.explicit_tool_names,
                extra_allowed_tools=frozenset(extra_allowed),
                memory_access=policy.memory_access,
            )
        merged_pool: dict[str, Tool] = {}
        for tool in source_pool:
            if not mcp_tools and (
                tool.name in {"tool_search", "tool_call"} or tool.name.startswith("mcp__")
            ):
                continue
            merged_pool[tool.name] = tool
        if profile.inherits_parent_tools and "bash" in merged_pool:
            child_bash = next((t for t in available_tools if t.name == "bash"), None)
            if child_bash is not None:
                merged_pool["bash"] = child_bash
        if extra_allowed:
            for tool in available_tools:
                if tool.name in extra_allowed and tool.name not in merged_pool:
                    merged_pool[tool.name] = tool
        if mcp_tools:
            merged_pool.setdefault("tool_search", ToolSearchTool())
            merged_pool.setdefault("tool_call", ToolCallTool())
        filtered = sorted(policy.filter_tools(list(merged_pool.values())), key=lambda t: t.name)
        effective_caps = available_capabilities
        if effective_caps is not None and policy.memory_access == "none":
            effective_caps = effective_caps - {"memory"}
        from core.tools.builtin.memory_tools import MemoryRememberTool

        final_list: list[Tool] = []
        unavailable: list[tuple[str, tuple[str, ...]]] = []
        for tool in filtered:
            try:
                required = parse_tool_requires(tool)
            except InvalidToolRequiresError as exc:
                logger.warning(
                    "assembler.tool_requires_invalid agent=%s tool=%s error=%s",
                    profile.agent_id,
                    tool.name,
                    exc,
                )
                unavailable.append((tool.name, (f"invalid_requires:{exc}",)))
                continue
            if required and effective_caps is not None:
                missing = tuple(sorted(cap for cap in required if cap not in effective_caps))
                if missing:
                    logger.warning(
                        "assembler.tool_capability_missing agent=%s tool=%s missing=%s",
                        profile.agent_id,
                        tool.name,
                        ",".join(missing),
                    )
                    unavailable.append((tool.name, missing))
                    continue
            if policy.memory_access == "read_only" and isinstance(tool, MemoryRememberTool):
                tool = tool.with_read_only(True)
            final_list.append(tool)
        return tuple(final_list), tuple(mcp_tools), policy, tuple(unavailable)

    def _build_execution_spec(
        self,
        profile: AgentProfile,
        *,
        overlay: InvocationOverlay,
        final_tools: tuple[Tool, ...],
        deferred_tools: tuple[Tool, ...],
        policy: PolicyEvaluator,
        approval_policy: ApprovalPolicy,
        skills_mode: Any,
        visible_skill_ids: tuple[str, ...],
        skills_digest: str,
        preloaded_skill_prompt: str,
        resolved_explicit_skills: tuple[SkillSummary, ...],
        user_id: str,
        username: str,
        project_id: str | None,
        language: str,
        worker_catalog: str,
        effective_ports: dict[str, Any],
        unavailable_tools: tuple[tuple[str, tuple[str, ...]], ...] = (),
    ) -> AgentExecutionSpec:
        skill_spec = profile.skill_binding or SkillBindingSpec()
        must_get = bool(
            self.platform_must_get_skills
            and skills_mode != "none"
            and not (skills_mode == "explicit" and skill_spec.preload)
        )
        effective_preloaded = preloaded_skill_prompt if skills_mode != "none" else ""
        effective_explicit_catalog = (
            skills_digest if (skills_mode != "none" and not effective_preloaded.strip()) else ""
        )
        prompt_spec = prompt_spec_for_profile(profile, preloaded_skills=effective_preloaded)
        effective_mem: MemoryAccess = policy.memory_access or (
            "read_write" if profile.is_primary else "none"
        )
        exec_caps = derive_capabilities(
            final_tools,
            surface=prompt_spec.surface,
            workspace_scope=effective_ports.get("workspace_scope"),
            is_user_chat=profile.is_primary,
            user_id=user_id,
            memory_port=(effective_ports.get(PORT_MEMORY) if effective_mem != "none" else None),
            memory_access=effective_mem,
            image_gen_client=(
                object() if any(t.name == "generate_image" for t in final_tools) else None
            ),
            must_get_skills=must_get,
            accepts_images=False,
        )
        if type(self.prompt_composer) is PromptComposer:
            system_prompt = self.prompt_composer.compose(
                profile,
                worker_catalog=worker_catalog,
                skills_digest=skills_digest,
                preloaded_skills=preloaded_skill_prompt,
                skills_mode=skills_mode,
                capabilities=exec_caps,
            )
        else:
            system_prompt = self.prompt_composer.compose(
                profile,
                worker_catalog=worker_catalog,
                skills_digest=skills_digest,
                preloaded_skills=preloaded_skill_prompt,
                skills_mode=skills_mode,
            )
        personal_selection = effective_ports.get("personal_model_selection")
        parent_selection = effective_ports.get("parent_model_selection")
        if isinstance(personal_selection, str) and personal_selection.strip():
            model_override: str | None = personal_selection.strip()
            thinking_enabled = None
            thinking_effort = None
        elif not profile.is_primary and profile.model:
            model_override = profile.model
            thinking_enabled = profile.thinking_enabled
            thinking_effort = profile.thinking_effort
        elif (
            not profile.is_primary
            and isinstance(parent_selection, str)
            and parent_selection.strip()
        ):
            model_override = parent_selection.strip()
            thinking_enabled = profile.thinking_enabled
            thinking_effort = profile.thinking_effort
        else:
            model_override = None
            thinking_enabled = None
            thinking_effort = None

        # Platform policy is authoritative; profile.limits & overlay may only tighten positive caps.
        platform_iters = (
            self.orchestration_config.max_iterations
            if profile.is_primary
            else self.orchestration_config.subagent_max_iterations
        )
        base_iters = _tighten_positive(platform_iters, profile.limits.max_iterations)
        max_iters = _tighten_positive(base_iters, overlay.max_iterations_override)

        platform_timeout = (
            None if profile.is_primary else self.orchestration_config.subagent_timeout_seconds
        )
        base_timeout = _tighten_optional(platform_timeout, profile.limits.timeout_seconds)
        timeout_seconds = _tighten_optional(base_timeout, overlay.timeout_seconds_override)
        if timeout_seconds == 0:
            timeout_seconds = None

        platform_summary = self.orchestration_config.subagent_max_summary_chars
        max_summary_chars = _tighten_positive(platform_summary, profile.limits.max_summary_chars)

        return AgentExecutionSpec(
            profile=profile,
            system_prompt=system_prompt,
            tools=final_tools,
            policy=policy,
            skills_mode=skills_mode,
            allowed_skill_ids=frozenset(visible_skill_ids),
            preloaded_skill_prompt=preloaded_skill_prompt,
            must_get_skills=must_get,
            model_override=model_override,
            thinking_enabled=thinking_enabled,
            thinking_effort=thinking_effort,
            approval_policy=approval_policy,
            max_iterations=max_iters,
            timeout_seconds=timeout_seconds,
            max_summary_chars=max_summary_chars,
            language=(language or "zh-CN").strip() or "zh-CN",
            project_id=project_id,
            username=username,
            runtime_context_block="",
            deferred_tools=deferred_tools,
            resolved_explicit_skills=resolved_explicit_skills,
            prompt_spec=prompt_spec,
            explicit_skills_catalog=effective_explicit_catalog,
            unavailable_tools=unavailable_tools,
            memory_access=effective_mem,
        )

    async def compile(
        self,
        profile: AgentProfile,
        *,
        available_tools: Sequence[Tool],
        overlay: InvocationOverlay | None = None,
        parent_tools: Sequence[Tool] | None = None,
        parent_mcp_bindings: Sequence[ResolvedToolBinding] = (),
        user_id: str = "",
        username: str = "",
        session_id: str = "",
        project_id: str | None = None,
        language: str = "zh-CN",
        depth: int | None = None,
        worker_catalog: str = "",
        ports: dict[str, Any] | None = None,
        services: ToolServices | None = None,
        available_capabilities: frozenset[str] | None = None,
    ) -> AgentExecutionSpec:
        ov = overlay or InvocationOverlay()
        effective_depth = (0 if profile.is_primary else 1) if depth is None else depth
        effective_ports = dict(ports or {})
        effective_ports.update(ov.extra_ports)
        resolved_caps = (
            available_capabilities
            if available_capabilities is not None
            else derive_available_capabilities(
                services=services,
                ports=effective_ports,
                storage_root=self.storage_root,
            )
        )
        (
            approval_policy,
            skills_mode,
            allowed_skill_ids,
            policy,
            extra_allowed,
            source_pool,
        ) = self._prepare_policy_and_pool(
            profile,
            overlay=ov,
            available_tools=available_tools,
            parent_tools=parent_tools,
            depth=effective_depth,
            effective_ports=effective_ports,
        )

        # 6. Resolve MCP bindings (explicit / inherit / overlay extra_mcp_slugs)
        mcp_tools = await self._resolve_mcp_tools(
            profile,
            overlay=ov,
            parent_mcp_bindings=parent_mcp_bindings,
            policy=policy,
            user_id=user_id,
            session_id=session_id,
        )

        # 7. Deduplicate & prune tools via PolicyEvaluator + declared tool.requires
        final_tools, deferred_tools, policy, unavailable_tools = self._finalize_tools(
            profile,
            available_tools=available_tools,
            source_pool=source_pool,
            extra_allowed=extra_allowed,
            policy=policy,
            mcp_tools=mcp_tools,
            available_capabilities=resolved_caps,
        )

        # 8. Resolve explicit skill digest / preload (strictly filtered by PolicyEvaluator)
        skill_spec = profile.skill_binding or SkillBindingSpec()
        profile_skill_ids: frozenset[str] = frozenset(
            rid for raw in skill_spec.ids if (rid := SkillRef.parse(str(raw)).resource_id)
        )
        visible_skill_ids = tuple(
            sid for sid in sorted(allowed_skill_ids) if policy.is_visible("skill", sid)
        )
        agent_layer_ids = (
            frozenset(sid for sid in visible_skill_ids if sid in profile_skill_ids)
            if can_bind_private_agent_skills(
                scope=profile.scope,
                is_primary=profile.is_primary,
                is_admin=True,
            )
            else frozenset()
        )
        skills_digest = ""
        preloaded_skill_prompt = ""
        resolved_explicit_skills: tuple[SkillSummary, ...] = ()
        if skills_mode == "explicit" and visible_skill_ids:
            (
                skills_digest,
                preloaded_skill_prompt,
                resolved_explicit_skills,
            ) = await self._render_explicit_skills(
                list(visible_skill_ids),
                user_id=user_id,
                preload=skill_spec.preload,
                workspace_scope=effective_ports.get("workspace_scope"),
                disabled_keys=effective_ports.get("skill_disabled_keys"),
                extra_roots=effective_ports.get("plugin_skill_roots"),
                preloaded_public=effective_ports.get("user_skill_summaries"),
                preloaded_plugin_skills=effective_ports.get("plugin_skill_summaries"),
                agent_layer_ids=agent_layer_ids,
            )

        return self._build_execution_spec(
            profile,
            overlay=ov,
            final_tools=final_tools,
            deferred_tools=deferred_tools,
            policy=policy,
            approval_policy=approval_policy,
            skills_mode=skills_mode,
            visible_skill_ids=visible_skill_ids,
            skills_digest=skills_digest,
            preloaded_skill_prompt=preloaded_skill_prompt,
            resolved_explicit_skills=resolved_explicit_skills,
            user_id=user_id,
            username=username,
            project_id=project_id,
            language=language,
            worker_catalog=worker_catalog,
            effective_ports=effective_ports,
            unavailable_tools=unavailable_tools,
        )

    async def _resolve_mcp_tools(
        self,
        profile: AgentProfile,
        *,
        overlay: InvocationOverlay,
        parent_mcp_bindings: Sequence[ResolvedToolBinding],
        policy: PolicyEvaluator,
        user_id: str,
        session_id: str,
    ) -> list[Tool]:
        bindings: dict[str, ResolvedToolBinding] = {}
        if profile.mcp_binding.mode == "inherit":
            for b in parent_mcp_bindings:
                bindings[b.name] = b
        slugs_to_resolve: list[str] = []
        if profile.mcp_binding.mode == "explicit":
            slugs_to_resolve.extend(profile.mcp_binding.slugs)
        for slug in overlay.extra_mcp_slugs:
            cleaned = slug.strip()
            if cleaned and cleaned not in slugs_to_resolve:
                slugs_to_resolve.append(cleaned)
        if slugs_to_resolve and self.mcp_slug_resolver is None:
            logger.warning(
                "assembler.mcp_resolver_unavailable agent=%s slugs=%s",
                profile.agent_id,
                ",".join(slugs_to_resolve),
            )
        elif slugs_to_resolve and self.mcp_slug_resolver is not None:
            for slug in slugs_to_resolve:
                try:
                    resolved = await self.mcp_slug_resolver(slug, user_id, session_id or None)
                except Exception as exc:  # noqa: BLE001 — fail-closed non-sensitive diagnostic
                    logger.warning(
                        "assembler.mcp_slug_unavailable agent=%s slug=%s error_type=%s",
                        profile.agent_id,
                        slug,
                        type(exc).__name__,
                    )
                    continue
                if not resolved:
                    logger.warning(
                        "assembler.mcp_slug_unavailable agent=%s slug=%s "
                        "reason=empty_or_unauthorized",
                        profile.agent_id,
                        slug,
                    )
                    continue
                for b in resolved:
                    bindings[b.name] = b
        out: list[Tool] = []
        for name in sorted(bindings):
            binding = bindings[name]
            meta = binding.metadata or {}
            slug = str(meta.get("slug") or "").strip()
            remote_tool = str(meta.get("remote_tool") or binding.name).strip()
            mcp_target = f"{slug}:{remote_tool}" if slug else remote_tool
            if not policy.is_mcp_binding_allowed(mcp_target, side_effect=bool(binding.side_effect)):
                continue
            if policy.evaluate("mcp", binding.name) == "deny":
                continue
            if policy.evaluate("tool", binding.name) == "deny":
                continue
            if mcp_target != binding.name and policy.evaluate("tool", mcp_target) == "deny":
                continue
            out.append(build_composer_tool(binding, mcp_invoker=self.mcp_invoker))
        return out

    async def _render_explicit_skills(
        self,
        skill_ids: list[str],
        *,
        user_id: str,
        preload: bool,
        workspace_scope: Any = None,
        disabled_keys: Any = None,
        extra_roots: Any = None,
        preloaded_public: Sequence[SkillSummary] | None = None,
        preloaded_plugin_skills: Sequence[SkillSummary] | None = None,
        agent_layer_ids: frozenset[str] = frozenset(),
    ) -> tuple[str, str, tuple[SkillSummary, ...]]:
        wanted = list(
            dict.fromkeys(
                rid for item in skill_ids if (rid := SkillRef.parse(str(item)).resource_id)
            )
        )
        if not wanted:
            return "", "", ()

        def _resolve_selected() -> list[SkillSummary]:
            agent_map = (
                load_agent_skills_by_ids(
                    self.storage_root, [s for s in wanted if s in agent_layer_ids]
                )
                if agent_layer_ids
                else {}
            )
            remaining = [sid for sid in wanted if sid not in agent_map]
            public_map: dict[str, SkillSummary] = {}
            if remaining:
                if preloaded_public is not None:
                    for summary in preloaded_public:
                        public_map.setdefault(summary.skill_id, summary)
                else:
                    for summary in load_skills(
                        self.storage_root,
                        workspace_scope,
                        user_id=user_id or None,
                        disabled_keys=disabled_keys,
                        extra_roots=extra_roots,
                    ):
                        public_map.setdefault(summary.skill_id, summary)
                if preloaded_plugin_skills:
                    for summary in preloaded_plugin_skills:
                        public_map.setdefault(summary.skill_id, summary)
                unresolved = [sid for sid in remaining if sid not in public_map]
                if unresolved and extra_roots and preloaded_public is not None:
                    for summary in load_skills(
                        self.storage_root,
                        workspace_scope,
                        user_id=user_id or None,
                        disabled_keys=disabled_keys,
                        extra_roots=extra_roots,
                    ):
                        public_map.setdefault(summary.skill_id, summary)
            selected: list[SkillSummary] = []
            seen_ids: set[str] = set()
            for sid in wanted:
                if sid in seen_ids:
                    continue
                meta = agent_map.get(sid) or public_map.get(sid)
                if meta is not None:
                    seen_ids.add(sid)
                    selected.append(meta)
            return selected

        if not preload:

            def _load_digest() -> tuple[str, tuple[SkillSummary, ...]]:
                selected = _resolve_selected()
                if not selected:
                    return "", ()
                text = render_skills_catalog(
                    selected,
                    bound_ids=[s.skill_id for s in selected],
                    explicit=True,
                ).text
                return text, tuple(selected)

            digest, resolved = await asyncio.to_thread(_load_digest)
            return digest, "", resolved

        def _load_bodies() -> tuple[str, tuple[SkillSummary, ...]]:
            from core.skills.mounts import skill_virtual_root

            selected = _resolve_selected()
            blocks: list[str] = []
            loaded_meta: list[SkillSummary] = []
            for meta in selected:
                if not meta.path.is_file():
                    continue
                doc = load_skill_file(meta.path)
                if doc.visibility != "public":
                    continue
                loaded_meta.append(meta)
                vroot = skill_virtual_root(
                    meta.path.parent,
                    meta.skill_id,
                    storage_root=self.storage_root,
                    user_id=user_id or None,
                )
                root_note = f"\nSkill directory: `{vroot}`\n" if vroot else "\n"
                blocks.append(
                    f"### Skill: {doc.name} (`{doc.skill_id}`){root_note}{doc.body.strip()}"
                )
            if not blocks:
                return "", ()
            return "## Preloaded Skills\n\n" + "\n\n".join(blocks), tuple(loaded_meta)

        preloaded, resolved = await asyncio.to_thread(_load_bodies)
        return "", preloaded, resolved


def _tool_required_capabilities(tool: Tool) -> frozenset[str]:
    return parse_tool_requires(tool)


def _tighten_positive(base: int, override: int | None) -> int:
    if override is None:
        return base
    if base == 0:
        return max(0, override)
    if override == 0:
        return base
    return min(base, override)


def _tighten_optional(base: int | None, override: int | None) -> int | None:
    if override is None:
        return base
    if base is None:
        return override
    if base == 0:
        return override
    if override == 0:
        return base
    return min(base, override)
