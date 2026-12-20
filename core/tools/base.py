"""Tool abstractions."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from core.messages.parts import MessagePart
from core.tools.paths import WorkspaceScope

if TYPE_CHECKING:
    from core.providers.container import SandboxRuntime
    from core.providers.hpc import HpcClient
    from core.providers.image_gen import ImageGenClient
    from core.providers.image_raster import ImageRasterPort
    from core.providers.memory import MemoryPort
    from core.providers.remote_compute import RemoteComputeProvider
    from core.providers.web_search import WebSearchClient
    from core.providers.workspace import WorkspaceResolver

PermissionTier = Literal["non_deniable", "auto", "confirm", "always_confirm"]
ToolUiRole = Literal[
    "standard",
    "hidden",
    "side_channel",
    "ui_surface",
    "delegation",
    "meta_proxy",
]


@dataclass(frozen=True, slots=True)
class ToolMetadata:
    """Declarative execution and governance metadata for a Tool (SSOT).

    Five orthogonal properties:
    - ``read_only``: pure observation (does not mutate files, DB, or remote state).
    - ``concurrency_safe``: safe to execute concurrently with sibling calls in one turn.
    - ``permission_tier``: user-facing approval posture (independent of ``read_only``):
        * ``non_deniable`` — HITL control return (never denied or overridden).
        * ``auto`` — internal / safe actions that never pop up a confirmation dialog.
        * ``confirm`` — mutating / costly / external egress actions (ask in strict/balanced,
          auto in permissive).
        * ``always_confirm`` — explicit user-choice actions that always prompt.
    - ``timeout_seconds``: executor wall-clock guard (``None`` = tool manages its own timeout).
    - ``ui_role``: user-facing stream/trace presentation role:
        * ``standard`` — normal visible tool (streaming status + pending/result trace).
        * ``hidden`` — internal tool omitted from user chat (e.g. ``memory_remember``).
        * ``side_channel`` — updates dedicated side UI from ``item.completed`` (``todo_write``).
        * ``ui_surface`` — renders its own chat UI / form card (``ask_user``, ``smiles_draw``).
        * ``delegation`` — spawns sub-agent cards (``delegate``).
        * ``meta_proxy`` — deferred proxy whose target name lives inside args (``tool_call``).

    Unannotated tools default to fail-closed (non-readonly, serial execution,
    ``permission_tier='confirm'``, 120s timeout, ``ui_role='standard'``).
    """

    read_only: bool = False
    concurrency_safe: bool = False
    permission_tier: PermissionTier = "confirm"
    timeout_seconds: float | None = 120.0
    ui_role: ToolUiRole = "standard"


DEFAULT_TOOL_METADATA = ToolMetadata()

# Canonical keys inside ``ToolExecutionContext.ports`` / ``user_context["_ports"]``.
PORT_MEMORY = "memory"
PORT_SESSION_REPO = "session_repo"


def resolve_tool_metadata(
    tool: Any,
    parameters: dict[str, Any] | None = None,
) -> ToolMetadata:
    """Return effective ToolMetadata for *tool* (class or instance).

    When *parameters* is provided (a runtime call dict), consults ``metadata_for(parameters)``
    if defined; when *parameters* is ``None`` (static inspection), returns the baseline
    ``metadata`` attribute (fail-closed for dual-mode tools).
    """
    if tool is None:
        return DEFAULT_TOOL_METADATA
    if parameters is not None:
        resolver = getattr(tool, "metadata_for", None)
        if callable(resolver):
            resolved = resolver(parameters)
            if isinstance(resolved, ToolMetadata):
                return resolved
    meta = getattr(tool, "metadata", None)
    if isinstance(meta, ToolMetadata):
        return meta
    return DEFAULT_TOOL_METADATA


def tool_metadata(tool: Any) -> ToolMetadata:
    """Return a tool's baseline declared ToolMetadata, or fail-closed defaults."""
    meta = getattr(tool, "metadata", None)
    if isinstance(meta, ToolMetadata):
        return meta
    return DEFAULT_TOOL_METADATA


def tool_needs_permission(
    tool: Any,
    parameters: dict[str, Any] | None = None,
) -> bool:
    """Derive ``Tool.needs_permission`` from ``ToolMetadata.permission_tier``."""
    return resolve_tool_metadata(tool, parameters).permission_tier in {
        "confirm",
        "always_confirm",
    }


