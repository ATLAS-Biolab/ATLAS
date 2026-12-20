"""Minimal embeddable headless runtime factory for external hosts and SDK consumers.

Provides ``create_headless_runtime(...) -> HeadlessRuntime`` so third-party
Python applications, local desktop sidecars, and standalone integration scripts
can embed the ATLAS agent runtime without understanding internal DI wiring or
importing ``apps.web_api`` / FastAPI.
"""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.agents import (
    AgentConfig,
    AgentManager,
    AgentProfile,
    PromptComposer,
    QuerySessionSubagentRunner,
    RoleProfileRegistry,
)
from core.agents.assembler import McpSlugResolver
from core.agents.profiles import review_profile
from core.auth.permissions import PermissionManager
from core.config.models import OrchestrationConfig
from core.messages.context import InMemoryMessageContext
from core.messages.db_store import DbMessageStore
from core.messages.history import HISTORY_PAGE_SIZE
from core.orchestration.permission_hook import RbacPermissionHook
from core.orchestration.query_session import QuerySession
from core.orchestration.turn_replace import TurnJobController
from core.providers.container import SandboxRuntime
from core.providers.extensions import (
    AssembledProviderExtensions,
    ProviderExtensionPolicy,
    assemble_provider_extensions,
)
from core.providers.hpc import HpcClient
from core.providers.llm import LlmClient
from core.providers.memory import MemoryPort
from core.providers.remote_compute import RemoteComputeProvider
from core.providers.storage import DatabaseAdapter
from core.providers.web_search import WebSearchClient
from core.providers.workspace import (
    LocalDirectoryWorkspaceResolver,
    ManagedStorageWorkspaceResolver,
    WorkspaceResolver,
)
from core.resources.mcp_discovery import McpToolInvoker
from core.resources.plugin_pack_opt_ins import PluginPackOptInStore
from core.resources.repository import ResourceRepository
from core.resources.resolver import ResourceResolver
from core.runtime.active import ActiveQueryRegistry
from core.runtime.actor import AccessGuard, ActorContext
from core.runtime.bus import EventStreamBus, EventSubscription
from core.runtime.composition import (
    ResolvedProviderBundle,
    ToolPoolConfig,
    bind_provider_extensions,
    build_authorized_mcp_slug_resolver,
    build_tool_pool,
    compile_agent_session,
    derive_pool_capabilities,
    filter_untrusted_ports,
)
from core.runtime.events import StreamEvent, StreamPublisher
from core.runtime.permissions import PermissionBroker, RuntimeToolAllowlist
from core.runtime.runs import AgentRunRepository
from core.runtime.service import ReplaceTurnPreview, SessionRuntime, TurnHandle
from core.runtime.turn_executor import TurnExecutor
from core.session.ids import ChatSessionId
from core.session.repository import SessionRepository
from core.storage.factory import build_database_adapter
from core.storage.migration import MigrationManager
from core.tools.base import Tool, ToolServices
from core.tools.paths import WorkspaceScope, local_root_scope


