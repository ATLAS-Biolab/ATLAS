"""QuerySession facade — orchestration entry point."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from core.config.models import OrchestrationConfig
from core.image_gen.catalog import ImageCatalog
from core.llm.catalog import ModelCatalog
from core.llm.router import ModelRouter
from core.media.attachments import WorkspaceAttachment, format_attachments_block
from core.media.normalize import VisionImageCache
from core.memory.models import MEMORY_REVISION_KEY, MEMORY_TOOL_NAME, PersonalMemoryError
from core.messages.compression import (
    ContextOverBudgetError,
    estimate_context_tokens,
)
from core.messages.context import MessageContext
from core.messages.models import (
    JOB_CALLBACK_SOURCE,
    PERSONAL_MEMORY_META,
    PLUGIN_CONTEXT_META,
    TODO_RESTORE_META,
    DisplayMessage,
    MessageType,
    UnifiedMessage,
    is_background_tool_trace,
    is_model_only_metadata,
    turn_generation,
    without_superseded,
)
from core.messages.ownership import (
    ExecutionOwnership,
    ExecutionOwnershipLostError,
    OwnershipVerifier,
    SessionFencedMessageStore,
)
from core.messages.run_errors import persist_run_error
from core.messages.store import MessageStore
from core.orchestration.clock import resolve_wall_clock
from core.orchestration.compactor import CompactionResult, OverflowRecovery, SessionCompactor
from core.orchestration.context_assembler import ContextAssembler
from core.orchestration.iteration_loop import IterationLoop
from core.orchestration.llm_caller import LlmCaller
from core.orchestration.model_selection import TurnModelSelector
from core.orchestration.permission_hook import PermissionHook
from core.orchestration.personal_memory import known_memory_revision, render_memory_snapshot
from core.orchestration.prompts import (
    DEFAULT_LANGUAGE,
    CompiledPrompt,
    PromptCatalogs,
    PromptSpec,
    compile_system_prompt,
    derive_capabilities,
    session_context_directive,
    wrap_system_reminder,
)
from core.orchestration.query_context import QueryContext
from core.orchestration.response_parser import ResponseParser
from core.orchestration.subagent_reconcile import reconcile_unsettled_subagents
from core.orchestration.tool_executor import SkillUsageHook, ToolExecutor
from core.orchestration.tool_policy import ToolPolicy
from core.orchestration.tool_schema import tools_to_llm_schema
from core.orchestration.truncation_repair import TruncationRepair
from core.orchestration.turn_state import (
    ActiveTurnScope,
    MountedResourceTools,
    PreparedTurnTools,
    SessionPromptPinState,
    SessionToolMountState,
    TurnToolAssembler,
    policy_allows_dynamic_mcp,
)
from core.orchestration.vision_analyzer import VisionAnalyzer
from core.providers.image_gen import ImageGenClient
from core.providers.image_raster import ImageRasterPort
from core.providers.llm import LlmClient
from core.providers.llm_clients.pool import LlmClientPool
from core.providers.memory import MemoryPort, ReadOnlyMemoryPort
from core.resources.mcp_discovery import McpToolInvoker
from core.resources.models import ResolvedToolBinding
from core.session.ids import is_user_facing_chat_session_id
from core.skills.catalog import SkillCatalogRender
from core.skills.session_tracker import (
    SKILL_RESTORE_META,
    SkillSessionTracker,
    format_invoked_skills_restore,
    reconstruct_invoked,
)
from core.todos import TodoService, format_todo_restore
from core.tools.base import (
    PORT_MEMORY,
    CancelSignal,
    InvalidToolRequiresError,
    Tool,
    parse_tool_requires,
)
from core.tools.builtin.deferred_tools import DEFERRED_POOL_PORT
from core.tools.builtin.memory_tools import MemoryRememberTool
from core.tools.deferred_pool import DeferredToolPool
from core.tools.paths import (
    conversation_scope,
    session_scope,
    user_scope,
)
from core.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from core.agents.models import AgentExecutionSpec
    from core.llm.router import ResolvedModel
    from core.orchestration.composer_injector import ComposerInjectionResult
    from core.usage import UsageMeterService


_INPUT_ORIGINS = frozenset({"composer", "ui"})
_PLUGIN_CONTEXT_HASH_KEY = "plugin_context_sha256"
_SKILLS_CATALOG_HASH_KEY = "skills_catalog_sha256"
# Iterations to wait before retrying auto-summarize after a failure (session circuit
# still caps total consecutive failures at compaction.max_consecutive_failures).
_SUMMARIZE_FAILURE_COOLDOWN_ITERS = 3


def _catalog_text_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _known_catalog_hashes(
    active_messages: list[UnifiedMessage],
    *,
    pinned_plugins: str,
    pinned_skills: str,
) -> tuple[str, str]:
    """Return ``(plugin_hash, skills_hash)`` currently visible to the model in active history."""
    known_plugin: str | None = None
    known_skills: str | None = None
    for message in reversed(active_messages):
        if not message.metadata.get(PLUGIN_CONTEXT_META):
            continue
        if known_plugin is None:
            digest = message.metadata.get(_PLUGIN_CONTEXT_HASH_KEY)
            known_plugin = digest if isinstance(digest, str) and digest else ""
        if known_skills is None:
            s_digest = message.metadata.get(_SKILLS_CATALOG_HASH_KEY)
            if isinstance(s_digest, str) and s_digest:
                known_skills = s_digest
        if known_plugin is not None and known_skills is not None:
            break
    return (
        known_plugin if known_plugin is not None else _catalog_text_hash(pinned_plugins),
        known_skills if known_skills is not None else _catalog_text_hash(pinned_skills),
    )


def _normalize_input_origin(value: str | None) -> str:
    if value in _INPUT_ORIGINS:
        return value
    return ""


class QuerySession:
    def __init__(
        self,
        *,
        llm: LlmClient,
        model: str,
        tool_registry: ToolRegistry,
        store: MessageStore,
        context: MessageContext,
        system_prompt: str = "",
        prompt_spec: PromptSpec | None = None,
        explicit_skills_catalog: str = "",
        config: OrchestrationConfig,
        storage_root: str = "/tmp/atlas",
        permission_hook: PermissionHook | None = None,
        llm_pool: LlmClientPool | None = None,
        model_router: ModelRouter | None = None,
        model_catalog: ModelCatalog | None = None,
        compactor: SessionCompactor | None = None,
        usage_meter: UsageMeterService | None = None,
        memory: MemoryPort | None = None,
        image_cache: VisionImageCache | None = None,
        image_catalog: ImageCatalog | None = None,
        image_gen_client: ImageGenClient | None = None,
        image_raster: ImageRasterPort | None = None,
        skill_usage_hook: SkillUsageHook | None = None,
        skill_tracker: SkillSessionTracker | None = None,
        must_get_skills: bool = False,
        skills_catalog_hook: Callable[[str], SkillCatalogRender] | None = None,
        worker_catalog_hook: Callable[[str], Awaitable[str]] | None = None,
        mcp_invoker: McpToolInvoker | None = None,
        ports: dict[str, Any] | None = None,
        execution_spec: AgentExecutionSpec | None = None,
        memory_access_provider: Callable[[], str | None] | None = None,
        memory_candidate_tools: Sequence[Tool] = (),
    ) -> None:
        self._llm = llm
        # Session-lifetime ports (e.g. the assistant reader); per-turn ports win.
        self._ports = dict(ports or {})
        self._mcp_invoker = mcp_invoker
        # Cross-turn session state: sticky resource mounts & KV-cache prompt pins.
        self._mounts = SessionToolMountState()
        self._prompt_pins = SessionPromptPinState()
        # Per-turn execution handle (set during IterationLoop, always cleared in finally).
        self._active_turn: ActiveTurnScope | None = None
        self._model = model
        if execution_spec is not None:
            scoped = ToolRegistry()
            for tool in execution_spec.tools:
                scoped.register(tool)
            self._registry = scoped
            self._ports.setdefault("policy_evaluator", execution_spec.policy)
            prompt_spec = execution_spec.prompt_spec or prompt_spec
            explicit_skills_catalog = (
                execution_spec.explicit_skills_catalog or explicit_skills_catalog
            )
            must_get_skills = execution_spec.must_get_skills
            system_prompt = execution_spec.system_prompt or system_prompt
            if execution_spec.max_iterations is not None:
                config = replace(config, max_iterations=execution_spec.max_iterations)
        else:
            self._registry = tool_registry
            if tool_registry.get("expand_tool_result") is None:
                from core.tools.builtin.message_tools import ExpandToolResultTool

                tool_registry.register(
                    ExpandToolResultTool(
                        max_chars=config.compression.expand_max_chars,
                        max_tokens=config.compression.expand_max_tokens,
                    )
                )
        self._execution_spec: AgentExecutionSpec | None = execution_spec
        self._memory_access_provider = memory_access_provider
        self._memory_candidate_tools: tuple[Tool, ...] = tuple(memory_candidate_tools)
        self._raw_store = store
        self._turn_ownership: dict[str, tuple[ExecutionOwnership, OwnershipVerifier | None]] = {}
        self._store: MessageStore = SessionFencedMessageStore(store, self._turn_ownership)
        self._context = context
        self._prompt_spec = (
            prompt_spec if prompt_spec is not None else PromptSpec.dedicated(system_prompt)
        )
        self._explicit_skills_catalog = explicit_skills_catalog.strip()
        self._config = config
        self._storage_root = storage_root
        self._permission_hook = permission_hook
        self._memory = memory
        self._image_cache = image_cache or VisionImageCache(config.multimodal.image_cache_max_bytes)
        self._image_catalog = image_catalog
        self._image_gen_client = image_gen_client
        self._image_raster = image_raster
        self._must_get_skills = must_get_skills
        self._system_prompt = (
            execution_spec.system_prompt
            if (
                execution_spec is not None
                and execution_spec.system_prompt
                and self._prompt_spec.surface not in {"main", "assistant"}
            )
            else (system_prompt if prompt_spec is None else self._render_static_baseline())
        )
        if llm_pool is None or model_router is None or model_catalog is None:
            from core.llm.bootstrap import build_llm_stack

            llm_pool, model_router, model_catalog = build_llm_stack(
                fallback=llm,
                default_model=model,
            )
        self._llm_pool = llm_pool
        self._model_router = model_router
        self._model_catalog = model_catalog
        self._model_selector = TurnModelSelector(
            llm_pool=llm_pool,
            model_router=model_router,
            model_catalog=model_catalog,
            usage_meter=usage_meter,
        )
        self._usage_meter = usage_meter
        self._compactor = compactor or SessionCompactor(
            store=self._store,
            context=context,
            compaction=config.compaction,
            compression=config.compression,
            llm_pool=self._llm_pool,
            model_router=self._model_router,
            model_catalog=self._model_catalog,
            storage_root=self._storage_root,
            multimodal=config.multimodal,
            image_cache=self._image_cache,
            max_request_image_bytes=config.multimodal.max_request_image_bytes,
            llm_retry=config.llm_retry,
            llm_fallback=config.llm_fallback,
            usage_meter=usage_meter,
        )
        self._skill_usage_hook = skill_usage_hook
        self._skill_tracker = skill_tracker or SkillSessionTracker()
        self._skills_catalog_hook = skills_catalog_hook
        self._worker_catalog_hook = worker_catalog_hook
        self._context_hydrated: set[str] = set()
        self._force_reload_context: set[str] = set()
        # Expose direct dict views backed by SessionPromptPinState / SessionToolMountState.
        self._last_prompt_meta = self._prompt_pins.last_prompt_meta
        self._pinned_composer_system = self._prompt_pins.composer_system
        self._latest_composer_system = self._prompt_pins.latest_composer_system
        self._pinned_skills_catalog = self._prompt_pins.skills_catalog
        self._latest_skills_catalog = self._prompt_pins.latest_skills_catalog
        self._sticky_tool_bindings = self._mounts.sticky_bindings
        self._sticky_suppressed = self._mounts.suppressed

    @property
    def _session_model_selection(self) -> str | None:
        return self._model_selector.session_override

    @_session_model_selection.setter
    def _session_model_selection(self, value: str | None) -> None:
        self._model_selector.set_session_override(value)

    @property
    def _query_model_override(self) -> str | None:
        return self._model_selector.query_override

    @_query_model_override.setter
    def _query_model_override(self, value: str | None) -> None:
        self._model_selector.set_query_override(value)

    @property
    def _last_resolved_model(self):
        return self._model_selector.last_resolved_model

    @_last_resolved_model.setter
    def _last_resolved_model(self, value) -> None:
        self._model_selector.last_resolved_model = value

    @property
    def last_resolved_model(self):
        return self._model_selector.last_resolved_model

    @property
    def compactor(self) -> SessionCompactor:
        return self._compactor

    @property
    def effective_model_selection(self) -> str | None:
        return self._model_selector.effective_selection

    def _render_static_baseline(self) -> str:
        """Render the static baseline prompt for preview/routing before turn execution."""
        if self._prompt_spec.surface == "dedicated":
            return self._prompt_spec.raw_prompt
        from core.tools.paths import member_scope

        is_main = self._prompt_spec.surface == "main"
        is_user_surface = self._prompt_spec.surface in {"main", "assistant"}
        static_mem = (
            self._execution_spec.memory_access if self._execution_spec is not None else None
        )
        caps = derive_capabilities(
            self._registry.list(),
            surface=self._prompt_spec.surface,
            workspace_scope=member_scope("_preview", "_preview") if is_main else None,
            is_user_chat=is_user_surface,
            user_id="_preview" if is_user_surface else "",
            memory_port=(self._memory if static_mem != "none" else None),
            memory_access=static_mem,
            image_gen_client=self._image_gen_client,
            image_catalog=self._image_catalog,
            must_get_skills=self._must_get_skills,
            accepts_images=False,
        )
        return compile_system_prompt(self._prompt_spec, caps).render()

    def configure_execution(
        self,
        *,
        prompt_spec: PromptSpec | None = None,
        explicit_skills_catalog: str = "",
        must_get_skills: bool | None = None,
        max_iterations: int | None = None,
        has_explicit_iter_budget: bool = False,
        baseline_system_prompt: str | None = None,
        tools: Sequence[Tool] | None = None,
        policy: Any | None = None,
        execution_spec: AgentExecutionSpec | None = None,
    ) -> None:
        """Public configuration hook used by AgentRuntimeAssembler / SubagentRunner."""
        if execution_spec is not None:
            self._execution_spec = execution_spec
        if tools is not None:
            scoped = ToolRegistry()
            for tool in tools:
                scoped.register(tool)
            self._registry = scoped
        if policy is not None:
            self._ports["policy_evaluator"] = policy
        if prompt_spec is not None:
            self._prompt_spec = prompt_spec
        self._explicit_skills_catalog = explicit_skills_catalog.strip()
        if must_get_skills is not None:
            self._must_get_skills = bool(must_get_skills)
        if max_iterations is not None:
            from dataclasses import replace

            cur = int(self._config.max_iterations)
            target = int(max_iterations)
            if has_explicit_iter_budget or cur <= 0:
                effective = target
            elif target <= 0:
                effective = cur
            else:
                effective = min(cur, target)
            self._config = replace(self._config, max_iterations=effective)
        if baseline_system_prompt is not None:
            # Prefer the assembler's capability-accurate baseline (derived from
            # pruned exec_spec.tools + real workspace_scope) over compiling
            # against the raw unfiltered session registry.
            self._system_prompt = baseline_system_prompt
        else:
            self._system_prompt = self._render_static_baseline()

    def apply_orchestration_config(self, config: OrchestrationConfig) -> None:
        """Hot-apply admin/platform orchestration overrides onto this live session."""
        effective_config = config
        if self._execution_spec is not None:
            from dataclasses import replace

            spec_limit = getattr(self._execution_spec.profile.limits, "max_iterations", None)
            if isinstance(spec_limit, int) and spec_limit > 0:
                cur = int(effective_config.max_iterations)
                tightened = spec_limit if cur <= 0 else min(cur, spec_limit)
                if tightened != cur:
                    effective_config = replace(effective_config, max_iterations=tightened)
        self._config = effective_config
        config = effective_config
        failures = self._compactor.export_failures()
        self._compactor = SessionCompactor(
            store=self._store,
            context=self._context,
            compaction=config.compaction,
            compression=config.compression,
            llm_pool=self._llm_pool,
            model_router=self._model_router,
            model_catalog=self._model_catalog,
            storage_root=self._storage_root,
            multimodal=config.multimodal,
            image_cache=self._image_cache,
            max_request_image_bytes=config.multimodal.max_request_image_bytes,
            llm_retry=config.llm_retry,
            llm_fallback=config.llm_fallback,
            usage_meter=self._usage_meter,
        )
        self._compactor.import_failures(failures)

    async def process_query(
        self,
        *,
        session_id: str,
        user_input: str,
        tools: list[Tool] | None = None,
        language: str | None = None,
        user_context: dict | None = None,
        attachments: list[WorkspaceAttachment] | None = None,
        cancel_signal: CancelSignal | None = None,
        stream_callback: Callable[[str, bool], Awaitable[None]] | None = None,
        reasoning_callback: Callable[[str, bool], Awaitable[None]] | None = None,
        round_started_callback: Callable[[str], Awaitable[None]] | None = None,
        status_callback: Callable[..., Awaitable[None]] | None = None,
        route_callback: Callable[..., Awaitable[None]] | None = None,
        user_message_callback: Callable[[UnifiedMessage], Awaitable[None]] | None = None,
        composer_context: ComposerInjectionResult | None = None,
        resolved_model: ResolvedModel | None = None,
        display_user_input: str | None = None,
        username: str = "",
        project_id: str | None = None,
        persist_user_message: bool = True,
        preset_user_message_id: str | None = None,
        replace_metadata: dict | None = None,
        input_origin: str | None = None,
        committed_user_message: UnifiedMessage | None = None,
        prepared_tools: PreparedTurnTools | tuple[ToolRegistry, DeferredToolPool] | None = None,
        execution_ownership: ExecutionOwnership | None = None,
        ownership_verifier: OwnershipVerifier | None = None,
    ) -> AsyncIterator[DisplayMessage]:
        # Capture and clear the one-shot query model override in an outer try/finally
        # so pre-loop errors (ModelAccessError, compaction failures, early cancel) can
        # never leak a turn-local override into the next turn.
        turn_model_override = self._query_model_override
        if execution_ownership is not None:
            self._turn_ownership[session_id] = (execution_ownership, ownership_verifier)
        try:
            async for item in self._run_turn(
                session_id=session_id,
                user_input=user_input,
                tools=tools,
                language=language,
                user_context=user_context,
                attachments=attachments,
                cancel_signal=cancel_signal,
                stream_callback=stream_callback,
                reasoning_callback=reasoning_callback,
                round_started_callback=round_started_callback,
                status_callback=status_callback,
                route_callback=route_callback,
                user_message_callback=user_message_callback,
                composer_context=composer_context,
                resolved_model=resolved_model,
                display_user_input=display_user_input,
                username=username,
                project_id=project_id,
                persist_user_message=persist_user_message,
                preset_user_message_id=preset_user_message_id,
                replace_metadata=replace_metadata,
                input_origin=input_origin,
                committed_user_message=committed_user_message,
                prepared_tools=prepared_tools,
                turn_model_override=turn_model_override,
            ):
                yield item
        finally:
            if execution_ownership is not None:
                current = self._turn_ownership.get(session_id)
                if current is not None and current[0] == execution_ownership:
                    self._turn_ownership.pop(session_id, None)
            self._active_turn = None
            self._query_model_override = None

    async def _run_turn(
        self,
        *,
        session_id: str,
        user_input: str,
        tools: list[Tool] | None,
        language: str | None,
        user_context: dict | None,
        attachments: list[WorkspaceAttachment] | None,
        cancel_signal: CancelSignal | None,
        stream_callback: Callable[[str, bool], Awaitable[None]] | None,
        reasoning_callback: Callable[[str, bool], Awaitable[None]] | None,
        round_started_callback: Callable[[str], Awaitable[None]] | None,
        status_callback: Callable[..., Awaitable[None]] | None,
        route_callback: Callable[..., Awaitable[None]] | None,
        user_message_callback: Callable[[UnifiedMessage], Awaitable[None]] | None,
        composer_context: ComposerInjectionResult | None,
        resolved_model: ResolvedModel | None,
        display_user_input: str | None,
        username: str,
        project_id: str | None,
        persist_user_message: bool,
        preset_user_message_id: str | None,
        replace_metadata: dict | None,
        input_origin: str | None,
        committed_user_message: UnifiedMessage | None,
        prepared_tools: PreparedTurnTools | tuple[ToolRegistry, DeferredToolPool] | None,
        turn_model_override: str | None,
    ) -> AsyncIterator[DisplayMessage]:
        enriched_user_context = self._enrich_user_context(user_context, user_input)
        # Freeze the orchestration policy snapshot for this turn, all its iterations,
        # and every subagent spawned from it (new turns pick up updated platform values).
        turn_config = self._config
        turn_compactor = self._compactor
        enriched_user_context["_ports"].setdefault("turn_orchestration_config", turn_config)
        from core.agents.tracker import InTurnSubagentTracker

        subagent_tracker = InTurnSubagentTracker()
        enriched_user_context["_ports"]["subagent_tracker"] = subagent_tracker
        if language:
            enriched_user_context["language"] = language
        composer_system, effective_input = self._extract_composer_context(
            composer_context, user_input
        )
        attachment_list = list(attachments or [])
        if attachment_list:
            block = format_attachments_block(attachment_list)
            effective_input = f"{effective_input}\n\n{block}" if effective_input else block
        await self.ensure_session_initialized(
            session_id,
            user_context=enriched_user_context,
        )
        await self._ensure_context(session_id)
        if committed_user_message is not None:
            # Exclude already-committed replacement prompt from pre-turn token preview
            # and memory/plugin sync until _adopt_committed_user_message appends it at the tail.
            prior = [
                item
                for item in self._context.get_all(session_id)
                if item.id != committed_user_message.id
            ]
            self._context.clear(session_id)
            for item in prior:
                self._context.append(item)
        normalized_composer_system = composer_system.strip()
        if session_id not in self._pinned_composer_system:
            self._pinned_composer_system[session_id] = normalized_composer_system
        pinned_composer_system = self._pinned_composer_system[session_id]
        self._latest_composer_system[session_id] = normalized_composer_system

        latest_skills_catalog = await self._resolve_skills_catalog(
            user_input=user_input,
            session_id=session_id,
            user_context=enriched_user_context,
        )
        if session_id not in self._pinned_skills_catalog:
            self._pinned_skills_catalog[session_id] = latest_skills_catalog
        pinned_skills_catalog = self._pinned_skills_catalog[session_id]
        self._latest_skills_catalog[session_id] = latest_skills_catalog

        is_job_wake = not persist_user_message
        # 会话级前缀基线用于编译 [tools, system_prompt]：主会话内 job_wake 不中途
        # 删工具或改 Zone 1 静态区，避免 Turn 1 -> job_wake -> Turn 3 双重击穿 KV 缓存；
        # 运行时仍按 effective_memory_access="none" 经端口/策略/执行器/工具入口多层硬拒绝。
        prefix_memory_access = self._effective_memory_access(
            session_id,
            enriched_user_context,
            is_job_wake=False,
        )
        effective_memory_access = self._effective_memory_access(
            session_id,
            enriched_user_context,
            is_job_wake=is_job_wake,
        )

        self._last_prompt_meta[session_id] = (language, pinned_composer_system)
        (
            compiled_prompt,
            session_context_prompt,
            query_registry,
            deferred_pool,
        ) = await self._prepare_prompt_and_registry(
            session_id=session_id,
            user_input=user_input,
            enriched_user_context=enriched_user_context,
            language=language,
            composer_context=composer_context,
            composer_system=pinned_composer_system,
            skills_catalog_override=pinned_skills_catalog,
            tools=tools,
            prepared_tools=prepared_tools,
            project_id=project_id,
            memory_access=prefix_memory_access,
        )
        self._apply_turn_memory_ports(enriched_user_context, effective_memory_access)
        await self._hydrate_skill_tracker(session_id)
        self._record_composer_invokes(session_id, composer_context)
        policy_cfg = self._config.tool_policy
        effective_override = turn_model_override or self._session_model_selection
        composer_mentions = [
            mention.model_dump(mode="json", exclude_none=True)
            for mention in (composer_context.mentions if composer_context is not None else [])
        ]
        ui_text = user_input if display_user_input is None else display_user_input
        ctx = QueryContext(
            session_id=session_id,
            user_input=effective_input,
            display_user_input=ui_text,
            composer_mentions=composer_mentions,
            system_prompt=compiled_prompt.render(),
            compiled_prompt=compiled_prompt,
            session_context_prompt=session_context_prompt,
            tools=query_registry.list(),
            user_context=enriched_user_context,
            language=language,
            model_override=effective_override,
            sticky_model_id=self._sticky_model_for(session_id),
            repair_attempts_left=self._config.tool_call_repair_max_attempts,
            cancel_signal=cancel_signal or CancelSignal(),
            stream_callback=stream_callback,
            reasoning_callback=reasoning_callback,
            round_started_callback=round_started_callback,
            status_callback=status_callback,
            route_callback=route_callback,
            tool_policy=ToolPolicy(
                readonly_tools=policy_cfg.readonly_tools,
                side_effect_tools=policy_cfg.side_effect_tools,
                max_readonly_per_iteration=policy_cfg.max_readonly_per_iteration,
            ),
            username=username,
            project_id=project_id,
            attachments=list(attachments or []),
            preset_user_message_id=preset_user_message_id or "",
            replace_metadata=dict(replace_metadata or {}),
            input_origin=_normalize_input_origin(input_origin),
            is_job_wake=is_job_wake,
            memory_access=effective_memory_access,
        )
        resolved_for_turn = resolved_model or await self.preview_resolved_model(
            session_id=session_id,
            user_input=effective_input,
            user_context=enriched_user_context,
            attachments=ctx.attachments,
            tools=list(ctx.tools),
        )
        self._model_selector.apply_resolved_to_context(
            ctx,
            resolved_for_turn,
            user_id=enriched_user_context.get("user_id"),
            has_file_read=query_registry.get("file_read") is not None,
            verify_personal_owner=True,
        )
        assembler = ContextAssembler(context=self._context, config=turn_config)
        ctx.auxiliary_prompt_tokens = await assembler.estimate_auxiliary_prompt_tokens(ctx)
        budget = assembler.budget_for(ctx)
        image_budget = assembler.image_budget_for(ctx)
        # Pre-turn compact on existing history, then append this turn's user message
        # so the latest user input stays after the summary in active history.
        # If the turn was already cancelled before compaction (e.g. Stop arrived
        # while replace_turn committed), skip compaction and still persist the
        # user message so the replacement is never lost.
        if not ctx.cancelled and committed_user_message is None:
            await self._reconcile_unsettled_subagents(
                session_id,
                enriched_user_context,
                max_summary_chars=turn_config.subagent_max_summary_chars,
            )
            wire_tools = tools_to_llm_schema(ctx.tools)
            compact_result = await turn_compactor.maybe_auto_compact(
                session_id=session_id,
                system_prompt=ctx.system_prompt,
                session_context_prompt=ctx.session_context_prompt,
                tools=wire_tools,
                user_context=enriched_user_context,
                model_override=_compaction_model_override(ctx),
                model_id=ctx.resolved_model.selection_id if ctx.resolved_model else None,
                allow_usage_anchor=ctx.reactive_shrink >= 1.0,
                budget=budget,
                image_budget=image_budget,
                personal_access=ctx.resolved_model.personal_access,
                username=ctx.username,
                project_id=ctx.project_id,
                static_system_prefix=ctx.compiled_prompt.static_text if ctx.compiled_prompt else "",
                anthropic_turn_blocks=ctx.anthropic_turn_blocks,
                responses_turn_items=ctx.responses_turn_items,
            )
            skipped = {"below_threshold", "disabled", "mode_not_semantic", "empty"}
            if compact_result.compacted or compact_result.reason == "no_compactable_prefix":
                # Pre-turn and iter 0 share total_iter == 0 (SCMP-19); iter 1+ may compact again.
                ctx.next_auto_summarize_iter = ctx.total_iter + 1
            elif compact_result.reason not in skipped:
                ctx.next_auto_summarize_iter = ctx.total_iter + _SUMMARIZE_FAILURE_COOLDOWN_ITERS
            if compact_result.compacted and compact_result.summary_message is not None:
                yield DisplayMessage.from_unified(compact_result.summary_message)
                catalogs_drifted = (
                    normalized_composer_system != pinned_composer_system
                    or latest_skills_catalog != pinned_skills_catalog
                )
                if catalogs_drifted:
                    self._pinned_composer_system[session_id] = normalized_composer_system
                    pinned_composer_system = normalized_composer_system
                    self._pinned_skills_catalog[session_id] = latest_skills_catalog
                    pinned_skills_catalog = latest_skills_catalog
                    self._last_prompt_meta[session_id] = (language, pinned_composer_system)
                    if ctx.compiled_prompt is not None:
                        ctx.compiled_prompt = ctx.compiled_prompt.with_installed_plugins(
                            pinned_composer_system
                        ).with_skills_catalog(pinned_skills_catalog)
                        ctx.system_prompt = ctx.compiled_prompt.render()
                        ctx.auxiliary_prompt_tokens = (
                            await assembler.estimate_auxiliary_prompt_tokens(ctx)
                        )
                await self._persist_skill_restore(session_id)
                await self._persist_todo_restore(session_id, enriched_user_context)
        if persist_user_message:
            if not ctx.cancelled:
                # When committed_user_message is already persisted at message_index=N,
                # keep pre-turn reminders ephemeral so no DB rows land at N+1 after it.
                ephemeral_pre_turn = committed_user_message is not None
                await self._sync_personal_memory(
                    session_id,
                    enriched_user_context,
                    ephemeral=ephemeral_pre_turn,
                    memory_access=ctx.memory_access,
                )
                await self._sync_plugin_context(
                    session_id,
                    normalized_composer_system,
                    latest_skills_catalog=latest_skills_catalog,
                    ephemeral=ephemeral_pre_turn,
                )
            if committed_user_message is not None:
                user_message = await self._adopt_committed_user_message(ctx, committed_user_message)
            else:
                user_message = await self._append_user_message(ctx)
            if user_message_callback is not None:
                await user_message_callback(user_message)
        else:
            # Job wake: the system notice is model-only (not a chat bubble).
            # The model still needs a new user-role turn or it will keep
            # answering the original request.
            if not ctx.cancelled:
                await self._sync_plugin_context(
                    session_id,
                    normalized_composer_system,
                    latest_skills_catalog=latest_skills_catalog,
                    ephemeral=True,
                )
            self._append_ephemeral_user_message(ctx)
        run_id = str(enriched_user_context.get("_ports", {}).get("run_id") or "")
        if ctx.cancelled:
            if ctx.cancel_signal.reason == "process_restart":
                err_msg = await asyncio.shield(
                    persist_run_error(
                        self._store,
                        context=self._context,
                        session_id=session_id,
                        error_code="process_restart",
                        run_id=run_id,
                        interrupt_reason="process_restart",
                    )
                )
                if err_msg is not None:
                    yield DisplayMessage.from_unified(err_msg)
            return
        # IterationLoop.run() invokes ``_recover_semantic_overflow(ctx)`` at the
        # start of iteration 0 (and every subsequent tool/reactive iteration),
        # so calling it again here would run overflow recovery twice back-to-back.
        loop = self._build_loop(
            query_registry,
            assembler=assembler,
            config=turn_config,
            compactor=turn_compactor,
        )
        self._last_resolved_model = None
        turn_policy = enriched_user_context.get("_ports", {}).get(
            "policy_evaluator", self._ports.get("policy_evaluator")
        )
        allows_dynamic = (
            prepared_tools.allows_dynamic_mounts
            if isinstance(prepared_tools, PreparedTurnTools)
            else (
                tools is None
                and policy_allows_dynamic_mcp(turn_policy)
                and (
                    query_registry.get("tool_call") is not None
                    or query_registry.get("tool_search") is not None
                )
            )
        )
        self._active_turn = ActiveTurnScope(
            ctx=ctx,
            registry=query_registry,
            deferred_pool=deferred_pool,
            allows_dynamic_mounts=allows_dynamic,
        )
        try:
            async for message in loop.run(ctx):
                if ctx.resolved_model is not None:
                    self._last_resolved_model = ctx.resolved_model
                if is_background_tool_trace(message):
                    continue
                yield message
            if ctx.cancelled and ctx.cancel_signal.reason == "process_restart":
                err_msg = await asyncio.shield(
                    persist_run_error(
                        self._store,
                        context=self._context,
                        session_id=session_id,
                        error_code="process_restart",
                        run_id=run_id,
                        interrupt_reason="process_restart",
                    )
                )
                if err_msg is not None:
                    yield DisplayMessage.from_unified(err_msg)
        except ExecutionOwnershipLostError:
            # 失权执行者绝不补写错误行或保留脏内存上下文，强制下轮从数据库重载真相。
            self.invalidate_context(session_id)
            raise
        except asyncio.CancelledError:
            if ctx.cancel_signal.reason == "process_restart":
                await asyncio.shield(
                    persist_run_error(
                        self._store,
                        context=self._context,
                        session_id=session_id,
                        error_code="process_restart",
                        run_id=run_id,
                        interrupt_reason="process_restart",
                    )
                )
            raise
        except Exception as exc:
            if not ctx.cancelled:
                err_msg = await persist_run_error(
                    self._store,
                    context=self._context,
                    session_id=session_id,
                    exc=exc,
                    run_id=run_id,
                )
                if err_msg is not None:
                    yield DisplayMessage.from_unified(err_msg)
            raise
        finally:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.shield(subagent_tracker.cancel_all())
            self._active_turn = None
            self._query_model_override = None

    async def _recover_semantic_overflow(
        self,
        ctx: QueryContext,
        *,
        config: OrchestrationConfig | None = None,
        compactor: SessionCompactor | None = None,
    ) -> AsyncIterator[DisplayMessage]:
        active_config = config or self._config
        active_compactor = compactor or self._compactor
        assembler = ContextAssembler(context=self._context, config=active_config)
        budget = assembler.budget_for(ctx)
        image_budget = assembler.image_budget_for(ctx)
        wire_tools = tools_to_llm_schema(ctx.tools)
        model_key = ctx.resolved_model.selection_id if ctx.resolved_model else None
        allow_anchor = ctx.reactive_shrink >= 1.0
        force_image_compact = ctx.reactive_image_compact
        ctx.reactive_image_compact = False
        recovery: OverflowRecovery = await active_compactor.ensure_active_fits_budget(
            session_id=ctx.session_id,
            system_prompt=ctx.system_prompt,
            session_context_prompt=ctx.session_context_prompt,
            tools=wire_tools,
            user_context=ctx.user_context,
            model_override=_compaction_model_override(ctx),
            model_id=model_key,
            allow_usage_anchor=allow_anchor,
            budget=budget,
            image_budget=image_budget,
            skip_summarize=False
            if force_image_compact
            else ctx.total_iter < ctx.next_auto_summarize_iter,
            force_image_compact=force_image_compact,
            force_zero_retain=ctx.reactive_shrink < 1.0,
            input_shrink_factor=ctx.reactive_shrink,
            personal_access=ctx.resolved_model.personal_access if ctx.resolved_model else None,
            username=ctx.username,
            project_id=ctx.project_id,
            static_system_prefix=ctx.compiled_prompt.static_text if ctx.compiled_prompt else "",
            anthropic_turn_blocks=ctx.anthropic_turn_blocks,
            responses_turn_items=ctx.responses_turn_items,
        )
        if (
            "recompact" in recovery.steps
            or "recompact_image_budget" in recovery.steps
            or "recompact_failed:no_compactable_prefix" in recovery.steps
        ):
            ctx.next_auto_summarize_iter = ctx.total_iter + 1
        elif any(step.startswith("recompact_failed:") for step in recovery.steps):
            ctx.next_auto_summarize_iter = ctx.total_iter + _SUMMARIZE_FAILURE_COOLDOWN_ITERS
        ctx.overflow_recovery_steps = list(recovery.steps)
        restored: list[UnifiedMessage] = []
        if recovery.summary_message is not None:
            yield DisplayMessage.from_unified(recovery.summary_message)
            pinned_now = self._pinned_composer_system.get(ctx.session_id, "")
            latest_now = self._latest_composer_system.get(ctx.session_id, pinned_now)
            pinned_skills_now = self._pinned_skills_catalog.get(ctx.session_id, "")
            latest_skills_now = self._latest_skills_catalog.get(ctx.session_id, pinned_skills_now)
            effective_pinned = pinned_now
            effective_pinned_skills = pinned_skills_now
            if (
                latest_now != pinned_now or latest_skills_now != pinned_skills_now
            ) and ctx.compiled_prompt is not None:
                # Compaction just started a fresh active-history prefix; re-pin the
                # latest plugin & skills catalogs into messages[0] so remaining iterations
                # and the next turn share one clean prefix without double cache-busting.
                self._pinned_composer_system[ctx.session_id] = latest_now
                self._pinned_skills_catalog[ctx.session_id] = latest_skills_now
                self._last_prompt_meta[ctx.session_id] = (ctx.language, latest_now)
                ctx.compiled_prompt = ctx.compiled_prompt.with_installed_plugins(
                    latest_now
                ).with_skills_catalog(latest_skills_now)
                ctx.system_prompt = ctx.compiled_prompt.render()
                effective_pinned = latest_now
                effective_pinned_skills = latest_skills_now
            plugin_restore = await self._sync_plugin_context(
                ctx.session_id,
                latest_now,
                latest_skills_catalog=latest_skills_now,
                pinned_override=effective_pinned,
                pinned_skills_override=effective_pinned_skills,
                active_override=recovery.active_override,
            )
            if ctx.compiled_prompt is None:
                self._pinned_composer_system.pop(ctx.session_id, None)
                self._pinned_skills_catalog.pop(ctx.session_id, None)
            memory_restore = (
                await self._sync_personal_memory(
                    ctx.session_id,
                    ctx.user_context,
                    memory_access=ctx.memory_access,
                )
                if not ctx.is_job_wake
                else None
            )
            for msg in (
                plugin_restore,
                memory_restore,
                await self._persist_skill_restore(ctx.session_id),
                await self._persist_todo_restore(ctx.session_id, ctx.user_context),
            ):
                if msg is not None:
                    restored.append(msg)
        effective_budget = assembler.budget_for(ctx)
        if recovery.active_override is not None:
            override_msgs = list(recovery.active_override)
            if restored:
                # Recompute budget in case ctx.system_prompt was re-pinned above.
                effective_budget = assembler.budget_for(ctx)
                replay_active = ctx.has_replay_blocks(model_key)
                for msg in restored:
                    candidate = [*override_msgs, msg]
                    cand_acc, _ = estimate_context_tokens(
                        candidate,
                        fixed_tokens=effective_budget.fixed_prompt_tokens,
                        system_prompt=ctx.system_prompt,
                        session_context_prompt=ctx.session_context_prompt,
                        tools=wire_tools,
                        model_id=model_key,
                        allow_usage_anchor=allow_anchor,
                        replay_blocks_active=replay_active,
                        image_budget=image_budget,
                        build_snapshot=False,
                    )
                    if cand_acc.total_tokens <= effective_budget.total_input_budget:
                        override_msgs.append(msg)
            ctx.semantic_active_override = override_msgs
        elif restored:
            # Verify persisted restores did not push the normal active view over budget.
            active_now = list(self._context.get_for_llm(ctx.session_id, active_only=True))
            replay_active = ctx.has_replay_blocks(model_key)
            now_acc, _ = estimate_context_tokens(
                active_now,
                fixed_tokens=effective_budget.fixed_prompt_tokens,
                system_prompt=ctx.system_prompt,
                session_context_prompt=ctx.session_context_prompt,
                tools=wire_tools,
                model_id=model_key,
                allow_usage_anchor=allow_anchor,
                replay_blocks_active=replay_active,
                image_budget=image_budget,
                build_snapshot=False,
            )
            if now_acc.total_tokens > effective_budget.total_input_budget:
                restored_ids = {m.id for m in restored}
                base_msgs = [m for m in active_now if m.id not in restored_ids]
                for msg in restored:
                    candidate = [*base_msgs, msg]
                    cand_acc, _ = estimate_context_tokens(
                        candidate,
                        fixed_tokens=effective_budget.fixed_prompt_tokens,
                        system_prompt=ctx.system_prompt,
                        session_context_prompt=ctx.session_context_prompt,
                        tools=wire_tools,
                        model_id=model_key,
                        allow_usage_anchor=allow_anchor,
                        replay_blocks_active=replay_active,
                        image_budget=image_budget,
                        build_snapshot=False,
                    )
                    if cand_acc.total_tokens <= effective_budget.total_input_budget:
                        base_msgs.append(msg)
                ctx.semantic_active_override = base_msgs
            else:
                ctx.semantic_active_override = None
        else:
            ctx.semantic_active_override = None
        if not recovery.fitted:
            raise ContextOverBudgetError(
                "Context still exceeds target after semantic compaction; "
                "shorten the latest input or clear older turns"
            )

    async def compact_context(
        self,
        *,
        session_id: str,
        user_context: dict | None = None,
        language: str | None = None,
        composer_context: ComposerInjectionResult | None = None,
        username: str | None = None,
    ) -> CompactionResult:
        """Run manual semantic compaction outside the agent tool loop.

        Reuses the same prompt / tool / ``<session_context>`` prefix assembly as
        :meth:`process_query` so the compaction call hits the existing conversation
        KV cache instead of cold-prefilling the entire transcript.
        """
        enriched = self._enrich_user_context(user_context, "/compact")
        prev_lang, prev_composer_system = self._last_prompt_meta.get(session_id, (None, ""))
        eff_language = (
            language
            or (str(enriched.get("language")) if enriched.get("language") else None)
            or prev_lang
        )
        if eff_language:
            enriched["language"] = eff_language
        await self.ensure_session_initialized(session_id, user_context=enriched)
        await self._ensure_context(session_id)
        composer_system, _ = self._extract_composer_context(composer_context, "/compact")
        if session_id in self._pinned_composer_system:
            composer_system = self._pinned_composer_system[session_id]
        elif not composer_system:
            composer_system = prev_composer_system
        effective_compact_mem = self._effective_memory_access(session_id, enriched)
        self._apply_turn_memory_ports(enriched, effective_compact_mem)
        (
            compiled_prompt,
            session_context_prompt,
            query_registry,
            _deferred_pool,
        ) = await self._prepare_prompt_and_registry(
            session_id=session_id,
            user_input="/compact",
            enriched_user_context=enriched,
            language=eff_language,
            composer_context=composer_context,
            composer_system=composer_system,
            skills_catalog_override=self._pinned_skills_catalog.get(session_id),
            tools=None,
            project_id=enriched.get("project_id"),
            memory_access=effective_compact_mem,
        )
        await self._reconcile_unsettled_subagents(session_id, enriched)
        effective_override = self._query_model_override or self._session_model_selection
        ctx = QueryContext(
            session_id=session_id,
            user_input="/compact",
            system_prompt=compiled_prompt.render(),
            compiled_prompt=compiled_prompt,
            session_context_prompt=session_context_prompt,
            tools=query_registry.list(),
            user_context=enriched,
            language=eff_language,
            model_override=effective_override,
            tool_policy=ToolPolicy(),
            memory_access=effective_compact_mem,
        )
        resolved_for_compact = await self.preview_resolved_model(
            session_id=session_id,
            user_input="/compact",
            user_context=enriched,
            tools=ctx.tools,
        )
        self._model_selector.apply_resolved_to_context(
            ctx,
            resolved_for_compact,
            user_id=enriched.get("user_id"),
            has_file_read=query_registry.get("file_read") is not None,
            verify_personal_owner=False,
        )
        assembler = ContextAssembler(context=self._context, config=self._config)
        ctx.auxiliary_prompt_tokens = await assembler.estimate_auxiliary_prompt_tokens(ctx)
        await self._hydrate_skill_tracker(session_id)
        manual_model_override = _manual_compaction_model_override(
            ctx, self._context.get_for_llm(session_id, active_only=True)
        )
        result = await self._compactor.compact_session(
            session_id=session_id,
            trigger="manual",
            system_prompt=ctx.system_prompt,
            session_context_prompt=ctx.session_context_prompt,
            tools=tools_to_llm_schema(ctx.tools),
            user_context=enriched,
            model_override=manual_model_override,
            budget=assembler.budget_for(ctx),
            image_budget=assembler.image_budget_for(ctx),
            personal_access=ctx.resolved_model.personal_access,
            username=str(username or enriched.get("username") or ""),
            project_id=str(enriched.get("project_id") or "") or None,
            static_system_prefix=ctx.compiled_prompt.static_text if ctx.compiled_prompt else "",
        )
        if result.compacted:
            self._pinned_composer_system.pop(session_id, None)
            self._pinned_skills_catalog.pop(session_id, None)
            await self._persist_skill_restore(session_id)
            await self._persist_todo_restore(session_id, enriched)
        return result

    async def _resolve_skills_catalog(
        self,
        *,
        user_input: str,
        session_id: str,
        user_context: dict[str, Any],
    ) -> str:
        if self._explicit_skills_catalog:
            return self._explicit_skills_catalog
        return (
            await self._fetch_skills_catalog(
                user_input,
                session_id,
                user_context=user_context,
            )
        ).strip()

    async def _prepare_prompt_and_registry(
        self,
        *,
        session_id: str,
        user_input: str,
        enriched_user_context: dict[str, Any],
        language: str | None,
        composer_context: ComposerInjectionResult | None,
        composer_system: str,
        skills_catalog_override: str | None = None,
        tools: list[Tool] | None,
        project_id: str | None,
        prepared_tools: tuple[ToolRegistry, DeferredToolPool] | None = None,
        memory_access: str | None = None,
    ) -> tuple[CompiledPrompt, str, ToolRegistry, DeferredToolPool]:
        """Single source of truth for compiling [CompiledPrompt, <session_context>, tools]."""
        is_user_chat = is_user_facing_chat_session_id(session_id)
        # 会话标识（session_id / project_id / project_name）跨会话必变；严禁放进 system_prompt
        # 破坏 [system, tools] 跨会话 KV 前缀缓存（DeepSeek/OpenAI/Anthropic/Gemini），改由
        # ContextAssembler / SessionCompactor 作为首条 model-only user 消息发送。
        session_context_prompt = ""
        if is_user_chat:
            session_context = session_context_directive(
                session_id=session_id,
                project_id=enriched_user_context.get("project_id"),
                project_name=enriched_user_context.get("project_name"),
            )
            session_context_prompt = wrap_system_reminder(session_context)
        effective_mem = (
            memory_access
            if memory_access in {"none", "read_only", "read_write"}
            else self._effective_memory_access(session_id, enriched_user_context)
        )
        query_registry, deferred_pool = prepared_tools or self.prepare_turn_tools(
            user_context=enriched_user_context,
            composer_context=composer_context,
            project_id=project_id,
            tools=tools,
            session_id=session_id,
            memory_access=effective_mem,
        )
        query_registry = self._apply_memory_access_to_registry(
            query_registry,
            effective_mem,
            explicit_tools_override=tools is not None,
            ports=enriched_user_context.get("_ports"),
        )
        enriched_user_context["_ports"][DEFERRED_POOL_PORT] = deferred_pool
        parent_mcp: list[ResolvedToolBinding] = []
        seen_mcp: set[str] = set()
        for entry in deferred_pool.entries():
            binding = getattr(entry.tool, "_binding", None)
            if (
                isinstance(binding, ResolvedToolBinding)
                and binding.kind == "mcp_server"
                and binding.name not in seen_mcp
            ):
                parent_mcp.append(binding)
                seen_mcp.add(binding.name)
        enriched_user_context["_ports"]["parent_mcp_bindings"] = parent_mcp
        enriched_user_context["_ports"]["parent_deferred_group_names"] = {
            g["group"]: g["name"] for g in deferred_pool.groups()
        }
        workspace_scope = enriched_user_context.get("workspace_scope")
        worker_block = ""
        if self._worker_catalog_hook is not None:
            try:
                worker_uid = str(enriched_user_context.get("user_id") or "")
                worker_block = (await self._worker_catalog_hook(worker_uid) or "").strip()
            except Exception:
                logger.warning("worker catalog hook failed", exc_info=True)
        skills_block = (
            skills_catalog_override
            if skills_catalog_override is not None
            else await self._resolve_skills_catalog(
                user_input=user_input,
                session_id=session_id,
                user_context=enriched_user_context,
            )
        )
        wall_clock = resolve_wall_clock(self._config.timezone)
        capabilities = derive_capabilities(
            query_registry.list(),
            surface=self._prompt_spec.surface,
            workspace_scope=workspace_scope,
            is_user_chat=is_user_chat,
            user_id=str(enriched_user_context.get("user_id") or ""),
            memory_port=(self._memory if effective_mem != "none" else None),
            memory_access=effective_mem,
            image_gen_client=self._image_gen_client,
            image_catalog=self._image_catalog,
            must_get_skills=self._must_get_skills,
            accepts_images=False,
        )
        normalized_language = language.strip() if isinstance(language, str) else ""
        effective_language = (
            normalized_language
            if normalized_language
            else (
                DEFAULT_LANGUAGE
                if (is_user_chat or self._prompt_spec.surface != "dedicated")
                else None
            )
        )
        catalogs = PromptCatalogs(
            language=effective_language,
            include_session_titles=is_user_chat,
            current_date=wall_clock.current_date,
            weekday=wall_clock.weekday,
            worker_catalog=worker_block,
            installed_plugins=composer_system,
            skills_catalog=skills_block,
        )
        compiled = compile_system_prompt(self._prompt_spec, capabilities, catalogs)
        return compiled, session_context_prompt, query_registry, deferred_pool

    def _effective_memory_access(
        self,
        session_id: str,
        user_context: dict[str, Any],
        *,
        is_job_wake: bool = False,
    ) -> str:
        from core.agents.models import resolve_effective_memory_access

        spec = self._execution_spec
        is_review = bool(
            user_context.get("review_mode")
            or user_context.get("review_readonly")
            or (spec is not None and spec.profile.agent_id == "atlas_review")
        )
        if self._memory_access_provider is not None:
            raw_declared = self._memory_access_provider()
            declared = raw_declared if raw_declared in {"none", "read_only", "read_write"} else None
        else:
            declared = spec.memory_access if spec is not None else None
        if spec is not None:
            role_kind = spec.profile.role_kind
        elif session_id:
            role_kind = "primary" if is_user_facing_chat_session_id(session_id) else "specialist"
        else:
            role_kind = "primary"
        ports = user_context.get("_ports")
        parent_raw = ports.get("memory_access") if isinstance(ports, dict) else None
        parent_mem = parent_raw if parent_raw in {"none", "read_only", "read_write"} else None
        return resolve_effective_memory_access(
            declared,
            role_kind=role_kind,
            is_review=is_review,
            is_job_wake=is_job_wake,
            session_id=session_id,
            parent_memory_access=parent_mem,
        )

    def _apply_turn_memory_ports(
        self,
        enriched_user_context: dict[str, Any],
        effective_mem: str,
    ) -> None:
        """Align turn-scoped memory_access, MemoryPort slot, and PolicyEvaluator to one decision."""
        ports = dict(enriched_user_context.get("_ports") or {})
        ports["memory_access"] = effective_mem
        if effective_mem == "none":
            ports.pop(PORT_MEMORY, None)
        elif effective_mem == "read_only":
            raw_mem = ports.get(PORT_MEMORY)
            if raw_mem is None:
                raw_mem = self._memory
            if raw_mem is not None:
                ports[PORT_MEMORY] = (
                    raw_mem
                    if isinstance(raw_mem, ReadOnlyMemoryPort)
                    else ReadOnlyMemoryPort(raw_mem)
                )
        else:
            current_mem = ports.get(PORT_MEMORY)
            if self._memory is not None and (
                current_mem is None or isinstance(current_mem, ReadOnlyMemoryPort)
            ):
                ports[PORT_MEMORY] = self._memory
        base_policy = ports.get("policy_evaluator")
        if base_policy is not None and getattr(base_policy, "memory_access", None) != effective_mem:
            from core.agents.policy import PolicyEvaluator

            if isinstance(base_policy, PolicyEvaluator):
                ports["policy_evaluator"] = replace(
                    base_policy,
                    memory_access=effective_mem,  # type: ignore[arg-type]
                )
        enriched_user_context["_ports"] = ports

    def _apply_memory_access_to_registry(
        self,
        registry: ToolRegistry,
        effective_mem: str,
        *,
        explicit_tools_override: bool = False,
        ports: Mapping[str, Any] | None = None,
    ) -> ToolRegistry:
        """Return a turn-local registry shaped for *effective_mem* without mutating shared tools."""
        has_memory_service = isinstance(self._memory, MemoryPort) or isinstance(
            (ports or {}).get(PORT_MEMORY), MemoryPort
        )
        existing_items = list(registry.list())
        shaped: list[Tool] = []
        seen_names: set[str] = set()
        changed = False

        for item in existing_items:
            try:
                required = parse_tool_requires(item)
            except InvalidToolRequiresError:
                changed = True
                continue
            if effective_mem == "none":
                if item.name == MEMORY_TOOL_NAME or "memory" in required:
                    changed = True
                    continue
            else:
                if "memory" in required and not has_memory_service:
                    changed = True
                    continue
                if isinstance(item, MemoryRememberTool):
                    adjusted = item.with_read_only(effective_mem == "read_only")
                    if adjusted is not item:
                        changed = True
                        item = adjusted
            shaped.append(item)
            seen_names.add(item.name)

        if not explicit_tools_override and effective_mem != "none" and self._memory_candidate_tools:
            for cand in self._memory_candidate_tools:
                if cand.name in seen_names:
                    continue
                try:
                    required = parse_tool_requires(cand)
                except InvalidToolRequiresError:
                    continue
                if "memory" in required and not has_memory_service:
                    continue
                if isinstance(cand, MemoryRememberTool):
                    cand = cand.with_read_only(effective_mem == "read_only")
                shaped.append(cand)
                seen_names.add(cand.name)
                changed = True

        if not changed:
            return registry
        out = ToolRegistry()
        for tool in shaped:
            out.register(tool)
        return out

    async def _sync_personal_memory(
        self,
        session_id: str,
        user_context: dict,
        *,
        ephemeral: bool = False,
        memory_access: str | None = None,
    ) -> UnifiedMessage | None:
        """Persist a model-only memory snapshot before the user turn when it changed.

        Main user chats only: sub-agents, team workers, review
        companions, profiles with ``memory_access='none'``, and job wakes never
        see personal memory.
        """
        if self._memory is None or not is_user_facing_chat_session_id(session_id):
            return None
        effective_mem = (
            memory_access
            if memory_access in {"none", "read_only", "read_write"}
            else self._effective_memory_access(session_id, user_context)
        )
        if effective_mem == "none":
            return None
        user_id = str(user_context.get("user_id") or "")
        if not user_id:
            return None
        try:
            document = await self._memory.read(user_id)
        except PersonalMemoryError as exc:
            logger.warning("personal_memory.read_failed session=%s error=%s", session_id, exc)
            return None
        known = known_memory_revision(self._context.get_for_llm(session_id, active_only=True))
        if known == document.revision or (known is None and document.is_empty):
            return None
        message = UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.USER_INPUT,
            content=render_memory_snapshot(document),
            display_content="",
            metadata={PERSONAL_MEMORY_META: True, MEMORY_REVISION_KEY: document.revision},
            message_index=-1 if ephemeral else await self._store.next_index(session_id),
        )
        if not ephemeral:
            await self._store.append(message)
        self._context.append(message)
        return message

    async def _sync_plugin_context(
        self,
        session_id: str,
        latest_composer_system: str,
        *,
        latest_skills_catalog: str | None = None,
        ephemeral: bool = False,
        pinned_override: str | None = None,
        pinned_skills_override: str | None = None,
        active_override: list[UnifiedMessage] | None = None,
    ) -> UnifiedMessage | None:
        """Append a tail <system-reminder> when active history's plugin or skills catalog differs.

        Derives the model's visible plugin & skills catalogs from active history (latest
        ``PLUGIN_CONTEXT_META`` row, falling back to pinned ``messages[0]``), so
        compaction, reconnects, forks, replace_turn, plugin opt-in/out, skill installs,
        and job wakes keep ``messages[0]`` byte-identical and never desync.
        """
        latest_plugins = latest_composer_system.strip()
        pinned_plugins = (
            pinned_override
            if pinned_override is not None
            else self._pinned_composer_system.get(session_id, "")
        )
        pinned_skills = (
            pinned_skills_override
            if pinned_skills_override is not None
            else self._pinned_skills_catalog.get(session_id, "")
        )
        latest_skills = (
            latest_skills_catalog.strip()
            if latest_skills_catalog is not None
            else pinned_skills.strip()
        )
        active = (
            active_override
            if active_override is not None
            else self._context.get_for_llm(session_id, active_only=True)
        )
        target_plugin_hash = _catalog_text_hash(latest_plugins)
        target_skills_hash = _catalog_text_hash(latest_skills)
        known_plugin_hash, known_skills_hash = _known_catalog_hashes(
            active,
            pinned_plugins=pinned_plugins,
            pinned_skills=pinned_skills,
        )
        plugins_changed = target_plugin_hash != known_plugin_hash
        skills_changed = target_skills_hash != known_skills_hash
        if not plugins_changed and not skills_changed:
            return None

        sections: list[str] = []
        if plugins_changed:
            if latest_plugins:
                sections.append(
                    "## Installed Plugins Updated\n"
                    "The active plugin context changed mid-session. Treat the following as the "
                    "current plugin state (superseding earlier plugin listings):\n\n"
                    f"{latest_plugins}"
                )
            else:
                sections.append(
                    "## Installed Plugins Updated\n"
                    "All previously listed plugins have been unmounted for this session."
                )
        if skills_changed:
            if latest_skills:
                sections.append(
                    "## Available Skills Updated\n"
                    "The active skills catalog changed mid-session. Treat the following as the "
                    "current skills catalog (superseding earlier catalog listings):\n\n"
                    f"{latest_skills}"
                )
            else:
                sections.append(
                    "## Available Skills Updated\n"
                    "All previously listed skills are no longer available for this session."
                )
        body = "\n\n".join(sections)
        metadata: dict[str, Any] = {
            PLUGIN_CONTEXT_META: True,
            _PLUGIN_CONTEXT_HASH_KEY: target_plugin_hash,
            _SKILLS_CATALOG_HASH_KEY: target_skills_hash,
        }
        if ephemeral:
            metadata["ephemeral"] = True
            message = UnifiedMessage(
                session_id=session_id,
                message_type=MessageType.USER_INPUT,
                content=wrap_system_reminder(body),
                display_content="",
                metadata=metadata,
            )
            self._context.append(message)
            return message
        message = UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.USER_INPUT,
            content=wrap_system_reminder(body),
            display_content="",
            metadata=metadata,
            message_index=await self._store.next_index(session_id),
        )
        await self._store.append(message)
        self._context.append(message)
        return message

    async def _reconcile_unsettled_subagents(
        self,
        session_id: str,
        user_context: dict,
        *,
        max_summary_chars: int | None = None,
    ) -> None:
        """Close any unsettled async sub-agent launches from prior turns before compaction/LLM."""
        active = self._context.get_for_llm(session_id, active_only=True)
        budget_chars = (
            max_summary_chars
            if max_summary_chars is not None
            else self._config.subagent_max_summary_chars
        )
        reconciled = await reconcile_unsettled_subagents(
            session_id=session_id,
            active_messages=active,
            user_context=user_context,
            store=self._store,
            max_summary_chars=budget_chars,
        )
        if reconciled is None:
            return
        await self._store.append(reconciled)
        self._context.append(reconciled)

    async def ensure_session_initialized(
        self,
        session_id: str,
        *,
        user_context: dict | None = None,
    ) -> None:
        ensure = getattr(self._store, "ensure_session", None)
        if callable(ensure):
            await ensure(session_id, user_context=user_context)

    async def restore_context_from_db(
        self,
        session_id: str,
        *,
        limit: int | None = None,
    ) -> int:
        list_active = getattr(self._store, "list_active_for_session", None)
        if limit is None and callable(list_active):
            loaded = await list_active(session_id)
        else:
            loaded = await self._store.list_for_session(session_id, limit=limit)
        return self.restore_context(session_id, without_superseded(loaded))

    def restore_context(self, session_id: str, messages: list[UnifiedMessage]) -> int:
        """Restore LLM context from an already-loaded history snapshot.

        Opening a chat no longer does this on the WS handshake — the UI page is
        a slim window. The first ``process_query`` hydrates via
        :meth:`_ensure_context` so read-only session opens stay cheap.
        """
        if hasattr(self._context, "restore"):
            self._context.restore(session_id, messages)  # type: ignore[attr-defined]
        else:
            self._context.clear(session_id)
            for message in messages:
                self._context.append(message)
        self._context_hydrated.add(session_id)
        return len(messages)

    def invalidate_context(self, session_id: str) -> None:
        """Drop the hydrated transcript so the next turn reloads without retired rows."""
        self._context_hydrated.discard(session_id)
        self._force_reload_context.add(session_id)
        self._context.clear(session_id)
        self._skill_tracker.forget(session_id)
        self._pinned_composer_system.pop(session_id, None)
        self._latest_composer_system.pop(session_id, None)
        self._pinned_skills_catalog.pop(session_id, None)
        self._latest_skills_catalog.pop(session_id, None)

    async def _ensure_context(self, session_id: str) -> None:
        if session_id in self._force_reload_context:
            self._force_reload_context.discard(session_id)
            self._context_hydrated.discard(session_id)
            self._context.clear(session_id)
            self._pinned_composer_system.pop(session_id, None)
            self._pinned_skills_catalog.pop(session_id, None)
            await self.restore_context_from_db(session_id)
            return
        if session_id in self._context_hydrated:
            if await self._context_is_current(session_id):
                return
            # 另一台设备 / 实例在本连接空闲时写过这条会话：内存上下文已落后。
            self._context_hydrated.discard(session_id)
            self._context.clear(session_id)
            self._skill_tracker.forget(session_id)
            self._pinned_composer_system.pop(session_id, None)
            self._pinned_skills_catalog.pop(session_id, None)
        elif self._context.get_all(session_id) and await self._store.next_index(session_id) == 0:
            # 仅兼容未落库的纯内存单测（预填 InMemoryMessageContext 且 store 为空）。
            # 一旦 store 存在持久化记录，未 hydrate 的内存片段绝不能冒充完整历史。
            self._context_hydrated.add(session_id)
            return
        await self.restore_context_from_db(session_id)

    async def _context_is_current(self, session_id: str) -> bool:
        persisted = [
            item.message_index
            for item in self._context.get_all(session_id)
            if not item.metadata.get("ephemeral")
        ]
        latest = max(persisted) if persisted else -1
        return await self._store.next_index(session_id) <= latest + 1

    def ingest_external_message(self, message: UnifiedMessage) -> None:
        """Append a message that was persisted outside this QuerySession (job callback).

        Only mutates RAM when ``session_id`` already holds a hydrated,
        contiguous active transcript. If the session has not yet hydrated — or
        if the incoming index exposes a gap from concurrent writes — keep/clear
        RAM unhydrated so the next ``_ensure_context`` loads authoritatively
        from the store instead of treating one external row as full history.
        """
        session_id = message.session_id
        if session_id not in self._context_hydrated:
            return
        existing = self._context.get_all(session_id)
        if any(item.id == message.id for item in existing):
            return
        if not message.metadata.get("ephemeral"):
            persisted = [
                item.message_index for item in existing if not item.metadata.get("ephemeral")
            ]
            expected_next = (max(persisted) + 1) if persisted else 0
            if message.message_index != expected_next:
                self._context_hydrated.discard(session_id)
                self._context.clear(session_id)
                self._skill_tracker.forget(session_id)
                self._pinned_composer_system.pop(session_id, None)
                self._pinned_skills_catalog.pop(session_id, None)
                return
        self._context.append(message)

    def get_query_token_usage(self, session_id: str) -> dict[str, int]:
        del session_id
        return {"prompt": 0, "completion": 0, "total": 0}

    def set_model_override(self, model: str | None) -> None:
        self._model_selector.set_session_override(model)

    # --- session-sticky resource tools (MCP-2) ----------------------------------

    def mount_resource_tools(
        self,
        slug: str,
        bindings: list[ResolvedToolBinding],
        *,
        name: str | None = None,
        description: str = "",
        error: str | None = None,
    ) -> None:
        """Keep ``bindings`` registered in the deferred pool until unmounted.

        When a turn is in flight the tools are registered in that turn's
        ``DeferredToolPool`` without mutating ``ctx.tools`` so prompt-cache
        prefixes stay byte-identical across iterations while ``tool_search`` /
        ``tool_call`` see the newly mounted group immediately.
        Strict-allowlist turns (review mode / subagents) refuse mid-turn expansion.
        """
        self._mounts.mount(
            slug,
            bindings,
            name=name,
            description=description,
            error=error,
        )
        if self._active_turn is not None:
            self._active_turn.apply_dynamic_mount(
                slug,
                bindings,
                mcp_invoker=self._mcp_invoker,
                name=name,
                description=description,
                error=error,
            )

    def unmount_resource_tools(self, slug: str) -> bool:
        if self._active_turn is not None:
            self._active_turn.remove_dynamic_mount(slug)
        return self._mounts.unmount(slug)

    def drop_resource_tools(self, slug: str) -> bool:
        """Remove sticky tools without suppressing remount (user opt-out)."""
        if self._active_turn is not None:
            self._active_turn.remove_dynamic_mount(slug)
        return self._mounts.drop(slug)

    def is_sticky_suppressed(self, slug: str) -> bool:
        return self._mounts.is_suppressed(slug)

    def mounted_resource_slugs(self) -> list[str]:
        return self._mounts.slugs()

    def mounted_resources(self) -> list[MountedResourceTools]:
        return self._mounts.resources()

    def sticky_mcp_bindings(self) -> list[ResolvedToolBinding]:
        """Flatten all session-sticky MCP tool bindings for child inheritance."""
        return self._mounts.sticky_mcp_bindings()

    def set_query_model_override(self, model: str | None) -> None:
        self._model_selector.set_query_override(model)

    async def validate_model_selection(
        self,
        selection: str,
        user_id: str,
        *,
        thinking_effort: str | None = None,
    ) -> None:
        await self._model_selector.validate_selection(
            selection, user_id, thinking_effort=thinking_effort
        )

    async def generate_session_title(
        self,
        *,
        first_user_message: str,
        second_user_message: str,
        user_context: dict | None = None,
        language: str | None = None,
        username: str | None = None,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> str:
        registry, _ = self.prepare_turn_tools(user_context=user_context)
        return await self._model_selector.generate_session_title(
            first_user_message=first_user_message,
            second_user_message=second_user_message,
            system_prompt=self._system_prompt,
            config=self._config,
            effective_tools=registry.list(),
            user_context=user_context,
            language=language,
            username=username,
            session_id=session_id,
            project_id=project_id,
        )

    def _extract_composer_context(
        self,
        composer_context: ComposerInjectionResult | None,
        user_input: str,
    ) -> tuple[str, str]:
        """Extract composer system fragment and folded user input for this turn.

        Returns ``(composer_system_block, effective_user_input)``. When no
        composer context is supplied returns ``("", user_input)`` (CC-1).
        """
        if composer_context is None or composer_context.is_empty:
            return "", user_input
        composer_system = ""
        # Plugin-pack L1 summary and team-run status use system_fragments; mention cites do not.
        if composer_context.system_fragments:
            fragments = "\n".join(composer_context.system_fragments)
            composer_system = f"## Composer Context\n{fragments}"
        effective_input = user_input
        cite_lines = composer_context.cite_lines or [
            line for line in composer_context.user_fragments if "<skill>" not in line
        ]
        invoke_bodies = composer_context.invoke_bodies or [
            line for line in composer_context.user_fragments if "<skill>" in line
        ]
        if cite_lines:
            listed = "\n".join(f"- {line}" for line in cite_lines)
            effective_input = f"{effective_input}\n\nReferenced:\n{listed}"
        if invoke_bodies:
            effective_input = f"{effective_input}\n\n" + "\n\n".join(invoke_bodies)
        return composer_system, effective_input

    async def _hydrate_skill_tracker(self, session_id: str) -> None:
        if self._skill_tracker.known(session_id):
            return
        if session_id in self._context_hydrated:
            # 冷启动只装载了压缩边界之后；边界后的技能恢复行带着之前加载过的全部技能。
            messages = without_superseded(self._context.get_all(session_id))
        else:
            messages = without_superseded(await self._store.list_for_session(session_id))
        self._skill_tracker.hydrate_if_absent(session_id, reconstruct_invoked(messages))

    def _record_composer_invokes(
        self,
        session_id: str,
        composer_context: ComposerInjectionResult | None,
    ) -> None:
        if composer_context is None:
            return
        for item in composer_context.invoked_skills:
            self._skill_tracker.record(
                session_id,
                item.skill_id,
                source=item.source,
                version=item.version,
            )

    async def _fetch_skills_catalog(
        self,
        query: str,
        session_id: str,
        *,
        user_context: dict | None = None,
    ) -> str:
        """Resolve the deterministic L1 skills catalog for this session."""
        import inspect

        del session_id
        if self._skills_catalog_hook is None:
            return ""
        preloaded = (user_context or {}).get("_ports", {}).get("user_skill_summaries")
        try:
            params = inspect.signature(self._skills_catalog_hook).parameters
            accepts_skills = "skills" in params
            if inspect.iscoroutinefunction(self._skills_catalog_hook):
                if accepts_skills:
                    render = await self._skills_catalog_hook(query, skills=preloaded)
                else:
                    render = await self._skills_catalog_hook(query)
            elif accepts_skills:
                render = await asyncio.to_thread(self._skills_catalog_hook, query, skills=preloaded)
            else:
                render = await asyncio.to_thread(self._skills_catalog_hook, query)
        except Exception:
            logger.warning("skills catalog hook failed", exc_info=True)
            return ""
        return (render.text or "").strip()

    async def _persist_skill_restore(self, session_id: str) -> UnifiedMessage | None:
        invoked = self._skill_tracker.list_invoked(session_id)
        content = format_invoked_skills_restore(invoked)
        if not content:
            return None
        message = UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.USER_INPUT,
            content=content,
            display_content="",
            metadata={
                SKILL_RESTORE_META: True,
                "invoked": [item.to_dict() for item in invoked],
            },
            message_index=await self._store.next_index(session_id),
        )
        await self._store.append(message)
        self._context.append(message)
        return message

    async def _persist_todo_restore(
        self,
        session_id: str,
        user_context: dict | None,
    ) -> UnifiedMessage | None:
        if not is_user_facing_chat_session_id(session_id):
            return None
        user_id = str((user_context or {}).get("user_id") or "").strip()
        if not user_id:
            return None
        active = self._context.get_for_llm(session_id, active_only=True)
        if any(
            msg.message_type == MessageType.TOOL_RESULT
            and msg.tool_name == "todo_write"
            and not msg.is_error
            for msg in active[1:]
        ):
            return None
        items = TodoService(storage_root=self._storage_root).read(
            conversation_scope(user_id=user_id, session_id=session_id)
        )
        stale = _todos_predate_recent_user_turn(items, self._context.get_all(session_id))
        content = format_todo_restore(items, stale=stale)
        if not content:
            return None
        message = UnifiedMessage(
            session_id=session_id,
            message_type=MessageType.USER_INPUT,
            content=content,
            display_content="",
            metadata={TODO_RESTORE_META: True},
            message_index=await self._store.next_index(session_id),
        )
        await self._store.append(message)
        self._context.append(message)
        return message

    def _enrich_user_context(self, user_context: dict | None, user_input: str) -> dict:
        data = dict(user_context or {})
        if "workspace_scope" not in data:
            if data.get("project_id"):
                # 项目会话的成员盘只能由鉴权层按成员身份解析后显式传入。
                raise ValueError("project sessions require an explicit member workspace_scope")
            user_id = str(data.get("user_id") or "anonymous")
            session_id = data.get("session_id")
            data["workspace_scope"] = (
                session_scope(user_id, str(session_id)) if session_id else user_scope(user_id)
            )
        data.setdefault("storage_root", self._storage_root)
        # Expose the session's message store so expand_tool_result can retrieve
        # collapsed tool outputs by id (strictly scoped to this session).
        ports = dict(data.get("_ports") or {})
        for key, value in self._ports.items():
            ports.setdefault(key, value)
        ports.setdefault("message_store", self._store)
        if self._memory is not None:
            static_mem = (
                self._execution_spec.memory_access
                if (self._execution_spec is not None and self._memory_access_provider is None)
                else None
            )
            if static_mem == "none":
                ports.pop(PORT_MEMORY, None)
            elif static_mem == "read_only":
                ports.setdefault(
                    PORT_MEMORY,
                    self._memory
                    if isinstance(self._memory, ReadOnlyMemoryPort)
                    else ReadOnlyMemoryPort(self._memory),
                )
            else:
                ports.setdefault(PORT_MEMORY, self._memory)
        if self._image_cache is not None:
            ports.setdefault("image_cache", self._image_cache)
        ports.setdefault("multimodal_config", self._config.multimodal)
        if self._image_gen_client is not None:
            ports.setdefault("image_gen", self._image_gen_client)
        if self._image_catalog is not None:
            ports.setdefault("image_catalog", self._image_catalog)
        if self._image_raster is not None:
            ports.setdefault("image_raster", self._image_raster)
        data["_ports"] = ports
        return data

    def _sticky_model_for(self, session_id: str) -> str | None:
        """Return the latest active-history assistant model id so Auto stays cache-sticky."""
        return self._model_selector.sticky_model_for(
            self._context.get_for_llm(session_id, active_only=True)
        )

    async def preview_resolved_model(
        self,
        *,
        session_id: str,
        user_input: str,
        user_context: dict | None = None,
        attachments: list[WorkspaceAttachment] | None = None,
        include_history: bool = True,
        tools: Sequence[Tool] | None = None,
    ):
        if tools is None:
            registry, _ = self.prepare_turn_tools(user_context=user_context)
            effective_tools = registry.list()
        else:
            effective_tools = list(tools)
        active_history = None
        if include_history:
            await self._ensure_context(session_id)
            active_history = self._context.get_for_llm(session_id, active_only=True)
        return await self._model_selector.preview_resolved_model(
            session_id=session_id,
            user_input=user_input,
            system_prompt=self._system_prompt,
            config=self._config,
            effective_tools=effective_tools,
            user_context=user_context,
            attachments=list(attachments or []),
            active_history=active_history,
        )

    def _model_image_limits(self, resolved: ResolvedModel | None) -> tuple[bool, int | None]:
        return self._model_selector.image_limits(resolved)

    def _model_accepts_images(self, resolved: ResolvedModel | None) -> bool:
        return self._model_selector.accepts_images(resolved)

    async def _adopt_committed_user_message(
        self, ctx: QueryContext, committed: UnifiedMessage
    ) -> UnifiedMessage:
        """Bind an already-persisted replacement user message into in-memory turn context."""
        adopted = committed.model_copy(update={"content": ctx.user_input})
        if ctx.user_input != committed.content:
            updater = getattr(self._store, "update_content", None)
            if callable(updater):
                await updater(ctx.session_id, committed.id, ctx.user_input)
        ctx.origin_message_id = adopted.id
        ctx.origin_generation = turn_generation(adopted)
        existing = [item for item in self._context.get_all(ctx.session_id) if item.id != adopted.id]
        self._context.clear(ctx.session_id)
        for item in existing:
            self._context.append(item)
        self._context.append(adopted)
        return adopted

    async def _append_user_message(self, ctx: QueryContext) -> UnifiedMessage:
        index = await self._store.next_index(ctx.session_id)
        display = ctx.display_user_input if ctx.display_user_input is not None else ctx.user_input
        metadata: dict = dict(ctx.replace_metadata)
        nested = dict(metadata.get("data") or {})
        if ctx.composer_mentions:
            nested["composer_mentions"] = list(ctx.composer_mentions)
        if ctx.attachments:
            nested["attachments"] = [item.to_payload() for item in ctx.attachments]
        origin = _normalize_input_origin(ctx.input_origin) or _normalize_input_origin(
            nested.get("input_origin") if isinstance(nested.get("input_origin"), str) else None
        )
        if origin:
            nested["input_origin"] = origin
        elif "input_origin" in nested:
            nested.pop("input_origin", None)
        if nested:
            metadata["data"] = nested
        else:
            metadata.pop("data", None)
        preset_id = ctx.preset_user_message_id
        message = UnifiedMessage(
            **({"id": preset_id} if preset_id else {}),
            session_id=ctx.session_id,
            message_type=MessageType.USER_INPUT,
            content=ctx.user_input,
            display_content=display,
            metadata=metadata,
            message_index=index,
        )
        ctx.origin_message_id = message.id
        ctx.origin_generation = turn_generation(message)
        await self._store.append(message)
        self._context.append(message)
        return message

    def _append_ephemeral_user_message(self, ctx: QueryContext) -> None:
        """LLM-only user turn (not persisted, not shown as a user bubble)."""
        display = ctx.display_user_input if ctx.display_user_input is not None else ctx.user_input
        content = ctx.user_input
        if (
            ctx.is_job_wake
            and ctx.memory_access == "none"
            and any(tool.name == MEMORY_TOOL_NAME for tool in ctx.tools)
        ):
            reminder = wrap_system_reminder(
                "Background job wake turn: personal memory access is disabled for this turn — "
                "do not call `memory_remember`."
            )
            content = f"{content}\n\n{reminder}" if content else reminder
        self._context.append(
            UnifiedMessage(
                session_id=ctx.session_id,
                message_type=MessageType.USER_INPUT,
                content=content,
                display_content=display,
                metadata={"source": JOB_CALLBACK_SOURCE, "ephemeral": True},
            )
        )

    def _build_deferred_pool(
        self,
        composer_context: ComposerInjectionResult | None,
    ) -> DeferredToolPool:
        """Build this turn's DeferredToolPool from sticky mounts and @-mentions."""
        return self._mounts.build_deferred_pool(
            composer_context,
            mcp_invoker=self._mcp_invoker,
        )

    def _mcp_enabled(self) -> bool:
        """Return True when runtime MCP invocation is configured and enabled."""
        if self._mcp_invoker is None:
            return False
        if getattr(self._mcp_invoker, "available", True) is False:
            return False
        cfg = getattr(self._mcp_invoker, "config", None)
        return not (cfg is not None and getattr(cfg, "enabled", True) is False)

    def prepare_turn_tools(
        self,
        *,
        user_context: dict[str, Any] | None,
        composer_context: ComposerInjectionResult | None = None,
        tools: list[Tool] | None = None,
        project_id: str | None = None,
        session_id: str | None = None,
        is_job_wake: bool = False,
        memory_access: str | None = None,
    ) -> PreparedTurnTools:
        """Freeze the top-level tool set once. Only the turn-local pool may grow."""
        prepared = TurnToolAssembler.prepare(
            base_registry=self._registry,
            mounts=self._mounts,
            user_context=user_context,
            default_ports=self._ports,
            composer_context=composer_context,
            tools=tools,
            project_id=project_id,
            mcp_invoker=self._mcp_invoker,
            mcp_enabled=self._mcp_enabled(),
        )
        sid = (
            session_id
            if session_id is not None
            else str((user_context or {}).get("session_id") or "")
        )
        # Prefix tool schema stays session-stable; job_wake enforces memory denial at runtime.
        del is_job_wake
        if memory_access in {"none", "read_only", "read_write"}:
            effective_mem: str | None = memory_access
        elif sid or self._execution_spec is not None or self._memory_access_provider is not None:
            effective_mem = self._effective_memory_access(
                sid,
                dict(user_context or {}),
                is_job_wake=False,
            )
        else:
            effective_mem = None
        if effective_mem is None:
            return prepared
        shaped_registry = self._apply_memory_access_to_registry(
            prepared.registry,
            effective_mem,
            explicit_tools_override=tools is not None,
            ports=(user_context or {}).get("_ports"),
        )
        if shaped_registry is prepared.registry:
            return prepared
        return PreparedTurnTools(
            registry=shaped_registry,
            deferred_pool=prepared.deferred_pool,
            allows_dynamic_mounts=prepared.allows_dynamic_mounts,
        )

    def _build_query_registry(
        self,
        composer_context: ComposerInjectionResult | None,
        tools: list[Tool] | None,
        *,
        deferred_pool: DeferredToolPool | None = None,
        is_project_session: bool = False,
        policy: Any | None = None,
    ) -> ToolRegistry:
        del composer_context
        return TurnToolAssembler.build_registry(
            base_registry=self._registry,
            tools=tools,
            deferred_pool=deferred_pool,
            is_project_session=is_project_session,
            policy=policy or self._ports.get("policy_evaluator"),
            mcp_enabled=self._mcp_enabled(),
        )

    def _build_loop(
        self,
        registry: ToolRegistry | None = None,
        *,
        assembler: ContextAssembler | None = None,
        config: OrchestrationConfig | None = None,
        compactor: SessionCompactor | None = None,
    ) -> IterationLoop:
        active_config = config or self._config
        active_compactor = compactor or self._compactor
        effective_registry = registry or self._registry
        assembler = assembler or ContextAssembler(context=self._context, config=active_config)
        caller = LlmCaller(
            pool=self._llm_pool,
            router=self._model_router,
            catalog=self._model_catalog,
            default_model=self._model,
            config=active_config,
            usage_meter=self._usage_meter,
            storage_root=self._storage_root,
            image_cache=self._image_cache,
            context=self._context,
        )
        vision = VisionAnalyzer(
            pool=self._llm_pool,
            catalog=self._model_catalog,
            router=self._model_router,
            config=active_config.multimodal,
            store=self._store,
            context=self._context,
            storage_root=self._storage_root,
            image_cache=self._image_cache,
            usage_meter=self._usage_meter,
        )
        parser = ResponseParser(config=active_config)
        repair = TruncationRepair()
        executor = ToolExecutor(
            registry=effective_registry,
            store=self._store,
            context=self._context,
            storage_root=self._storage_root,
            permission_hook=self._permission_hook,
            skill_usage_hook=self._skill_usage_hook,
            skill_tracker=self._skill_tracker,
            multimodal_config=active_config.multimodal,
            image_cache=self._image_cache,
            compression_config=active_config.compression,
        )
        return IterationLoop(
            assembler=assembler,
            caller=caller,
            parser=parser,
            repair=repair,
            executor=executor,
            store=self._store,
            context=self._context,
            config=active_config,
            overflow_recover=lambda c: self._recover_semantic_overflow(
                c, config=active_config, compactor=active_compactor
            ),
            vision=vision,
        )


