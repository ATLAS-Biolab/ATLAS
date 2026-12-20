"""Shared host-agnostic runtime composition (Web, Desktop, Python SDK).

Single source of truth for:
1. Protocol-validated ``atlas.providers`` extension binding (``bind_provider_extensions``).
2. Candidate tool pool construction (``build_tool_pool``).
3. Unified ``AgentProfile -> AgentRuntimeAssembler -> AgentExecutionSpec`` compilation
   (``compile_agent_session``) so Web and Headless never diverge in provider overrides,
   policy evaluation, or capability checks.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from core.agents.assembler import AgentRuntimeAssembler, McpSlugResolver
from core.agents.models import AgentExecutionSpec, AgentProfile
from core.agents.profiles import (
    ASSISTANT_AGENT_ID,
    REVIEW_AGENT_ID,
    assistant_profile,
    default_primary_profile,
)
from core.agents.prompt import PromptComposer
from core.config.models import OrchestrationConfig
from core.memory.models import MEMORY_TOOL_NAME
from core.prompts import PromptSpec
from core.providers.container import SandboxRuntime
from core.providers.extensions import AssembledProviderExtensions, ProviderExtensionPolicy
from core.providers.hpc import HpcClient
from core.providers.memory import MemoryPort
from core.providers.remote_compute import RemoteComputeProvider
from core.providers.web_search import WebSearchClient
from core.providers.workspace import WorkspaceResolver
from core.session.models import SessionKind
from core.tools.base import (
    RESERVED_PROVIDER_PORT_KEYS,
    InvalidToolRequiresError,
    Tool,
    ToolServices,
    derive_available_capabilities,
    parse_tool_requires,
)
from core.tools.builtin.message_tools import ExpandToolResultTool
from core.tools.builtin.review_tools import build_review_own_tools
from core.tools.manifest_loader import (
    ASSISTANT_READ_TOOL_NAMES,
    drop_assistant_excluded_tools,
    register_assistant_tools,
    register_builtin_tools,
)
from core.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

# Canonical protocol-checked override slots shared across all runtime hosts.
PROVIDER_EXTENSION_PROTOCOLS: dict[str, type[Any]] = {
    "web_search": WebSearchClient,
    "hpc": HpcClient,
    "container_runtime": SandboxRuntime,
    "remote_compute": RemoteComputeProvider,
    "memory": MemoryPort,
    "workspace_resolver": WorkspaceResolver,
}


@dataclass(frozen=True)
class ResolvedProviderBundle:
    """Protocol-bound platform providers shared between Web DI and Headless runtime.

    Explicitly separates three views:
    - Verified built-in slots (``web_search_client``, ``hpc_client``, ...).
    - Verified third-party custom extensions (``custom_extensions``) excluding
      reserved built-in slot and capability names.
    - Raw discovered registry (``extensions``) retained solely for diagnostics
      and single-close teardown (``aclose``).
    """

    web_search_client: WebSearchClient | None = None
    hpc_client: HpcClient | None = None
    container_runtime: SandboxRuntime | None = None
    remote_compute: RemoteComputeProvider | None = None
    memory: MemoryPort | None = None
    workspace_resolver: WorkspaceResolver | None = None
    custom_extensions: Mapping[str, Any] = field(default_factory=dict)
    rejected_slots: tuple[str, ...] = ()
    extensions: AssembledProviderExtensions = field(default_factory=AssembledProviderExtensions)

    def session_extension_ports(self) -> dict[str, Any]:
        """Return only validated non-reserved custom extensions for session ports."""
        return dict(self.custom_extensions)

    def is_owned_extension(self, slot: str, instance: Any) -> bool:
        """Return True when *instance* was constructed and bound from extension *slot*."""
        return instance is not None and self.extensions.get(slot) is instance


def filter_untrusted_ports(ports: Mapping[str, Any] | None) -> dict[str, Any]:
    """Strip reserved built-in provider and capability keys from untrusted port maps."""
    if not ports:
        return {}
    filtered: dict[str, Any] = {}
    for key, value in ports.items():
        if key in RESERVED_PROVIDER_PORT_KEYS:
            logger.warning(
                "ignoring untrusted reserved port key '%s': "
                "built-in providers must be bound via ResolvedProviderBundle",
                key,
            )
            continue
        filtered[key] = value
    return filtered


def bind_provider_extensions(
    assembled: AssembledProviderExtensions,
    *,
    policy: ProviderExtensionPolicy,
    web_search_client: WebSearchClient | None = None,
    hpc_client: HpcClient | None = None,
    container_runtime: SandboxRuntime | None = None,
    remote_compute: RemoteComputeProvider | None = None,
    memory: MemoryPort | None = None,
    workspace_resolver: WorkspaceResolver | None = None,
) -> ResolvedProviderBundle:
    """Bind protocol-valid ``atlas.providers`` entries onto built-in provider slots.

    Fail-closed:
    - Any entry targeting a built-in slot in ``PROVIDER_EXTENSION_PROTOCOLS`` that
      does not satisfy its runtime-checkable Protocol raises ``TypeError`` when
      ``policy.on_error == 'raise'`` or logs a warning, records the slot in
      ``rejected_slots``, and preserves the existing default otherwise.
    - Any entry using another reserved built-in provider/capability name (e.g.
      ``hpc_client``, ``job_scheduler``, ``sandbox``) is rejected identically and
      never enters ``custom_extensions``.
    - Raw ``assembled`` is preserved untouched on ``bundle.extensions`` so teardown
      closes every constructed instance cleanly and once.
    """
    resolved: dict[str, Any] = {
        "web_search": web_search_client,
        "hpc": hpc_client,
        "container_runtime": container_runtime,
        "remote_compute": remote_compute,
        "memory": memory,
        "workspace_resolver": workspace_resolver,
    }
    rejected: list[str] = []
    for slot, protocol in PROVIDER_EXTENSION_PROTOCOLS.items():
        if slot not in assembled:
            continue
        candidate = assembled.get(slot)
        if isinstance(candidate, protocol):
            resolved[slot] = candidate
        elif policy.on_error == "raise":
            raise TypeError(f"provider extension {slot!r} does not satisfy {protocol.__name__}")
        else:
            rejected.append(slot)
            logger.warning(
                "ignoring provider extension '%s': does not satisfy %s",
                slot,
                protocol.__name__,
            )

    custom_extensions: dict[str, Any] = {}
    for name, instance in assembled.providers.items():
        if name in PROVIDER_EXTENSION_PROTOCOLS:
            continue
        if name in RESERVED_PROVIDER_PORT_KEYS:
            if policy.on_error == "raise":
                raise TypeError(f"provider extension {name!r} uses a reserved built-in slot name")
            rejected.append(name)
            logger.warning(
                "ignoring provider extension '%s': reserved built-in provider/capability name",
                name,
            )
            continue
        custom_extensions[name] = instance

    return ResolvedProviderBundle(
        web_search_client=resolved["web_search"],
        hpc_client=resolved["hpc"],
        container_runtime=resolved["container_runtime"],
        remote_compute=resolved["remote_compute"],
        memory=resolved["memory"],
        workspace_resolver=resolved["workspace_resolver"],
        custom_extensions=custom_extensions,
        rejected_slots=tuple(rejected),
        extensions=assembled,
    )


@dataclass(frozen=True)
class ToolPoolConfig:
    """Host-supplied capability switches for assembling a candidate ``ToolRegistry``."""

    container_runtime: SandboxRuntime | None = None
    hpc_client: HpcClient | None = None
    hpc_enabled: bool = False
    remote_compute_enabled: bool = False
    web_search_client: WebSearchClient | None = None
    image_gen_enabled: bool = False
    allow_exec_tools: bool | None = None
    include_builtin_tools: bool = True
    load_entry_points: bool = True
    services: ToolServices | None = None
    extra_tools: tuple[Tool, ...] = ()


def resolve_effective_execution(
    pool_config: ToolPoolConfig,
) -> tuple[bool, SandboxRuntime | None]:
    """Single source of truth for execution tool availability and bound sandbox runtime.

    - ``allow_exec_tools is False`` disables execution even when a runtime exists.
    - ``allow_exec_tools is True`` or ``None`` enables execution only when a valid
      ``SandboxRuntime`` instance is bound on ``pool_config.container_runtime``.
    """
    runtime = (
        pool_config.container_runtime
        if isinstance(pool_config.container_runtime, SandboxRuntime)
        else None
    )
    if pool_config.allow_exec_tools is False or runtime is None:
        return False, None
    return True, runtime


def build_tool_pool(
    pool_config: ToolPoolConfig,
    *,
    session_kind: SessionKind = "chat",
    subagent: bool = False,
    tool_names: Sequence[str] | None = None,
    orchestration_config: OrchestrationConfig | None = None,
    include_review_tools: bool = False,
    include_expand_tool: bool = True,
) -> ToolRegistry:
    """Build the candidate tool pool using one shared assembly contract."""
    registry = ToolRegistry()
    effective_allow_exec, effective_runtime = resolve_effective_execution(pool_config)
    effective_hpc_enabled = bool(pool_config.hpc_enabled and pool_config.hpc_client is not None)
    effective_hpc = pool_config.hpc_client if effective_hpc_enabled else None
    effective_remote = bool(pool_config.remote_compute_enabled and not subagent)
    base_services = pool_config.services
    effective_services = (
        replace(
            base_services,
            sandbox=effective_runtime,
            hpc_client=effective_hpc,
            remote_compute=base_services.remote_compute if effective_remote else None,
            image_gen=base_services.image_gen if pool_config.image_gen_enabled else None,
        )
        if base_services is not None
        else None
    )
    if pool_config.include_builtin_tools:
        register_builtin_tools(
            registry,
            runtime=effective_runtime,
            hpc_client=effective_hpc,
            hpc_enabled=effective_hpc_enabled,
            remote_compute_enabled=effective_remote,
            web_search_client=pool_config.web_search_client,
            image_gen_enabled=pool_config.image_gen_enabled,
            allow_background_bash=not subagent,
            allow_exec_tools=effective_allow_exec,
            services=effective_services,
            load_entry_points=pool_config.load_entry_points,
        )
        assistant = session_kind == "assistant" and tool_names is None
        resolver = effective_services.workspace_resolver if effective_services is not None else None
        if assistant:
            drop_assistant_excluded_tools(registry)
            register_assistant_tools(
                registry,
                runtime=effective_runtime,
                workspace_resolver=resolver,
            )
        elif tool_names is not None:
            # Subagent sessions keep read-only assistant tools ready; runner gates via port.
            register_assistant_tools(
                registry,
                runtime=effective_runtime,
                workspace_resolver=resolver,
                names=ASSISTANT_READ_TOOL_NAMES,
            )
    for tool in pool_config.extra_tools:
        registry.register(tool)
    if include_expand_tool and registry.get("expand_tool_result") is None:
        cfg = orchestration_config or OrchestrationConfig()
        registry.register(
            ExpandToolResultTool(
                max_chars=cfg.compression.expand_max_chars,
                max_tokens=cfg.compression.expand_max_tokens,
            )
        )
    if include_review_tools:
        for review_tool in build_review_own_tools(services=effective_services):
            if registry.get(review_tool.name) is None:
                registry.register(review_tool)
    return registry


def filter_registry_by_capabilities(
    registry: ToolRegistry,
    available_capabilities: frozenset[str],
) -> ToolRegistry:
    """Return a registry containing only tools with valid, satisfied ``requires``."""
    filtered = ToolRegistry()
    for tool in registry.list():
        try:
            required = parse_tool_requires(tool)
        except InvalidToolRequiresError as exc:
            logger.warning("tool_pool.tool_requires_invalid tool=%s error=%s", tool.name, exc)
            continue
        missing = tuple(sorted(cap for cap in required if cap not in available_capabilities))
        if missing:
            logger.warning(
                "tool_pool.tool_capability_missing tool=%s missing=%s",
                tool.name,
                ",".join(missing),
            )
            continue
        filtered.register(tool)
    return filtered


@dataclass(frozen=True)
class CompiledSessionBlueprint:
    """Host-agnostic result of compiling a surface AgentProfile into QuerySession inputs."""

    profile: AgentProfile | None
    execution_spec: AgentExecutionSpec | None
    registry: ToolRegistry
    prompt_spec: PromptSpec
    session_ports: dict[str, Any]
    is_review: bool
    is_assistant: bool
    memory_candidate_tools: tuple[Tool, ...] = ()


def derive_pool_capabilities(
    pool_config: ToolPoolConfig,
    *,
    ports: Mapping[str, Any] | None = None,
    storage_root: str = "",
    subagent: bool = False,
) -> frozenset[str]:
    """Derive capabilities from verified ``ToolPoolConfig`` + host switches (SSOT)."""
    effective_allow_exec, effective_runtime = resolve_effective_execution(pool_config)
    effective_remote = pool_config.remote_compute_enabled and not subagent
    base_svc = pool_config.services or ToolServices()
    effective_services = replace(
        base_svc,
        sandbox=effective_runtime,
        web_search_client=(
            pool_config.web_search_client
            if pool_config.web_search_client is not None
            else base_svc.web_search_client
        ),
        hpc_client=pool_config.hpc_client if pool_config.hpc_enabled else None,
        remote_compute=base_svc.remote_compute if effective_remote else None,
        image_gen=base_svc.image_gen if pool_config.image_gen_enabled else None,
    )
    return derive_available_capabilities(
        services=effective_services,
        ports=ports,
        storage_root=storage_root,
        hpc_enabled=pool_config.hpc_enabled,
        remote_compute_enabled=effective_remote,
        allow_exec_tools=effective_allow_exec,
        image_gen_enabled=pool_config.image_gen_enabled,
    )


def compile_agent_session(
    *,
    pool_config: ToolPoolConfig,
    orchestration_config: OrchestrationConfig,
    storage_root: str,
    profile: AgentProfile | None = None,
    main_agent: AgentProfile | None = None,
    session_kind: SessionKind = "chat",
    subagent: bool = False,
    tool_names: Sequence[str] | None = None,
    user_id: str | None = None,
    prompt_spec: PromptSpec | None = None,
    system_prompt: str | None = None,
    platform_must_get_skills: bool = False,
    resolved_providers: ResolvedProviderBundle | None = None,
    provider_extensions: AssembledProviderExtensions | None = None,
    base_ports: Mapping[str, Any] | None = None,
    assistant_ports: Mapping[str, Any] | None = None,
    include_expand_tool: bool = True,
) -> CompiledSessionBlueprint:
    """Compile any surface role (primary, assistant, review, custom) through one assembler.

    Used identically by Web DI (``Container.create_query_session``) and Headless
    (``create_headless_runtime``). Subagent base sessions pass ``subagent=True`` and
    defer final compilation to ``QuerySessionSubagentRunner`` (which runs async
    ``AgentRuntimeAssembler.compile`` for MCP and explicit skills).
    """
    effective_session_kind: SessionKind = (
        "assistant"
        if profile is not None and profile.agent_id == ASSISTANT_AGENT_ID
        else session_kind
    )
    resolved_profile = profile
    if resolved_profile is None and not subagent and tool_names is None:
        if prompt_spec is None and system_prompt is None:
            if effective_session_kind == "assistant":
                resolved_profile = assistant_profile(main_agent)
            else:
                resolved_profile = default_primary_profile(main_agent)
        elif system_prompt is not None and prompt_spec is None and effective_session_kind == "chat":
            # Headless callers passing a custom system_prompt still compile via
            # AgentRuntimeAssembler (tools, policy, limits, capabilities) while preserving
            # their explicit dedicated prompt text.
            resolved_profile = default_primary_profile(main_agent)

    is_review = resolved_profile is not None and resolved_profile.agent_id == REVIEW_AGENT_ID
    is_assistant = (
        resolved_profile is not None and resolved_profile.agent_id == ASSISTANT_AGENT_ID
    ) or (
        resolved_profile is None
        and effective_session_kind == "assistant"
        and not subagent
        and tool_names is None
    )

    registry = build_tool_pool(
        pool_config,
        session_kind=effective_session_kind,
        subagent=subagent,
        tool_names=tool_names,
        orchestration_config=orchestration_config,
        include_review_tools=is_review,
        include_expand_tool=include_expand_tool,
    )

    session_ports: dict[str, Any] = {}
    if not is_review:
        if resolved_providers is not None:
            session_ports.update(resolved_providers.session_extension_ports())
        elif provider_extensions is not None:
            session_ports.update(filter_untrusted_ports(provider_extensions.providers))
    if base_ports:
        session_ports.update(filter_untrusted_ports(base_ports))
    verified_resolver = (
        pool_config.services.workspace_resolver
        if pool_config.services is not None
        else (resolved_providers.workspace_resolver if resolved_providers is not None else None)
    )
    if verified_resolver is not None:
        session_ports["workspace_resolver"] = verified_resolver
    elif base_ports and isinstance(base_ports.get("workspace_resolver"), WorkspaceResolver):
        session_ports["workspace_resolver"] = base_ports["workspace_resolver"]
    if is_assistant and assistant_ports:
        session_ports.update(assistant_ports)

    compiled_spec: AgentExecutionSpec | None = None
    memory_candidate_tools: tuple[Tool, ...] = ()
    if resolved_profile is not None:
        pool_registry = registry
        assembler = AgentRuntimeAssembler(
            prompt_composer=PromptComposer(),
            orchestration_config=orchestration_config,
            storage_root=storage_root,
            platform_must_get_skills=platform_must_get_skills,
        )
        available_caps = derive_pool_capabilities(
            pool_config,
            ports=session_ports,
            storage_root=storage_root,
            subagent=subagent,
        )
        compiled_spec = assembler.compile_sync(
            resolved_profile,
            available_tools=list(pool_registry.list()),
            user_id=user_id or "",
            depth=0,
            ports=session_ports,
            services=pool_config.services,
            available_capabilities=available_caps,
        )
        effective_registry = ToolRegistry()
        for tool in compiled_spec.tools:
            effective_registry.register(tool)
        registry = effective_registry
        session_ports["policy_evaluator"] = compiled_spec.policy
        if resolved_profile.is_primary and not is_review and not subagent:
            rw_policy = replace(compiled_spec.policy, memory_access="read_write")
            candidates: list[Tool] = []
            for tool in pool_registry.list():
                try:
                    required = parse_tool_requires(tool)
                except InvalidToolRequiresError:
                    continue
                is_mem_tool = tool.name == MEMORY_TOOL_NAME or "memory" in required
                if not is_mem_tool:
                    continue
                if not rw_policy.is_visible("tool", tool.name):
                    continue
                if required and not required.issubset(available_caps):
                    continue
                candidates.append(tool)
            memory_candidate_tools = tuple(candidates)

    if prompt_spec is not None:
        effective_spec = prompt_spec
    elif system_prompt is not None and (system_prompt.strip() or compiled_spec is None):
        effective_spec = PromptSpec.dedicated(system_prompt)
    elif compiled_spec is not None:
        effective_spec = compiled_spec.prompt_spec or PromptSpec.main()
    elif is_assistant:
        effective_spec = PromptSpec.assistant()
    else:
        effective_spec = PromptSpec.main()

    if compiled_spec is not None and compiled_spec.prompt_spec != effective_spec:
        compiled_spec = replace(
            compiled_spec,
            prompt_spec=effective_spec,
            system_prompt=(
                system_prompt
                if (system_prompt is not None and effective_spec.surface == "dedicated")
                else compiled_spec.system_prompt
            ),
        )

    return CompiledSessionBlueprint(
        profile=resolved_profile,
        execution_spec=compiled_spec,
        registry=registry,
        prompt_spec=effective_spec,
        session_ports=session_ports,
        is_review=is_review,
        is_assistant=is_assistant,
        memory_candidate_tools=memory_candidate_tools,
    )


def build_authorized_mcp_slug_resolver(
    *,
    resource_resolver: Any,
    plugin_pack_opt_ins: Any | None = None,
    plugin_pack_registry: Any | None = None,
    resources: Any | None = None,
) -> McpSlugResolver:
    """Shared fail-closed MCP slug resolver for Web DI and Headless hosts.

    Enforces resource visibility, enabled flag, per-user plugin pack opt-in,
    pack readiness/credentials, and emits non-sensitive diagnostics when a
    declared slug cannot be mounted.
    """

    async def _resolve_mcp_slug(slug: str, uid: str, sid: str | None) -> list[Any]:
        binding = await resource_resolver.find_accessible_by_slug(
            slug, user_id=uid, kind="mcp_server"
        )
        if binding is None or not binding.enabled:
            logger.warning(
                "mcp_slug.unavailable slug=%s reason=not_found_or_disabled",
                slug,
            )
            return []
        cred_ref: str | None = None
        if binding.pack_ref:
            if plugin_pack_opt_ins is None:
                logger.warning(
                    "mcp_slug.unavailable slug=%s pack=%s reason=opt_in_store_unavailable",
                    slug,
                    binding.pack_ref,
                )
                return []
            records = await plugin_pack_opt_ins.list_for_user(uid)
            opt_in = next(
                (rec for rec in records if rec.pack_id == binding.pack_ref and rec.enabled),
                None,
            )
            if opt_in is None:
                logger.warning(
                    "mcp_slug.unavailable slug=%s pack=%s reason=user_not_opted_in",
                    slug,
                    binding.pack_ref,
                )
                return []
            cred_ref = opt_in.credentials_ref
            if resources is not None or plugin_pack_registry is not None:
                from core.plugins.mcp_pack_runtime import list_official_pack_states

                store = getattr(resource_resolver, "secret_store", None)
                user_payload = (
                    await store.get(cred_ref) if (store is not None and cred_ref) else None
                )
                repo = (
                    resources
                    if resources is not None
                    else getattr(resource_resolver, "_repository", None)
                )
                if repo is not None:
                    states = await list_official_pack_states(
                        repo,
                        secret_store=store,
                        registry=plugin_pack_registry,
                        decrypt_platform_secrets_for={binding.pack_ref},
                    )
                    pack_state = next(
                        (s for s in states if s.manifest.pack_id == binding.pack_ref),
                        None,
                    )
                    if pack_state is None or not pack_state.ready_for(user_payload):
                        logger.warning(
                            "mcp_slug.unavailable slug=%s pack=%s reason=pack_not_ready",
                            slug,
                            binding.pack_ref,
                        )
                        return []
        bindings, err = await resource_resolver.mcp_tool_bindings(
            binding,
            credentials_ref=cred_ref,
            session_id=sid,
        )
        if err and not bindings:
            logger.warning(
                "mcp_slug.unavailable slug=%s reason=discovery_failed",
                slug,
            )
            return []
        return bindings

    return _resolve_mcp_slug


__all__ = [
    "PROVIDER_EXTENSION_PROTOCOLS",
    "RESERVED_PROVIDER_PORT_KEYS",
    "CompiledSessionBlueprint",
    "ResolvedProviderBundle",
    "ToolPoolConfig",
    "bind_provider_extensions",
    "build_authorized_mcp_slug_resolver",
    "build_tool_pool",
    "compile_agent_session",
    "derive_pool_capabilities",
    "filter_registry_by_capabilities",
    "filter_untrusted_ports",
    "resolve_effective_execution",
]
