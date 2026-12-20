"""Unified QuerySession-backed agent runner (v1 Hub-and-Spoke & v2 narrow-waist)."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from core.agents.assembler import AgentRuntimeAssembler, McpSlugResolver
from core.agents.models import (
    AgentExecutionSpec,
    AgentProfile,
    DelegateResult,
    InvocationOverlay,
    SpawnRequest,
)
from core.agents.prompt import PromptComposer, build_delegated_user_message
from core.agents.registry import RoleProfileRegistry
from core.agents.tool_groups import SUBAGENT_EXCLUDED_TOOLS as SUBAGENT_EXCLUDED_TOOLS
from core.config.models import OrchestrationConfig
from core.llm.thinking import apply_agent_thinking_pref
from core.messages.models import DisplayMessage, MessageType, is_user_visible
from core.messages.ownership import (
    ExecutionOwnership,
    ExecutionOwnershipLostError,
    OwnershipVerifier,
)
from core.messages.run_errors import persist_run_error
from core.orchestration.query_session import QuerySession
from core.runtime.inbox import InMemoryRunInbox, RunInbox
from core.runtime.models import RunSpec
from core.skills.mounts import narrow_skill_visibility_scope, skill_visibility_scope_from_ports
from core.tools.base import (
    PORT_MEMORY,
    RESERVED_PROVIDER_PORT_KEYS,
    CancelSignal,
    Tool,
    ToolServices,
)
from core.tools.builtin.deferred_tools import DEFERRED_POOL_PORT
from core.tools.deferred_pool import DeferredToolPool
from core.tools.output_budget import write_spill_text
from core.tools.paths import WorkspaceScope

_FILE_MUTATION_TOOLS = frozenset({"file_write", "file_edit"})
_SIDE_CHANNEL_TOOLS = frozenset({"todo_write"})

# Parent-bound ports that must NEVER bleed into a child QuerySession.
_PARENT_BOUND_PORTS = frozenset(
    {
        PORT_MEMORY,
        "skill_requirement_activator",
        "message_store",
        "parent_tools",
        "parent_mcp_bindings",
        "policy_evaluator",
        "parent_policy_evaluator",
        "parent_approval_policy",
        "run_inbox",
        "cancel_signal",
        "subagent_tracker",
        "hpc_job_watch",
        "remote_ssh_job_watch",
        "_active_tool_lookup",
        "execution_ownership",
        "ownership_verifier",
        DEFERRED_POOL_PORT,
    }
)

SessionFactory = Callable[[AgentProfile, str], QuerySession]
AgentMessageCallback = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass
class QuerySessionSubagentRunner:
    """Executes an AgentProfile on the unified QuerySession harness."""

    registry: RoleProfileRegistry
    session_factory: SessionFactory
    prompt_composer: PromptComposer
    orchestration_config: OrchestrationConfig | None = None
    storage_root: str = "/tmp/atlas"
    mcp_slug_resolver: McpSlugResolver | None = None
    mcp_invoker: Any | None = None
    mcp_session_releaser: Callable[[str], Awaitable[None]] | None = None
    must_get_skills_provider: Callable[[], bool] | None = None
    orchestration_config_provider: Callable[[], OrchestrationConfig] | None = None
    services_provider: Callable[[], ToolServices] | None = None
    capabilities_provider: Callable[[Mapping[str, Any], str], frozenset[str]] | None = None

    async def __call__(self, spec: RunSpec, context: dict) -> str:
        """Legacy callable entrypoint used by AgentManager.run_subagent."""
        result = await self.run_execution(spec=spec, context=context)
        context["_delegate_result"] = result
        return result.summary

    async def run_execution(
        self,
        *,
        spec: RunSpec,
        context: dict[str, Any],
        spawn_request: SpawnRequest | None = None,
        inbox: RunInbox | None = None,
        execution_ownership: ExecutionOwnership | None = None,
        ownership_verifier: OwnershipVerifier | None = None,
    ) -> DelegateResult:
        started = time.monotonic()
        user_id = str(context.get("user_id") or (spawn_request.user_id if spawn_request else ""))
        agent = await self.registry.resolve_agent_async(
            spec.agent_id or "",
            user_id=user_id or None,
        )
        if agent is None:
            raise ValueError(f"unknown agent: {spec.agent_id}")

        snap_cfg = (
            spawn_request.orchestration_config
            if spawn_request is not None and spawn_request.orchestration_config is not None
            else context.get("orchestration_config")
        )
        has_explicit_cfg = (
            snap_cfg is not None
            or self.orchestration_config_provider is not None
            or self.orchestration_config is not None
        )
        cfg = (
            snap_cfg
            if snap_cfg is not None
            else (
                self.orchestration_config_provider()
                if self.orchestration_config_provider is not None
                else (self.orchestration_config or OrchestrationConfig())
            )
        )
        effective_storage_root = str(context.get("storage_root") or self.storage_root)
        assembler = AgentRuntimeAssembler(
            prompt_composer=self.prompt_composer,
            orchestration_config=cfg,
            storage_root=effective_storage_root,
            mcp_slug_resolver=self.mcp_slug_resolver,
            mcp_invoker=self.mcp_invoker,
            platform_must_get_skills=(
                bool(self.must_get_skills_provider())
                if self.must_get_skills_provider is not None
                else False
            ),
        )

        # Build the base QuerySession via injected factory so BFF/tests keep control over DB/LLM.
        provisional_prompt = self.prompt_composer.compose(agent)
        session = self.session_factory(agent, provisional_prompt)

        depth = int(
            spawn_request.depth
            if spawn_request is not None
            else spec.metadata.get("depth", context.get("agent_depth", 1))
        )
        parent_run_id = (
            spawn_request.parent_run_id if spawn_request is not None else spec.parent_run_id
        )
        run_id = str(context.get("subagent_run_id") or spec.metadata.get("run_id") or "")
        parent_session_id = str(
            (spawn_request.parent_session_id if spawn_request is not None else None)
            or context.get("session_id")
            or ""
        )
        project_id = (
            spawn_request.project_id
            if spawn_request is not None and spawn_request.project_id
            else (str(context["project_id"]) if context.get("project_id") else None)
        )
        username = str(
            (spawn_request.username if spawn_request is not None and spawn_request.username else "")
            or context.get("username")
            or ""
        )
        language = str(
            (spawn_request.language if spawn_request is not None and spawn_request.language else "")
            or context.get("language")
            or "zh-CN"
        )
        overlay = (
            spawn_request.overlay
            if spawn_request is not None
            else InvocationOverlay(
                extra_skills=tuple(context.get("extra_skills") or ()),
                extra_mcp_slugs=tuple(context.get("extra_mcp_slugs") or ()),
                approval_policy_override=context.get("approval_policy_override"),
                max_iterations_override=context.get("max_iterations_override"),
                timeout_seconds_override=context.get("timeout_seconds_override"),
                extra_rules=tuple(context.get("extra_rules") or ()),
                extra_ports=dict(context.get("extra_ports") or {}),
            )
        )
        raw_ports = dict(context.get("_ports") or {})
        parent_tools = raw_ports.get("parent_tools")
        parent_mcp_bindings = raw_ports.get("parent_mcp_bindings") or ()
        parent_policy = raw_ports.get("policy_evaluator") or raw_ports.get(
            "parent_policy_evaluator"
        )
        parent_approval = raw_ports.get("parent_approval_policy")
        root_session_id = str(
            context.get("root_session_id")
            or raw_ports.get("root_session_id")
            or parent_session_id
            or ""
        )
        child_services = self.services_provider() if self.services_provider is not None else None
        session_ext_ports = {
            k: v
            for k, v in (getattr(session, "_ports", None) or {}).items()
            if k not in _PARENT_BOUND_PORTS and k not in RESERVED_PROVIDER_PORT_KEYS
        }
        # Strip parent-bound ports so child never mutates parent QuerySession or message_store.
        # When host-verified services are wired, also strip untrusted reserved provider keys
        # so neither parent ports nor overlays can smuggle rejected built-in capabilities.
        if child_services is not None:
            ports = {
                k: v
                for k, v in raw_ports.items()
                if k not in _PARENT_BOUND_PORTS and k not in RESERVED_PROVIDER_PORT_KEYS
            }
        else:
            ports = {k: v for k, v in raw_ports.items() if k not in _PARENT_BOUND_PORTS}
        safe_overlay_ports = {
            k: v for k, v in overlay.extra_ports.items() if k not in RESERVED_PROVIDER_PORT_KEYS
        }
        assembler_ports = {
            **session_ext_ports,
            **ports,
            **safe_overlay_ports,
            "workspace_scope": context.get("workspace_scope"),
        }
        if parent_policy is not None:
            assembler_ports["parent_policy_evaluator"] = parent_policy
        if parent_approval is not None:
            assembler_ports["parent_approval_policy"] = parent_approval

        resumed_from = str(
            (spawn_request.resume_run_id if spawn_request is not None else None)
            or context.get("resume_run_id")
            or ""
        ).strip()
        session_id = str(
            (spawn_request.persistent_session_id if spawn_request is not None else None)
            or context.get("persistent_session_id")
            or (f"web_sub_{resumed_from}" if resumed_from else None)
            or spec.metadata.get("persistent_session_id")
            or f"web_sub_{run_id or agent.agent_id}"
        )
        available_caps = (
            self.capabilities_provider(assembler_ports, effective_storage_root)
            if self.capabilities_provider is not None
            else None
        )

        async def _owns_execution() -> bool:
            if ownership_verifier is None:
                return True
            try:
                res = ownership_verifier()
                if inspect.isawaitable(res):
                    await res
            except ExecutionOwnershipLostError:
                return False
            return True

        async def _release_mcp() -> None:
            if self.mcp_session_releaser is None or not session_id:
                return
            if not await _owns_execution():
                return
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.shield(self.mcp_session_releaser(session_id))

        safe_overlay = replace(overlay, extra_ports=safe_overlay_ports)
        try:
            exec_spec = await assembler.compile(
                agent,
                available_tools=list(session._registry.list()),  # noqa: SLF001
                overlay=safe_overlay,
                parent_tools=parent_tools if isinstance(parent_tools, list | tuple) else None,
                parent_mcp_bindings=parent_mcp_bindings,
                user_id=user_id,
                username=username,
                session_id=session_id,
                project_id=project_id,
                language=language,
                depth=depth,
                ports=assembler_ports,
                services=child_services,
                available_capabilities=available_caps,
            )
        except BaseException:
            await _release_mcp()
            raise

        # Apply explicit/parent-snapshotted orchestration config (compression/compaction/etc.)
        # before applying compiled execution spec ceilings. When no config was supplied to the
        # runner (e.g. headless/test session_factory), preserve the session's own config.
        if has_explicit_cfg:
            apply_cfg = getattr(session, "apply_orchestration_config", None)
            if callable(apply_cfg):
                apply_cfg(cfg)

        # Apply compiled spec onto QuerySession cleanly (zero if-subagent inside QuerySession!)
        has_explicit_iter_budget = (
            has_explicit_cfg
            or agent.limits.max_iterations is not None
            or overlay.max_iterations_override is not None
        )
        _apply_execution_spec(
            session,
            exec_spec,
            has_explicit_iter_budget=has_explicit_iter_budget,
        )

        run_inbox = inbox or InMemoryRunInbox()
        user_context = {
            **context,
            "subagent_run_id": run_id,
            "agent_id": agent.agent_id,
            "agent_name": agent.name,
            "parent_run_id": parent_run_id,
            "parent_session_id": parent_session_id,
            "root_session_id": root_session_id or parent_session_id,
            "agent_depth": depth,
            "approval_policy": exec_spec.approval_policy,
            "language": exec_spec.language,
        }
        if has_explicit_cfg:
            user_context.setdefault("_turn_default_permission_level", cfg.default_permission_level)
        if project_id:
            user_context["project_id"] = project_id
        spawn_username = (
            getattr(spawn_request, "username", None) if spawn_request is not None else None
        )
        if spawn_username and not user_context.get("username"):
            user_context["username"] = str(spawn_username)
        merged_ports = {
            **session_ext_ports,
            **ports,
            **safe_overlay_ports,
            "agent_depth": depth,
            "run_id": run_id,
            "subagent_run_id": run_id,
            "parent_run_id": parent_run_id,
            "root_session_id": root_session_id or parent_session_id,
            "agent_id": agent.agent_id,
            "agent_name": agent.name,
            "policy_evaluator": exec_spec.policy,
            "allowed_skill_ids": exec_spec.allowed_skill_ids,
            "run_inbox": run_inbox,
        }
        if child_services is not None:
            if child_services.workspace_resolver is not None:
                merged_ports["workspace_resolver"] = child_services.workspace_resolver
            if child_services.hpc_client is not None:
                merged_ports["hpc_client"] = child_services.hpc_client
        # Narrow sandbox /skills mount & host file_read visibility to the subagent's
        # effective skill policy (strict allowlist for explicit/none; unchanged for catalog).
        parent_skill_scope = skill_visibility_scope_from_ports(merged_ports)
        child_skill_scope = narrow_skill_visibility_scope(
            parent_skill_scope,
            skills_mode=exec_spec.skills_mode,
            allowed_skill_ids=exec_spec.allowed_skill_ids,
            resolved_skills=(
                exec_spec.resolved_explicit_skills if exec_spec.skills_mode == "explicit" else None
            ),
        )
        if child_skill_scope is not None:
            merged_ports["skill_visibility_scope"] = child_skill_scope
            if child_skill_scope.strict_allowlist:
                allowed_packs = child_skill_scope.allowed_plugin_packs
                parent_packs = [
                    str(pid)
                    for pid in (merged_ports.get("plugin_pack_ids") or ())
                    if str(pid) in allowed_packs
                ]
                merged_ports["plugin_pack_ids"] = parent_packs
                parent_digests = merged_ports.get("plugin_pack_digests") or ()
                narrowed_digests = tuple(
                    (pid, digest) for pid, digest in parent_digests if pid in allowed_packs
                )
                if narrowed_digests:
                    merged_ports["plugin_pack_digests"] = narrowed_digests
                else:
                    merged_ports.pop("plugin_pack_digests", None)
                if not allowed_packs:
                    merged_ports.pop("plugin_credential_resolver", None)
                    merged_ports.pop("plugin_skill_roots", None)
                    merged_ports["plugin_skill_summaries"] = ()
        if exec_spec.skills_mode == "none":
            merged_ports["active_skill_summaries"] = ()
        elif exec_spec.skills_mode == "explicit":
            # Feed the exact resolved bound summaries via active_skill_summaries without
            # clobbering the parent user's user_skill_summaries pool.
            merged_ports["active_skill_summaries"] = exec_spec.resolved_explicit_skills
        child_pool = DeferredToolPool()
        child_mcp_bindings: list[Any] = []
        raw_group_names = ports.get("parent_deferred_group_names")
        parent_group_names: dict[str, str] = (
            dict(raw_group_names) if isinstance(raw_group_names, dict) else {}
        )
        raw_group_descs = ports.get("parent_deferred_group_descriptions")
        parent_group_descs: dict[str, str] = (
            dict(raw_group_descs) if isinstance(raw_group_descs, dict) else {}
        )
        if exec_spec.deferred_tools:
            by_group: dict[str, list[Tool]] = {}
            group_display: dict[str, str] = {}
            for dtool in exec_spec.deferred_tools:
                binding = getattr(dtool, "_binding", None)
                meta = getattr(binding, "metadata", None) or {}
                slug = str(meta.get("slug") or "").strip() or "extended"
                by_group.setdefault(slug, []).append(dtool)
                if slug not in group_display:
                    display = (
                        str(meta.get("resource_name") or "").strip()
                        or str(meta.get("display_name") or "").strip()
                        or str(parent_group_names.get(slug) or "").strip()
                        or slug
                    )
                    group_display[slug] = display
                if binding is not None and getattr(binding, "kind", None) == "mcp_server":
                    child_mcp_bindings.append(binding)
            for slug, grouped in by_group.items():
                child_pool.register_group(
                    slug,
                    grouped,
                    display_name=group_display.get(slug, slug),
                    description=str(parent_group_descs.get(slug) or ""),
                    source="mcp",
                )
        # Always bind child_pool (even when empty) and overwrite parent_mcp_bindings so
        # restricted subagents cannot inherit or re-delegate parent deferred tools.
        merged_ports[DEFERRED_POOL_PORT] = child_pool
        merged_ports["parent_mcp_bindings"] = child_mcp_bindings
        merged_ports["parent_deferred_group_names"] = {
            str(g["group"]): str(g["name"]) for g in child_pool.groups()
        }
        merged_ports["parent_deferred_group_descriptions"] = {
            str(g["group"]): str(g.get("description") or "") for g in child_pool.groups()
        }
        user_context["_ports"] = merged_ports

        if exec_spec.model_override:
            session.set_query_model_override(exec_spec.model_override)
            if exec_spec.thinking_enabled is not None or exec_spec.thinking_effort:
                apply_agent_thinking_pref(
                    user_context,
                    model=exec_spec.model_override,
                    thinking_enabled=exec_spec.thinking_enabled,
                    thinking_effort=exec_spec.thinking_effort,
                )

        user_input = build_delegated_user_message(
            spec.input,
            runtime_context=exec_spec.runtime_context_block,
        )

        callback = context.get("on_agent_message")
        if callable(callback):
            start_event: dict[str, Any] = {
                "action": "start",
                "run_id": run_id,
                "agent_id": agent.agent_id,
                "agent_name": agent.name,
                "session_id": session_id,
                "parent_run_id": parent_run_id,
                "status": "running",
            }
            if resumed_from:
                start_event["resumed_from"] = resumed_from
            await callback(start_event)

        cancel_signal = context.get("cancel_signal")
        if not isinstance(cancel_signal, CancelSignal):
            cancel_signal = None

        outputs: list[str] = []
        partial_outputs: list[str] = []
        modified_files: list[str] = []
        iterations = 0
        try:
            iterations = await _run_with_heartbeat_timeout(
                session=session,
                session_id=session_id,
                user_input=user_input,
                exec_spec=exec_spec,
                user_context=user_context,
                cancel_signal=cancel_signal,
                callback=callback,
                run_id=run_id,
                agent_id=agent.agent_id,
                outputs=outputs,
                partial_outputs=partial_outputs,
                modified_files=modified_files,
                execution_ownership=execution_ownership,
                ownership_verifier=ownership_verifier,
            )
        except ExecutionOwnershipLostError:
            session.invalidate_context(session_id)
            if cancel_signal is not None:
                cancel_signal.cancel(reason="ownership_lost")
            raise
        except TimeoutError as exc:
            context["_failed_error"] = str(exc)
            context["_timed_out"] = True
            err_msg = None
            still_owns = await _owns_execution()
            store = getattr(session, "_store", None)
            if store is not None and still_owns:
                err_msg = await persist_run_error(
                    store,
                    context=getattr(session, "_context", None),
                    session_id=session_id,
                    exc=exc,
                    error_code="subagent_timeout",
                    run_id=run_id,
                )
            if callable(callback):
                if err_msg is not None:
                    await callback(
                        {
                            "action": "message",
                            "run_id": run_id,
                            "agent_id": agent.agent_id,
                            "message": DisplayMessage.from_unified(err_msg).model_dump(mode="json"),
                        }
                    )
                await callback(
                    {
                        "action": "end",
                        "run_id": run_id,
                        "agent_id": agent.agent_id,
                        "agent_name": agent.name,
                        "session_id": session_id,
                        "parent_run_id": parent_run_id,
                        "status": "timed_out",
                    }
                )
            raise
        except asyncio.CancelledError:
            context["_cancelled_partial"] = (
                outputs[-1] if outputs else (partial_outputs[-1] if partial_outputs else "")
            )
            cancel_reason = cancel_signal.reason if cancel_signal is not None else ""
            if cancel_reason:
                context["_cancel_reason"] = cancel_reason
            if callable(callback):
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await asyncio.shield(
                        callback(
                            {
                                "action": "end",
                                "run_id": run_id,
                                "agent_id": agent.agent_id,
                                "agent_name": agent.name,
                                "session_id": session_id,
                                "parent_run_id": parent_run_id,
                                "status": (
                                    "interrupted"
                                    if cancel_reason == "process_restart"
                                    else "cancelled"
                                ),
                            }
                        )
                    )
            raise
        except Exception:
            if callable(callback):
                await callback(
                    {
                        "action": "end",
                        "run_id": run_id,
                        "agent_id": agent.agent_id,
                        "agent_name": agent.name,
                        "session_id": session_id,
                        "parent_run_id": parent_run_id,
                        "status": "failed",
                    }
                )
            raise
        finally:
            await _release_mcp()

        if cancel_signal is not None and cancel_signal.cancelled:
            context["_cancelled_partial"] = (
                outputs[-1] if outputs else (partial_outputs[-1] if partial_outputs else "")
            )
            cancel_reason = cancel_signal.reason
            if cancel_reason:
                context["_cancel_reason"] = cancel_reason
            if callable(callback):
                await callback(
                    {
                        "action": "end",
                        "run_id": run_id,
                        "agent_id": agent.agent_id,
                        "agent_name": agent.name,
                        "session_id": session_id,
                        "parent_run_id": parent_run_id,
                        "status": (
                            "interrupted" if cancel_reason == "process_restart" else "cancelled"
                        ),
                    }
                )
            raise asyncio.CancelledError()

        raw_final = outputs[-1] if outputs else ""
        parent_can_read = context.get("parent_can_read_workspace")
        if parent_can_read is None:
            parent_can_read = raw_ports.get("parent_can_read_workspace", True)
        summary, truncated, full_path = _apply_summary_budget(
            raw_final,
            max_chars=min(
                exec_spec.max_summary_chars,
                int(context["summary_budget_chars"]),
            )
            if context.get("summary_budget_chars")
            else exec_spec.max_summary_chars,
            storage_root=str(context.get("storage_root") or self.storage_root),
            workspace_scope=context.get("workspace_scope"),
            run_id=run_id or agent.agent_id,
            session_id=session_id,
            parent_can_read_workspace=bool(parent_can_read),
            workspace_resolver=(
                (getattr(child_services, "workspace_resolver", None) if child_services else None)
                or merged_ports.get("workspace_resolver")
                or raw_ports.get("workspace_resolver")
            ),
        )

        if callable(callback):
            await callback(
                {
                    "action": "end",
                    "run_id": run_id,
                    "agent_id": agent.agent_id,
                    "agent_name": agent.name,
                    "session_id": session_id,
                    "parent_run_id": parent_run_id,
                    "status": "succeeded",
                }
            )

        elapsed_ms = int((time.monotonic() - started) * 1000)
        resolved_model = getattr(session, "last_resolved_model", None)
        metrics: dict[str, Any] = {
            "iterations": iterations,
            "duration_ms": elapsed_ms,
        }
        if resolved_model is not None and getattr(resolved_model, "model_id", None):
            metrics["model_id"] = str(resolved_model.model_id)

        return DelegateResult(
            run_id=run_id,
            session_id=session_id,
            agent_id=agent.agent_id,
            agent_name=agent.name,
            status="succeeded",
            summary=summary,
            truncated=truncated,
            full_output_path=full_path,
            modified_files=tuple(dict.fromkeys(modified_files)),
            metrics=metrics,
        )


def _apply_execution_spec(
    session: QuerySession,
    spec: AgentExecutionSpec,
    *,
    has_explicit_iter_budget: bool = False,
) -> None:
    """Configure a QuerySession instance from a compiled AgentExecutionSpec."""
    configure = getattr(session, "configure_execution", None)
    if callable(configure):
        configure(
            prompt_spec=spec.prompt_spec,
            explicit_skills_catalog=spec.explicit_skills_catalog,
            must_get_skills=spec.must_get_skills,
            max_iterations=spec.max_iterations,
            has_explicit_iter_budget=has_explicit_iter_budget,
            baseline_system_prompt=spec.system_prompt,
            tools=spec.tools,
            policy=spec.policy,
            execution_spec=spec,
        )
        return
    # Minimal duck-typed fallback for lightweight test doubles (e.g. _CaptureSession).
    if hasattr(session, "_system_prompt"):
        session._system_prompt = spec.system_prompt  # noqa: SLF001
    if hasattr(session, "_must_get_skills"):
        session._must_get_skills = spec.must_get_skills  # noqa: SLF001
    if hasattr(session, "_config") and hasattr(session._config, "max_iterations"):  # noqa: SLF001
        from dataclasses import replace

        cur = int(session._config.max_iterations)  # noqa: SLF001
        target = int(spec.max_iterations)
        if has_explicit_iter_budget or cur <= 0:
            effective = target
        elif target <= 0:
            effective = cur
        else:
            effective = min(cur, target)
        session._config = replace(session._config, max_iterations=effective)  # noqa: SLF001


def _is_awaiting_permission(
    session: QuerySession, *, run_id: str, session_id: str, root_session_id: str | None
) -> bool:
    hook = getattr(session, "_permission_hook", None)
    manager = getattr(hook, "_manager", None) if hook is not None else None
    checker = getattr(manager, "has_pending_confirm", None) if manager is not None else None
    if not callable(checker):
        return False
    if run_id:
        return bool(checker(run_id=run_id))
    return bool(checker(session_id=root_session_id or session_id))


async def _run_with_heartbeat_timeout(
    *,
    session: QuerySession,
    session_id: str,
    user_input: str,
    exec_spec: AgentExecutionSpec,
    user_context: dict[str, Any],
    cancel_signal: CancelSignal | None,
    callback: Any,
    run_id: str,
    agent_id: str,
    outputs: list[str],
    modified_files: list[str],
    partial_outputs: list[str] | None = None,
    execution_ownership: ExecutionOwnership | None = None,
    ownership_verifier: OwnershipVerifier | None = None,
) -> int:
    """Iterate process_query with an inactivity timeout reset on every yielded event.

    Pauses the inactivity deadline while the subagent is blocked awaiting user
    approval on a permission prompt so reading a confirmation bubble never kills
    the run prematurely. On genuine timeout, closes the stream cleanly.
    """
    stream = session.process_query(
        session_id=session_id,
        user_input=user_input,
        tools=list(exec_spec.tools),
        language=exec_spec.language,
        user_context=user_context,
        cancel_signal=cancel_signal,
        username=exec_spec.username,
        project_id=exec_spec.project_id,
        execution_ownership=execution_ownership,
        ownership_verifier=ownership_verifier,
    )
    iterator = stream.__aiter__()
    timeout = exec_spec.timeout_seconds
    root_sid_raw = user_context.get("root_session_id")
    root_session_id = root_sid_raw if isinstance(root_sid_raw, str) and root_sid_raw else None
    steps = 0
    try:
        while True:
            if timeout is not None and timeout > 0:
                next_task = asyncio.ensure_future(iterator.__anext__())
                try:
                    while True:
                        done, _ = await asyncio.wait({next_task}, timeout=float(timeout))
                        if next_task in done:
                            message = next_task.result()
                            break
                        if _is_awaiting_permission(
                            session,
                            run_id=run_id,
                            session_id=session_id,
                            root_session_id=root_session_id,
                        ):
                            # User is reading a confirmation bubble; wait until it resolves.
                            poll_slice = min(0.25, float(timeout))
                            while not next_task.done() and _is_awaiting_permission(
                                session,
                                run_id=run_id,
                                session_id=session_id,
                                root_session_id=root_session_id,
                            ):
                                await asyncio.wait({next_task}, timeout=poll_slice)
                            if next_task.done():
                                message = next_task.result()
                                break
                            # Permission resolved: grant a fresh inactivity window.
                            continue
                        next_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                            await next_task
                        if cancel_signal is not None:
                            cancel_signal.cancel()
                        raise TimeoutError(
                            f"subagent {agent_id} timed out after {timeout}s of inactivity"
                        )
                except StopAsyncIteration:
                    break
                except asyncio.CancelledError:
                    if cancel_signal is not None:
                        cancel_signal.cancel()
                    if not next_task.done():
                        next_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration, Exception):
                        await asyncio.shield(asyncio.wait({next_task}, timeout=2.0))
                    raise
            else:
                try:
                    message = await iterator.__anext__()
                except StopAsyncIteration:
                    break
                except asyncio.CancelledError:
                    if cancel_signal is not None:
                        cancel_signal.cancel()
                    raise

            steps += 1
            if message.message_type == MessageType.ASSISTANT_RESPONSE and message.display_content:
                outputs.append(message.display_content)
                if partial_outputs is not None:
                    partial_outputs.append(message.display_content)
            elif (
                message.message_type in {MessageType.TOOL_CALL, MessageType.TOOL_RESULT}
                and message.tool_name not in _SIDE_CHANNEL_TOOLS
            ):
                # Discard pre-tool narration so a silent stop never returns stale progress text.
                outputs.clear()
            if (
                message.message_type == MessageType.TOOL_RESULT
                and not message.is_error
                and message.tool_name in _FILE_MUTATION_TOOLS
            ):
                _record_modified_path(message, modified_files)
            if callable(callback) and is_user_visible(message):
                await callback(
                    {
                        "action": "message",
                        "run_id": run_id,
                        "agent_id": agent_id,
                        "message": message.model_dump(mode="json"),
                    }
                )
    finally:
        aclose = getattr(stream, "aclose", None)
        if callable(aclose):
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await asyncio.shield(aclose())
    return steps


def _record_modified_path(message: Any, out: list[str]) -> None:
    data = getattr(message, "data", None) or {}
    params = data.get("tool_params") if isinstance(data, dict) else None
    if isinstance(params, dict):
        path = str(params.get("path") or params.get("file_path") or "").strip()
        if path:
            out.append(path)


def _apply_summary_budget(
    text: str,
    *,
    max_chars: int,
    storage_root: str,
    workspace_scope: Any,
    run_id: str,
    session_id: str | None = None,
    parent_can_read_workspace: bool = True,
    workspace_resolver: Any | None = None,
) -> tuple[str, bool, str | None]:
    if not text or max_chars <= 0 or len(text) <= max_chars:
        return text, False, None
    spill_virtual: str | None = None
    if parent_can_read_workspace and isinstance(workspace_scope, WorkspaceScope):
        spill_virtual = write_spill_text(
            storage_root,
            workspace_scope,
            tool_name="subagent",
            ref_id=run_id,
            content=text,
            ext="md",
            format_json=False,
            append_nonce=False,
            workspace_resolver=workspace_resolver,
        )
    head = text[: max(200, max_chars - 240)].rstrip()
    ref_session = session_id or f"web_sub_{run_id}"
    pointer = (
        f"Full output saved at `{spill_virtual}`."
        if spill_virtual
        else f"Full transcript stored in sub-session `{ref_session}`."
    )
    truncated = f"{head}\n\n[Truncated: {len(text)} chars > {max_chars} char budget. {pointer}]"
    return truncated, True, spill_virtual
