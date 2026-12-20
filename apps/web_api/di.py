"""Dependency injection container — composition root."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from core.agents import (
    MAIN_AGENT_ID,
    AgentCatalogService,
    AgentConfig,
    AgentConfigRepository,
    AgentManager,
    PromptComposer,
    QuerySessionSubagentRunner,
    RoleProfileRegistry,
    expand_tool_specs,
)
from core.agents.models import AgentProfile
from core.agents.profiles import review_profile
from core.artifacts import ArtifactService
from core.assistant.access import ASSISTANT_ACCESS_PORT, AssistantProjectAccess
from core.assistant.dispatch import ASSISTANT_DISPATCH_PORT
from core.auth.access_challenges import AccessChallenges
from core.auth.account_security import AccountSecurity
from core.auth.administration import UserAdministration
from core.auth.admission import RegistrationAdmission
from core.auth.bootstrap import AdministratorBootstrap
from core.auth.data_export import AccountExports
from core.auth.enrollment import AccountEnrollment
from core.auth.operator_authority import OperatorAuthority
from core.auth.password import Pbkdf2PasswordHasher
from core.auth.password_reset import PasswordResetService
from core.auth.permissions import AuthRevokedDecision, PermissionManager
from core.auth.repository import AuthSessionRepository, UserRepository
from core.auth.retirement import AccountRetirement
from core.auth.security_events import SecurityEvents
from core.auth.service import AuthService
from core.config.app_config import AppConfigRepository
from core.config.models import (
    DEFAULT_PROJECT_INVITE_TTL_DAYS,
    DEFAULT_SHARED_ASSET_MAX_FILES,
    DEFAULT_SHARED_ASSET_MAX_TOTAL_MB,
    DEFAULT_SKILLS_CATALOG_CONTEXT_PERCENT,
    DEFAULT_SKILLS_CATALOG_DEFAULT_CHARS,
    DEFAULT_SKILLS_CATALOG_MAX_ENTRIES,
    AtlasSettings,
    OrchestrationConfig,
    ResourcesConfig,
)
from core.config.platform_config import (
    PlatformConfigService,
    effective_storage_config,
)
from core.distributed import DistributedCoordinator, build_distributed_coordinator
from core.distributed.rate_limit import DistributedRateLimiter, build_rate_limiter
from core.dream.backup import MemoryBackupStore
from core.dream.consolidator import DreamConsolidator
from core.dream.models import DREAM_PORT
from core.dream.repository import DreamRepository
from core.filesystem.quota import StorageQuotaRepository, StorageQuotaService
from core.filesystem.service import FilesystemService
from core.hpc import HpcJobIndexService
from core.image_gen.catalog import ImageCatalog, unified_image_entries
from core.image_gen.resolve import registry_enabled_image_ids
from core.llm.bootstrap import build_llm_stack, project_root
from core.llm.catalog import ModelCatalog, ModelKind
from core.llm.catalog_overrides import CatalogOverrideRepository, prepare_catalog
from core.llm.gateway import LlmGatewayService
from core.llm.router import ModelRouter
from core.media.normalize import VisionImageCache
from core.memory import FileMemoryStore
from core.messages.context import InMemoryMessageContext
from core.messages.db_store import DbMessageStore
from core.messages.store import InMemoryMessageStore
from core.notifications import (
    NotificationRepository,
    NotificationService,
)
from core.notifications.db_store import DatabaseVerificationCodeStore
from core.orchestration.draft_enhancer import DraftEnhancer
from core.orchestration.permission_hook import RbacPermissionHook
from core.orchestration.prompts import (
    PromptCapabilities,
    PromptSpec,
    derive_capabilities,
    format_worker_agent_catalog,
)
from core.orchestration.query_session import QuerySession
from core.plugins.oauth_service import PluginPackOAuthService
from core.plugins.registry import PluginPackRegistry
from core.projects.invites import ProjectInviteService
from core.projects.lifecycle import ProjectLifecycleService
from core.projects.repository import (
    ProjectCleanupJobRepository,
    ProjectInviteRepository,
    ProjectRepository,
    SharedFileRepository,
)
from core.projects.shared_files import SharedFileService
from core.projects.tasks import TaskRepository
from core.providers.container import ContainerRuntime
from core.providers.email import EmailProvider
from core.providers.email_clients import SmtpEmailProvider
from core.providers.embeddings import HashEmbedder
from core.providers.extensions import (
    AssembledProviderExtensions,
    ProviderExtensionPolicy,
    assemble_provider_extensions,
)
from core.providers.hpc import HpcClient
from core.providers.image_gen import ImageGenClient
from core.providers.image_gen_clients import build_image_gen_client
from core.providers.image_raster import ImageRasterPort
from core.providers.llm import LlmClient
from core.providers.llm_clients.pool import UnconfiguredLlmClient
from core.providers.mcp import McpClientPort
from core.providers.memory import MemoryPort
from core.providers.object_store_clients import RoutedObjectStore
from core.providers.remote_compute import RemoteComputeProvider
from core.providers.storage import DatabaseAdapter
from core.providers.tokens import HeuristicTokenCounter, set_token_counter
from core.providers.web_search import WebSearchClient
from core.providers.web_search_clients import build_web_search_client
from core.providers.workspace import ManagedStorageWorkspaceResolver, WorkspaceResolver
from core.resources import (
    OfficialResourceCatalog,
    ResourceRepository,
    ResourceResolver,
    ResourceSecretStore,
    SlashCommandRegistry,
    build_default_registry,
    is_disabled_catalog_path,
)
from core.resources.mcp_discovery import McpDiscoveryService
from core.resources.mcp_tool_cache import McpToolCacheRepository
from core.resources.plugin_pack_opt_ins import PluginPackOptInStore
from core.runtime.composition import (
    ResolvedProviderBundle,
    ToolPoolConfig,
    bind_provider_extensions,
    build_authorized_mcp_slug_resolver,
    compile_agent_session,
    derive_pool_capabilities,
)
from core.runtime.port import RuntimePort
from core.runtime.presence import RuntimePresence
from core.runtime.runs import AgentRunRepository
from core.runtime.service import SessionRuntime
from core.session.ids import as_chat_session_id
from core.session.models import SessionKind
from core.session.repository import SessionRepository
from core.skills.catalog import resolve_skills_catalog
from core.skills.catalog_repo import (
    SkillCatalogRepository,
    UserSkillPreferenceRepository,
)
from core.skills.catalog_sync import reconcile_skill_catalog
from core.skills.change_requests import SkillChangeRequestRepository
from core.skills.community import CommunitySkillsRepository
from core.skills.community_engagement import CommunityEngagementRepository
from core.skills.community_requests import CommunityPublishRequestRepository
from core.skills.platform_engagement import PlatformEngagementRepository
from core.skills.platform_revisions import PlatformSkillRevisionRepository
from core.skills.usage import SkillUsageRepository
from core.skills.user_revisions import UserSkillRevisionRepository
from core.snapshots.repository import SnapshotRepository, SnapshotResourceRepository
from core.snapshots.service import SnapshotService
from core.storage.factory import build_database_adapter
from core.storage.migration import MigrationManager
from core.todos import TodoService
from core.tools.base import ToolServices
from core.tools.registry import ToolRegistry
from core.usage import UsageMeterService, UsageRepository, normalize_usage_counts

from apps.web_api.adapters.image_raster import PillowImageRaster
from apps.web_api.adapters.llm_credentials import EnvCredentialStore
from apps.web_api.adapters.mcp import build_mcp_client, env_secret_lookup
from apps.web_api.adapters.personal_llm import PersonalModels
from apps.web_api.adapters.runtime_adapter import AgentManagerRuntimeAdapter
from apps.web_api.adapters.sandbox_runtime import build_agent_sandbox_runtime
from apps.web_api.jobs.dispatch import AssistantSessionDispatcher
from apps.web_api.jobs.dream_worker import DreamWorker
from apps.web_api.jobs.wake import JobWakeService
from apps.web_api.runtime_view import collect_running_runs
from apps.web_api.stream.commands import SessionCommandService
from apps.web_api.wiring import (
    ToolRegistryBuilder,
    build_compute_stack,
    build_plugin_pack_stack,
    sync_plugin_packs_on_startup,
    teardown_plugin_packs,
)
from apps.web_api.ws.active_queries import ActiveQueryRegistry
from apps.web_api.ws.auth_presence import AuthPresenceHub
from apps.web_api.ws.fanout import WsFanoutHub
from apps.web_api.ws.permission_allowlist import BffToolAllowlist
from apps.web_api.ws.permission_bridge import PermissionBridge
from apps.web_api.ws.query_handler import QueryHandler
from apps.web_api.ws.stream_publisher import StreamPublisher
from apps.web_api.ws.turn_context import TurnContextBuilder

logger = logging.getLogger(__name__)


@dataclass
class Container:
    settings: AtlasSettings
    db: DatabaseAdapter
    auth: AuthService
    enrollment: AccountEnrollment
    registration_admission: RegistrationAdmission
    security_events: SecurityEvents
    user_administration: UserAdministration
    operator_authority: OperatorAuthority
    administrator_bootstrap: AdministratorBootstrap
    permission_manager: PermissionManager
    permission_bridge: PermissionBridge
    permission_allowlist: BffToolAllowlist
    sessions: SessionRepository
    projects: ProjectRepository
    project_invites: ProjectInviteService
    shared_files: SharedFileService
    storage_quota: StorageQuotaService
    tasks: TaskRepository
    query_handler: QueryHandler
    publisher: StreamPublisher
    fanout: WsFanoutHub
    active_queries: ActiveQueryRegistry
    auth_presence: AuthPresenceHub
    rate_limiter: DistributedRateLimiter
    community_star_rate_limiter: DistributedRateLimiter
    model_catalog: ModelCatalog
    image_catalog: ImageCatalog
    image_gen_client: ImageGenClient | None
    image_raster: ImageRasterPort
    model_router: ModelRouter
    llm_pool: object
    credentials: EnvCredentialStore
    personal_models: PersonalModels
    tool_registry: ToolRegistry
    filesystem: FilesystemService
    image_cache: VisionImageCache
    artifacts: ArtifactService
    todos: TodoService
    catalog_overrides: CatalogOverrideRepository
    app_config: AppConfigRepository
    platform_config: PlatformConfigService
    embedder: HashEmbedder
    hpc_client: HpcClient
    hpc_job_index: HpcJobIndexService
    remote_compute: RemoteComputeProvider | None
    agent_manager: AgentManager
    agent_repo: AgentConfigRepository
    agent_catalog: AgentCatalogService
    runtime: RuntimePort
    notifications: NotificationService
    email: EmailProvider
    password_reset: PasswordResetService
    account_security: AccountSecurity
    object_store: RoutedObjectStore
    password_reset_rate_limiter: DistributedRateLimiter
    users: UserRepository
    usage_meter: UsageMeterService
    container_runtime: ContainerRuntime | None
    llm_gateway: LlmGatewayService
    distributed: DistributedCoordinator
    resources: ResourceRepository
    resource_secrets: ResourceSecretStore
    resource_resolver: ResourceResolver
    slash_commands: SlashCommandRegistry
    web_search_client: WebSearchClient
    # None when mcp.enabled=false or the optional `mcp` extra is missing (MCP-7).
    mcp_client: McpClientPort | None
    mcp_discovery: McpDiscoveryService
    agent_runs: AgentRunRepository
    runtime_presence: RuntimePresence
    resource_catalog: OfficialResourceCatalog = field(default_factory=OfficialResourceCatalog)
    account_exports: AccountExports | None = None
    account_retirement: AccountRetirement | None = None
    _account_data_task: Any | None = None
    job_wake: Any | None = None
    assistant_access: AssistantProjectAccess | None = None
    assistant_dispatch: AssistantSessionDispatcher | None = None
    dream_repo: DreamRepository | None = None
    dream_backups: MemoryBackupStore | None = None
    dream_consolidator: DreamConsolidator | None = None
    dream_worker: DreamWorker | None = None
    turn_context: TurnContextBuilder | None = None
    session_runtime: SessionRuntime | None = None
    session_commands: SessionCommandService | None = None
    project_lifecycle: ProjectLifecycleService | None = None
    snapshots: SnapshotService | None = None
    memory: MemoryPort | None = None
    workspace_resolver: WorkspaceResolver | None = None
    plugin_pack_opt_ins: PluginPackOptInStore | None = None
    plugin_pack_oauth: PluginPackOAuthService | None = None
    plugin_pack_registry: PluginPackRegistry | None = None
    skill_change_requests: SkillChangeRequestRepository | None = None
    skill_usage: SkillUsageRepository | None = None
    provider_extensions: AssembledProviderExtensions = field(
        default_factory=AssembledProviderExtensions
    )
    bound_providers: ResolvedProviderBundle = field(default_factory=ResolvedProviderBundle)
    skill_catalog: SkillCatalogRepository | None = None
    user_skill_prefs: UserSkillPreferenceRepository | None = None
    community_skills: CommunitySkillsRepository | None = None
    community_engagement: CommunityEngagementRepository | None = None
    platform_engagement: PlatformEngagementRepository | None = None
    community_publish_requests: CommunityPublishRequestRepository | None = None
    platform_skill_revisions: PlatformSkillRevisionRepository | None = None
    user_skill_revisions: UserSkillRevisionRepository | None = None
    community_review_tasks: set[Any] = field(default_factory=set)
    email_send_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    integration_checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    _circuit_sync_task: object | None = None
    _presence_task: object | None = None
    _email_retry_task: object | None = None
    _upload_sweep_task: object | None = None
    _storage_quota_task: object | None = None
    _catalog_reload_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def create_draft_enhancer(self) -> DraftEnhancer:
        return DraftEnhancer(self.settings.draft_enhancement)

    def effective_default_selection(self, raw: Any = None) -> str:
        """Return the valid enabled platform LLM default selection, or ``'auto'`` if stale."""
        selection = str(
            (raw if raw is not None else self.platform_config.get("llm.default_selection"))
            or self.settings.llm.default_selection
        ).strip()
        if not selection or selection == ModelRouter.AUTO:
            return ModelRouter.AUTO
        catalog = getattr(self, "model_catalog", None)
        if catalog is None:
            return selection
        spec = catalog.get_model(selection)
        if (
            spec is not None
            and catalog.is_model_enabled(spec.id)
            and getattr(spec, "kind", ModelKind.LLM) == ModelKind.LLM
        ):
            return spec.id
        return ModelRouter.AUTO

    def default_model_id(self) -> str:
        """Resolve the single platform default LLM model id (or first enabled LLM fallback)."""
        catalog = getattr(self, "model_catalog", None)
        selection = self.effective_default_selection()
        if selection != "auto":
            return selection
        if catalog is not None:
            pool = getattr(self, "llm_pool", None)
            credentialed = pool.credentialed_providers() if pool is not None else frozenset()
            llm_models = [
                m
                for m in catalog.list_models(enabled_only=True, sort_by_name=False)
                if getattr(m, "kind", ModelKind.LLM) == ModelKind.LLM
            ]
            for model in llm_models:
                if model.provider_id in credentialed:
                    return model.id
            if llm_models:
                return llm_models[0].id
        return "default"

    async def record_draft_usage(
        self,
        user,
        draft,
        model: str,
        usage: dict | None,
        credential_source: str = "platform",
        *,
        project_id: str | None = None,
    ) -> None:
        normalized = normalize_usage_counts(usage)
        resolved_project_id = (
            project_id if project_id is not None else getattr(draft, "project_id", None)
        )
        await self.usage_meter.record_shielded(
            username=user.username,
            model=model,
            prompt_tokens=normalized.prompt_tokens,
            completion_tokens=normalized.completion_tokens,
            total_tokens=normalized.total_tokens,
            cached_tokens=normalized.cached_tokens,
            session_id=draft.session_id or "",
            project_id=resolved_project_id or "",
            credential_source=credential_source,
            usage_source=normalized.usage_source,
        )

    async def resolve_tool_auth_context(self, context: dict) -> dict | AuthRevokedDecision:
        from core.projects.models import ProjectAccessPolicy, ProjectState

        # 已受理回合的工具执行归属账号与当前项目，不绑定单次客户端登录态。
        # 登录失效/单点换端/改密仅断开前端接入，不中断服务端已在执行的任务；
        # 仅当账号停用/封禁/注销或当前项目写权限被撤销时立即中止对应回合。
        user_id = str(context.get("user_id") or "")
        user = await self.auth.get_user(user_id) if user_id else None
        if (
            user is None
            or not user.is_active
            or user.is_banned
            or user.account_state != "active"
            or user.id != context.get("user_id")
        ):
            return AuthRevokedDecision(reason="account_disabled")
        if project_id := context.get("project_id"):
            project = await self.projects.find_by_id(str(project_id))
            member = await self.projects.get_member(str(project_id), user.id)
            if (
                project is None
                or project.state != ProjectState.ACTIVE
                or not ProjectAccessPolicy.can_write(member)
            ):
                return AuthRevokedDecision(reason="project_access_revoked")
        return {
            **context,
            "role": user.role.value,
            "tool_permission_level": user.preferences.get("tool_permission_level")
            or context.get("_turn_default_permission_level")
            or self.platform_config.get("orchestration.default_permission_level")
            or self.settings.orchestration.default_permission_level,
        }

    def _effective_workspace_resolver(
        self, *, storage_root: str | None = None
    ) -> WorkspaceResolver:
        resolved_root = storage_root or self.filesystem.storage_root
        current = self.workspace_resolver
        if current is None:
            return ManagedStorageWorkspaceResolver(resolved_root)
        if (
            storage_root is None
            or resolved_root == self.filesystem.storage_root
            or self.bound_providers.is_owned_extension("workspace_resolver", current)
            or not isinstance(current, ManagedStorageWorkspaceResolver)
        ):
            return current
        return ManagedStorageWorkspaceResolver(resolved_root)

    @property
    def sandbox_enabled(self) -> bool:
        return self.settings.container.runtime.strip().lower() != "disabled"

    @property
    def hpc_enabled(self) -> bool:
        return bool(self.settings.hpc.enabled)

    @property
    def remote_compute_enabled(self) -> bool:
        return bool(self.settings.remote_compute.enabled)

    def tool_services(self, *, storage_root: str | None = None) -> ToolServices:
        """Return application-lifetime services injected into tools at registration time."""
        return ToolServices(
            sandbox=self.container_runtime if self.sandbox_enabled else None,
            workspace_resolver=self._effective_workspace_resolver(storage_root=storage_root),
            web_search_client=self.web_search_client,
            hpc_client=self.hpc_client if self.hpc_enabled else None,
            hpc_job_index=self.hpc_job_index,
            remote_compute=self.remote_compute if self.remote_compute_enabled else None,
            resource_repository=self.resources,
            resource_secrets=self.resource_secrets,
            storage_quota=self.storage_quota,
            memory=self.memory,
            shared_files=self.shared_files,
            image_gen=self.image_gen_client,
            image_catalog=self.image_catalog,
            image_cache=self.image_cache,
            image_raster=self.image_raster,
            skill_catalog=self.skill_catalog,
            user_skill_revisions=self.user_skill_revisions,
            agent_runs=self.agent_runs,
            agent_manager=self.agent_manager,
            agent_repo=self.agent_repo,
            session_repo=self.sessions,
            multimodal_config=self.settings.orchestration.multimodal,
        )

    def _tool_pool_config(self, *, root: str) -> ToolPoolConfig:
        services = self.tool_services(storage_root=root)
        effective_sandbox = self.container_runtime if self.sandbox_enabled else None
        effective_hpc = self.hpc_client if self.hpc_enabled else None
        effective_remote = self.remote_compute if self.remote_compute_enabled else None
        return ToolPoolConfig(
            container_runtime=effective_sandbox,
            hpc_client=effective_hpc,
            hpc_enabled=self.hpc_enabled and effective_hpc is not None,
            remote_compute_enabled=self.remote_compute_enabled and effective_remote is not None,
            web_search_client=self.web_search_client,
            image_gen_enabled=self.image_gen_client is not None,
            allow_exec_tools=self.sandbox_enabled and effective_sandbox is not None,
            include_builtin_tools=True,
            load_entry_points=True,
            services=services,
        )

    def create_query_session(
        self,
        *,
        storage_root: str | None = None,
        system_prompt: str | None = None,
        prompt_spec: PromptSpec | None = None,
        ephemeral: bool = False,
        tool_names: list[str] | None = None,
        user_id: str | None = None,
        subagent: bool = False,
        session_kind: SessionKind = "chat",
        profile: AgentProfile | None = None,
    ) -> QuerySession:
        store = InMemoryMessageStore() if ephemeral else DbMessageStore(self.sessions)
        context = InMemoryMessageContext()
        root = storage_root or self.filesystem.storage_root
        config = self.effective_orchestration_config()
        if subagent:
            config = replace(config, max_iterations=config.subagent_max_iterations)
        main_agent = self.get_main_agent() if not subagent else None
        pool_config = self._tool_pool_config(root=root)
        blueprint = compile_agent_session(
            pool_config=pool_config,
            orchestration_config=config,
            storage_root=root,
            profile=profile,
            main_agent=main_agent,
            session_kind=session_kind,
            subagent=subagent,
            tool_names=tool_names,
            user_id=user_id,
            prompt_spec=prompt_spec,
            system_prompt=system_prompt,
            platform_must_get_skills=False,
            resolved_providers=self.bound_providers,
            assistant_ports=self._assistant_ports(),
            include_expand_tool=True,
        )
        registry = blueprint.registry
        compiled_spec = blueprint.execution_spec
        effective_spec = blueprint.prompt_spec
        session_ports = blueprint.session_ports

        is_user_surface = effective_spec.surface in {"main", "assistant"} and not subagent
        fallback = self._build_scripted_fallback()
        # skill_get 工具成功加载技能时记录使用统计（路径 A）。
        skill_usage_repo = self.skill_usage

        async def _skill_usage_hook(skill_id: str, uid: str, success: bool) -> None:
            if skill_usage_repo is None:
                return
            try:
                await skill_usage_repo.record_use(skill_id, uid, success=success)
            except Exception:
                logger.warning("skill usage record failed", exc_info=True)

        worker_catalog_hook = None
        if is_user_surface:
            # Main / assistant session: live tenant-safe worker catalog is injected
            # per turn via worker_catalog_hook (TENANT-1 / H3).
            async def _worker_catalog_hook(uid: str) -> str:
                visible = await self.agent_catalog.list_visible(
                    uid or user_id or None, delegatable_only=True
                )
                return format_worker_agent_catalog(visible)

            worker_catalog_hook = _worker_catalog_hook
        skills_catalog_hook = None
        if (
            is_user_surface
            and main_agent is not None
            and (compiled_spec is None or compiled_spec.skills_mode == "catalog")
        ):
            bound_specs = main_agent.skills

            async def skills_catalog_hook(query: str, skills=None):
                del query
                effective_skills = skills
                if effective_skills is None and self.skill_catalog is not None:
                    from core.skills.visibility import resolve_user_visible_skills

                    effective_skills = await resolve_user_visible_skills(
                        root,
                        catalog_repo=self.skill_catalog,
                        prefs_repo=self.user_skill_prefs,
                        community_repo=self.community_skills,
                        user_id=user_id,
                    )
                return await asyncio.to_thread(
                    resolve_skills_catalog,
                    root,
                    user_id=user_id,
                    bound_specs=bound_specs,
                    skills=effective_skills,
                    **self._skills_catalog_kwargs(),
                )

        must_get_skills = compiled_spec.must_get_skills if compiled_spec is not None else False
        memory_access_provider = (
            (lambda: ag.memory_access if (ag := self.get_main_agent()) is not None else None)
            if (profile is None and not subagent and is_user_surface)
            else None
        )
        return QuerySession(
            llm=fallback,
            model=self.default_model_id(),
            tool_registry=registry,
            store=store,
            context=context,
            prompt_spec=effective_spec,
            config=config,
            storage_root=root,
            permission_hook=RbacPermissionHook(
                self.permission_manager,
                allowlist=self.permission_allowlist,
                tool_lookup=registry.get,
                context_resolver=self.resolve_tool_auth_context,
            ),
            llm_pool=self.llm_pool,
            model_router=self.model_router,
            model_catalog=self.model_catalog,
            usage_meter=self.usage_meter,
            memory=self.memory,
            image_cache=self.image_cache,
            image_catalog=self.image_catalog,
            image_gen_client=self.image_gen_client,
            image_raster=self.image_raster,
            skill_usage_hook=_skill_usage_hook,
            must_get_skills=must_get_skills,
            skills_catalog_hook=skills_catalog_hook,
            worker_catalog_hook=worker_catalog_hook,
            mcp_invoker=(
                self.mcp_discovery
                if (compiled_spec is None or compiled_spec.policy.allows_dynamic_mcp())
                else None
            ),
            ports=session_ports or None,
            execution_spec=compiled_spec,
            memory_access_provider=memory_access_provider,
            memory_candidate_tools=blueprint.memory_candidate_tools,
        )

    def build_main_prompt_capabilities(self) -> PromptCapabilities:
        """Build truthful PromptCapabilities for the main project chat surface (Admin preview).

        Compiles ``default_primary_profile`` through the exact same shared
        ``compile_agent_session`` (``AgentRuntimeAssembler`` + ``PolicyEvaluator`` +
        capability contract) pipeline used at runtime so Admin preview, live chat,
        cold job wake, and Headless share one capability SSOT.
        """
        from core.tools.builtin.deferred_tools import ToolCallTool, ToolSearchTool
        from core.tools.paths import member_scope

        root = self.filesystem.storage_root
        config = self.effective_orchestration_config()
        blueprint = compile_agent_session(
            pool_config=self._tool_pool_config(root=root),
            orchestration_config=config,
            storage_root=root,
            main_agent=self.get_main_agent(),
            session_kind="chat",
            subagent=False,
            user_id="_preview",
            platform_must_get_skills=False,
            resolved_providers=self.bound_providers,
            include_expand_tool=True,
        )
        compiled_spec = blueprint.execution_spec
        assert compiled_spec is not None
        effective_tools = list(compiled_spec.tools)
        mcp_enabled = bool(
            self.mcp_discovery is not None
            and getattr(self.mcp_discovery, "available", True) is not False
            and not (
                getattr(self.mcp_discovery, "config", None) is not None
                and getattr(self.mcp_discovery.config, "enabled", True) is False
            )
        )
        if mcp_enabled and compiled_spec.policy.allows_dynamic_mcp():
            present = {t.name for t in effective_tools}
            if "tool_search" not in present:
                effective_tools.append(ToolSearchTool())
            if "tool_call" not in present:
                effective_tools.append(ToolCallTool())
        return derive_capabilities(
            effective_tools,
            surface="main",
            workspace_scope=member_scope("_preview", "_preview"),
            is_user_chat=True,
            user_id="_preview",
            memory_port=(self.memory if compiled_spec.memory_access != "none" else None),
            memory_access=compiled_spec.memory_access,
            image_gen_client=self.image_gen_client,
            image_catalog=self.image_catalog,
            must_get_skills=compiled_spec.must_get_skills,
            accepts_images=False,
        )

    def _assistant_ports(self) -> dict[str, Any]:
        ports: dict[str, Any] = {}
        if self.assistant_access is not None:
            ports[ASSISTANT_ACCESS_PORT] = self.assistant_access
        if self.assistant_dispatch is not None:
            ports[ASSISTANT_DISPATCH_PORT] = self.assistant_dispatch
        if self.dream_repo is not None:
            ports[DREAM_PORT] = self.dream_repo
        return ports

    def create_review_query_session(
        self,
        *,
        storage_root: str | None = None,
        user_id: str | None = None,
    ) -> QuerySession:
        """Companion review session compiled via unified AgentRuntimeAssembler."""
        return self.create_query_session(
            storage_root=storage_root,
            user_id=user_id,
            profile=review_profile(),
        )

    def build_review_tools(self, query_session: QuerySession) -> list[Any]:
        """Return the compiled read-only tool allowlist already bound to *query_session*."""
        return list(query_session._registry.list())  # noqa: SLF001

    def get_main_agent(self) -> AgentConfig | None:
        """Return the platform main-session agent config, if loaded."""
        agent = self.agent_catalog.get_primary_cached()
        if agent is not None:
            return agent
        fallback = self.agent_manager.registry.get_agent(MAIN_AGENT_ID)
        if fallback is not None and fallback.is_primary:
            return fallback
        return None

    def _skills_catalog_kwargs(self) -> dict[str, object]:
        """Auto-budgeted kwargs for :func:`resolve_skills_catalog` using built-in defaults."""
        context_window = int(self.settings.orchestration.compression.context_window)
        model_id = self.default_model_id()
        if model_id and getattr(self, "model_catalog", None) is not None:
            try:
                model = self.model_catalog.get_model(model_id)
                if model is not None and getattr(model, "context_window", None):
                    context_window = int(model.context_window)
            except Exception:
                pass
        return {
            "max_entries": DEFAULT_SKILLS_CATALOG_MAX_ENTRIES,
            "budget_chars": None,
            "context_window_tokens": context_window,
            "catalog_context_percent": DEFAULT_SKILLS_CATALOG_CONTEXT_PERCENT,
            "catalog_default_chars": DEFAULT_SKILLS_CATALOG_DEFAULT_CHARS,
        }

    def effective_orchestration_config(self) -> OrchestrationConfig:
        """Overlay strictly the 9 admin-managed Agent policy keys onto built-in settings."""
        base = self.settings.orchestration
        pc = self.platform_config
        compression = replace(
            base.compression,
            trigger_ratio=pc.get_float(
                "orchestration.compression.trigger_ratio",
                base.compression.trigger_ratio,
            ),
            target_ratio=pc.get_float(
                "orchestration.compression.target_ratio",
                base.compression.target_ratio,
            ),
        )
        compaction = replace(
            base.compaction,
            retain_ratio=pc.get_float(
                "orchestration.compaction.retain_ratio",
                base.compaction.retain_ratio,
            ),
        )
        return replace(
            base,
            max_iterations=pc.get_int("orchestration.max_iterations", base.max_iterations),
            subagent_max_iterations=pc.get_int(
                "orchestration.subagent_max_iterations", base.subagent_max_iterations
            ),
            subagent_max_concurrency=max(
                1,
                pc.get_int("orchestration.subagent_max_concurrency", base.subagent_max_concurrency),
            ),
            subagent_timeout_seconds=max(
                0,
                pc.get_int("orchestration.subagent_timeout_seconds", base.subagent_timeout_seconds),
            ),
            subagent_max_summary_chars=max(
                2000,
                pc.get_int(
                    "orchestration.subagent_max_summary_chars",
                    base.subagent_max_summary_chars,
                ),
            ),
            compression=compression,
            compaction=compaction,
            default_permission_level=str(
                pc.get(
                    "orchestration.default_permission_level",
                    base.default_permission_level,
                )
            ),
        )

    def _build_scripted_fallback(self) -> LlmClient:
        return UnconfiguredLlmClient()

    async def _load_llm_catalog(self) -> ModelCatalog:
        root = project_root()
        catalog_path = str(root / self.settings.llm.catalog_path)
        overrides = await self.catalog_overrides.list_all()
        return prepare_catalog(
            catalog_path,
            extra_entries=unified_image_entries(self.image_catalog),
            db_overrides=overrides,
        )

    def publish_llm_catalog(self, catalog: ModelCatalog) -> None:
        """Synchronously swap all in-process catalog consumers (no awaits between snapshots)."""
        prev_catalog = self.model_catalog
        prev_image_client = self.image_gen_client
        try:
            # credentials MUST update before llm_pool so set_catalog sees fresh resolved creds.
            self.model_catalog = catalog
            self.credentials.set_catalog(catalog)
            self.model_router.set_catalog(catalog)
            self.llm_pool.set_catalog(catalog)
            self._sync_image_gen_client()
        except BaseException:
            self.model_catalog = prev_catalog
            self.credentials.set_catalog(prev_catalog)
            self.model_router.set_catalog(prev_catalog)
            self.llm_pool.set_catalog(prev_catalog)
            self.image_gen_client = prev_image_client
            self._sync_image_gen_tool_registration()
            raise

    async def retire_evicted_llm_clients(self) -> None:
        """Best-effort cleanup of retired clients; never fail a committed catalog save."""
        try:
            await self.llm_pool.aclose_retired()
        except Exception:  # noqa: BLE001 — cleanup failure must not mask committed catalog update
            logger.warning("llm.retire_evicted_clients_failed", exc_info=True)

    async def reload_llm_catalog(self, *, publish: bool = True) -> ModelCatalog:
        async with self._catalog_reload_lock:
            catalog = await self._load_llm_catalog()
            if publish:
                self.publish_llm_catalog(catalog)
        if publish:
            await self.retire_evicted_llm_clients()
        return catalog

    def _sync_image_gen_client(self) -> None:
        """Rebuild the image client and catalog tool after admin enable/disable."""
        self.image_gen_client = build_image_gen_client(
            self.image_catalog,
            self.credentials,
            enabled_ids=registry_enabled_image_ids(self.model_catalog),
        )
        self._sync_image_gen_tool_registration()

    def _sync_image_gen_tool_registration(self) -> None:
        from core.tools.builtin.image_gen_tools import register_image_gen_tools

        if self.image_gen_client is not None:
            if self.tool_registry.get("generate_image") is None:
                register_image_gen_tools(self.tool_registry, services=self.tool_services())
        else:
            self.tool_registry.unregister("generate_image")

    async def reload_agents(self, *, user_id: str | None = None) -> dict[str, Any]:
        # Strictly reload ONLY public profiles into shared process memory (TENANT-1).
        # User-scoped agents are fetched per user_id from DB on demand by AgentCatalogService.
        del user_id
        count = await self.agent_catalog.reload_public()
        return {"target": "agents", "reloaded": True, "count": count}


def _coerce_string_list(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def _build_memory_store(
    settings: AtlasSettings, distributed: DistributedCoordinator
) -> FileMemoryStore:
    return FileMemoryStore(
        settings.storage.root,
        max_tokens=settings.memory.max_tokens,
        coordinator=distributed,
        # Redis configured but unreachable → cross-machine locking is lost.
        warn_unlocked_writes=settings.redis.enabled and distributed.mode == "memory",
    )


def _build_resource_catalog(settings: AtlasSettings) -> OfficialResourceCatalog:
    raw = str(settings.resources.catalog_path).strip()
    fallback = settings.edition.product.strip().lower() != "community"
    if is_disabled_catalog_path(raw):
        return OfficialResourceCatalog(path="none", fallback_to_builtin=False)
    if raw == ResourcesConfig().catalog_path:
        return OfficialResourceCatalog(fallback_to_builtin=fallback)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = project_root() / candidate
    return OfficialResourceCatalog(path=candidate, fallback_to_builtin=fallback)


def build_container(settings: AtlasSettings, *, dsn: str | None = None) -> Container:
    set_token_counter(HeuristicTokenCounter())
    root = project_root()
    catalog_path = root / settings.llm.catalog_path
    image_catalog = ImageCatalog.load(root / "config" / "image.catalog.yaml")
    catalog = prepare_catalog(
        str(catalog_path),
        extra_entries=unified_image_entries(image_catalog),
    )
    credentials = EnvCredentialStore(catalog)
    fallback = UnconfiguredLlmClient()
    pool, router, _ = build_llm_stack(
        fallback=fallback,
        default_model="",
        catalog=catalog,
        credentials=credentials,
        catalog_path=str(catalog_path),
        circuit_config=settings.orchestration.llm_circuit,
        fallback_config=settings.orchestration.llm_fallback,
        egress_proxy=settings.llm.egress_proxy,
    )

    url = dsn or settings.database.url
    db = build_database_adapter(
        url,
        pool_min_size=settings.database.pool_min_size,
        pool_max_size=settings.database.pool_max_size,
    )
    users = UserRepository(db)
    auth_sessions = AuthSessionRepository(db)
    sessions = SessionRepository(db)
    projects = ProjectRepository(db, users=users)
    tasks = TaskRepository(db)
    resources = ResourceRepository(db)
    resource_secrets = ResourceSecretStore(
        db, encryption_key=settings.llm.encryption_key.strip() or None
    )
    plugin_pack_opt_ins = PluginPackOptInStore(db)
    skill_change_requests = SkillChangeRequestRepository(db)
    skill_usage = SkillUsageRepository(db)
    skill_catalog = SkillCatalogRepository(db)
    user_skill_prefs = UserSkillPreferenceRepository(db)
    community_skills = CommunitySkillsRepository(db)
    community_engagement = CommunityEngagementRepository(db)
    platform_engagement = PlatformEngagementRepository(db)
    community_publish_requests = CommunityPublishRequestRepository(db)
    platform_skill_revisions = PlatformSkillRevisionRepository(db)
    user_skill_revisions = UserSkillRevisionRepository(db)
    hasher = Pbkdf2PasswordHasher(iterations=settings.auth.pbkdf2_iterations)
    auth = AuthService(
        users=users,
        sessions=auth_sessions,
        hasher=hasher,
        session_ttl_hours=settings.auth.session_ttl_hours,
        absolute_session_ttl_hours=settings.auth.absolute_session_ttl_hours,
    )
    bridge = PermissionBridge(
        timeout_seconds=settings.orchestration.permission_timeout_seconds,
    )
    permission_allowlist = BffToolAllowlist(auth)
    permission_manager = PermissionManager(
        confirm_port=bridge,
        level=settings.orchestration.default_permission_level,
    )
    publisher = StreamPublisher()
    # PR sandbox path: route agent container runtime through sandbox-runner.
    container_runtime: ContainerRuntime | None = build_agent_sandbox_runtime(settings.container)
    storage_root = str((root / settings.storage.root).resolve())
    Path(storage_root).mkdir(parents=True, exist_ok=True)
    compute_stack = build_compute_stack(settings, storage_root=storage_root)
    hpc_client = compute_stack.hpc_client
    hpc_job_index = compute_stack.hpc_job_index
    remote_compute = compute_stack.remote_compute
    slash_commands = build_default_registry()
    filesystem = FilesystemService(storage_root=storage_root)
    image_cache = VisionImageCache(settings.orchestration.multimodal.image_cache_max_bytes)
    artifacts = ArtifactService(storage_root=storage_root)
    todos = TodoService(storage_root=storage_root)
    catalog_overrides = CatalogOverrideRepository(db)
    app_config = AppConfigRepository(db)
    platform_config = PlatformConfigService(settings=settings, app_config=app_config)

    async def user_keys_enabled() -> bool:
        return bool(await platform_config.get_current("llm.allow_user_keys"))

    personal_models = PersonalModels(
        db,
        lambda: container.model_catalog,
        user_keys_enabled,
        settings.llm.encryption_key,
        egress_proxy=settings.llm.egress_proxy,
    )
    pool.personal = personal_models
    shared_file_repo = SharedFileRepository(db)
    snapshot_resource_repo = SnapshotResourceRepository(db)
    storage_quota = StorageQuotaService(
        storage_root=storage_root,
        repo=StorageQuotaRepository(db),
        storage_config=lambda: effective_storage_config(settings.storage, platform_config),
        shared_bytes=shared_file_repo.sum_owned_bytes,
        snapshot_bytes=snapshot_resource_repo.sum_bytes_for_user,
        refresh_config=platform_config.refresh,
    )
    shared_files = SharedFileService(
        storage_root,
        shared_file_repo,
        projects,
        storage_quota,
        asset_max_files=lambda: DEFAULT_SHARED_ASSET_MAX_FILES,
        asset_max_bytes=lambda: DEFAULT_SHARED_ASSET_MAX_TOTAL_MB * 1024 * 1024,
    )
    project_invites = ProjectInviteService(
        ProjectInviteRepository(db),
        projects,
        ttl_days=lambda: DEFAULT_PROJECT_INVITE_TTL_DAYS,
    )
    plugin_pack_stack = build_plugin_pack_stack(
        storage_root=storage_root,
        resources=resources,
        resource_secrets=resource_secrets,
        opt_ins=plugin_pack_opt_ins,
    )
    plugin_pack_registry = plugin_pack_stack.registry
    plugin_pack_oauth = plugin_pack_stack.oauth
    resource_catalog = _build_resource_catalog(settings)
    mcp_client = build_mcp_client(settings.mcp)
    mcp_discovery = McpDiscoveryService(
        client=mcp_client,
        config=settings.mcp,
        secret_lookup=env_secret_lookup,
        cache=McpToolCacheRepository(db),
        repository=resources,
        secret_store=resource_secrets,
        oauth_refresher=plugin_pack_oauth.ensure_fresh_access_token,
        official_catalog=resource_catalog,
    )
    agent_repo = AgentConfigRepository(db)
    agent_catalog = AgentCatalogService(agent_repo)
    resource_resolver = ResourceResolver(
        repository=resources,
        storage_root=storage_root,
        secret_store=resource_secrets,
        mcp_discovery=mcp_discovery,
        agent_catalog=agent_catalog,
        skill_catalog=skill_catalog,
        user_skill_prefs=user_skill_prefs,
        community_skills=community_skills,
        official_catalog=resource_catalog,
    )
    web_search_client = build_web_search_client(
        settings.search,
        get_provider=lambda: str(
            platform_config.get("search.provider") or settings.search.provider
        ),
        get_provider_async=lambda: platform_config.get_current(
            "search.provider", settings.search.provider
        ),
    )
    distributed = DistributedCoordinator.memory(
        single_instance=settings.runtime.single_instance,
    )
    default_memory = _build_memory_store(settings, distributed)
    default_workspace_resolver = ManagedStorageWorkspaceResolver(storage_root)
    provider_ext_cfg = settings.plugins.providers
    provider_ext_policy = ProviderExtensionPolicy(
        enabled=provider_ext_cfg.enabled,
        allowlist=provider_ext_cfg.allowlist,
        denylist=provider_ext_cfg.denylist,
        on_conflict=provider_ext_cfg.on_conflict,
        on_error=provider_ext_cfg.on_error,
    )
    provider_extensions = assemble_provider_extensions(
        policy=provider_ext_policy,
        config=settings,
        existing={
            "db": db,
            "hpc": hpc_client,
            "web_search": web_search_client,
            "mcp": mcp_client,
            "container_runtime": container_runtime,
            "remote_compute": remote_compute,
            "memory": default_memory,
            "workspace_resolver": default_workspace_resolver,
            "email": None,
            "sms": None,
        },
    )
    try:
        bound_providers = bind_provider_extensions(
            provider_extensions,
            policy=provider_ext_policy,
            web_search_client=web_search_client,
            hpc_client=hpc_client,
            container_runtime=container_runtime,
            remote_compute=remote_compute,
            memory=default_memory,
            workspace_resolver=default_workspace_resolver,
        )
    except Exception:
        provider_extensions.close_sync()
        raise
    sandbox_enabled = settings.container.runtime.strip().lower() != "disabled"
    hpc_enabled = bool(settings.hpc.enabled)
    remote_compute_enabled = bool(settings.remote_compute.enabled)
    web_search_client = bound_providers.web_search_client or web_search_client
    platform_config.set_web_search_overridden_by_extension(
        bound_providers.is_owned_extension("web_search_client", web_search_client)
    )
    hpc_client = (bound_providers.hpc_client or hpc_client) if hpc_enabled else hpc_client
    effective_hpc_client = hpc_client if hpc_enabled else None
    container_runtime = bound_providers.container_runtime if sandbox_enabled else None
    remote_compute = bound_providers.remote_compute if remote_compute_enabled else None
    memory: MemoryPort = bound_providers.memory or default_memory
    workspace_resolver: WorkspaceResolver = (
        bound_providers.workspace_resolver or default_workspace_resolver
    )
    image_gen_client = build_image_gen_client(
        image_catalog,
        credentials,
        enabled_ids=registry_enabled_image_ids(catalog),
    )
    catalog_services = ToolServices(
        sandbox=container_runtime,
        workspace_resolver=workspace_resolver,
        web_search_client=web_search_client,
        hpc_client=effective_hpc_client,
        hpc_job_index=hpc_job_index,
        remote_compute=remote_compute,
        resource_repository=resources,
        resource_secrets=resource_secrets,
        storage_quota=storage_quota,
        memory=memory,
        shared_files=shared_files,
        image_gen=image_gen_client,
        image_catalog=image_catalog,
        image_cache=image_cache,
        skill_catalog=skill_catalog,
        user_skill_revisions=user_skill_revisions,
        session_repo=sessions,
        multimodal_config=settings.orchestration.multimodal,
    )
    tool_registry = ToolRegistryBuilder(
        container_runtime=container_runtime,
        hpc_client=effective_hpc_client,
        hpc_enabled=hpc_enabled and effective_hpc_client is not None,
        remote_compute_enabled=remote_compute_enabled and remote_compute is not None,
        web_search_client=web_search_client,
        image_gen_enabled=image_gen_client is not None,
        allow_exec_tools=sandbox_enabled and container_runtime is not None,
        services=catalog_services,
        storage_root=storage_root,
        extra_ports=bound_providers.session_extension_ports(),
    ).build_default()
    embedder = HashEmbedder()
    email = SmtpEmailProvider(platform_config)
    security_events = SecurityEvents(db)
    registration_admission = RegistrationAdmission(db, platform_config, security_events)
    verification_codes = DatabaseVerificationCodeStore(
        db,
        secret=settings.auth.csrf_secret,
        max_failures=settings.auth.email_verification_max_attempts,
    )
    enrollment = AccountEnrollment(
        db=db,
        auth=auth,
        users=users,
        codes=verification_codes,
        email=email,
        config=platform_config,
        admission=registration_admission,
        events=security_events,
        auth_config=settings.auth,
        notifications_config=settings.notifications,
    )
    notifications = NotificationService(NotificationRepository(db), users, email_provider=email)
    account_security = AccountSecurity(
        db=db,
        auth=auth,
        users=users,
        sessions=auth_sessions,
        hasher=hasher,
        enrollment=enrollment,
        codes=verification_codes,
        email=email,
        config=settings.auth,
        events=security_events,
    )
    password_reset = PasswordResetService(
        users=users,
        sessions=auth_sessions,
        hasher=hasher,
        email=email,
        codes=verification_codes,
        notifications_config=settings.notifications,
    )
    operator_authority = OperatorAuthority(db, users, settings.auth)
    access_challenges = AccessChallenges(enrollment)
    administrator_bootstrap = AdministratorBootstrap(operator_authority, access_challenges, auth)
    object_store = RoutedObjectStore(
        platform_config,
        settings.storage.root,
        url_prefixes={
            "avatars": "/api/auth/avatars",
            "notifications": "/api/notifications/images",
        },
    )
    usage_meter = UsageMeterService(UsageRepository(db))

    llm_gateway = LlmGatewayService(
        pool=pool,
        router=router,
        default_model=settings.llm.default_selection,
        usage_meter=usage_meter,
        retry_config=settings.orchestration.llm_retry,
        fallback_config=settings.orchestration.llm_fallback,
    )
    fanout = WsFanoutHub(instance_id=distributed.instance_id)
    fanout.configure(distributed)
    bridge.bind_bus(fanout)
    active_queries = ActiveQueryRegistry()
    auth_presence = AuthPresenceHub(fanout=fanout)
    agent_runs = AgentRunRepository(db)
    # Redis-backed aggregation is wired in ``startup_container`` once the real
    # coordinator exists; until then presence covers this process only.
    runtime_presence = RuntimePresence(
        instance_id=distributed.instance_id,
        ttl_seconds=settings.runtime.presence_ttl_seconds,
    )
    rate_limiter = build_rate_limiter(distributed)
    community_star_rate_limiter = build_rate_limiter(
        distributed,
        max_requests=settings.community.star_write_max_requests,
        window_seconds=settings.community.write_window_seconds,
    )
    password_reset_rate_limiter = build_rate_limiter(
        distributed,
        max_requests=settings.auth.email_requests_per_hour,
        window_seconds=3600,
    )
    container_holder: dict[str, Container] = {}

    def _build_agent_manager() -> AgentManager:
        # Registry delegates to tenant-safe AgentCatalogService (public cache + live user DB).
        registry = RoleProfileRegistry(catalog=agent_catalog)
        composer = PromptComposer()

        def session_factory(agent: AgentConfig, prompt: str) -> QuerySession:
            expanded_names = expand_tool_specs(agent.tools)
            return container_holder["container"].create_query_session(
                storage_root=storage_root,
                system_prompt=prompt,
                ephemeral=False,
                tool_names=list(expanded_names),
                subagent=True,
            )

        _resolve_mcp_slug = build_authorized_mcp_slug_resolver(
            resource_resolver=resource_resolver,
            plugin_pack_opt_ins=plugin_pack_opt_ins,
            plugin_pack_registry=plugin_pack_registry,
            resources=resources,
        )

        async def _ensure_subagent_session(sub_sid: str, req) -> None:
            await sessions.get_or_create(
                as_chat_session_id(sub_sid),
                user_id=req.user_id,
                title=f"[{req.agent_id}] {req.task[:40]}".strip(),
                project_id=req.project_id,
                parent_session_id=req.parent_session_id,
            )

        def _subagent_concurrency() -> int:
            c = container_holder.get("container")
            if c is None:
                return settings.orchestration.subagent_max_concurrency
            return c.effective_orchestration_config().subagent_max_concurrency

        runner = QuerySessionSubagentRunner(
            registry=registry,
            session_factory=session_factory,
            prompt_composer=composer,
            storage_root=storage_root,
            mcp_slug_resolver=_resolve_mcp_slug,
            mcp_invoker=mcp_discovery,
            mcp_session_releaser=resource_resolver.release_mcp_session,
            orchestration_config_provider=lambda: container_holder[
                "container"
            ].effective_orchestration_config(),
            services_provider=lambda: container_holder["container"].tool_services(
                storage_root=storage_root
            ),
            capabilities_provider=lambda ports, root: derive_pool_capabilities(
                container_holder["container"]._tool_pool_config(root=root),  # noqa: SLF001
                ports=ports,
                storage_root=root,
                subagent=True,
            ),
        )
        return AgentManager(
            registry=registry,
            catalog=agent_catalog,
            storage_root=storage_root,
            runner=runner,
            max_concurrency=settings.orchestration.subagent_max_concurrency,
            agent_runs=agent_runs,
            session_ensurer=_ensure_subagent_session,
            instance_id=distributed.instance_id,
            concurrency_provider=_subagent_concurrency,
        )

    agent_manager = _build_agent_manager()
    runtime = AgentManagerRuntimeAdapter(agent_manager)
    handler = QueryHandler(
        sessions=sessions,
        projects=projects,
        shared_files=shared_files,
        storage_quota=storage_quota,
        permission_bridge=bridge,
        agent_manager=agent_manager,
        agent_repo=agent_repo,
        hpc_client=hpc_client if settings.hpc.enabled else None,
        hpc_job_index=hpc_job_index,
        publisher=publisher,
        resource_resolver=resource_resolver,
        slash_commands=slash_commands,
        resources=resources,
        remote_compute=remote_compute,
        resource_secrets=resource_secrets,
        permission_allowlist=permission_allowlist,
        active_queries=active_queries,
        agent_runs=agent_runs,
        instance_id=distributed.instance_id,
        is_single_instance=distributed.is_single_instance,
        run_stale_after_seconds=settings.runtime.run_stale_after_seconds,
        fanout=fanout,
        orchestration_config_provider=lambda: container_holder[
            "container"
        ].effective_orchestration_config(),
        skill_catalog=skill_catalog,
        user_skill_prefs=user_skill_prefs,
        user_skill_revisions=user_skill_revisions,
        community_skills=community_skills,
        plugin_pack_opt_ins=plugin_pack_opt_ins,
        plugin_pack_oauth=plugin_pack_oauth,
        plugin_pack_registry=plugin_pack_registry,
        max_sticky_mcp=settings.mcp.max_sticky_servers,
        refresh_config=platform_config.refresh,
    )
    container = Container(
        settings=settings,
        db=db,
        auth=auth,
        enrollment=enrollment,
        registration_admission=registration_admission,
        security_events=security_events,
        user_administration=UserAdministration(account_security),
        operator_authority=operator_authority,
        administrator_bootstrap=administrator_bootstrap,
        users=users,
        permission_manager=permission_manager,
        permission_bridge=bridge,
        permission_allowlist=permission_allowlist,
        sessions=sessions,
        projects=projects,
        project_invites=project_invites,
        shared_files=shared_files,
        storage_quota=storage_quota,
        snapshots=SnapshotService(
            storage_root,
            SnapshotRepository(db),
            snapshot_resource_repo,
            sessions,
            projects=projects,
            users=users,
            storage_quota=storage_quota,
            encryption_key=lambda: settings.llm.encryption_key,
        ),
        tasks=tasks,
        query_handler=handler,
        publisher=publisher,
        fanout=fanout,
        active_queries=active_queries,
        auth_presence=auth_presence,
        agent_runs=agent_runs,
        runtime_presence=runtime_presence,
        rate_limiter=rate_limiter,
        community_star_rate_limiter=community_star_rate_limiter,
        model_catalog=catalog,
        image_catalog=image_catalog,
        image_gen_client=image_gen_client,
        image_raster=PillowImageRaster(
            max_pixels=settings.orchestration.multimodal.max_image_pixels
        ),
        model_router=router,
        llm_pool=pool,
        credentials=credentials,
        personal_models=personal_models,
        tool_registry=tool_registry,
        filesystem=filesystem,
        image_cache=image_cache,
        artifacts=artifacts,
        todos=todos,
        catalog_overrides=catalog_overrides,
        app_config=app_config,
        platform_config=platform_config,
        embedder=embedder,
        hpc_client=hpc_client,
        hpc_job_index=hpc_job_index,
        remote_compute=remote_compute,
        agent_manager=agent_manager,
        agent_repo=agent_repo,
        agent_catalog=agent_catalog,
        runtime=runtime,
        notifications=notifications,
        email=email,
        password_reset=password_reset,
        account_security=account_security,
        object_store=object_store,
        password_reset_rate_limiter=password_reset_rate_limiter,
        usage_meter=usage_meter,
        container_runtime=container_runtime,
        llm_gateway=llm_gateway,
        distributed=distributed,
        memory=memory,
        workspace_resolver=workspace_resolver,
        resources=resources,
        resource_secrets=resource_secrets,
        resource_catalog=resource_catalog,
        plugin_pack_opt_ins=plugin_pack_opt_ins,
        plugin_pack_oauth=plugin_pack_oauth,
        plugin_pack_registry=plugin_pack_registry,
        resource_resolver=resource_resolver,
        slash_commands=slash_commands,
        web_search_client=web_search_client,
        mcp_client=mcp_client,
        mcp_discovery=mcp_discovery,
        skill_change_requests=skill_change_requests,
        skill_usage=skill_usage,
        skill_catalog=skill_catalog,
        user_skill_prefs=user_skill_prefs,
        community_skills=community_skills,
        community_engagement=community_engagement,
        platform_engagement=platform_engagement,
        community_publish_requests=community_publish_requests,
        platform_skill_revisions=platform_skill_revisions,
        user_skill_revisions=user_skill_revisions,
        provider_extensions=provider_extensions,
        bound_providers=bound_providers,
    )
    router.set_default_model_provider(container.effective_default_selection)

    async def _can_access_project(project_id: str, user_id: str) -> bool:
        from core.projects.models import ProjectAccessPolicy, ProjectState

        project = await projects.find_by_id(project_id)
        if project is None or project.state != ProjectState.ACTIVE:
            return False
        return ProjectAccessPolicy.can_write(await projects.get_member(project_id, user_id))

    turn_context = TurnContextBuilder(
        settings=settings,
        platform_config=platform_config,
        get_user=auth.get_user,
        llm_pool=pool,
        record_personal_job=personal_models.record_job,
    )
    container.turn_context = turn_context

    async def _resolve_queued_attachments(
        raw: list[dict[str, Any]], scope: Any, user_id: str
    ) -> list[Any]:
        from apps.web_api.ws.attachments import resolve_attachments

        return await resolve_attachments(
            raw,
            storage_root=storage_root,
            scope=scope,
            user_id=user_id,
            max_attachments=settings.orchestration.multimodal.max_attachments_per_query,
        )

    session_runtime = SessionRuntime(
        sessions=sessions,
        turn_executor=handler,
        active_queries=active_queries,
        bus=fanout,
        permission_broker=container.permission_bridge,
        create_query_session=container.create_query_session,
        create_review_query_session=container.create_review_query_session,
        storage_root=storage_root,
        agent_runs=agent_runs,
        publisher=publisher,
        hpc_job_index=hpc_job_index,
        hpc_client=effective_hpc_client,
        sandbox_runtime=container_runtime,
        remote_compute=remote_compute,
        resources=resources,
        resource_secrets=resource_secrets,
        user_context_factory=lambda user_id, session_id, project_id: turn_context.for_user_id(
            user_id, chat_key=session_id, project_id=project_id
        ),
        can_access_project=_can_access_project,
        attachment_resolver=_resolve_queued_attachments,
    )
    container.session_runtime = session_runtime
    container.session_commands = SessionCommandService(container)
    job_wake = JobWakeService(
        sessions=sessions,
        job_index=hpc_job_index,
        active_queries=active_queries,
        fanout=fanout,
        publisher=publisher,
        query_handler=handler,
        create_query_session=container.create_query_session,
        storage_root=storage_root,
        storage_quota=container.storage_quota,
        hpc_client=effective_hpc_client,
        remote_compute=remote_compute,
        resources=resources,
        resource_secrets=resource_secrets,
        remote_poll_seconds=settings.remote_compute.job_poll_seconds,
        claim_personal_job=personal_models.claim_job,
        record_personal_job=personal_models.record_job,
        can_access_project=_can_access_project,
        user_context_factory=lambda user_id, session_id, project_id: turn_context.for_user_id(
            user_id, chat_key=session_id, project_id=project_id
        ),
        agent_runs=agent_runs,
        distributed=distributed,
        max_chain_depth=settings.orchestration.job_wake_max_chain_depth,
        max_total_wakes=settings.orchestration.job_wake_max_total_per_turn,
        coalesce_seconds=settings.orchestration.job_wake_coalesce_seconds,
        barrier_stall_seconds=settings.orchestration.job_wake_barrier_stall_seconds,
        barrier_max_hold_seconds=settings.orchestration.job_wake_barrier_max_hold_seconds,
    )
    container.job_wake = job_wake
    session_runtime.set_job_supervisor(job_wake)
    container.assistant_dispatch = AssistantSessionDispatcher(
        sessions=sessions, active_queries=active_queries, turns=job_wake.turns
    )
    container.assistant_access = AssistantProjectAccess(
        projects=projects,
        sessions=sessions,
        users=users,
        agent_runs=agent_runs,
        is_running=active_queries.is_running,
        config=settings.assistant,
    )
    dream_repo = DreamRepository(db)
    dream_backups = MemoryBackupStore(storage_root, max_backups=settings.dream.max_memory_backups)

    def _resolve_dream_llm() -> tuple[None, str] | None:
        credentialed = container.llm_pool.credentialed_providers()
        candidates = [
            settings.dream.model,
            container.default_model_id(),
        ]
        for model_id in candidates:
            if not model_id:
                continue
            spec = container.model_catalog.get_model(model_id)
            if (
                spec is not None
                and spec.provider_id in credentialed
                and container.model_catalog.is_model_enabled(spec.id)
            ):
                return None, spec.id
        for spec in container.model_catalog.list_models():
            if spec.enabled and spec.provider_id in credentialed:
                return None, spec.id
        return None

    def _build_dream_session(
        system_prompt: str,
        max_iterations: int,
        registry: ToolRegistry,
        store: InMemoryMessageStore,
        ports: dict[str, Any],
    ) -> QuerySession:
        orch_config = replace(
            container.effective_orchestration_config(),
            max_iterations=max(1, int(max_iterations)),
        )
        return QuerySession(
            llm=container._build_scripted_fallback(),  # noqa: SLF001
            model=settings.dream.model or container.default_model_id(),
            tool_registry=registry,
            store=store,
            context=InMemoryMessageContext(),
            system_prompt=system_prompt,
            config=orch_config,
            storage_root=storage_root,
            permission_hook=None,
            llm_pool=container.llm_pool,
            model_router=container.model_router,
            model_catalog=container.model_catalog,
            usage_meter=container.usage_meter,
            must_get_skills=False,
            ports=ports,
        )

    dream_publisher = StreamPublisher()

    async def _on_dream_proactive_message(message: Any) -> None:
        from core.messages.models import DisplayMessage

        sid = str(message.session_id)
        active_queries.invalidate_sessions(sid)
        event = dream_publisher.full_message(DisplayMessage.from_unified(message), session_id=sid)
        await fanout.publish(sid, event.model_dump(mode="json"))

    dream_consolidator = DreamConsolidator(
        dream_repo=dream_repo,
        memory=container.memory,
        backups=dream_backups,
        access=container.assistant_access,
        sessions=sessions,
        llm=container._build_scripted_fallback(),  # noqa: SLF001
        config=settings.dream,
        storage_root=storage_root,
        session_factory=_build_dream_session,
        session_busy_check=active_queries.is_running,
        on_proactive_message=_on_dream_proactive_message,
        usage_meter=container.usage_meter,
    )
    dream_worker = DreamWorker(
        dream_repo=dream_repo,
        consolidator=dream_consolidator,
        users=users,
        sessions=sessions,
        active_queries=active_queries,
        coordinator_getter=lambda: container.distributed,
        settings=settings,
        llm_resolver=_resolve_dream_llm,
        has_byok_checker=personal_models.has_any_binding,
    )
    container.dream_repo = dream_repo
    container.dream_backups = dream_backups
    container.dream_consolidator = dream_consolidator
    container.dream_worker = dream_worker
    handler.set_dream_activity_hook(dream_worker.record_activity)
    handler.set_job_wake(job_wake)
    container_holder["container"] = container

    cleanup_jobs = ProjectCleanupJobRepository(db)

    async def _revoke_project_access(project_id: str, user_ids: list[str]) -> None:
        if not user_ids:
            return
        chat_ids: set[str] = set()
        for user_id in user_ids:
            for entry in active_queries.list_for_user(user_id):
                if entry.project_id == project_id:
                    chat_ids.add(entry.chat_id)
            for row in await cleanup_jobs.session_rows(project_id, user_id):
                sid = str(row.get("id") or "")
                if sid:
                    chat_ids.add(sid)
        runtime = container.session_runtime
        for chat_id in chat_ids:
            if runtime is not None:
                if hasattr(runtime, "session_queue_guard"):
                    try:
                        async with runtime.session_queue_guard(chat_id):
                            await runtime.cancel_turn(
                                chat_id, force=True, reason="project_access_revoked"
                            )
                    except (TypeError, ValueError):
                        await runtime.cancel_turn(
                            chat_id, force=True, reason="project_access_revoked"
                        )
                else:
                    await runtime.cancel_turn(chat_id, force=True, reason="project_access_revoked")
                runtime.cached_sessions.pop(chat_id, None)
            else:
                bridge.cancel_session_ids(chat_id)
                active_queries.cancel(chat_id, force=True, reason="project_access_revoked")
            permission_allowlist.clear_session(session_id=chat_id)
            active_queries.invalidate_sessions(chat_id)
            fanout.close_topic(chat_id)

    async def _notify_project_users(
        user_ids: list[str], event_type: str, data: dict[str, Any]
    ) -> None:
        await notifications.notify_users(
            user_ids=user_ids,
            event_type=event_type,
            data=data,
        )

    container.project_lifecycle = ProjectLifecycleService(
        storage_root=storage_root,
        projects=projects,
        jobs=cleanup_jobs,
        shared=shared_file_repo,
        sessions=sessions,
        on_revoked=_revoke_project_access,
        notify=_notify_project_users,
        storage_quota=container.storage_quota,
    )
    handler.set_member_reaper(container.project_lifecycle.reap_revoked_member_disk)
    job_wake.set_member_reaper(container.project_lifecycle.reap_revoked_member_disk)

    def _validate_catalog_bundle(effective: dict[str, Any] | Any, touched: frozenset[str]) -> None:
        if "llm.default_selection" not in touched:
            return
        sel = str(effective.get("llm.default_selection") or settings.llm.default_selection).strip()
        if sel == ModelRouter.AUTO:
            return
        active_catalog = container.model_catalog
        spec = active_catalog.get_model(sel)
        if (
            spec is None
            or not active_catalog.is_model_enabled(sel)
            or getattr(spec, "kind", ModelKind.LLM) != ModelKind.LLM
        ):
            raise ValueError(f"llm.default_selection must be 'auto' or an enabled LLM model: {sel}")

    platform_config.set_bundle_validator(_validate_catalog_bundle)

    async def _hook_subagent_concurrency(_key: str, _value: Any) -> None:
        await container.agent_manager.notify_concurrency_limit_changed()

    platform_config.set_hook("orchestration.subagent_max_concurrency", _hook_subagent_concurrency)

    from apps.web_api.adapters.account_data import AccountDataAdapter

    account_data = AccountDataAdapter(container)
    container.account_exports = AccountExports(
        account_security, account_data, settings.account_data, sessions, container.memory
    )
    container.account_retirement = AccountRetirement(
        account_security, account_data, settings.account_data
    )
    return container


async def _resolve_startup_reclaim_all(container: Container) -> bool:
    """Resolve whether startup reclaim may reclaim all running rows across instances.

    Fail-safe topology conflict guard: if ``single_instance=True`` was declared but
    live peer instances are already advertising in Redis, downgrade this process to
    multi-instance ownership semantics so it never clobbers a healthy peer's runs
    (neither on startup nor on shutdown).
    """
    reclaim_all = container.distributed.is_single_instance
    if reclaim_all and container.distributed.mode == "redis":
        presence = await container.runtime_presence.aggregate()
        peers = [
            inst.instance_id
            for inst in presence.instances
            if inst.instance_id and inst.instance_id != container.distributed.instance_id
        ]
        if peers:
            from core.monitoring import get_logger

            get_logger(__name__).error(
                "runtime.topology_conflict_detected",
                instance_id=container.distributed.instance_id,
                live_peers=peers,
                detail="single_instance=True declared while live peer instances exist in Redis; refusing reclaim_all",
            )
            container.distributed.single_instance = False
            container.query_handler.set_single_instance(False)
            return False
    return reclaim_all


async def startup_container(container: Container) -> None:
    import os

    from core.monitoring import configure_logging, init_tracing

    monitoring = container.settings.monitoring
    configure_logging(
        level="DEBUG" if container.settings.debug else monitoring.log_level,
    )
    init_tracing(
        service_name=monitoring.otel_service_name,
        enabled=monitoring.tracing_enabled,
    )
    instance_id = os.getenv("ATLAS_INSTANCE_ID") or container.distributed.instance_id
    container.distributed = await build_distributed_coordinator(
        container.settings.redis,
        instance_id=instance_id,
        single_instance=container.settings.runtime.single_instance,
    )
    resolved_instance_id = container.distributed.instance_id
    container.agent_manager.set_instance_id(resolved_instance_id)
    container.query_handler.set_instance_id(resolved_instance_id)
    container.query_handler.set_single_instance(container.distributed.is_single_instance)
    if container.plugin_pack_oauth is not None:
        container.plugin_pack_oauth.set_distributed(container.distributed)
    if container.job_wake is not None and hasattr(container.job_wake, "set_distributed"):
        container.job_wake.set_distributed(container.distributed)
    if isinstance(
        container.memory, FileMemoryStore
    ) and not container.bound_providers.is_owned_extension("memory", container.memory):
        container.memory.configure_coordinator(
            container.distributed,
            warn_unlocked_writes=(
                container.settings.redis.enabled and container.distributed.mode == "memory"
            ),
        )
    if container.dream_consolidator is not None and container.memory is not None:
        container.dream_consolidator._memory = container.memory  # noqa: SLF001
    container.rate_limiter = build_rate_limiter(container.distributed)
    container.community_star_rate_limiter = build_rate_limiter(
        container.distributed,
        max_requests=container.settings.community.star_write_max_requests,
        window_seconds=container.settings.community.write_window_seconds,
    )
    container.password_reset_rate_limiter = build_rate_limiter(
        container.distributed,
        max_requests=10,
        window_seconds=3600,
    )
    _start_circuit_sync(container)
    container.fanout.configure(container.distributed)
    await container.fanout.start()
    skip_seed = False
    if os.getenv("ATLAS_TEST_SEED_TEMPLATE"):
        from apps.web_api.seed_template import apply_test_seed_template

        skip_seed = apply_test_seed_template(container.settings)
    await container.db.connect()
    await MigrationManager(container.db).upgrade()
    await container.operator_authority.initialize()
    from core.projects.member_migration import MemberWorkspaceMigration
    from core.session.workspace_migration import SessionWorkspaceMigration

    try:
        await MemberWorkspaceMigration(container.db, container.filesystem.storage_root).run()
    except Exception:
        logger.warning("member workspace migration failed; will retry on next start", exc_info=True)
    try:
        await asyncio.to_thread(SessionWorkspaceMigration(container.filesystem.storage_root).run)
    except Exception:
        logger.warning(
            "session workspace migration failed; will retry on next start", exc_info=True
        )
    storage_root = container.filesystem.storage_root
    # Sync plugin packs into CAS + publish PackOwnershipIndex + purge relocated skills
    # BEFORE initializing/reconciling platform skills so custom seed_dir pack skills are
    # never erroneously indexed as platform skills.
    await sync_plugin_packs_on_startup(
        settings=container.settings,
        storage_root=storage_root,
        resources=container.resources,
        registry=container.plugin_pack_registry,
        container_runtime=container.container_runtime,
        distributed=container.distributed,
        mcp_discovery=container.mcp_discovery,
    )
    if not skip_seed:
        # Initialize missing built-in system templates once; never overwrite runtime edits
        # or resurrect templates already tracked (including deleted) in skill_catalog.
        from core.skills.catalog_sync import sync_disk_skill_to_catalog
        from core.skills.install import SkillNameConflictError
        from core.skills.sync import (
            ensure_system_template_skills,
            remove_storage_platform_package,
        )

        existing_platform_ids: set[str] = set()
        if container.skill_catalog is not None:
            existing_platform_ids = {
                row.skill_id
                for row in await container.skill_catalog.list_by_layer(
                    "platform",
                    include_deleted=True,
                )
            }
        initialized_ids = await asyncio.to_thread(
            ensure_system_template_skills,
            storage_root,
            skip_ids=existing_platform_ids,
        )
        if container.skill_catalog is not None:
            # Full reconcile only when catalog has no indexed disk packages yet (first boot /
            # fresh DB / post-0078 upgrade with stub rows); regular restarts sync only newly
            # initialized system templates so NFS is not scanned.
            if await container.skill_catalog.count_indexed() == 0:
                await reconcile_skill_catalog(
                    storage_root,
                    container.skill_catalog,
                    community_repo=container.community_skills,
                )
            elif initialized_ids:
                for sid in initialized_ids:
                    try:
                        await sync_disk_skill_to_catalog(
                            storage_root,
                            container.skill_catalog,
                            layer="platform",
                            skill_id=sid,
                            status="active",
                        )
                    except SkillNameConflictError:
                        logger.warning(
                            "skip system template %s on startup: display name collides with existing platform skill",
                            sid,
                        )
                        await asyncio.to_thread(remove_storage_platform_package, storage_root, sid)
        if os.getenv("ATLAS_TEST_SEED_TEMPLATE"):
            from apps.web_api.seed_template import mark_test_seed_ready

            mark_test_seed_ready(storage_root)
    elif container.skill_catalog is not None and await container.skill_catalog.count_indexed() == 0:
        await reconcile_skill_catalog(
            storage_root,
            container.skill_catalog,
            community_repo=container.community_skills,
        )

    async def maintain_account_data():
        cleanup_elector = container.distributed.leader("project-cleanup")
        while True:
            try:
                await container.account_exports.purge_expired()
                await container.account_retirement.run_pending()
                if container.project_lifecycle is not None and await cleanup_elector.is_leader():
                    await container.project_lifecycle.run_pending(min_pending_age_seconds=60)
            except Exception:
                logging.getLogger(__name__).warning("account_data.maintenance_failed")
            await asyncio.sleep(container.settings.account_data.cleanup_interval_seconds)

    # Load persisted catalog overrides and 23 DB-backed platform keys before starting workers.
    await container.reload_llm_catalog()
    await container.platform_config.reload()

    container._account_data_task = asyncio.create_task(maintain_account_data())
    if container.dream_worker is not None:
        container.dream_worker.start()
    # Load public agents from DB into the catalog/registry.
    await container.reload_agents()
    # Drop placeholder sessions that were never started (empty title + no
    # messages) so accidental "+ 新建" or aborted queries don't accumulate.
    await container.sessions.prune_empty_sessions()
    # 撤权已在事务内生效；上次进程未完成的物理清理在此重试。
    if container.project_lifecycle is not None:
        await container.project_lifecycle.run_pending()
    # Same idea for main & subagent runs: the asyncio tasks died with the old process,
    # so anything still marked active (accepted/running) is interrupted.
    # Web and Headless share SessionRuntime.recover_interrupted_runs() as the single SSOT.
    reclaim_all = await _resolve_startup_reclaim_all(container)
    if container.session_runtime is not None:
        reclaimed_count = await container.session_runtime.recover_interrupted_runs(
            instance_id=container.distributed.instance_id,
            stale_after_seconds=container.settings.runtime.run_stale_after_seconds,
            reclaim_all=reclaim_all,
            reason="process_restart",
        )
        if reclaimed_count:
            from core.monitoring import get_logger

            get_logger(__name__).info(
                "runtime.agent_runs.reclaimed",
                count=reclaimed_count,
            )
    else:
        from core.messages.db_store import DbMessageStore
        from core.runtime.recovery import reclaim_interrupted_runs

        async def _session_exists(sid: str) -> bool:
            return await container.sessions.find_by_id(sid) is not None

        claimed_runs = await container.agent_runs.claim_stale_interrupted(
            instance_id=container.distributed.instance_id,
            stale_after_seconds=container.settings.runtime.run_stale_after_seconds,
            reclaim_all=reclaim_all,
        )
        if claimed_runs:
            from core.monitoring import get_logger

            persisted_notices = await reclaim_interrupted_runs(
                container.agent_runs,
                DbMessageStore(container.sessions),
                runs=claimed_runs,
                reason="process_restart",
                session_exists=_session_exists,
            )
            get_logger(__name__).info(
                "runtime.agent_runs.reclaimed",
                count=len(claimed_runs),
                persisted_notices=persisted_notices,
            )
    if container.community_publish_requests is not None:
        recovered_reviews = (
            await container.community_publish_requests.fail_stale_in_progress_reviews()
        )
        if recovered_reviews:
            logger.info(
                "recovered %d interrupted community skill review(s) on startup",
                recovered_reviews,
            )
    if container.job_wake is not None:
        try:
            elector = container.distributed.leader("job-wake-resume")
            if await elector.is_leader():
                resumed = container.job_wake.resume_all_open_jobs(
                    container.hpc_client,
                    container.container_runtime,
                )
            else:
                resumed = 0
        except Exception:  # noqa: BLE001 — boot must not die on a bad pointer file
            from core.monitoring import get_logger

            get_logger(__name__).exception("runtime.hpc.follows.resume_failed")
            resumed = 0
        if resumed:
            from core.monitoring import get_logger

            get_logger(__name__).info("runtime.hpc.follows.resumed", count=resumed)
    _start_runtime_presence(container)
    _start_email_retry(container)
    _start_upload_staging_sweep(container)
    _start_storage_quota_rescan(container)


def _start_storage_quota_rescan(container: Container) -> None:
    """Workspace usage scan queue: drain queued rows often, calibrate daily."""
    import asyncio
    import time

    storage = container.settings.storage
    elector = container.distributed.leader("storage-quota-rescan")
    poll = max(1, storage.quota_scan_poll_seconds)
    full_interval = max(poll, storage.quota_full_rescan_interval_seconds)

    async def _storage_quota_loop() -> None:
        # 发布会频繁重启，不在启动时校准全盘；启动后只处理已排队的工作区。
        last_full = time.monotonic()
        while True:
            with contextlib.suppress(Exception):
                if await elector.is_leader():
                    if time.monotonic() - last_full >= full_interval:
                        last_full = time.monotonic()
                        found = await container.storage_quota.calibrate()
                        logger.info("storage quota calibration queued: %d workspaces", found)
                    await container.storage_quota.pump()
            # 队列空着才按 poll 睡；有扫描在跑时，结束一个就立刻补位，不把 5 秒睡满。
            await container.storage_quota.wait_for_slot(poll)

    container._storage_quota_task = asyncio.create_task(_storage_quota_loop())


def _start_upload_staging_sweep(container: Container) -> None:
    """Drop chunked-upload staging dirs the browser abandoned.

    Leader-only so instances sharing one NAS do not race on the same tree; the walk
    runs in a thread. The first pass happens right after boot.
    """
    import asyncio

    from core.filesystem.upload_staging import sweep_stale_uploads

    storage = container.settings.storage
    elector = container.distributed.leader("upload-staging-sweep")
    interval = max(60, storage.upload_staging_sweep_interval_seconds)

    async def _upload_sweep_loop() -> None:
        while True:
            with contextlib.suppress(Exception):
                if await elector.is_leader():
                    removed = await asyncio.to_thread(
                        sweep_stale_uploads,
                        container.filesystem.storage_root,
                        ttl_seconds=storage.upload_staging_ttl_seconds,
                    )
                    if removed:
                        logger.info("swept %d stale upload staging dirs", len(removed))
            await asyncio.sleep(interval)

    container._upload_sweep_task = asyncio.create_task(_upload_sweep_loop())


def _start_email_retry(container: Container) -> None:
    """失败 email 投递的后台重试：仅 leader 实例每 120s 扫一轮可重试 delivery。

    多实例部署靠 leader election 保证只有一个实例在重发；单实例（memory
    coordinator）恒为 leader。循环内异常整体吞掉，下一轮继续，不退出任务。
    """

    elector = container.distributed.leader("email-delivery-retry")

    async def _email_retry_loop() -> None:
        while True:
            await asyncio.sleep(120)
            try:
                if await elector.is_leader():
                    await container.notifications.retry_failed_email_deliveries()
            except Exception:  # noqa: BLE001 — 单轮失败仅记日志，下轮继续
                logger.warning("notification email retry loop failed", exc_info=True)

    container._email_retry_task = asyncio.create_task(_email_retry_loop())


def _start_runtime_presence(container: Container) -> None:
    """Publish this instance's in-flight runs on a heartbeat.

    Also the only writer of ``atlas_active_queries`` / ``atlas_active_users`` and
    the ``agent_runs.heartbeat_at`` liveness marker that lets the next boot spot
    runs abandoned by a killed process.
    """

    import time

    from core.monitoring import set_active_runs

    container.runtime_presence = RuntimePresence(
        instance_id=container.distributed.instance_id,
        kv=container.distributed.kv_store,
        ttl_seconds=container.settings.runtime.presence_ttl_seconds,
    )
    interval = max(1.0, float(container.settings.runtime.presence_heartbeat_seconds))
    stale_after = max(15, int(container.settings.runtime.run_stale_after_seconds))
    reclaim_interval = max(15.0, min(30.0, stale_after / 2.0))
    reclaim_elector = container.distributed.leader("agent-runs-reaper")

    async def _presence_loop() -> None:
        last_reclaim = time.monotonic()
        while True:
            runs = collect_running_runs(
                container.active_queries,
                instance_id=container.distributed.instance_id,
            )
            # Isolate Redis presence publish from DB heartbeats so a transient Redis
            # hiccup can never starve DB heartbeats and trigger false 60s reaps.
            with contextlib.suppress(Exception):
                await container.runtime_presence.publish(
                    runs=runs,
                    ws_connections=container.fanout.connection_count(),
                )
            with contextlib.suppress(Exception):
                set_active_runs(
                    queries=len(runs),
                    users=len({run.user_id for run in runs if run.user_id}),
                )
                subagent_ids = container.agent_manager.active_run_ids()
                live_ids = list(
                    dict.fromkeys([*(run.run_id for run in runs if run.run_id), *subagent_ids])
                )
                await container.agent_runs.heartbeat(live_ids)
                now_mono = time.monotonic()
                if now_mono - last_reclaim >= reclaim_interval:
                    last_reclaim = now_mono
                    if await reclaim_elector.is_leader():
                        if container.session_runtime is not None:
                            periodic_count = (
                                await container.session_runtime.recover_interrupted_runs(
                                    instance_id=container.distributed.instance_id,
                                    stale_after_seconds=stale_after,
                                    reclaim_all=False,
                                    reason="heartbeat_expired",
                                    exclude_run_ids=live_ids,
                                    heartbeat_only=True,
                                )
                            )
                            if periodic_count:
                                from core.monitoring import get_logger

                                get_logger(__name__).info(
                                    "runtime.agent_runs.periodic_reclaimed",
                                    count=periodic_count,
                                )
                        else:
                            claimed = await container.agent_runs.claim_stale_interrupted(
                                instance_id=container.distributed.instance_id,
                                stale_after_seconds=stale_after,
                                reason="heartbeat_expired",
                                heartbeat_only=True,
                                exclude_run_ids=live_ids,
                            )
                            if claimed:
                                from core.messages.db_store import DbMessageStore
                                from core.monitoring import get_logger
                                from core.runtime.recovery import reclaim_interrupted_runs

                                async def _periodic_session_exists(sid: str) -> bool:
                                    return await container.sessions.find_by_id(sid) is not None

                                persisted_notices = await reclaim_interrupted_runs(
                                    container.agent_runs,
                                    DbMessageStore(container.sessions),
                                    runs=claimed,
                                    reason="heartbeat_expired",
                                    session_exists=_periodic_session_exists,
                                )
                                get_logger(__name__).info(
                                    "runtime.agent_runs.periodic_reclaimed",
                                    count=len(claimed),
                                    persisted_notices=persisted_notices,
                                )
            await asyncio.sleep(interval)

    container._presence_task = asyncio.create_task(_presence_loop())


def _start_circuit_sync(container: Container) -> None:
    """多实例共享 LLM 熔断状态。

    只在 Redis 模式下启动：memory 模式意味着单实例，本地状态已经是全量真相。
    """

    from core.llm.circuit_sync import CircuitSyncWorker, RedisCircuitStateSync

    client = container.distributed.redis_client
    if client is None:
        return
    circuit_config = container.settings.orchestration.llm_circuit
    if not circuit_config.enabled:
        return
    worker = CircuitSyncWorker(
        breaker=container.model_router.circuit,
        sync=RedisCircuitStateSync(
            client,
            key=container.distributed.namespaced("llm:circuit:open"),
            instance_id=container.distributed.instance_id,
        ),
        interval_seconds=circuit_config.sync_interval_seconds,
    )
    container._circuit_sync_task = asyncio.create_task(worker.run())  # noqa: SLF001


async def shutdown_container(container: Container) -> None:
    # Stop auto-draining queued user messages immediately so turns finishing while
    # shutdown awaits job_wake/live_tasks cannot spawn fresh turns.
    if container.session_runtime is not None and hasattr(
        container.session_runtime, "begin_shutdown"
    ):
        container.session_runtime.begin_shutdown()
    # Stop scheduling new job-wake turns before canceling active queries so
    # their finally hooks cannot kick off fresh turns during shutdown.
    if container.job_wake is not None:
        if hasattr(container.job_wake, "aclose"):
            await container.job_wake.aclose()
        elif hasattr(container.job_wake, "shutdown"):
            container.job_wake.shutdown()
    # Gracefully cancel in-flight queries and subagents so their finally blocks
    # flush terminal status, then hard-reclaim any remaining DB running rows.
    active_entries = container.active_queries.snapshot()
    live_tasks: list[asyncio.Future[Any]] = []
    for entry in active_entries:
        container.active_queries.cancel(entry.chat_id, force=True, reason="process_restart")
        if entry.task is not None and asyncio.isfuture(entry.task) and not entry.task.done():
            live_tasks.append(entry.task)
    if hasattr(container.agent_manager, "active_tasks"):
        live_tasks.extend(container.agent_manager.active_tasks())
    for sub_rid in container.agent_manager.active_run_ids():
        with contextlib.suppress(Exception):
            await container.agent_manager.interrupt(run_id=sub_rid, reason="process_restart")
    if live_tasks:
        with contextlib.suppress(Exception):
            await asyncio.wait(live_tasks, timeout=2.5)
    if container.session_runtime is not None:
        with contextlib.suppress(Exception):
            await container.session_runtime.aclose()
    for attr in (
        "_circuit_sync_task",
        "_presence_task",
        "_email_retry_task",
        "_upload_sweep_task",
        "_storage_quota_task",
        "_account_data_task",
    ):
        task = getattr(container, attr, None)
        if task is not None:
            task.cancel()
    teardown_plugin_packs(container.plugin_pack_registry)
    await container.storage_quota.close()
    if container.dream_worker is not None:
        await container.dream_worker.stop()
    if container._email_retry_task is not None:
        with contextlib.suppress(asyncio.CancelledError):
            await container._email_retry_task  # type: ignore[misc]
    if container._account_data_task is not None:
        with contextlib.suppress(asyncio.CancelledError):
            await container._account_data_task
    # Leave the presence aggregate now rather than lingering for the TTL, so an
    # operator watching the admin page sees this instance go away immediately.
    with contextlib.suppress(Exception):
        await container.runtime_presence.retract()
    with contextlib.suppress(Exception):
        from core.messages.db_store import DbMessageStore
        from core.runtime.recovery import reclaim_interrupted_runs

        async def _shutdown_session_exists(sid: str) -> bool:
            return await container.sessions.find_by_id(sid) is not None

        claimed_shutdown = await container.agent_runs.claim_instance_interrupted(
            container.distributed.instance_id,
            reason="process_restart",
            reclaim_all=container.distributed.is_single_instance,
        )
        if claimed_shutdown:
            await reclaim_interrupted_runs(
                container.agent_runs,
                DbMessageStore(container.sessions),
                runs=claimed_shutdown,
                reason="process_restart",
                session_exists=_shutdown_session_exists,
            )
    if container.mcp_client is not None:
        with contextlib.suppress(Exception):
            await container.mcp_client.close_all()
    remote_owned_by_ext = container.bound_providers.is_owned_extension(
        "remote_compute", container.remote_compute
    )
    if container.remote_compute is not None and not remote_owned_by_ext:
        with contextlib.suppress(Exception):
            await container.remote_compute.close_all()
    hpc_owned_by_ext = container.bound_providers.is_owned_extension("hpc", container.hpc_client)
    if container.hpc_client is not None and not hpc_owned_by_ext:
        with contextlib.suppress(Exception):
            await container.hpc_client.close()
    if container.provider_extensions is not None:
        with contextlib.suppress(Exception):
            await container.provider_extensions.aclose()
    with contextlib.suppress(Exception):
        await container.llm_pool.aclose()
    if container.community_review_tasks:
        pending_reviews = list(container.community_review_tasks)
        for task in pending_reviews:
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.wait(pending_reviews, timeout=2.0)
    if container.email_send_tasks:
        pending_emails = list(container.email_send_tasks)
        for task in pending_emails:
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.wait(pending_emails, timeout=5.0)
    with contextlib.suppress(Exception):
        await container.usage_meter.drain()
    await container.fanout.stop()
    await container.distributed.close()
    await container.db.disconnect()