@dataclass
class ToolOutput:
    summary: str
    details: str
    details_format: str = "markdown"
    metrics: dict[str, Any] | None = None
    artifacts: list[str] | None = None
    is_error: bool = False
    extra_data: dict[str, Any] | None = None
    # When True, the orchestration loop stops the current turn after this tool and
    # returns control to the user (HITL clarification / interactive feedback). The
    # user's next message resumes the conversation with full history.
    await_input: bool = False
    # 非文本产出（目前只有图片）。为空时 ``details`` 即全部内容，所以
    # 既有工具与既有渲染路径完全不受影响。
    content_parts: list[MessagePart] = field(default_factory=list)


@dataclass
class ToolResult:
    tool_call_id: str
    content: str
    summary: str = ""
    details_format: str = "markdown"
    metrics: dict[str, Any] | None = None
    artifacts: list[str] | None = None
    is_error: bool = False
    extra_data: dict[str, Any] | None = None
    await_input: bool = False
    # ``content`` 是上 wire 的字符串，图片走这里：tool 角色消息在多数 provider 上
    # 只接受字符串，所以图片得由渲染层挪到相邻的 user 消息。
    content_parts: list[MessagePart] = field(default_factory=list)


@dataclass
class CancelSignal:
    """Mutable cancel flag shared across query loop and tool execution.

    A child signal created via :meth:`child` observes parent cancellation one-way
    without ever mutating the parent when the child times out or is interrupted.
    """

    _cancelled: bool = False
    _reason: str = ""
    parent: CancelSignal | None = None

    @property
    def cancelled(self) -> bool:
        return self._cancelled or (self.parent.cancelled if self.parent is not None else False)

    @property
    def reason(self) -> str:
        if self._reason:
            return self._reason
        if self.parent is not None and self.parent.cancelled:
            return self.parent.reason
        return ""

    def cancel(self, *, reason: str = "") -> None:
        self._cancelled = True
        if reason and not self._reason:
            self._reason = reason

    def child(self) -> CancelSignal:
        return CancelSignal(parent=self)


@dataclass
class CancelToken:
    signal: CancelSignal = field(default_factory=CancelSignal)

    @property
    def cancelled(self) -> bool:
        return self.signal.cancelled


@dataclass(frozen=True)
class ToolServices:
    """Application-lifetime services injected into tools at registration time."""

    sandbox: SandboxRuntime | None = None
    workspace_resolver: WorkspaceResolver | None = None
    web_search_client: WebSearchClient | None = None
    hpc_client: HpcClient | None = None
    hpc_job_index: Any | None = None
    remote_compute: RemoteComputeProvider | None = None
    resource_repository: Any | None = None
    resource_secrets: Any | None = None
    storage_quota: Any | None = None
    memory: MemoryPort | None = None
    shared_files: Any | None = None
    image_gen: ImageGenClient | None = None
    image_catalog: Any | None = None
    image_cache: Any | None = None
    image_raster: ImageRasterPort | None = None
    skill_catalog: Any | None = None
    user_skill_revisions: Any | None = None
    agent_runs: Any | None = None
    agent_manager: Any | None = None
    agent_repo: Any | None = None
    session_repo: Any | None = None
    plugin_credential_resolver: Any | None = None
    multimodal_config: Any | None = None

    @classmethod
    def from_ports(cls, ports: Mapping[str, Any] | None) -> ToolServices:
        p = ports or {}
        return cls(
            sandbox=p.get("sandbox") or p.get("container_runtime"),
            web_search_client=p.get("web_search_client") or p.get("web_search"),
            hpc_client=p.get("hpc_client"),
            hpc_job_index=p.get("hpc_job_index"),
            remote_compute=p.get("remote_compute"),
            resource_repository=p.get("resource_repository"),
            resource_secrets=p.get("resource_secrets"),
            storage_quota=p.get("storage_quota"),
            memory=p.get(PORT_MEMORY),
            shared_files=p.get("shared_files"),
            image_gen=p.get("image_gen"),
            image_catalog=p.get("image_catalog"),
            image_cache=p.get("image_cache"),
            image_raster=p.get("image_raster"),
            skill_catalog=p.get("skill_catalog"),
            user_skill_revisions=p.get("user_skill_revisions"),
            agent_runs=p.get("agent_runs"),
            agent_manager=p.get("agent_manager"),
            agent_repo=p.get("agent_repo"),
            session_repo=p.get(PORT_SESSION_REPO),
            plugin_credential_resolver=p.get("plugin_credential_resolver"),
            multimodal_config=p.get("multimodal_config"),
            workspace_resolver=p.get("workspace_resolver"),
        )


