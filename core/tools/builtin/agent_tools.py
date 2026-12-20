"""Unified agent delegation & discovery tools."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from core.agents import (
    AgentManager,
    AgentProfile,
    DelegateResult,
    InTurnSubagentTracker,
    RoleProfileRegistry,
    SpawnRequest,
)
from core.auth.models import TurnAuthRevokedError
from core.runtime.runs import RunStartError
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput

# Default inherited generic sub-agent id used when delegate omits agent_id.
DEFAULT_GENERIC_AGENT_ID = "general"

# Legacy category/role_kind values that must not be invoked directly via delegate.
NON_DIRECT_CALL_CATEGORIES: frozenset[str] = frozenset(
    {
        "team_member",
        "team_orchestration",
        "main",
        "primary",
        "internal",
    }
)


def _reject_non_direct_call(agent_id: str, role_label: str) -> ToolOutput:
    return ToolOutput(
        summary=f"cannot call {role_label} agent directly",
        details=(
            f"{agent_id} is a {role_label} agent and is not callable via "
            "delegate. Use a catalog sub-agent id instead."
        ),
        is_error=True,
    )


def _summarize(text: str, limit: int = 160) -> str:
    """Collapse whitespace and truncate to *limit* characters."""
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "\u2026"


async def _resolve_visible_agent(
    manager: AgentManager,
    agent_id: str,
    *,
    user_id: str | None,
) -> AgentProfile | None:
    if manager.catalog is not None:
        return await manager.catalog.resolve(agent_id, user_id=user_id, allow_inactive=False)
    return await manager.registry.resolve_agent_async(
        agent_id, user_id=user_id, allow_inactive=False
    )


async def _validate_target(
    manager: AgentManager,
    agent_id: str,
    ctx: ToolExecutionContext,
) -> ToolOutput | None:
    """Validate visibility, role_kind delegatability, and caller policy before spawn."""
    cleaned = str(agent_id or "").strip()
    if not cleaned:
        return ToolOutput(
            summary="agent_id required", details="agent_id cannot be empty", is_error=True
        )

    policy = ctx.turn_capabilities.policy_evaluator
    if policy is not None and not policy.is_delegate_allowed(cleaned):
        return ToolOutput(
            summary=f"delegation to {cleaned} denied by policy",
            details=f"Agent policy forbids delegating to '{cleaned}'.",
            is_error=True,
        )

    agent = await _resolve_visible_agent(manager, cleaned, user_id=ctx.user_id or None)
    if agent is None:
        # Check if it exists as a non-delegatable public role to return a clearer hint
        return None
    if not agent.is_directly_delegatable:
        label = agent.category if agent.category in NON_DIRECT_CALL_CATEGORIES else agent.role_kind
        return _reject_non_direct_call(cleaned, label)
    return None


async def _validate_resume_run_id(
    resume_run_id: str,
    agent_id: str,
    ctx: ToolExecutionContext,
    *,
    bound_agent_runs: Any | None = None,
    bound_session_repo: Any | None = None,
) -> tuple[ToolOutput | None, str | None]:
    """Verify resume_run_id belongs to the current parent session & agent (tenant safety).

    Returns ``(error_output, resolved_sub_session_id)``.
    """
    rid = resume_run_id.strip()
    if not rid:
        return None, None
    resolved_sub_session: str | None = None
    services = ctx.tool_services
    agent_runs = bound_agent_runs if bound_agent_runs is not None else services.agent_runs
    if agent_runs is not None and hasattr(agent_runs, "find_by_id"):
        run_row = await agent_runs.find_by_id(rid)
        if run_row is None:
            return (
                ToolOutput(
                    summary="resume_run_id not found",
                    details=f"No resumable subagent run found for resume_run_id='{rid}'.",
                    is_error=True,
                ),
                None,
            )
        if run_row.user_id != ctx.user_id or run_row.parent_session_id != ctx.session_id:
            return (
                ToolOutput(
                    summary="resume_run_id forbidden",
                    details=f"Subagent run '{rid}' does not belong to the current session.",
                    is_error=True,
                ),
                None,
            )
        if run_row.agent_id and run_row.agent_id != agent_id:
            return (
                ToolOutput(
                    summary="resume_run_id agent mismatch",
                    details=(
                        f"Subagent run '{rid}' belongs to agent '{run_row.agent_id}', "
                        f"not '{agent_id}'."
                    ),
                    is_error=True,
                ),
                None,
            )
        resolved_sub_session = run_row.session_id or f"web_sub_{rid}"

    target_sub_session = resolved_sub_session or f"web_sub_{rid}"
    session_repo = bound_session_repo if bound_session_repo is not None else services.session_repo
    if session_repo is not None and hasattr(session_repo, "find_by_id"):
        sub = await session_repo.find_by_id(target_sub_session)
        if sub is None:
            return (
                ToolOutput(
                    summary="resume_run_id not found",
                    details=f"No resumable subagent run found for resume_run_id='{rid}'.",
                    is_error=True,
                ),
                None,
            )
        if sub.user_id != ctx.user_id or sub.parent_session_id != ctx.session_id:
            return (
                ToolOutput(
                    summary="resume_run_id forbidden",
                    details=f"Subagent run '{rid}' does not belong to the current session.",
                    is_error=True,
                ),
                None,
            )
        resolved_sub_session = str(sub.id)
    return None, resolved_sub_session or target_sub_session


class ListAgentsTool:
    name = "list_agents"
    description = "List delegatable sub-agents with their ids, roles, descriptions, and tool lists."
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=30.0,
    )

    def __init__(self, *, agent_manager: AgentManager | None = None) -> None:
        self._agent_manager = agent_manager

    def get_schema(self) -> dict:
        return {"type": "object", "properties": {}, "required": []}

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        del parameters
        ident = ctx.turn_identity
        policy = ctx.turn_capabilities.policy_evaluator
        if (
            ident.agent_depth >= 1
            or ident.subagent_run_id
            or (ctx.session_id and ctx.session_id.startswith("web_sub_"))
            or (
                policy is not None
                and (
                    getattr(policy, "role_kind", None) != "primary"
                    or not policy.is_visible("tool", "list_agents")
                )
            )
        ):
            yield ToolOutput(
                summary="list_agents denied",
                details="nested delegation is disabled; only the primary agent may list agents",
                is_error=True,
            )
            return
        manager = _manager(ctx, self._agent_manager)
        if manager.catalog is not None:
            visible = await manager.catalog.list_visible(ctx.user_id or None, delegatable_only=True)
        else:
            visible = await manager.registry.list_visible_async(
                user_id=ctx.user_id or None, delegatable_only=True
            )
        policy = ctx.turn_capabilities.policy_evaluator
        if policy is not None:
            visible = policy.filter_delegate_targets(visible)

        agents = [
            {
                "id": agent.agent_id,
                "name": agent.name,
                "role": agent.effective_role,
                "role_kind": agent.role_kind,
                "description": agent.description or _summarize(agent.instructions),
                "tools": agent.tools,
            }
            for agent in visible
        ]
        yield ToolOutput(
            summary=f"{len(agents)} agent(s)",
            details=json.dumps(agents, ensure_ascii=False, indent=2),
            details_format="json",
        )


class DelegateTool:
    """Unified Hub-and-Spoke delegation tool (single-task concurrent, resume)."""

    name = "delegate"
    description = (
        "Launch an isolated background sub-agent and return run_id immediately; emit "
        "multiple calls in one turn to run in parallel. End the turn immediately after "
        "delegating — take no actions, tool calls, or polling while waiting."
    )
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=None,
        ui_role="delegation",
    )

    def __init__(
        self,
        *,
        agent_manager: AgentManager | None = None,
        agent_runs: Any | None = None,
        session_repo: Any | None = None,
    ) -> None:
        self._agent_manager = agent_manager
        self._agent_runs = agent_runs
        self._session_repo = session_repo

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "agent_id": {
                    "type": "string",
                    "description": "Catalog sub-agent id (omit or 'general' for default)",
                },
                "task": {
                    "type": "string",
                    "description": "Self-contained instructions (only context a fresh sub-agent sees)",
                },
                "resume_run_id": {
                    "type": "string",
                    "description": "Prior run_id in this session to continue with its context",
                },
            },
            "required": ["task"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        manager = _manager(ctx, self._agent_manager)
        aid = str(parameters.get("agent_id") or "").strip() or DEFAULT_GENERIC_AGENT_ID
        task_text = str(parameters.get("task") or "").strip()
        if not task_text:
            yield ToolOutput(
                summary="task required",
                details="Provide a non-empty task (and optional agent_id, resume_run_id).",
                is_error=True,
            )
            return

        # Defense-in-depth: block nested delegation even on direct tool calls or forged contexts.
        ident = ctx.turn_identity
        caps = ctx.turn_capabilities
        caller_policy = caps.policy_evaluator
        caller_role = (
            getattr(caller_policy, "role_kind", None) if caller_policy is not None else None
        )
        if (
            ident.agent_depth >= 1
            or ident.subagent_run_id
            or (ctx.session_id and ctx.session_id.startswith("web_sub_"))
            or (
                caller_policy is not None
                and (caller_role != "primary" or not caller_policy.is_visible("tool", "delegate"))
            )
        ):
            yield ToolOutput(
                summary=f"delegate {aid} denied",
                details="nested delegation is disabled; only the primary agent may delegate",
                is_error=True,
            )
            return

        rejected = await _validate_target(manager, aid, ctx)
        if rejected is not None:
            yield rejected
            return

        resume_id = str(parameters.get("resume_run_id") or "").strip()
        resolved_resume_session: str | None = None
        if resume_id:
            resume_err, resolved_resume_session = await _validate_resume_run_id(
                resume_id,
                aid,
                ctx,
                bound_agent_runs=self._agent_runs,
                bound_session_repo=self._session_repo,
            )
            if resume_err is not None:
                yield resume_err
                return

        delegation = _delegation_context(ctx)
        delegation["agent_id"] = aid
        if resume_id:
            delegation["resume_run_id"] = resume_id
            if resolved_resume_session:
                delegation["persistent_session_id"] = resolved_resume_session

        # In-turn async mode: inside QuerySession, delegate spawns
        # immediately via AgentManager.spawn() and lets InTurnSubagentTracker wake
        # IterationLoop as each sub-agent finishes within the same continuous turn.
        tracker = caps.subagent_tracker
        if isinstance(tracker, InTurnSubagentTracker):
            spawn_req = SpawnRequest(
                agent_id=aid,
                task=task_text,
                user_id=ctx.user_id,
                username=ctx.username,
                parent_session_id=ctx.session_id or None,
                workspace_scope=ctx.workspace_scope,
                language=str(delegation.get("language") or "zh-CN"),
                project_id=str(delegation["project_id"]) if delegation.get("project_id") else None,
                parent_run_id=_parent_run_id(ctx),
                depth=_next_depth(ctx),
                context_mode="resume" if resume_id else "fresh",
                resume_run_id=resume_id or None,
                persistent_session_id=resolved_resume_session,
                orchestration_config=caps.orchestration_config,
                caller_role_kind=caller_role,
            )
            spawn_ports = {
                **ctx.ports,
                "cancel_signal": ctx.cancel.signal,
                "connection_id": ctx.connection_id,
                "parent_can_read_workspace": caps.catalog.parent_can_read_workspace,
            }
            try:
                handle = await manager.spawn(spawn_req, ctx_ports=spawn_ports)
            except (ValueError, RunStartError) as exc:
                yield ToolOutput(
                    summary=f"delegate {aid} failed",
                    details=str(exc),
                    is_error=True,
                )
                return
            tracker.register(handle)
            launch_payload = {
                "run_id": handle.run_id,
                "agent_id": aid,
                "status": "running",
                "note": (
                    "Running in background; results arrive automatically. Stop here and "
                    "end this turn without calling more tools or doing side work (do not "
                    "sleep or poll)."
                ),
            }
            launch_ref: dict[str, str] = {
                "run_id": handle.run_id,
                "agent_id": aid,
                "status": "running",
            }
            extra: dict[str, Any] = {
                "status": "running",
                "run_id": handle.run_id,
                "agent_id": aid,
                "subagent_runs": [launch_ref],
            }
            if handle.session_id and handle.session_id != f"web_sub_{handle.run_id}":
                launch_ref["session_id"] = handle.session_id
                extra["session_id"] = handle.session_id
            yield ToolOutput(
                summary=f"launched {aid} ({handle.run_id})",
                details=json.dumps(launch_payload, ensure_ascii=False, indent=2),
                details_format="json",
                is_error=False,
                extra_data=extra,
            )
            return

        # Direct standalone invocation (no QuerySession / InTurnSubagentTracker).
        try:
            result = await manager.run_subagent(
                agent_id=aid,
                task=task_text,
                scope=ctx.workspace_scope,
                parent_run_id=_parent_run_id(ctx),
                depth=_next_depth(ctx),
                context=delegation,
            )
        except TurnAuthRevokedError as exc:
            run_id_val = str(delegation.get("subagent_run_id") or "")
            refs = (
                [{"run_id": run_id_val, "agent_id": aid, "status": "failed"}] if run_id_val else []
            )
            raise TurnAuthRevokedError(
                exc.reason,
                str(exc),
                extra_data={"status": "failed", "subagent_runs": refs},
            ) from exc
        except asyncio.CancelledError:
            run_id_val = str(delegation.get("subagent_run_id") or "")
            partial = str(delegation.get("_cancelled_partial") or "").strip()
            entry = {
                "run_id": run_id_val,
                "agent_id": aid,
                "output": partial,
                "status": "cancelled",
            }
            yield ToolOutput(
                summary=f"subagent {aid} cancelled",
                details=json.dumps(entry, ensure_ascii=False, indent=2),
                details_format="json",
                is_error=True,
                extra_data={
                    "status": "cancelled",
                    "subagent_runs": _subagent_run_refs([entry]),
                },
            )
            return
        except TimeoutError as exc:
            run_id_val = str(delegation.get("subagent_run_id") or "")
            entry = {
                "run_id": run_id_val,
                "agent_id": aid,
                "output": str(delegation.get("_failed_error") or exc),
                "status": "timed_out",
            }
            yield ToolOutput(
                summary=f"subagent {aid} timed out",
                details=json.dumps(entry, ensure_ascii=False, indent=2),
                details_format="json",
                is_error=True,
                extra_data={
                    "status": "failed",
                    "subagent_runs": _subagent_run_refs([entry]),
                },
            )
            return
        except Exception as exc:
            run_id_val = str(delegation.get("subagent_run_id") or "")
            status = "timed_out" if delegation.get("_timed_out") else "failed"
            entry = {
                "run_id": run_id_val,
                "agent_id": aid,
                "output": str(delegation.get("_failed_error") or exc),
                "status": status,
            }
            yield ToolOutput(
                summary=f"subagent {aid} failed",
                details=json.dumps(entry, ensure_ascii=False, indent=2),
                details_format="json",
                is_error=True,
                extra_data={
                    "status": "failed",
                    "subagent_runs": _subagent_run_refs([entry]),
                },
            )
            return

        dr = delegation.get("_delegate_result")
        if isinstance(dr, DelegateResult):
            entry = dr.to_payload()
        else:
            entry = {
                "run_id": result.run.run_id,
                "agent_id": result.run.spec.agent_id,
                "output": result.output,
                "status": str(result.run.state),
            }
        succeeded = entry["status"] in {"succeeded", "done", "completed"}
        extra_data: dict[str, Any] = {
            "status": "succeeded" if succeeded else "failed",
            "subagent_runs": _subagent_run_refs([entry]),
        }
        if isinstance(dr, DelegateResult) and dr.full_output_path:
            extra_data["_exec_spills"] = [
                {
                    "stream": "subagent",
                    "path": dr.full_output_path,
                    "total_bytes": len(dr.summary.encode("utf-8", errors="replace")),
                    "capped": False,
                }
            ]
        yield ToolOutput(
            summary=f"1 subagent run ({aid})",
            details=json.dumps(entry, ensure_ascii=False, indent=2),
            details_format="json",
            is_error=not succeeded,
            extra_data=extra_data,
        )


def _subagent_run_refs(payload: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Extract run_id/agent_id refs from a delegate payload (metadata only)."""
    refs: list[dict[str, str]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        run_id = str(item.get("run_id") or "").strip()
        if not run_id:
            continue
        ref = {
            "run_id": run_id,
            "agent_id": str(item.get("agent_id") or ""),
            "status": str(item.get("status") or ""),
        }
        session_id = str(item.get("session_id") or "").strip()
        if session_id and session_id != f"web_sub_{run_id}":
            ref["session_id"] = session_id
        refs.append(ref)
    return refs


def _delegation_context(ctx: ToolExecutionContext) -> dict[str, Any]:
    ident = ctx.turn_identity
    caps = ctx.turn_capabilities
    project_id = ident.project_id
    if not project_id and ctx.workspace_scope.kind == "member":
        project_id, _sep, _uid = ctx.workspace_scope.id.partition("/")
    delegation: dict[str, Any] = {
        "user_id": ctx.user_id,
        "session_id": ctx.session_id,
        "root_session_id": ident.root_session_id,
        "connection_id": ctx.connection_id,
        "username": ctx.username,
        "language": ident.language,
        # 工作区 scope 必须透传给子智能体：否则 QuerySession 兜底成 session
        # 域，项目会话中父子会看到不同的文件系统（子落 users/<u>/sessions/）。
        "workspace_scope": ctx.workspace_scope,
        "on_agent_message": caps.on_agent_message,
        "agent_depth": ident.agent_depth,
        # Pass parent cancel signal; AgentManager creates a one-way child() per run.
        "cancel_signal": ctx.cancel.signal,
        "parent_can_read_workspace": caps.catalog.parent_can_read_workspace,
        "orchestration_config": caps.orchestration_config,
        "caller_role_kind": (
            getattr(caps.policy_evaluator, "role_kind", None)
            if caps.policy_evaluator is not None
            else None
        ),
        "_ports": ctx.ports,
    }
    if project_id:
        delegation["project_id"] = str(project_id)
    return delegation


def _next_depth(ctx: ToolExecutionContext) -> int:
    return ctx.turn_identity.agent_depth + 1


def _parent_run_id(ctx: ToolExecutionContext) -> str | None:
    # Prefer the active subagent's own run_id when nested delegation runs;
    # at depth 0, fall back to the parent query's run_id injected by query_handler.
    ident = ctx.turn_identity
    value = ident.subagent_run_id or ident.parent_run_id
    return str(value) if value else None


def _manager(ctx: ToolExecutionContext, bound_manager: AgentManager | None = None) -> AgentManager:
    manager = bound_manager if bound_manager is not None else ctx.tool_services.agent_manager
    if isinstance(manager, AgentManager):
        return manager
    return AgentManager(
        registry=RoleProfileRegistry(),
        storage_root=ctx.storage_root,
    )