async def _ensure_actor_user_row(db: DatabaseAdapter, actor: ActorContext) -> None:
    """Ensure *actor* exists in ``users`` so foreign keys on ``sessions`` succeed."""
    existing = await db.fetch_one("SELECT id FROM users WHERE id = ?", {"id": actor.user_id})
    if existing is not None:
        return
    now = datetime.now(UTC).isoformat()
    await db.execute(
        """
        INSERT INTO users (id, username, password_hash, role, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        {
            "id": actor.user_id,
            "username": actor.username or actor.user_id,
            "password_hash": "headless-local-only",
            "role": actor.role or "user",
            "created_at": now,
            "updated_at": now,
        },
    )


class HeadlessRuntime:
    """Self-contained facade around ``SessionRuntime`` with managed resource cleanup."""

    def __init__(
        self,
        *,
        runtime: SessionRuntime,
        db: DatabaseAdapter,
        owns_db: bool,
        sessions: SessionRepository,
        agent_runs: AgentRunRepository,
        bus: EventStreamBus,
        permission_broker: PermissionBroker,
        workspace_resolver: WorkspaceResolver,
        workspace_scope: WorkspaceScope | None,
        agent_manager: AgentManager,
        providers: AssembledProviderExtensions,
        bound_providers: ResolvedProviderBundle | None = None,
        actor: ActorContext,
        storage_root: str,
        web_search_client: WebSearchClient | None = None,
        hpc_client: HpcClient | None = None,
        container_runtime: SandboxRuntime | None = None,
        remote_compute: RemoteComputeProvider | None = None,
        memory: MemoryPort | None = None,
        recovered_runs: int = 0,
        temp_dir: tempfile.TemporaryDirectory[str] | None = None,
    ) -> None:
        self.runtime = runtime
        self.db = db
        self._owns_db = owns_db
        self.sessions = sessions
        self.agent_runs = agent_runs
        self.bus = bus
        self.permission_broker = permission_broker
        self.workspace_resolver = workspace_resolver
        self.workspace_scope = workspace_scope
        self.agent_manager = agent_manager
        self.providers = providers
        self.bound_providers = bound_providers or ResolvedProviderBundle(extensions=providers)
        self.web_search_client = web_search_client
        self.hpc_client = hpc_client
        self.container_runtime = container_runtime
        self.remote_compute = remote_compute
        self.memory = memory
        self.actor = actor
        self.storage_root = storage_root
        self.recovered_runs = recovered_runs
        self._temp_dir = temp_dir
        self._closed = False

    async def __aenter__(self) -> HeadlessRuntime:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        del exc_type, exc, tb
        await self.aclose()

    def subscribe(
        self,
        session_id: str,
        *,
        connection_id: str | None = None,
    ) -> EventSubscription:
        return self.runtime.subscribe(session_id, connection_id=connection_id)

    def subscribe_user(
        self,
        user_id: str | None = None,
        *,
        connection_id: str | None = None,
    ) -> EventSubscription:
        return self.runtime.subscribe_user(
            user_id or self.actor.user_id,
            connection_id=connection_id,
        )

    async def submit_turn(
        self,
        *,
        session_id: str,
        content: str,
        actor: ActorContext | None = None,
        project_id: str | None = None,
        workspace_scope: WorkspaceScope | None = None,
        message_id: str | None = None,
        composer_context: dict[str, Any] | None = None,
        attachments: list[Any] | None = None,
        language: str | None = None,
        selection: str | None = None,
        thinking_enabled: bool | None = None,
        thinking_effort: str | None = None,
        ports: dict[str, Any] | None = None,
        access_guard: AccessGuard | None = None,
    ) -> TurnHandle:
        return await self.runtime.submit_turn(
            actor=actor or self.actor,
            session_id=session_id,
            content=content,
            project_id=project_id,
            workspace_scope=workspace_scope or self.workspace_scope,
            message_id=message_id,
            composer_context=composer_context,
            attachments=attachments,
            language=language,
            selection=selection,
            thinking_enabled=thinking_enabled,
            thinking_effort=thinking_effort,
            ports=ports,
            access_guard=access_guard,
        )

    async def preview_replace_turn(
        self,
        *,
        session_id: str,
        message_id: str,
        actor: ActorContext | None = None,
        access_guard: AccessGuard | None = None,
    ) -> ReplaceTurnPreview:
        return await self.runtime.preview_replace_turn(
            actor=actor or self.actor,
            session_id=session_id,
            message_id=message_id,
            access_guard=access_guard,
        )

    async def replace_turn(
        self,
        *,
        session_id: str,
        message_id: str,
        content: str,
        actor: ActorContext | None = None,
        project_id: str | None = None,
        workspace_scope: WorkspaceScope | None = None,
        ports: dict[str, Any] | None = None,
        access_guard: AccessGuard | None = None,
        expected_history_revision: int | None = None,
        expected_turn_generation: int | None = None,
    ) -> TurnHandle:
        return await self.runtime.replace_turn(
            actor=actor or self.actor,
            session_id=session_id,
            message_id=message_id,
            content=content,
            project_id=project_id,
            workspace_scope=workspace_scope or self.workspace_scope,
            ports=ports,
            access_guard=access_guard,
            expected_history_revision=expected_history_revision,
            expected_turn_generation=expected_turn_generation,
        )

    async def cancel_turn(
        self,
        session_id: str,
        *,
        force: bool = False,
        reason: str = "",
        occupancy_id: str | None = None,
    ) -> bool:
        return await self.runtime.cancel_turn(
            session_id,
            force=force,
            reason=reason,
            occupancy_id=occupancy_id,
        )

    async def respond_permission(
        self,
        *,
        session_id: str,
        request_id: str,
        decision: bool,
        remember: str | None = None,
        actor: ActorContext | None = None,
    ) -> bool:
        return await self.runtime.respond_permission(
            actor=actor or self.actor,
            session_id=session_id,
            request_id=request_id,
            decision=decision,
            remember=remember,
        )

    async def update_preferences(
        self,
        *,
        session_id: str,
        actor: ActorContext | None = None,
        language: str | None = None,
        selection: str | None = None,
        thinking_enabled: bool | None = None,
        thinking_effort: str | None = None,
    ) -> dict[str, Any]:
        return await self.runtime.update_preferences(
            actor=actor or self.actor,
            session_id=session_id,
            language=language,
            selection=selection,
            thinking_enabled=thinking_enabled,
            thinking_effort=thinking_effort,
        )

    async def build_snapshot(
        self,
        session_id: str,
        *,
        actor: ActorContext | None = None,
        limit: int = HISTORY_PAGE_SIZE,
    ) -> tuple[StreamEvent, str | None]:
        return await self.runtime.build_snapshot(
            session_id,
            actor=actor or self.actor,
            limit=limit,
        )

    async def recover_interrupted_runs(
        self,
        *,
        instance_id: str | None = None,
        stale_after_seconds: int = 60,
        reclaim_all: bool | None = None,
        reason: str = "process_restart",
        exclude_run_ids: tuple[str, ...] | list[str] = (),
        heartbeat_only: bool = False,
        include_live: bool = False,
    ) -> int:
        return await self.runtime.recover_interrupted_runs(
            instance_id=instance_id,
            stale_after_seconds=stale_after_seconds,
            reclaim_all=reclaim_all,
            reason=reason,
            exclude_run_ids=exclude_run_ids,
            heartbeat_only=heartbeat_only,
            include_live=include_live,
        )

    async def aclose(self) -> None:
        """Gracefully stop active turns, subagents, assembled providers, and owned storage."""
        if self._closed:
            return
        self._closed = True
        try:
            sub_tasks = list(self.agent_manager.active_tasks())
            for run_id in self.agent_manager.active_run_ids():
                with suppress(Exception):
                    await self.agent_manager.interrupt(run_id=run_id, reason="process_restart")
            await self.runtime.aclose()
            if sub_tasks:
                with suppress(Exception):
                    await asyncio.wait(sub_tasks, timeout=2.5)
        finally:
            with suppress(Exception):
                await self.providers.aclose()
            if self._owns_db:
                with suppress(Exception):
                    await self.db.disconnect()
            if self._temp_dir is not None:
                with suppress(Exception):
                    self._temp_dir.cleanup()


async def create_headless_runtime(
    *,
    llm: LlmClient,
    model: str = "default",
    subagent_llm: LlmClient | None = None,
    subagent_model: str | None = None,
    storage_dir: str | Path | None = None,
    workspace_dir: str | Path | None = None,
    workspace_resolver: WorkspaceResolver | None = None,
    default_workspace_scope: WorkspaceScope | None = None,
    db: DatabaseAdapter | None = None,
    run_migrations: bool = True,
    extra_tools: Sequence[Tool] = (),
    include_builtin_tools: bool = True,
    allow_exec_tools: bool = False,
    hpc_enabled: bool | None = None,
    remote_compute_enabled: bool | None = None,
    load_tool_extensions: bool = False,
    provider_extensions_policy: ProviderExtensionPolicy | None = None,
    provider_extensions_config: Any | None = None,
    existing_providers: Mapping[str, Any] | None = None,
    agents: Sequence[AgentConfig] = (),
    profile: AgentProfile | None = None,
    system_prompt: str = "",
    orchestration_config: OrchestrationConfig | None = None,
    permission_level: str | None = None,
    permission_timeout_seconds: float | None = None,
    instance_id: str = "headless",
    recover_on_start: bool = True,
    default_actor: ActorContext | None = None,
    ensure_default_user: bool = True,
    job_controller: TurnJobController | None = None,
    web_search_client: WebSearchClient | None = None,
    hpc_client: HpcClient | None = None,
    sandbox_runtime: SandboxRuntime | None = None,
    remote_compute: RemoteComputeProvider | None = None,
    memory: MemoryPort | None = None,
    extra_ports: Mapping[str, Any] | None = None,
    mcp_slug_resolver: McpSlugResolver | None = None,
    mcp_invoker: McpToolInvoker | None = None,
    mcp_session_releaser: Callable[[str], Awaitable[None]] | None = None,
    resource_resolver: ResourceResolver | None = None,
    resources: ResourceRepository | None = None,
    resource_secrets: Any | None = None,
    plugin_pack_opt_ins: PluginPackOptInStore | None = None,
    plugin_pack_registry: Any | None = None,
    skill_catalog: Any | None = None,
    user_skill_prefs: Any | None = None,
    community_skills: Any | None = None,
) -> HeadlessRuntime:
    """Create a standalone, Web-free ATLAS runtime with minimal configuration.

    Zero FastAPI / Starlette / HTTP dependencies. External hosts inject their
    own ``LlmClient``, optional custom ``Tool`` objects, ``DatabaseAdapter``,
    ``WorkspaceResolver``, and ``AgentConfig`` subagents, and receive a single
    ``HeadlessRuntime`` with ``async with`` cleanup.
    """
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    if storage_dir is None:
        temp_dir = tempfile.TemporaryDirectory(prefix="atlas_headless_")
        storage_path = Path(temp_dir.name)
    else:
        storage_path = Path(storage_dir).expanduser().resolve()
        storage_path.mkdir(parents=True, exist_ok=True)

    owns_db = db is None
    active_db = db
    assembled_providers = AssembledProviderExtensions()
    try:
        if active_db is None:
            active_db = build_database_adapter(f"sqlite+aiosqlite:///{storage_path / 'atlas.db'}")
            await active_db.connect()
        if run_migrations:
            await MigrationManager(active_db).upgrade()

        orch_cfg = orchestration_config or OrchestrationConfig()
        effective_perm = permission_level or orch_cfg.default_permission_level
        actor = default_actor or ActorContext(
            user_id="local",
            username="local",
            role="user",
            permission_level=effective_perm,
        )
        if ensure_default_user:
            await _ensure_actor_user_row(active_db, actor)

        resolved_scope = default_workspace_scope
        if workspace_resolver is not None:
            resolver = workspace_resolver
        elif workspace_dir is not None:
            ws_path = Path(workspace_dir).expanduser().resolve()
            ws_path.mkdir(parents=True, exist_ok=True)
            resolver = LocalDirectoryWorkspaceResolver(
                {"workspace": ws_path},
                metadata_base=storage_path / "workspace_meta",
            )
            if resolved_scope is None:
                resolved_scope = local_root_scope("workspace")
        else:
            resolver = ManagedStorageWorkspaceResolver(str(storage_path))

        policy = provider_extensions_policy or ProviderExtensionPolicy(enabled=False)
        existing_map: dict[str, Any] = {
            "db": active_db,
            "llm": llm,
            "workspace_resolver": resolver,
            "web_search": web_search_client,
            "hpc": hpc_client,
            "container_runtime": sandbox_runtime,
            "remote_compute": remote_compute,
            "memory": memory,
            **(dict(existing_providers) if existing_providers else {}),
        }
        assembled_providers = assemble_provider_extensions(
            policy=policy,
            config=provider_extensions_config,
            existing=existing_map,
        )
        bound = bind_provider_extensions(
            assembled_providers,
            policy=policy,
            web_search_client=web_search_client,
            hpc_client=hpc_client,
            container_runtime=sandbox_runtime,
            remote_compute=remote_compute,
            memory=memory,
            workspace_resolver=resolver,
        )
        effective_resolver = bound.workspace_resolver or resolver
        effective_web_search = bound.web_search_client
        effective_sandbox = (
            bound.container_runtime
            if bool(allow_exec_tools) and isinstance(bound.container_runtime, SandboxRuntime)
            else None
        )
        effective_allow_exec = effective_sandbox is not None
        effective_hpc_enabled = (
            bool(hpc_enabled) if hpc_enabled is not None else (bound.hpc_client is not None)
        )
        effective_hpc = bound.hpc_client if effective_hpc_enabled else None
        effective_remote_enabled = (
            bool(remote_compute_enabled)
            if remote_compute_enabled is not None
            else (bound.remote_compute is not None)
        )
        effective_remote_compute = bound.remote_compute if effective_remote_enabled else None
        effective_memory = bound.memory

        storage_root = str(storage_path)
        sessions = SessionRepository(active_db)
        agent_runs = AgentRunRepository(active_db)
        bus = EventStreamBus(instance_id=instance_id)
        active_queries = ActiveQueryRegistry()
        publisher = StreamPublisher()
        broker = PermissionBroker(
            timeout_seconds=(
                float(permission_timeout_seconds)
                if permission_timeout_seconds is not None
                else orch_cfg.permission_timeout_seconds
            ),
            bus=bus,
        )
        allowlist = RuntimeToolAllowlist(auth=None)
        perm_mgr = PermissionManager(confirm_port=broker)
        role_registry = RoleProfileRegistry(list(agents))

        services_holder: dict[str, ToolServices] = {}
        agent_manager_holder: dict[str, AgentManager] = {}
        extra_tool_tuple = tuple(extra_tools)
        base_ports: dict[str, Any] = {
            **filter_untrusted_ports(extra_ports),
        }

        def _pool_config() -> ToolPoolConfig:
            return ToolPoolConfig(
                container_runtime=effective_sandbox,
                hpc_client=effective_hpc,
                hpc_enabled=effective_hpc_enabled and effective_hpc is not None,
                remote_compute_enabled=(
                    effective_remote_enabled and effective_remote_compute is not None
                ),
                web_search_client=effective_web_search,
                allow_exec_tools=effective_allow_exec,
                include_builtin_tools=include_builtin_tools,
                load_entry_points=load_tool_extensions,
                services=services_holder["services"],
                extra_tools=extra_tool_tuple,
            )

        def _build_subagent_session(agent: AgentConfig, prompt: str) -> QuerySession:
            del agent
            reg = build_tool_pool(
                _pool_config(),
                session_kind="chat",
                subagent=True,
                orchestration_config=orch_cfg,
                include_expand_tool=True,
            )
            sub_ports = {
                **bound.session_extension_ports(),
                **base_ports,
                "workspace_resolver": effective_resolver,
            }
            return QuerySession(
                llm=subagent_llm or llm,
                model=subagent_model or model,
                store=DbMessageStore(sessions),
                context=InMemoryMessageContext(),
                tool_registry=reg,
                system_prompt=prompt,
                permission_hook=RbacPermissionHook(perm_mgr, allowlist, tool_lookup=reg.get),
                config=orch_cfg,
                storage_root=storage_root,
                memory=effective_memory,
                ports=sub_ports,
            )

        async def _ensure_sub_session(sub_sid: str, req: Any) -> None:
            await sessions.get_or_create(
                ChatSessionId(sub_sid),
                user_id=req.user_id,
                project_id=req.project_id,
            )

        effective_mcp_invoker = (
            mcp_invoker
            if mcp_invoker is not None
            else (
                getattr(resource_resolver, "_mcp_discovery", None)
                if resource_resolver is not None
                else None
            )
        )
        effective_mcp_releaser = (
            mcp_session_releaser
            if mcp_session_releaser is not None
            else (resource_resolver.release_mcp_session if resource_resolver is not None else None)
        )
        effective_mcp_slug_resolver = (
            mcp_slug_resolver
            if mcp_slug_resolver is not None
            else (
                build_authorized_mcp_slug_resolver(
                    resource_resolver=resource_resolver,
                    plugin_pack_opt_ins=plugin_pack_opt_ins,
                    plugin_pack_registry=plugin_pack_registry,
                    resources=resources,
                )
                if resource_resolver is not None
                else None
            )
        )

        subagent_runner = QuerySessionSubagentRunner(
            registry=role_registry,
            session_factory=_build_subagent_session,
            prompt_composer=PromptComposer(),
            orchestration_config=orch_cfg,
            storage_root=storage_root,
            mcp_slug_resolver=effective_mcp_slug_resolver,
            mcp_invoker=effective_mcp_invoker,
            mcp_session_releaser=effective_mcp_releaser,
            services_provider=lambda: services_holder["services"],
            capabilities_provider=lambda ports, root: derive_pool_capabilities(
                _pool_config(),
                ports=ports,
                storage_root=root,
                subagent=True,
            ),
        )
        agent_manager = AgentManager(
            registry=role_registry,
            storage_root=storage_root,
            runner=subagent_runner,
            max_concurrency=orch_cfg.subagent_max_concurrency,
            agent_runs=agent_runs,
            session_ensurer=_ensure_sub_session,
            instance_id=instance_id,
        )
        agent_manager_holder["manager"] = agent_manager
        base_ports["agent_manager"] = agent_manager
        services_holder["services"] = ToolServices(
            sandbox=effective_sandbox,
            workspace_resolver=effective_resolver,
            web_search_client=effective_web_search,
            hpc_client=effective_hpc,
            remote_compute=effective_remote_compute,
            resource_repository=resources,
            resource_secrets=resource_secrets,
            memory=effective_memory,
            skill_catalog=skill_catalog,
            agent_manager=agent_manager,
            agent_runs=agent_runs,
            session_repo=sessions,
        )

        def _create_main_query_session(**kwargs: Any) -> QuerySession:
            req_user_id = str(kwargs.get("user_id") or actor.user_id)
            req_kind = kwargs.get("session_kind") or "chat"
            req_root = str(kwargs.get("storage_root") or storage_root)
            blueprint = compile_agent_session(
                pool_config=_pool_config(),
                orchestration_config=orch_cfg,
                storage_root=req_root,
                profile=profile,
                session_kind=req_kind,
                user_id=req_user_id,
                system_prompt=system_prompt if system_prompt else None,
                resolved_providers=bound,
                base_ports=base_ports,
                include_expand_tool=True,
            )
            return QuerySession(
                llm=llm,
                model=model,
                store=DbMessageStore(sessions),
                context=InMemoryMessageContext(),
                tool_registry=blueprint.registry,
                prompt_spec=blueprint.prompt_spec,
                permission_hook=RbacPermissionHook(
                    perm_mgr, allowlist, tool_lookup=blueprint.registry.get
                ),
                config=orch_cfg,
                storage_root=req_root,
                memory=effective_memory,
                mcp_invoker=(
                    effective_mcp_invoker
                    if (
                        blueprint.execution_spec is None
                        or blueprint.execution_spec.policy.allows_dynamic_mcp()
                    )
                    else None
                ),
                ports=blueprint.session_ports,
                execution_spec=blueprint.execution_spec,
            )

        def _create_review_query_session(**kwargs: Any) -> QuerySession:
            req_user_id = str(kwargs.get("user_id") or actor.user_id)
            req_root = str(kwargs.get("storage_root") or storage_root)
            blueprint = compile_agent_session(
                pool_config=_pool_config(),
                orchestration_config=orch_cfg,
                storage_root=req_root,
                profile=review_profile(),
                user_id=req_user_id,
                resolved_providers=bound,
                include_expand_tool=True,
            )
            return QuerySession(
                llm=llm,
                model=model,
                store=DbMessageStore(sessions),
                context=InMemoryMessageContext(),
                tool_registry=blueprint.registry,
                prompt_spec=blueprint.prompt_spec,
                permission_hook=RbacPermissionHook(
                    perm_mgr, allowlist, tool_lookup=blueprint.registry.get
                ),
                config=orch_cfg,
                storage_root=req_root,
                ports=blueprint.session_ports,
                execution_spec=blueprint.execution_spec,
            )

        executor = TurnExecutor(
            sessions=sessions,
            publisher=publisher,
            permission_bridge=broker,
            permission_allowlist=allowlist,
            active_queries=active_queries,
            fanout=bus,
            agent_manager=agent_manager,
            agent_runs=agent_runs,
            hpc_client=effective_hpc,
            remote_compute=effective_remote_compute,
            resource_resolver=resource_resolver,
            resources=resources,
            resource_secrets=resource_secrets,
            plugin_pack_opt_ins=plugin_pack_opt_ins,
            plugin_pack_registry=plugin_pack_registry,
            skill_catalog=skill_catalog,
            user_skill_prefs=user_skill_prefs,
            community_skills=community_skills,
            is_single_instance=True,
            instance_id=instance_id,
        )
        runtime = SessionRuntime(
            sessions=sessions,
            turn_executor=executor,
            active_queries=active_queries,
            bus=bus,
            permission_broker=broker,
            create_query_session=_create_main_query_session,
            create_review_query_session=_create_review_query_session,
            storage_root=storage_root,
            agent_runs=agent_runs,
            publisher=publisher,
            job_controller=job_controller,
            hpc_client=effective_hpc,
            sandbox_runtime=effective_sandbox,
            remote_compute=effective_remote_compute,
            default_workspace_scope=resolved_scope,
        )

        recovered = 0
        if recover_on_start:
            recovered = await runtime.recover_interrupted_runs(
                instance_id=instance_id,
                reclaim_all=True,
            )

        return HeadlessRuntime(
            runtime=runtime,
            db=active_db,
            owns_db=owns_db,
            sessions=sessions,
            agent_runs=agent_runs,
            bus=bus,
            permission_broker=broker,
            workspace_resolver=effective_resolver,
            workspace_scope=resolved_scope,
            agent_manager=agent_manager,
            providers=assembled_providers,
            bound_providers=bound,
            web_search_client=effective_web_search,
            hpc_client=effective_hpc,
            container_runtime=effective_sandbox,
            remote_compute=effective_remote_compute,
            memory=effective_memory,
            actor=actor,
            storage_root=storage_root,
            recovered_runs=recovered,
            temp_dir=temp_dir,
        )
    except Exception:
        with suppress(Exception):
            await assembled_providers.aclose()
        if owns_db and active_db is not None:
            with suppress(Exception):
                await active_db.disconnect()
        if temp_dir is not None:
            with suppress(Exception):
                temp_dir.cleanup()
        raise


__all__ = [
    "HeadlessRuntime",
    "create_headless_runtime",
]
