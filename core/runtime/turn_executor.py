"""Headless per-turn execution lifecycle (RT-3.2).

Zero FastAPI / Starlette / HTTP dependencies. Orchestrates run ledger tracking,
Composer/MCP/pack preparation, ``QuerySession`` streaming via ``TurnEventEmitter``,
HITL permission resolution, snapshot hydration, and session auto-titling.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from core.agents import AgentManager
from core.agents.repository import AgentConfigRepository
from core.auth.errors import AuthError
from core.auth.permissions import ALWAYS_CONFIRM_TOOLS, TurnAuthRevokedError
from core.auth.tool_allowlist import SCOPE_GLOBAL, SCOPE_SESSION, ToolAllowlistPort
from core.config.models import OrchestrationConfig
from core.filesystem.quota import StorageQuotaService, WorkspaceWriteMarker
from core.hpc import HpcJobIndexService
from core.llm.errors import NoModelAvailableError
from core.llm.personal import ModelAccessError
from core.media.attachments import WorkspaceAttachment
from core.messages.history import HistoryPage
from core.messages.models import MessageType as CoreMessageType
from core.messages.models import UnifiedMessage
from core.messages.ownership import ExecutionOwnership, ExecutionOwnershipLostError
from core.monitoring import get_logger
from core.projects.models import Project, ProjectAccessPolicy, ProjectMember, ProjectState
from core.projects.repository import ProjectRepository
from core.projects.shared_files import SharedFileService
from core.providers.hpc import HpcClient
from core.providers.remote_compute import RemoteComputeProvider
from core.resources import (
    ResourceRepository,
    ResourceResolver,
    SlashCommandError,
    SlashCommandRegistry,
)
from core.resources.plugin_pack_opt_ins import PluginPackOptInStore
from core.runtime.active import ActiveQueryRegistry
from core.runtime.actor import AccessGuard, ActorContext
from core.runtime.events import StreamPublisher
from core.runtime.permissions import PermissionBroker
from core.runtime.runs import (
    AgentRun,
    AgentRunRepository,
    AgentRunState,
    RunFinalization,
    RunLifecycle,
    new_agent_run_id,
)
from core.runtime.snapshot import SessionSnapshotBuilder
from core.runtime.stream_sink import TurnEventEmitter, resolved_model_payload
from core.runtime.title import SessionTitleMixin, _session_language
from core.runtime.turn_outcome import (
    TurnOutcomeProjector,
    adjudicate_turn_outcome,
    classify_turn_exception,
)
from core.runtime.turn_preparer import TurnPreparerMixin, _strip_query_slash_prefix
from core.session.ids import ChatSessionId
from core.session.repository import SessionRepository
from core.skills.visibility import resolve_user_visible_skills_with_scope
from core.tools.base import PORT_SESSION_REPO, CancelSignal
from core.tools.paths import WorkspaceScope, session_scope

if TYPE_CHECKING:
    from core.orchestration.query_session import QuerySession

logger = get_logger(__name__)
_resolved_model_payload = resolved_model_payload


class TurnExecutor(TurnPreparerMixin, SessionTitleMixin):
    """Canonical headless per-turn executor shared by Web BFF, Desktop, and background tasks."""

    def __init__(
        self,
        *,
        sessions: SessionRepository,
        permission_bridge: PermissionBroker,
        projects: ProjectRepository | None = None,
        agent_manager: AgentManager | None = None,
        agent_repo: AgentConfigRepository | None = None,
        hpc_client: HpcClient | None = None,
        hpc_job_index: HpcJobIndexService | None = None,
        publisher: StreamPublisher | None = None,
        resource_resolver: ResourceResolver | None = None,
        slash_commands: SlashCommandRegistry | None = None,
        resources: ResourceRepository | None = None,
        permission_allowlist: ToolAllowlistPort | None = None,
        active_queries: ActiveQueryRegistry | None = None,
        agent_runs: AgentRunRepository | None = None,
        instance_id: str = "",
        is_single_instance: bool = True,
        run_stale_after_seconds: int = 60,
        fanout: Any | None = None,
        orchestration_config_provider: Callable[[], OrchestrationConfig] | None = None,
        refresh_config: Callable[[], Awaitable[Any]] | None = None,
        skill_catalog: Any | None = None,
        user_skill_prefs: Any | None = None,
        user_skill_revisions: Any | None = None,
        community_skills: Any | None = None,
        job_wake: Any | None = None,
        max_sticky_mcp: int = 5,
        plugin_pack_opt_ins: PluginPackOptInStore | None = None,
        plugin_pack_oauth: Any | None = None,
        plugin_pack_registry: Any | None = None,
        shared_files: SharedFileService | None = None,
        storage_quota: StorageQuotaService | None = None,
        remote_compute: RemoteComputeProvider | None = None,
        resource_secrets: Any | None = None,
    ) -> None:
        self._sessions = sessions
        self._max_sticky_mcp = max(1, int(max_sticky_mcp))
        self._projects = projects
        self._permission_bridge = permission_bridge
        self._agent_manager = agent_manager
        self._agent_repo = agent_repo
        self._hpc_client = hpc_client
        self._hpc_job_index = hpc_job_index
        self._publisher = publisher or StreamPublisher()
        self._resource_resolver = resource_resolver
        self._slash_commands = slash_commands
        self._resources = resources
        self._permission_allowlist = permission_allowlist
        self._active_queries = active_queries
        self._agent_runs = agent_runs
        self._lifecycle = RunLifecycle(agent_runs) if agent_runs is not None else None
        self._instance_id = instance_id
        self._run_stale_after_seconds = max(1, int(run_stale_after_seconds))
        self._is_single_instance = bool(is_single_instance)
        self._fanout = fanout
        self._orchestration_config_provider = orchestration_config_provider
        self._refresh_config = refresh_config
        self._skill_catalog = skill_catalog
        self._user_skill_prefs = user_skill_prefs
        self._user_skill_revisions = user_skill_revisions
        self._community_skills = community_skills
        self._job_wake = job_wake
        self._plugin_pack_opt_ins = plugin_pack_opt_ins
        self._plugin_pack_oauth = plugin_pack_oauth
        self._plugin_pack_registry = plugin_pack_registry
        self._shared_files = shared_files
        self._storage_quota = storage_quota
        self._remote_compute = remote_compute
        self._resource_secrets = resource_secrets
        self._member_reaper: Callable[[WorkspaceScope], Awaitable[bool]] | None = None
        self._dream_activity_hook: Callable[[str], Awaitable[None]] | None = None
        self._preferences_sync_hook: Callable[[str, dict[str, Any]], None] | None = None
        self._snapshots = SessionSnapshotBuilder(
            sessions=self._sessions,
            publisher=self._publisher,
            permission_bridge=self._permission_bridge,
            active_queries=self._active_queries,
            fanout=self._fanout,
            agent_runs=self._agent_runs,
            agent_manager=self._agent_manager,
            projects=self._projects,
            is_single_instance=self._is_single_instance,
            instance_id=self._instance_id,
            run_stale_after_seconds=self._run_stale_after_seconds,
            mounted_mcp_loader=self._mounted_mcp_payload,
        )
        self._projector = TurnOutcomeProjector(
            sessions=self._sessions,
            publisher=self._publisher,
            permission_bridge=self._permission_bridge,
            active_queries=self._active_queries,
            agent_runs=self._agent_runs,
            fanout=self._fanout,
            storage_quota=self._storage_quota,
        )

    @property
    def snapshot_builder(self) -> SessionSnapshotBuilder:
        """Read-side snapshot projector composed onto this executor."""
        return self._snapshots

    @property
    def projector(self) -> TurnOutcomeProjector:
        """Post-commit turn outcome projector composed onto this executor."""
        return self._projector

    def set_preferences_sync_hook(self, hook: Callable[[str, dict[str, Any]], None] | None) -> None:
        """Notify SessionRuntime cache when in-turn slash commands persist preferences."""
        self._preferences_sync_hook = hook

    def set_job_wake(self, job_wake: Any) -> None:
        self._job_wake = job_wake

    def set_instance_id(self, instance_id: str) -> None:
        """Keep ``agent_runs.instance_id`` aligned after startup env resolution."""
        if instance_id:
            self._instance_id = instance_id
            self._snapshots.set_instance_id(instance_id)

    def set_single_instance(self, is_single_instance: bool) -> None:
        """Record whether this process is the sole API instance (memory vs redis)."""
        self._is_single_instance = bool(is_single_instance)
        self._snapshots.set_single_instance(self._is_single_instance)

    def set_dream_activity_hook(self, hook: Callable[[str], Awaitable[None]] | None) -> None:
        """Notify Dream watermark on completed user turns."""
        self._dream_activity_hook = hook
        self._projector.set_dream_activity_hook(hook)

    def set_member_reaper(self, reaper: Callable[[WorkspaceScope], Awaitable[bool]]) -> None:
        """``ProjectLifecycleService.reap_revoked_member_disk``（组合根晚绑定）。"""
        self._member_reaper = reaper
        self._projector.set_member_reaper(reaper)

    def set_max_sticky_mcp(self, value: int) -> None:
        """Hot-reload from platform key ``mcp.max_sticky_servers``."""
        self._max_sticky_mcp = max(1, int(value))

    async def handle_query(
        self,
        *,
        query_session: QuerySession,
        chat_id: ChatSessionId,
        user_id: str,
        content: str,
        user_context: dict[str, Any],
        send: Any,
        reply: Any = None,
        cancel_signal: CancelSignal | None = None,
        composer_context: dict[str, Any] | None = None,
        attachments: list[WorkspaceAttachment] | None = None,
        username: str = "",
        persist_user_message: bool = True,
        before_stream: Any = None,
        client_message_id: str | None = None,
        replace_metadata: dict | None = None,
        input_origin: str | None = None,
        committed_user_message: UnifiedMessage | None = None,
        accepted_run_id: str | None = None,
        occupancy_id: str | None = None,
        ownership_generation: int | None = None,
        on_turn_settled: Callable[[], None] | None = None,
        on_turn_settling: Callable[[], None] | None = None,
        on_user_message_persisted: Callable[[], None] | None = None,
        on_turn_finished: Callable[[AgentRunState], Awaitable[None]] | None = None,
    ) -> None:
        """Run one turn. ``on_turn_settled`` frees the session before ``query_done``.

        A client may send the next query the moment it sees ``query_done``; the
        title pass that follows must not hold the session.
        """
        correlation_id = f"q_{uuid4().hex[:12]}"
        settled = False
        outcome_decided = False
        decided_state: AgentRunState | None = None
        finished_notified = False

        async def settle() -> None:
            # 只跑一次：会话放行后下一轮可能已挂上 MCP，再释放会拆掉别人的连接。
            nonlocal settled
            if settled:
                return
            settled = True
            still_owns = (
                self._active_queries is None
                or not occupancy_id
                or self._active_queries.holds_ownership(str(chat_id), occupancy_id=occupancy_id)
            )
            if still_owns:
                await self._release_query_mcp_session(str(chat_id))
            if on_turn_settled is not None:
                on_turn_settled()

        def mark_settling() -> None:
            if on_turn_settling is not None:
                on_turn_settling()
            elif self._active_queries is not None:
                self._active_queries.mark_settling(str(chat_id))

        def mark_outcome_decided(state: AgentRunState | None = None) -> None:
            nonlocal outcome_decided, decided_state
            outcome_decided = True
            if state is not None:
                decided_state = state

        async def notify_finished(state: AgentRunState) -> None:
            nonlocal finished_notified
            if finished_notified or on_turn_finished is None:
                return
            finished_notified = True
            await on_turn_finished(state)

        try:
            await self._handle_query_body(
                correlation_id=correlation_id,
                settle=settle,
                mark_settling=mark_settling,
                mark_outcome_decided=mark_outcome_decided,
                query_session=query_session,
                chat_id=chat_id,
                user_id=user_id,
                content=content,
                user_context=user_context,
                send=send,
                reply=reply,
                cancel_signal=cancel_signal,
                composer_context=composer_context,
                attachments=attachments,
                username=username,
                persist_user_message=persist_user_message,
                before_stream=before_stream,
                client_message_id=client_message_id,
                replace_metadata=replace_metadata,
                input_origin=input_origin,
                committed_user_message=committed_user_message,
                accepted_run_id=accepted_run_id,
                occupancy_id=occupancy_id,
                ownership_generation=ownership_generation,
                on_user_message_persisted=on_user_message_persisted,
                notify_finished=notify_finished,
            )
        except asyncio.CancelledError:
            active_entry = (
                self._active_queries.get(str(chat_id)) if self._active_queries is not None else None
            )
            cancel_run_id = accepted_run_id or (
                active_entry.run_id if active_entry and active_entry.run_id else correlation_id
            )
            mark_settling()
            if not outcome_decided:
                cancel_state = (
                    AgentRunState.INTERRUPTED
                    if cancel_signal is not None and cancel_signal.reason == "process_restart"
                    else AgentRunState.CANCELLED
                )
                mark_outcome_decided(cancel_state)
                if accepted_run_id and self._lifecycle is not None:
                    eff_occ = occupancy_id or (
                        active_entry.occupancy_id if active_entry is not None else ""
                    )
                    eff_gen = (
                        ownership_generation
                        if ownership_generation is not None
                        else (active_entry.generation if active_entry is not None else 0)
                    )
                    await asyncio.shield(
                        self.finalize_accepted_run(
                            accepted_run_id,
                            chat_id=str(chat_id),
                            occupancy_id=eff_occ,
                            generation=eff_gen,
                            state=cancel_state,
                            outcome_reason=(
                                cancel_signal.reason
                                if cancel_signal is not None and cancel_signal.reason
                                else cancel_state.value
                            ),
                            send=send,
                        )
                    )
                else:
                    await send(
                        self._publisher.run_state(
                            session_id=str(chat_id),
                            run_id=cancel_run_id,
                            state="cancelled",
                        )
                    )
            await settle()
        finally:
            await settle()
            if not finished_notified and decided_state is not None:
                await notify_finished(decided_state)

    async def _handle_query_body(
        self,
        *,
        correlation_id: str,
        settle: Callable[[], Awaitable[None]],
        mark_settling: Callable[[], None],
        mark_outcome_decided: Callable[..., None],
        notify_finished: Callable[[AgentRunState], Awaitable[None]] | None = None,
        query_session: QuerySession,
        chat_id: ChatSessionId,
        user_id: str,
        content: str,
        user_context: dict[str, Any],
        send: Any,
        reply: Any = None,
        cancel_signal: CancelSignal | None = None,
        composer_context: dict[str, Any] | None = None,
        attachments: list[WorkspaceAttachment] | None = None,
        username: str = "",
        persist_user_message: bool = True,
        before_stream: Any = None,
        client_message_id: str | None = None,
        replace_metadata: dict | None = None,
        input_origin: str | None = None,
        committed_user_message: UnifiedMessage | None = None,
        accepted_run_id: str | None = None,
        occupancy_id: str | None = None,
        ownership_generation: int | None = None,
        on_user_message_persisted: Callable[[], None] | None = None,
    ) -> None:
        if before_stream is None and persist_user_message and self._job_wake is not None:
            self._job_wake.reset(str(chat_id))
            await self._job_wake.deliver_deferred_for_user_query(str(chat_id), query_session)
        if self._active_queries is not None:
            self._active_queries.set_correlation(str(chat_id), correlation_id)
        if self._refresh_config is not None:
            await self._refresh_config()
        if self._orchestration_config_provider is not None:
            turn_orch = self._orchestration_config_provider()
            query_session.apply_orchestration_config(turn_orch)
            user_context = {
                **dict(user_context or {}),
                "_turn_default_permission_level": turn_orch.default_permission_level,
            }
        active_entry_init = (
            self._active_queries.get(str(chat_id)) if self._active_queries is not None else None
        )
        eff_occ_init = occupancy_id or (
            active_entry_init.occupancy_id if active_entry_init is not None else ""
        )
        eff_gen_init = (
            ownership_generation
            if ownership_generation is not None
            else (active_entry_init.generation if active_entry_init is not None else 0)
        )

        async def _close_pre_activation(
            *,
            state: AgentRunState,
            reason: str,
            error_payload: dict[str, Any] | None = None,
            target_send: Any | None = None,
            persist_error_code: str | None = None,
        ) -> None:
            mark_settling()
            mark_outcome_decided(state)
            emit_fn = target_send if target_send is not None else send
            if accepted_run_id and self._lifecycle is not None:
                await asyncio.shield(
                    self.finalize_accepted_run(
                        accepted_run_id,
                        chat_id=str(chat_id),
                        occupancy_id=eff_occ_init,
                        generation=eff_gen_init,
                        state=state,
                        outcome_reason=reason,
                        send=emit_fn,
                        error_payload=error_payload,
                        persist_error_code=persist_error_code,
                    )
                )
                return
            await emit_fn(
                self._publisher.run_state(
                    session_id=str(chat_id),
                    run_id=accepted_run_id or correlation_id,
                    state=state.value,
                    error=error_payload if state is AgentRunState.FAILED else None,
                )
            )

        project_id = user_context.get("project_id")
        member: ProjectMember | None = None
        project: Project | None = None
        if project_id is not None and self._projects is not None:
            member = await self._projects.get_member(str(project_id), user_id)
            project = await self._projects.find_by_id(str(project_id))
            if (
                member is None
                or project is None
                or project.state != ProjectState.ACTIVE
                or not ProjectAccessPolicy.can_write(member)
            ):
                emit_err = reply if reply is not None else send
                await _close_pre_activation(
                    state=AgentRunState.FAILED,
                    reason="forbidden",
                    error_payload={"code": "forbidden", "message": "project access denied"},
                    target_send=emit_err,
                )
                return
            # 项目会话的 /workspace 落在本人成员盘。
            member_disk = member.workspace_scope()
            user_context = {
                **user_context,
                "workspace_scope": member_disk,
                "project_name": project.name,
            }
        # Prior query may have left subagent EventLog rows stuck in running
        # (disconnect / incomplete cancel). Reclaim quietly — interrupt already
        # persists cancelled tool_results into history; do not WS-append onto
        # this new turn (would pin stale cards in the wrong place).
        await self._reclaim_running_subagent_runs(
            chat_id,
            scope=user_context.get("workspace_scope") or session_scope(user_id, str(chat_id)),
            reason="superseded by new query",
            send=None,
        )

        ports = dict(user_context.get("_ports") or {})
        if member is not None and self._shared_files is not None:
            member_project_id = member.project_id

            async def _current_member() -> ProjectMember | None:
                if self._projects is None:
                    return None
                return await self._projects.get_member(member_project_id, user_id)

            ports["shared_files"] = self._shared_files
            ports["project_member"] = _current_member
        if self._skill_catalog is not None:
            ports["skill_catalog"] = self._skill_catalog
        if self._user_skill_revisions is not None:
            ports["user_skill_revisions"] = self._user_skill_revisions
        workspace_writes = WorkspaceWriteMarker()
        ports["workspace_writes"] = workspace_writes
        if self._storage_quota is not None:
            ports["storage_quota"] = self._storage_quota
        if user_context.get("review_mode"):
            ports[PORT_SESSION_REPO] = self._sessions
            if self._agent_runs is not None:
                ports["agent_runs"] = self._agent_runs
            source_id = user_context.get("review_source_session_id")
            if isinstance(source_id, str) and source_id:
                ports["review_source_session_id"] = source_id
        user_context = {**user_context, "_ports": ports}
        if self._agent_manager is not None:
            ports = dict(user_context.get("_ports") or {})
            ports["agent_manager"] = self._agent_manager
            ports[PORT_SESSION_REPO] = self._sessions
            if self._agent_runs is not None:
                ports["agent_runs"] = self._agent_runs
            ports["is_single_instance"] = self._is_single_instance
            ports["instance_id"] = self._instance_id
            ports["run_stale_after_seconds"] = self._run_stale_after_seconds
            if self._agent_repo is not None:
                ports["agent_repo"] = self._agent_repo
            ports.setdefault("agent_depth", 0)
            user_context = {**user_context, "_ports": ports}
        if self._resources is not None:
            ports = dict(user_context.get("_ports") or {})
            ports["resource_repository"] = self._resources
            user_context = {**user_context, "_ports": ports}
        if self._hpc_job_index is not None:
            ports = dict(user_context.get("_ports") or {})
            ports["hpc_job_index"] = self._hpc_job_index
            user_context = {**user_context, "_ports": ports}
        if self._hpc_client is not None:
            ports = dict(user_context.get("_ports") or {})
            ports["hpc_client"] = self._hpc_client
            user_context = {**user_context, "_ports": ports}
        if self._job_wake is not None:
            ports = dict(user_context.get("_ports") or {})
            ports["hpc_job_watch"] = self._job_wake.watch_hpc
            ports["hpc_job_is_watching"] = self._job_wake.is_watching_hpc
            ports["remote_ssh_job_watch"] = self._job_wake.watch_remote_ssh
            user_context = {**user_context, "_ports": ports}
        if self._remote_compute is not None:
            ports = dict(user_context.get("_ports") or {})
            ports["remote_compute"] = self._remote_compute
            if self._resource_secrets is not None:
                ports["resource_secrets"] = self._resource_secrets
            user_context = {**user_context, "_ports": ports}

        emitter = TurnEventEmitter(
            chat_id=str(chat_id),
            run_id=correlation_id,
            emit=send,
            publisher=self._publisher,
            active_queries=self._active_queries,
            cancel_signal=cancel_signal,
            flush_outbound=lambda: self._flush_outbound(send, chat_id=str(chat_id)),
            on_user_message_persisted=on_user_message_persisted,
        )

        ports = dict(user_context.get("_ports") or {})
        ports["on_agent_message"] = emitter.on_subagent_event
        # Skill × MCP (5.7f): the same activator serves `/skill` invokes here and
        # `skill_get` mid-turn, so both paths mount through QuerySession.
        pack_secrets = await self._user_pack_secrets(user_id)
        activator = self._skill_requirement_activator(
            query_session,
            user_id=user_id,
            opted_pack_ids=pack_secrets.opted,
            pack_credential_refs=pack_secrets.refs,
            session_id=str(chat_id),
        )
        if activator is not None:
            ports["skill_requirement_activator"] = activator
        user_context = {**user_context, "_ports": ports}
        await self._sessions.get_or_create(
            chat_id,
            user_id=user_id,
            project_id=str(project_id) if project_id is not None else None,
        )
        pending_prefs = user_context.get("_pending_preferences")
        if isinstance(pending_prefs, dict) and pending_prefs:
            seed_keys = frozenset({"model_override", "thinking_payload"})
            try:
                updater = getattr(self._sessions, "update_preferences_with_status", None)
                if callable(updater):
                    merged, _ = await updater(str(chat_id), pending_prefs, seed_keys=seed_keys)
                else:
                    merged = await self._sessions.update_preferences(str(chat_id), pending_prefs)
                if self._preferences_sync_hook is not None:
                    self._preferences_sync_hook(str(chat_id), merged)
            except Exception:
                logger.warning("runtime.pending_preferences_flush_failed session=%s", chat_id)
                if self._preferences_sync_hook is not None and hasattr(
                    self._sessions, "get_preferences"
                ):
                    with contextlib.suppress(Exception):
                        self._preferences_sync_hook(
                            str(chat_id), await self._sessions.get_preferences(str(chat_id))
                        )
        resolved_username = str(username or user_context.get("username") or user_id)
        user_context = {
            **{k: v for k, v in user_context.items() if k != "_pending_preferences"},
            "user_id": user_id,
            "username": resolved_username,
            "session_id": str(chat_id),
        }

        if user_context.get("review_mode"):
            injection, command_only = None, False
        else:
            try:
                injection, command_only = await self._prepare_composer_context(
                    composer_context,
                    query_session=query_session,
                    chat_id=chat_id,
                    user_id=user_id,
                    project_id=str(project_id) if project_id is not None else None,
                    send=send,
                    content=content,
                    user_context=user_context,
                    pack_secrets=pack_secrets,
                )
            except (SlashCommandError, ModelAccessError) as exc:
                await _close_pre_activation(
                    state=AgentRunState.FAILED,
                    reason=exc.code or "query_failed",
                    error_payload={"code": exc.code, "message": str(exc)},
                    persist_error_code=exc.code or "query_failed",
                )
                await self._release_query_mcp_session(str(chat_id))
                return
        if command_only:
            await _close_pre_activation(state=AgentRunState.DONE, reason="command_only")
            await self._release_query_mcp_session(str(chat_id))
            return
        if before_stream is not None:
            try:
                await before_stream()
            except Exception as exc:
                from core.orchestration.turn_replace import ReplaceTurnError

                await self._release_query_mcp_session(str(chat_id))
                code = exc.code if isinstance(exc, ReplaceTurnError) else "query_failed"
                await _close_pre_activation(
                    state=AgentRunState.FAILED,
                    reason=code,
                    error_payload={"code": code, "message": str(exc)},
                    persist_error_code=code,
                )
                return
        # Preload DB-backed visible skills once per turn (after plugin_skill_roots
        # are resolved) so L1 Catalog, skill_get, and skill_search do zero disk scan.
        if self._skill_catalog is not None and query_session._storage_root:
            ports = dict(user_context.get("_ports") or {})
            summaries, skill_scope = await resolve_user_visible_skills_with_scope(
                query_session._storage_root,
                catalog_repo=self._skill_catalog,
                prefs_repo=self._user_skill_prefs,
                community_repo=self._community_skills,
                user_id=user_id,
                scope=user_context.get("workspace_scope"),
                extra_roots=ports.get("plugin_skill_roots") or (),
                preloaded_plugin_skills=ports.get("plugin_skill_summaries"),
            )
            ports["user_skill_summaries"] = summaries
            ports["skill_visibility_scope"] = skill_scope
            user_context = {**user_context, "_ports": ports}
        try:
            display_text = content.strip()
            llm_text = _strip_query_slash_prefix(
                composer_context.get("slash_command")
                if isinstance(composer_context, dict)
                else None,
                display_text,
            )
            llm_text = llm_text or (
                # 给模型的提示语，回复语言由 `language_directive` 统一约束，不进 UI 字典。
                "Continue with the resources I referenced."
                if injection is not None and injection.mentions
                else ("Continue with the files I attached." if attachments else content)
            )
            effective_injection = None if user_context.get("review_mode") else injection
            prepared_tools = query_session.prepare_turn_tools(
                user_context=user_context,
                composer_context=effective_injection,
                project_id=project_id,
                session_id=str(chat_id),
                is_job_wake=not persist_user_message,
            )
            resolved = await query_session.preview_resolved_model(
                session_id=str(chat_id),
                tools=prepared_tools[0].list(),
                user_input=llm_text,
                user_context=user_context,
                attachments=attachments,
            )
            resolved_payload = _resolved_model_payload(resolved)
            outcome = AgentRunState.DONE
            outcome_reason = ""
            persisted_run_error = False
            terminal_error: dict[str, Any] | None = None
            run: AgentRun | None = None
            effective_user_message_id: str | None = (
                committed_user_message.id
                if committed_user_message is not None
                else (
                    client_message_id
                    or (f"msg_{uuid4().hex[:12]}" if persist_user_message else None)
                )
            )
            try:
                # A run exists exactly between query_started and query_done, so the
                # observable lifecycle and the persisted index can never disagree.
                run = await self._begin_run(
                    chat_id=str(chat_id),
                    user_id=user_id,
                    project_id=str(project_id) if project_id is not None else None,
                    trigger_source="user" if persist_user_message else "job_wake",
                    accepted_run_id=accepted_run_id,
                    occupancy_id=occupancy_id,
                    ownership_generation=ownership_generation,
                    user_message_id=effective_user_message_id,
                )
                if run is not None:
                    await self._projector.publish_runtime_state(
                        run,
                        state=AgentRunState.RUNNING,
                        phase="running",
                    )
                execution_ownership: ExecutionOwnership | None = None
                ownership_verifier: Callable[[], None] | None = None
                if run is not None:
                    active_entry = (
                        self._active_queries.get(str(chat_id))
                        if self._active_queries is not None
                        else None
                    )
                    if active_entry is not None and (
                        not occupancy_id or active_entry.occupancy_id == occupancy_id
                    ):
                        active_entry.phase = "running"
                    effective_occ = (
                        occupancy_id
                        or (active_entry.occupancy_id if active_entry is not None else "")
                        or run.occupancy_id
                    )
                    effective_gen = (
                        ownership_generation
                        if ownership_generation is not None
                        else (
                            active_entry.generation if active_entry is not None else run.generation
                        )
                    )
                    execution_ownership = ExecutionOwnership(
                        session_id=str(chat_id),
                        run_id=run.run_id,
                        occupancy_id=effective_occ,
                        generation=effective_gen,
                    )
                    if self._active_queries is not None and effective_occ:
                        aq = self._active_queries
                        bound_chat = str(chat_id)
                        bound_run_id = run.run_id

                        def _verify_local_ownership() -> None:
                            if not aq.holds_ownership(
                                bound_chat,
                                occupancy_id=effective_occ,
                                generation=effective_gen or None,
                                run_id=bound_run_id,
                            ):
                                raise ExecutionOwnershipLostError(
                                    f"session {bound_chat} execution ownership revoked",
                                    session_id=bound_chat,
                                    run_id=bound_run_id,
                                    reason="ownership_revoked",
                                )

                        ownership_verifier = _verify_local_ownership
                    user_context = {
                        **user_context,
                        "_ports": {
                            **(user_context.get("_ports") or {}),
                            "run_id": run.run_id,
                            "parent_run_id": run.run_id,
                        },
                    }
                active_run_id = (
                    run.run_id if run is not None else (accepted_run_id or correlation_id)
                )
                await send(
                    self._publisher.run_state(
                        session_id=str(chat_id),
                        run_id=active_run_id,
                        state="running",
                        phase="running",
                        resolved_model=resolved_payload,
                    )
                )
                # 流式执行可能耗时很久，先把首条用户消息落成标题：否则执行期间用户
                # 刷新/重进时，前端列表会把这个无标题会话当成占位会话隐藏掉。
                # 第二阶段 LLM 标题必须在 run.state(done) 之后：否则终稿已上屏，composer
                # 仍停在「正在思考 / 停止」。
                if persist_user_message:
                    title_seed = display_text or (attachments[0].name if attachments else "")
                    await self._set_early_session_title(
                        chat_id=chat_id,
                        text=title_seed,
                        send=send,
                    )
                if resolved is not None and resolved.degraded_from:
                    # 选型阶段就因熔断换了模型：立刻通告，别等到运行期才让用户发现
                    # 回答不是自己点的那个模型给的。
                    await send(
                        self._publisher.session_updated(
                            session_id=str(chat_id),
                            selection=resolved.degraded_from,
                            resolved_model=resolved_payload,
                            degraded_from={"model_id": resolved.degraded_from},
                            route_reason=resolved.route_reason,
                        )
                    )

                emitter.set_run_id(active_run_id)
                async with contextlib.aclosing(
                    query_session.process_query(
                        session_id=str(chat_id),
                        user_input=llm_text,
                        display_user_input=display_text,
                        language=_session_language(user_context),
                        user_context=user_context,
                        cancel_signal=cancel_signal,
                        stream_callback=emitter.on_text_delta,
                        reasoning_callback=emitter.on_reasoning_delta,
                        round_started_callback=emitter.on_round_started,
                        status_callback=emitter.on_status,
                        route_callback=emitter.on_route_degraded,
                        user_message_callback=emitter.on_user_message,
                        composer_context=effective_injection,
                        prepared_tools=prepared_tools,
                        attachments=attachments,
                        resolved_model=resolved,
                        username=username or str(user_id),
                        project_id=str(project_id) if project_id is not None else None,
                        persist_user_message=persist_user_message,
                        preset_user_message_id=(
                            effective_user_message_id
                            if committed_user_message is None and persist_user_message
                            else client_message_id
                        ),
                        replace_metadata=replace_metadata,
                        input_origin=input_origin,
                        committed_user_message=committed_user_message,
                        execution_ownership=execution_ownership,
                        ownership_verifier=ownership_verifier,
                    )
                ) as query_stream:
                    async for message in query_stream:
                        # 取消时仍放行 ToolExecutor._finalize_cancelled 补写的 tool_result，
                        # 以及 process_restart 落盘的终态错误行，其余消息立即止损退出。
                        is_persisted_error = (
                            message.message_type == CoreMessageType.SYSTEM and message.is_error
                        )
                        if (
                            cancel_signal is not None
                            and cancel_signal.cancelled
                            and message.message_type != CoreMessageType.TOOL_RESULT
                            and not is_persisted_error
                        ):
                            break
                        if is_persisted_error:
                            persisted_run_error = True
                        await emitter.on_display_message(message)
            except BaseException as exc:
                if not isinstance(exc, (asyncio.CancelledError, Exception)):
                    raise
                outcome, outcome_reason, terminal_error = classify_turn_exception(
                    exc,
                    cancel_signal=cancel_signal,
                    persisted_run_error=persisted_run_error,
                )
            finally:
                mark_settling()
                if run is None and accepted_run_id and self._lifecycle is not None:
                    mark_outcome_decided(outcome)
                    err_code = (
                        str(terminal_error.get("code") or "query_failed")
                        if isinstance(terminal_error, dict)
                        else None
                    )
                    await asyncio.shield(
                        self.finalize_accepted_run(
                            accepted_run_id,
                            chat_id=str(chat_id),
                            occupancy_id=eff_occ_init,
                            generation=eff_gen_init,
                            state=outcome,
                            outcome_reason=outcome_reason,
                            send=send,
                            error_payload=terminal_error,
                            persist_error_code=(
                                err_code
                                if (outcome is AgentRunState.FAILED and not persisted_run_error)
                                else None
                            ),
                        )
                    )
                    await settle()
                else:
                    decision = await adjudicate_turn_outcome(
                        run=run,
                        correlation_id=accepted_run_id or correlation_id,
                        provisional_state=outcome,
                        outcome_reason=outcome_reason,
                        terminal_error=terminal_error,
                        cancel_signal=cancel_signal,
                        finish_run=lambda r, st, rsn: self._finish_run(
                            r, state=st, outcome_reason=rsn
                        ),
                    )
                    if decision.run is None or decision.transitioned:
                        mark_outcome_decided(decision.state)
                    else:
                        # Run was already finalized externally; leave decided_state unset so
                        # handle_query's finally block does not re-trigger auto-drain.
                        mark_outcome_decided()
                    await self._projector.project(
                        decision,
                        chat_id=chat_id,
                        user_id=user_id,
                        user_context=user_context,
                        workspace_writes=workspace_writes,
                        query_session=query_session,
                        send=send,
                        settle=settle,
                        initial_resolved_payload=resolved_payload,
                        on_turn_published=(
                            (lambda d: notify_finished(d.state))
                            if notify_finished is not None
                            and (decision.run is None or decision.transitioned)
                            else None
                        ),
                        on_title_refresh=(
                            None
                            if (user_context.get("_ports") or {}).get("job_wake_depth") is not None
                            else lambda: self._maybe_update_session_title(
                                chat_id=chat_id,
                                user_context=(
                                    user_context
                                    if user_context.get("username") or not username
                                    else {**user_context, "username": username}
                                ),
                                query_session=query_session,
                                send=send,
                            )
                        ),
                    )
        except ModelAccessError as exc:
            await _close_pre_activation(
                state=AgentRunState.FAILED,
                reason=exc.code or "model_access_denied",
                error_payload={"code": exc.code, "message": str(exc)},
                persist_error_code=exc.code or "query_failed",
            )
        except NoModelAvailableError as exc:
            code = str(exc.code or "no_model_available")
            await _close_pre_activation(
                state=AgentRunState.FAILED,
                reason=code,
                error_payload={"code": code, "message": str(exc)},
                persist_error_code=code,
            )
        except Exception as exc:
            if accepted_run_id and self._lifecycle is not None:
                code = str(getattr(exc, "code", "") or "query_failed")
                await _close_pre_activation(
                    state=AgentRunState.FAILED,
                    reason=code,
                    error_payload={"code": code, "message": str(exc) or code},
                    persist_error_code=code,
                )
                return
            raise

    def _sync_snapshot_refs(self) -> None:
        # Keep composed snapshot builder aligned if callers/tests rebind attributes late.
        self._snapshots._agent_runs = self._agent_runs  # noqa: SLF001
        self._snapshots._agent_manager = self._agent_manager  # noqa: SLF001

    async def build_snapshot(
        self,
        chat_id: ChatSessionId,
        *,
        messages: list[Any] | None = None,
        page: HistoryPage | None = None,
        snapshot_seq: int | None = None,
        seq_before_db: int | None = None,
        epoch_before_db: str | None = None,
        preferences: dict[str, Any] | None = None,
        queued_messages: list[dict[str, Any]] | None = None,
    ):
        self._sync_snapshot_refs()
        return await self._snapshots.build_snapshot(
            chat_id,
            messages=messages,
            page=page,
            snapshot_seq=snapshot_seq,
            seq_before_db=seq_before_db,
            epoch_before_db=epoch_before_db,
            preferences=preferences,
            queued_messages=queued_messages,
            collect_orphans=self._collect_orphan_subagent_runs,
            reclaim_runs=self._reclaim_running_subagent_runs,
        )

    async def build_snapshot_with_epoch(
        self,
        chat_id: ChatSessionId,
        *,
        messages: list[Any] | None = None,
        page: HistoryPage | None = None,
        snapshot_seq: int | None = None,
        seq_before_db: int | None = None,
        epoch_before_db: str | None = None,
        preferences: dict[str, Any] | None = None,
        queued_messages: list[dict[str, Any]] | None = None,
    ) -> tuple[Any, str | None]:
        self._sync_snapshot_refs()
        return await self._snapshots.build_snapshot_with_epoch(
            chat_id,
            messages=messages,
            page=page,
            snapshot_seq=snapshot_seq,
            seq_before_db=seq_before_db,
            epoch_before_db=epoch_before_db,
            preferences=preferences,
            queued_messages=queued_messages,
            collect_orphans=self._collect_orphan_subagent_runs,
            reclaim_runs=self._reclaim_running_subagent_runs,
        )

    async def restore_history(
        self,
        chat_id: ChatSessionId,
        send: Any,
        *,
        messages: list[Any] | None = None,
        page: HistoryPage | None = None,
        on_stream_snapshot: Callable[..., None] | None = None,
    ) -> None:
        self._sync_snapshot_refs()
        await self._snapshots.restore_history(
            chat_id,
            send,
            messages=messages,
            page=page,
            on_stream_snapshot=on_stream_snapshot,
            collect_orphans=self._collect_orphan_subagent_runs,
            reclaim_runs=self._reclaim_running_subagent_runs,
        )

    async def _collect_orphan_subagent_runs(
        self,
        chat_id: ChatSessionId,
        messages: list[Any],
        *,
        anchored: set[str],
        seen_run_ids: set[str],
        event_log_summaries: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        self._sync_snapshot_refs()
        return await self._snapshots._collect_orphan_subagent_runs(  # noqa: SLF001
            chat_id,
            messages,
            anchored=anchored,
            seen_run_ids=seen_run_ids,
            event_log_summaries=event_log_summaries,
        )

    async def _reclaim_running_subagent_runs(
        self,
        chat_id: ChatSessionId,
        *,
        scope: WorkspaceScope,
        reason: str,
        send: Any | None = None,
    ) -> list[dict[str, Any]] | None:
        self._sync_snapshot_refs()
        return await self._snapshots._reclaim_running_subagent_runs(  # noqa: SLF001
            chat_id,
            scope=scope,
            reason=reason,
            send=send,
        )

    async def _latest_subagent_progress_message(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any] | None:
        return await self._snapshots._latest_subagent_progress_message(*args, **kwargs)  # noqa: SLF001

    def _cleanup_idle_notifiers(self, chat_key: str) -> None:
        self._projector.cleanup_idle_notifiers(chat_key)

    async def publish_turn_replaced(self, plan: Any, *, send: Any, chat_id: ChatSessionId) -> None:
        await self._projector.publish_turn_replaced(plan, send=send, chat_id=chat_id)

    async def finalize_accepted_run(
        self,
        run_id: str,
        *,
        chat_id: str,
        occupancy_id: str,
        generation: int,
        state: AgentRunState,
        outcome_reason: str = "",
        send: Any | None = None,
        error_payload: dict[str, Any] | None = None,
        persist_error_code: str | None = None,
    ) -> RunFinalization | None:
        """Conditionally close an unactivated ``accepted`` run for *(occupancy_id, generation)*.

        Leaves already-activated ``running`` runs untouched, preserves committed DB terminal states
        without duplicating notices, and reports ``runtime_unavailable`` when DB cannot confirm.
        """
        if not run_id:
            return None
        if self._lifecycle is None:
            if send is not None:
                with contextlib.suppress(Exception):
                    await send(
                        self._publisher.run_state(
                            session_id=str(chat_id),
                            run_id=run_id,
                            state=state.value,
                            error=error_payload if state is AgentRunState.FAILED else None,
                        )
                    )
            return None
        last_index = 0
        with contextlib.suppress(Exception):
            last_index = await self._sessions.next_message_index(ChatSessionId(str(chat_id)))
        final = await self._lifecycle.finalize_accepted(
            run_id,
            occupancy_id=occupancy_id,
            generation=generation,
            state=state,
            outcome_reason=outcome_reason,
            last_message_index=last_index,
        )
        if final is None:
            return None
        if not final.persisted:
            if send is not None:
                with contextlib.suppress(Exception):
                    await send(
                        self._publisher.run_state(
                            session_id=str(chat_id),
                            run_id=run_id,
                            state=AgentRunState.FAILED.value,
                            error={
                                "code": "runtime_unavailable",
                                "message": "run outcome could not be persisted",
                            },
                        )
                    )
            return final
        if final.state is AgentRunState.RUNNING and not final.transitioned:
            # Executor already activated this run; do not interfere with live execution.
            return final
        if final.transitioned:
            if state is AgentRunState.FAILED and persist_error_code:
                with contextlib.suppress(Exception):
                    from core.messages.db_store import DbMessageStore
                    from core.messages.run_errors import persist_run_error

                    await persist_run_error(
                        DbMessageStore(self._sessions),
                        session_id=str(chat_id),
                        error_code=persist_error_code,
                        run_id=run_id,
                    )
            if final.run is not None:
                with contextlib.suppress(Exception):
                    await self._projector.publish_runtime_state(final.run, state=state)
            if send is not None:
                with contextlib.suppress(Exception):
                    await send(
                        self._publisher.run_state(
                            session_id=str(chat_id),
                            run_id=run_id,
                            state=state.value,
                            error=error_payload if state is AgentRunState.FAILED else None,
                        )
                    )
            return final
        # Another party already committed a terminal state (e.g. external reaper -> interrupted):
        # project DB truth without overwriting or duplicating notices.
        if send is not None:
            with contextlib.suppress(Exception):
                await send(
                    self._publisher.run_state(
                        session_id=str(chat_id),
                        run_id=run_id,
                        state=final.state.value,
                    )
                )
        return final

    async def _begin_run(
        self,
        *,
        chat_id: str,
        user_id: str,
        project_id: str | None,
        trigger_source: str,
        accepted_run_id: str | None = None,
        occupancy_id: str | None = None,
        ownership_generation: int | None = None,
        user_message_id: str | None = None,
    ) -> AgentRun | None:
        if self._lifecycle is None:
            return None
        if (
            occupancy_id
            and self._active_queries is not None
            and not self._active_queries.holds_ownership(chat_id, occupancy_id=occupancy_id)
        ):
            raise ExecutionOwnershipLostError(
                f"ownership lost before starting run for session {chat_id}",
                session_id=chat_id,
                run_id=accepted_run_id or "",
                reason="ownership_lost",
            )
        active_entry = (
            self._active_queries.get(chat_id) if self._active_queries is not None else None
        )
        effective_occ = (
            occupancy_id
            or (active_entry.occupancy_id if active_entry is not None else "")
            or f"occ_{uuid4().hex[:12]}"
        )
        raw_gen = (
            ownership_generation
            if ownership_generation is not None
            else (active_entry.generation if active_entry is not None else 0)
        )
        effective_gen = raw_gen if raw_gen > 0 else 1
        if accepted_run_id:
            if self._active_queries is not None:
                self._active_queries.set_run_id(
                    chat_id, accepted_run_id, occupancy_id=effective_occ or None
                )
            try:
                run = await self._lifecycle.activate(
                    accepted_run_id,
                    instance_id=self._instance_id,
                    occupancy_id=effective_occ,
                    generation=effective_gen,
                    clear_pending_ops=False,
                    user_id=user_id,
                )
            except AuthError as exc:
                logger.warning(
                    "runtime.agent_run.activate_auth_revoked",
                    session_id=chat_id,
                    run_id=accepted_run_id,
                    error=str(exc),
                )
                raise TurnAuthRevokedError(reason=str(exc) or "account_disabled") from exc
            if run is None:
                raise ExecutionOwnershipLostError(
                    f"accepted run {accepted_run_id} is no longer active",
                    session_id=chat_id,
                    run_id=accepted_run_id,
                    reason="accepted_run_reclaimed",
                )
            return run

        planned_run_id = new_agent_run_id()
        # 在落库前同步绑定 run_id 到 ActiveQuery，消除“库已 running 但进程活集未见 run_id”的空窗。
        if self._active_queries is not None:
            self._active_queries.set_run_id(
                chat_id, planned_run_id, occupancy_id=effective_occ or None
            )
        try:
            run = await self._lifecycle.start(
                run_id=planned_run_id,
                session_id=chat_id,
                user_id=user_id,
                project_id=project_id,
                instance_id=self._instance_id,
                trigger_source=trigger_source,
                occupancy_id=effective_occ,
                generation=effective_gen,
                user_message_id=user_message_id,
            )
        except AuthError as exc:
            if self._active_queries is not None:
                self._active_queries.set_run_id(chat_id, "", occupancy_id=effective_occ or None)
            logger.warning(
                "runtime.agent_run.start_auth_revoked",
                session_id=chat_id,
                error=str(exc),
            )
            raise TurnAuthRevokedError(reason=str(exc) or "account_disabled") from exc
        except Exception:
            if self._active_queries is not None:
                self._active_queries.set_run_id(chat_id, "", occupancy_id=effective_occ or None)
            raise
        if self._active_queries is not None:
            self._active_queries.set_run_id(chat_id, run.run_id, occupancy_id=effective_occ or None)
        return run

    async def _finish_run(
        self, run: AgentRun, *, state: AgentRunState, outcome_reason: str = ""
    ) -> RunFinalization:
        assert self._lifecycle is not None
        last_index = 0
        try:
            last_index = await self._sessions.next_message_index(ChatSessionId(run.session_id))
        except Exception:
            logger.exception("runtime.last_message_index_unavailable", run_id=run.run_id)
        return await self._lifecycle.finalize(
            run.run_id,
            state=state,
            outcome_reason=outcome_reason,
            last_message_index=max(0, last_index - 1),
        )

    async def handle_permission_response(
        self, payload: dict[str, Any], *, user_id: str, session_id: str
    ) -> bool:
        if not isinstance(payload, dict) or not isinstance(payload.get("decision"), bool):
            return False
        request_id = str(payload.get("request_id", ""))
        decision = payload["decision"]
        remember_raw = str(payload.get("remember") or "").strip().lower()
        ctx = self._permission_bridge.pending_context(request_id)
        if ctx is None or ctx[:2] != (user_id, session_id):
            return False
        meta = self._permission_bridge.pending_metadata(request_id) or {}
        allow_remember = bool(meta.get("allow_remember", True))
        agent_id = meta.get("agent_id")
        resolved = self._permission_bridge.resolve(request_id, decision)
        if resolved and self._fanout is not None:
            # 多端同时展示同一确认卡：先答者生效，其余端据此收起卡片。
            await self._fanout.publish(
                session_id,
                self._publisher.permission_updated(
                    session_id=session_id,
                    status="resolved",
                    request_id=request_id,
                    decision=decision,
                ).model_dump(mode="json"),
            )
        # 仅在「允许」且用户勾选 remember 且该请求允许记住时记录允许名单；拒绝不记。
        # 强制确认工具（always_confirm / 声明式 ask 规则）永远逐次询问，不进允许名单。
        # 子代理审批不允许写入全局白名单，其 session 作用域严格隔离到 (root_session_id, agent_id)。
        if (
            resolved
            and decision
            and allow_remember
            and remember_raw in {SCOPE_SESSION, SCOPE_GLOBAL}
            and self._permission_allowlist is not None
        ):
            tool_name = ctx[2]
            if tool_name in ALWAYS_CONFIRM_TOOLS:
                return resolved
            is_subagent = isinstance(agent_id, str) and bool(agent_id)
            if is_subagent and remember_raw == SCOPE_GLOBAL:
                return resolved
            target_session_id = f"{session_id}::agent:{agent_id}" if is_subagent else session_id
            await self._permission_allowlist.allow(
                scope=remember_raw,
                user_id=user_id,
                session_id=target_session_id,
                tool_name=tool_name,
            )
        return resolved

    async def _flush_outbound(self, send: Any, *, chat_id: str | None = None) -> None:
        await self._projector.flush_outbound(send, chat_id=chat_id)

    async def run_actor_turn(
        self,
        *,
        actor: ActorContext,
        query_session: QuerySession,
        chat_id: ChatSessionId,
        content: str,
        send: Any,
        project_id: str | None = None,
        workspace_scope: WorkspaceScope | None = None,
        ports: dict[str, Any] | None = None,
        session_preferences: dict[str, Any] | None = None,
        review_mode: bool = False,
        access_guard: AccessGuard | None = None,
        **kwargs: Any,
    ) -> None:
        """Execute a turn directly from a transport-agnostic ``ActorContext``."""
        if access_guard is not None:
            await access_guard()
        user_context = actor.to_user_context(
            session_id=str(chat_id),
            project_id=project_id,
            workspace_scope=workspace_scope,
            ports=ports,
            review_mode=review_mode,
            session_preferences=session_preferences,
        )
        if session_preferences:
            from core.runtime.service import apply_thinking_preferences

            apply_thinking_preferences(user_context, session_preferences)
        await self.handle_query(
            query_session=query_session,
            chat_id=chat_id,
            user_id=actor.user_id,
            username=actor.username,
            content=content,
            user_context=user_context,
            send=send,
            **kwargs,
        )