@dataclass(frozen=True)
class TurnIdentity:
    """Pure per-turn identity & metadata (no service capabilities)."""

    user_id: str
    username: str
    session_id: str
    root_session_id: str
    project_id: str | None = None
    run_id: str = ""
    parent_run_id: str | None = None
    subagent_run_id: str | None = None
    language: str = "zh-CN"
    connection_id: str | None = None
    agent_depth: int = 0
    job_wake_depth: int = 0
    review_source_session_id: str | None = None
    review_readonly: bool = False
    accepts_images: bool = True
    personal_model_selection: str | None = None
    instance_id: str = ""
    is_single_instance: bool = True
    run_stale_after_seconds: int | None = None
    sandbox_profile_id: str | None = None

    @classmethod
    def from_context(
        cls,
        *,
        user_id: str,
        username: str,
        session_id: str,
        connection_id: str | None = None,
        ports: Mapping[str, Any] | None = None,
    ) -> TurnIdentity:
        p = ports or {}
        try:
            depth = int(p.get("agent_depth") or 0)
        except (TypeError, ValueError):
            depth = 0
        try:
            wake_depth = int(p.get("job_wake_depth") or 0)
        except (TypeError, ValueError):
            wake_depth = 0
        raw_profile = p.get("sandbox_profile_id")
        profile_id = (
            str(raw_profile).strip()
            if isinstance(raw_profile, str) and raw_profile.strip()
            else None
        )
        raw_review_src = p.get("review_source_session_id")
        review_src = (
            str(raw_review_src).strip()
            if isinstance(raw_review_src, str) and raw_review_src.strip()
            else None
        )
        raw_sub_id = p.get("subagent_run_id")
        raw_parent_run = p.get("parent_run_id")
        raw_project = p.get("project_id")
        raw_stale = p.get("run_stale_after_seconds")
        return cls(
            user_id=user_id,
            username=username,
            session_id=session_id,
            root_session_id=str(p.get("root_session_id") or session_id),
            project_id=str(raw_project) if raw_project is not None else None,
            run_id=str(p.get("run_id") or ""),
            parent_run_id=str(raw_parent_run) if raw_parent_run else None,
            subagent_run_id=str(raw_sub_id) if raw_sub_id else None,
            language=str(p.get("language") or "zh-CN"),
            connection_id=connection_id
            or (str(p["connection_id"]) if p.get("connection_id") else None),
            agent_depth=depth,
            job_wake_depth=wake_depth,
            review_source_session_id=review_src,
            review_readonly=bool(p.get("review_readonly")),
            accepts_images=p.get("accepts_images", True) is not False,
            personal_model_selection=(
                str(p["personal_model_selection"]).strip()
                if isinstance(p.get("personal_model_selection"), str)
                and p["personal_model_selection"].strip()
                else None
            ),
            instance_id=str(p.get("instance_id") or ""),
            is_single_instance=bool(p.get("is_single_instance", True)),
            run_stale_after_seconds=int(raw_stale) if isinstance(raw_stale, int) else None,
            sandbox_profile_id=profile_id,
        )