def _compaction_model_override(ctx: QueryContext) -> str | None:
    """Pin compaction to the active turn's resolved model so KV cache stays warm.

    Prefers ``ctx.resolved_model`` first so both Auto mode (including literal
    ``"auto"`` overrides) and post-L3 fallback turns stay on the warm model.
    """
    resolved = ctx.resolved_model
    if (
        resolved is not None
        and resolved.provider_id != "scripted"
        and "scripted" not in resolved.route_reason
        and resolved.route_reason != "platform_fallback"
    ):
        return resolved.selection_id
    override = (ctx.model_override or "").strip()
    if override and override.lower() != "auto":
        return override
    return None


def _manual_compaction_model_override(
    ctx: QueryContext,
    active: list[UnifiedMessage],
) -> str | None:
    """For manual /compact in Auto mode, prefer the session's last live model over preview."""
    override = (ctx.model_override or "").strip()
    if override and override.lower() != "auto":
        return override
    for msg in reversed(active):
        if msg.message_type == MessageType.ASSISTANT_RESPONSE:
            model_id = str(msg.metadata.get("model_id") or "").strip()
            if model_id:
                return model_id
    return _compaction_model_override(ctx)


def _todos_predate_recent_user_turn(
    items: list[Any],
    transcript: list[UnifiedMessage],
) -> bool:
    """True when open todos were last updated before a newer real user turn."""
    from datetime import UTC, datetime

    latest_todo_ts: datetime | None = None
    for item in items:
        raw = str(getattr(item, "updated_at", "") or "").strip()
        if not raw:
            continue
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        if latest_todo_ts is None or parsed > latest_todo_ts:
            latest_todo_ts = parsed
    if latest_todo_ts is None:
        return False
    # If a real user turn occurred strictly after the last todo_write (allowing a
    # small clock/test tolerance), mark the restored checklist as potentially stale.
    for msg in reversed(transcript):
        if (
            msg.message_type == MessageType.USER_INPUT
            and not is_model_only_metadata(msg.metadata)
            and msg.metadata.get("source") != JOB_CALLBACK_SOURCE
            and msg.created_at is not None
        ):
            msg_ts = msg.created_at
            if msg_ts.tzinfo is None:
                msg_ts = msg_ts.replace(tzinfo=UTC)
            return (msg_ts - latest_todo_ts).total_seconds() > 60.0
    return False


_policy_allows_dynamic_mcp = policy_allows_dynamic_mcp