@dataclass(frozen=True)
class TurnCatalogSnapshot:
    """Per-turn preloaded skill, plugin pack, and parent tool overlays."""

    user_skill_summaries: Any | None = None
    active_skill_summaries: Any | None = None
    skill_visibility_scope: Any | None = None
    skill_disabled_keys: Any | None = None
    plugin_skill_summaries: Any | None = None
    plugin_skill_roots: Any | None = None
    plugin_pack_ids: Any | None = None
    plugin_pack_digests: Any | None = None
    parent_tools: Any | None = None
    parent_mcp_bindings: Any | None = None
    parent_deferred_group_names: Any | None = None
    parent_deferred_group_descriptions: Any | None = None
    parent_can_read_workspace: bool = True

    @classmethod
    def from_ports(cls, ports: Mapping[str, Any] | None) -> TurnCatalogSnapshot:
        p = ports or {}
        return cls(
            user_skill_summaries=p.get("user_skill_summaries"),
            active_skill_summaries=p.get("active_skill_summaries"),
            skill_visibility_scope=p.get("skill_visibility_scope"),
            skill_disabled_keys=p.get("skill_disabled_keys"),
            plugin_skill_summaries=p.get("plugin_skill_summaries"),
            plugin_skill_roots=p.get("plugin_skill_roots"),
            plugin_pack_ids=p.get("plugin_pack_ids"),
            plugin_pack_digests=p.get("plugin_pack_digests"),
            parent_tools=p.get("parent_tools"),
            parent_mcp_bindings=p.get("parent_mcp_bindings"),
            parent_deferred_group_names=p.get("parent_deferred_group_names"),
            parent_deferred_group_descriptions=p.get("parent_deferred_group_descriptions"),
            parent_can_read_workspace=bool(p.get("parent_can_read_workspace", True)),
        )


@dataclass(frozen=True)
class TurnCapabilities:
    """Per-turn / session-scoped hooks, governance evaluators, and overlays."""

    policy_evaluator: Any | None = None
    parent_policy_evaluator: Any | None = None
    parent_approval_policy: Any | None = None
    deferred_pool: Any | None = None
    subagent_tracker: Any | None = None
    on_agent_message: Any | None = None
    skill_requirement_activator: Any | None = None
    hpc_job_watch: Any | None = None
    hpc_job_is_watching: Any | None = None
    remote_ssh_job_watch: Any | None = None
    record_personal_job: Any | None = None
    workspace_writes: Any | None = None
    spill_readers: Any | None = None
    has_spill_readers_flag: bool = False
    assistant_access: Any | None = None
    assistant_dispatch: Any | None = None
    dream_repo: Any | None = None
    message_store: Any | None = None
    active_tool_lookup: Any | None = None
    project_member: Any | None = None
    memory_access: str | None = None
    orchestration_config: Any | None = None
    catalog: TurnCatalogSnapshot = field(default_factory=TurnCatalogSnapshot)

    @classmethod
    def from_ports(cls, ports: Mapping[str, Any] | None) -> TurnCapabilities:
        p = ports or {}
        return cls(
            policy_evaluator=p.get("policy_evaluator"),
            parent_policy_evaluator=p.get("parent_policy_evaluator"),
            parent_approval_policy=p.get("parent_approval_policy"),
            deferred_pool=p.get("deferred_tool_pool") or p.get("deferred_pool"),
            subagent_tracker=p.get("subagent_tracker"),
            on_agent_message=p.get("on_agent_message"),
            skill_requirement_activator=p.get("skill_requirement_activator"),
            hpc_job_watch=p.get("hpc_job_watch"),
            hpc_job_is_watching=p.get("hpc_job_is_watching"),
            remote_ssh_job_watch=p.get("remote_ssh_job_watch"),
            record_personal_job=p.get("record_personal_job"),
            workspace_writes=p.get("workspace_writes"),
            spill_readers=p.get("spill_readers"),
            has_spill_readers_flag="spill_readers" in p,
            assistant_access=p.get("assistant_projects") or p.get("assistant_access"),
            assistant_dispatch=p.get("assistant_dispatch"),
            dream_repo=p.get("assistant_dream") or p.get("dream_repo"),
            message_store=p.get("message_store"),
            active_tool_lookup=p.get("_active_tool_lookup"),
            project_member=p.get("project_member"),
            memory_access=(str(p["memory_access"]) if p.get("memory_access") else None),
            orchestration_config=p.get("turn_orchestration_config"),
            catalog=TurnCatalogSnapshot.from_ports(p),
        )


# Canonical built-in capability tokens derived strictly from verified services/switches.
BUILTIN_CAPABILITY_NAMES: frozenset[str] = frozenset(
    {
        "permissions",
        "workspace",
        "sandbox",
        "web_search",
        "hpc",
        "job_scheduler",
        "remote_compute",
        "memory",
        "delegation",
        "shared_files",
        "image_gen",
        "skills",
        "sessions",
    }
)

# Reserved platform provider/capability port keys that must NEVER pass through
# ``extract_extensions`` or untrusted ``extra_ports`` as custom extensions.
RESERVED_PROVIDER_PORT_KEYS: frozenset[str] = frozenset(
    {
        "web_search",
        "web_search_client",
        "hpc",
        "hpc_client",
        "container_runtime",
        "sandbox",
        "remote_compute",
        PORT_MEMORY,
        "workspace_resolver",
        "image_gen",
        "image_gen_client",
        "db",
        "llm",
        "mcp",
        "email",
        "sms",
        *BUILTIN_CAPABILITY_NAMES,
    }
)

# Canonical registry of mapped keys (unknown keys flow cleanly into ``extensions``).
KNOWN_PORT_KEYS: frozenset[str] = frozenset(
    {
        *RESERVED_PROVIDER_PORT_KEYS,
        PORT_MEMORY,
        PORT_SESSION_REPO,
        "workspace_resolver",
        "hpc_client",
        "hpc_job_index",
        "remote_compute",
        "resource_repository",
        "resource_secrets",
        "storage_quota",
        "shared_files",
        "image_gen",
        "image_catalog",
        "image_cache",
        "image_raster",
        "skill_catalog",
        "user_skill_revisions",
        "agent_runs",
        "agent_manager",
        "agent_repo",
        "plugin_credential_resolver",
        "multimodal_config",
        "run_id",
        "parent_run_id",
        "subagent_run_id",
        "root_session_id",
        "project_id",
        "language",
        "connection_id",
        "agent_depth",
        "job_wake_depth",
        "review_source_session_id",
        "review_readonly",
        "accepts_images",
        "personal_model_selection",
        "instance_id",
        "is_single_instance",
        "run_stale_after_seconds",
        "sandbox_profile_id",
        "workspace_scope",
        "_storage_root",
        "policy_evaluator",
        "parent_policy_evaluator",
        "parent_approval_policy",
        "deferred_pool",
        "deferred_tool_pool",
        "subagent_tracker",
        "on_agent_message",
        "skill_requirement_activator",
        "hpc_job_watch",
        "hpc_job_is_watching",
        "remote_ssh_job_watch",
        "record_personal_job",
        "workspace_writes",
        "spill_readers",
        "assistant_access",
        "assistant_projects",
        "assistant_dispatch",
        "dream_repo",
        "assistant_dream",
        "message_store",
        "_active_tool_lookup",
        "project_member",
        "memory_access",
        "cancel_signal",
        "user_skill_summaries",
        "active_skill_summaries",
        "skill_visibility_scope",
        "skill_disabled_keys",
        "plugin_skill_summaries",
        "plugin_skill_roots",
        "plugin_pack_ids",
        "plugin_pack_digests",
        "parent_tools",
        "parent_mcp_bindings",
        "parent_deferred_group_names",
        "parent_deferred_group_descriptions",
        "parent_can_read_workspace",
    }
)


def extract_extensions(ports: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return non-core extension entries (third-party plugins & v1.5+ collab hooks)."""
    if not ports:
        return {}
    return {k: v for k, v in ports.items() if k not in KNOWN_PORT_KEYS}


def _provider_protocols() -> dict[str, type[Any]]:
    # Lazy import leaf Protocol modules to avoid circular import via core.providers.extensions.
    from core.providers.container import SandboxRuntime
    from core.providers.hpc import HpcClient
    from core.providers.image_gen import ImageGenClient
    from core.providers.memory import MemoryPort
    from core.providers.remote_compute import RemoteComputeProvider
    from core.providers.web_search import WebSearchClient
    from core.providers.workspace import WorkspaceResolver

    return {
        "sandbox": SandboxRuntime,
        "workspace_resolver": WorkspaceResolver,
        "web_search": WebSearchClient,
        "hpc": HpcClient,
        "remote_compute": RemoteComputeProvider,
        "memory": MemoryPort,
        "image_gen": ImageGenClient,
    }


def _is_valid_provider(candidate: Any, protocol: type[Any]) -> bool:
    return candidate is not None and isinstance(candidate, protocol)


def derive_available_capabilities(
    *,
    services: ToolServices | None = None,
    ports: Mapping[str, Any] | None = None,
    storage_root: str = "",
    hpc_enabled: bool | None = None,
    remote_compute_enabled: bool | None = None,
    allow_exec_tools: bool | None = None,
    image_gen_enabled: bool | None = None,
) -> frozenset[str]:
    """Derive verifiable assembly-time capability tokens from verified services and switches.

    Built-in capabilities are NEVER synthesized from unvalidated ``ports`` entries or
    rejected ``atlas.providers`` extensions:
    - When ``services`` is supplied, built-in capabilities are checked exclusively
      against ``services`` (Protocol-validated) and explicit host switches.
    - When ``services`` is omitted (e.g. standalone unit tests passing ``ports``),
      candidates in ``ports`` still undergo runtime-checkable Protocol validation.
    - Reserved built-in capability and provider slot names are never admitted via
      ``extract_extensions``.
    """
    protocols = _provider_protocols()
    p = ports or {}
    from_services_only = services is not None
    svc = services if services is not None else ToolServices.from_ports(p)

    caps: set[str] = {"permissions"}

    workspace_cand = (
        svc.workspace_resolver
        if from_services_only
        else (svc.workspace_resolver or p.get("workspace_resolver"))
    )
    if _is_valid_provider(workspace_cand, protocols["workspace_resolver"]) or storage_root:
        caps.add("workspace")

    sandbox_cand = (
        svc.sandbox
        if from_services_only
        else (svc.sandbox or p.get("container_runtime") or p.get("sandbox"))
    )
    if allow_exec_tools is not False and _is_valid_provider(sandbox_cand, protocols["sandbox"]):
        caps.add("sandbox")

    web_search_cand = (
        svc.web_search_client
        if from_services_only
        else (svc.web_search_client or p.get("web_search") or p.get("web_search_client"))
    )
    if _is_valid_provider(web_search_cand, protocols["web_search"]):
        caps.add("web_search")

    hpc_cand = (
        svc.hpc_client
        if from_services_only
        else (svc.hpc_client or p.get("hpc_client") or p.get("hpc"))
    )
    if hpc_enabled is not False and _is_valid_provider(hpc_cand, protocols["hpc"]):
        caps.add("hpc")
        caps.add("job_scheduler")

    remote_cand = (
        svc.remote_compute
        if from_services_only
        else (svc.remote_compute or p.get("remote_compute"))
    )
    if remote_compute_enabled is not False and _is_valid_provider(
        remote_cand, protocols["remote_compute"]
    ):
        caps.add("remote_compute")

    memory_cand = svc.memory if from_services_only else (svc.memory or p.get(PORT_MEMORY))
    if _is_valid_provider(memory_cand, protocols["memory"]):
        caps.add("memory")

    delegation_cand = (
        svc.agent_manager if from_services_only else (svc.agent_manager or p.get("agent_manager"))
    )
    if delegation_cand is not None:
        caps.add("delegation")

    shared_cand = (
        svc.shared_files if from_services_only else (svc.shared_files or p.get("shared_files"))
    )
    if shared_cand is not None:
        caps.add("shared_files")

    image_cand = (
        svc.image_gen
        if from_services_only
        else (svc.image_gen or p.get("image_gen") or p.get("image_gen_client"))
    )
    if image_gen_enabled is not False and _is_valid_provider(image_cand, protocols["image_gen"]):
        caps.add("image_gen")

    skill_cand = (
        svc.skill_catalog if from_services_only else (svc.skill_catalog or p.get("skill_catalog"))
    )
    if skill_cand is not None or storage_root:
        caps.add("skills")

    session_cand = (
        svc.session_repo if from_services_only else (svc.session_repo or p.get(PORT_SESSION_REPO))
    )
    if session_cand is not None:
        caps.add("sessions")

    for ext_name, ext_val in extract_extensions(p).items():
        if ext_val is not None and ext_name not in RESERVED_PROVIDER_PORT_KEYS:
            caps.add(str(ext_name))
    return frozenset(caps)


class InvalidToolRequiresError(ValueError):
    """Raised when a Tool declares a malformed ``requires`` capability contract."""


def parse_tool_requires(tool: Any) -> frozenset[str]:
    """Parse and validate ``tool.requires`` fail-closed.

    Contract:
    - Missing attribute or ``None`` → ``frozenset()`` (legacy tools without dependencies).
    - Valid empty collection (``frozenset()``, ``set()``, ``()``, ``[]``) → ``frozenset()``.
    - Valid non-empty ``Collection`` (recommended ``frozenset[str]``) of non-blank,
      whitespace-free strings → ``frozenset[str]``.
    - Bare ``str``, ``bytes``/``bytearray``/``memoryview``, ``Mapping``, non-collection,
      non-string item, or blank/whitespace capability name → raises
      ``InvalidToolRequiresError``.
    """
    raw = getattr(tool, "requires", None)
    if raw is None:
        return frozenset()
    if isinstance(raw, (str, bytes, bytearray, memoryview, Mapping)) or not isinstance(
        raw, Collection
    ):
        raise InvalidToolRequiresError(
            f"tool {getattr(tool, 'name', '<unnamed>')!r} has invalid requires type "
            f"{type(raw).__name__}; expected a collection of non-empty capability names "
            "(recommended: frozenset[str])"
        )
    parsed: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise InvalidToolRequiresError(
                f"tool {getattr(tool, 'name', '<unnamed>')!r} has non-string entry "
                f"{type(item).__name__} in requires"
            )
        if not item or any(ch.isspace() for ch in item):
            raise InvalidToolRequiresError(
                f"tool {getattr(tool, 'name', '<unnamed>')!r} has blank or whitespace "
                f"capability name {item!r} in requires"
            )
        parsed.add(item)
    return frozenset(parsed)


@dataclass(frozen=True)
class ToolExecutionContext:
    user_id: str
    username: str
    session_id: str
    storage_root: str
    workspace_scope: WorkspaceScope
    connection_id: str | None
    container_name: str | None
    registry: Any
    ports: dict[str, Any] = field(default_factory=dict)
    cancel: CancelToken = field(default_factory=CancelToken)
    origin_message_id: str = ""
    origin_generation: int = 0
    identity: TurnIdentity | None = None
    capabilities: TurnCapabilities | None = None
    services: ToolServices | None = None
    extensions: dict[str, Any] = field(default_factory=dict)

    @property
    def turn_identity(self) -> TurnIdentity:
        if self.identity is not None:
            return self.identity
        return TurnIdentity.from_context(
            user_id=self.user_id,
            username=self.username,
            session_id=self.session_id,
            connection_id=self.connection_id,
            ports=self.ports,
        )

    @property
    def turn_capabilities(self) -> TurnCapabilities:
        if self.capabilities is not None:
            return self.capabilities
        return TurnCapabilities.from_ports(self.ports)

    @property
    def tool_services(self) -> ToolServices:
        if self.services is not None:
            return self.services
        return ToolServices.from_ports(self.ports)

    def update_catalog_snapshot(
        self,
        *,
        user_skill_summaries: Any = ...,
        skill_visibility_scope: Any = ...,
    ) -> None:
        """Refresh mutable same-turn skill catalog entries (used after ``skill_publish``)."""
        if user_skill_summaries is not ...:
            self.ports["user_skill_summaries"] = user_skill_summaries
        if skill_visibility_scope is not ...:
            self.ports["skill_visibility_scope"] = skill_visibility_scope
        if self.capabilities is not None:
            from dataclasses import replace

            new_cat = replace(
                self.capabilities.catalog,
                user_skill_summaries=(
                    user_skill_summaries
                    if user_skill_summaries is not ...
                    else self.capabilities.catalog.user_skill_summaries
                ),
                skill_visibility_scope=(
                    skill_visibility_scope
                    if skill_visibility_scope is not ...
                    else self.capabilities.catalog.skill_visibility_scope
                ),
            )
            object.__setattr__(self, "capabilities", replace(self.capabilities, catalog=new_cat))


@runtime_checkable
class Tool(Protocol):
    name: str
    description: str

    def get_schema(self) -> dict[str, Any]: ...

    async def needs_permission(self, parameters: dict[str, Any]) -> bool: ...

    def call(
        self,
        parameters: dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> AsyncIterator[ToolOutput]: ...
