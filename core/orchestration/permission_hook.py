"""Unified pre-execution permission hook (AuthZ → Capability Policy → HITL Approval)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol, runtime_checkable

from core.auth.models import PermissionValue, Role
from core.auth.permissions import (
    ALWAYS_CONFIRM_TOOLS,
    AuthRevokedDecision,
    PermissionManager,
    PolicyDeniedDecision,
    ToolPermissionDecision,
)
from core.auth.tool_allowlist import SCOPE_GLOBAL, SCOPE_SESSION, ToolAllowlistPort
from core.tools.base import Tool, ToolMetadata, resolve_tool_metadata
from core.tools.builtin.deferred_tools import (
    ToolCallTool,
    deferred_pool_from_ports,
    evaluate_deferred_policy,
    resolve_deferred_target,
)
from core.tools.deferred_pool import DeferredToolEntry, validate_tool_arguments

ResolvedAuthContext = dict[str, Any] | AuthRevokedDecision | None
ContextResolver = Callable[[dict[str, Any]], Awaitable[ResolvedAuthContext]]


@runtime_checkable
class PermissionHook(Protocol):
    async def allow_execution(
        self,
        *,
        tool_name: str,
        params: dict[str, Any],
        user_context: dict[str, Any],
    ) -> ToolPermissionDecision: ...


class RbacPermissionHook:
    """Single pre-execution authorization & approval gate for every tool call.

    Precedence (strictly monotonic):
      1. Live AuthZ re-check (account active + project writable) → ``AuthRevokedDecision``
      2. Agent capability / ``PolicyEvaluator`` (hard guard, explicit tool allowlist,
         declarative deny rules, MCP binding gates)
         → ``PolicyDeniedDecision``
      3. ``PermissionManager`` (``non_deniable`` / ``always_confirm`` / custom role map
         / user approval mode ``auto`` vs ``confirm``)
      4. Declarative ``PermissionRule(effect="allow")`` & user allowlist
         (skipped for ``always_confirm`` and declarative ``ask`` rules)
      5. ``approval_policy == "auto_deny"`` → deny without prompting
      6. Interactive user confirmation + post-approval AuthZ re-check
    """

    def __init__(
        self,
        manager: PermissionManager,
        allowlist: ToolAllowlistPort | None = None,
        *,
        tool_lookup: Callable[[str], Tool | None] | None = None,
        context_resolver: ContextResolver | None = None,
    ) -> None:
        self._manager = manager
        self._allowlist = allowlist
        self._tool_lookup = tool_lookup
        self._context_resolver = context_resolver

    async def allow_execution(
        self,
        *,
        tool_name: str,
        params: dict[str, Any],
        user_context: dict[str, Any],
    ) -> ToolPermissionDecision:
        # 1. Live AuthZ re-check (account active + project write permission).
        if self._context_resolver is not None:
            resolved = await self._context_resolver(user_context)
            if isinstance(resolved, AuthRevokedDecision):
                return resolved
            if resolved is None:
                return AuthRevokedDecision()
            user_context = resolved
        try:
            role = Role(user_context.get("role", Role.USER.value))
        except ValueError:
            return False

        ports = user_context.get("_ports") if isinstance(user_context.get("_ports"), dict) else {}
        policy = ports.get("policy_evaluator") or user_context.get("policy_evaluator")
        active_lookup = ports.get("_active_tool_lookup") or user_context.get("_active_tool_lookup")
        level = user_context.get("tool_permission_level")

        # Resolve tool instance & parameter-aware ToolMetadata once.
        outer_tool = _lookup_tool(tool_name, active_lookup, self._tool_lookup)
        outer_meta = _resolve_meta(outer_tool, params)

        # 2. Capability / PolicyEvaluator check (tool + MCP + skill + delegate + readonly).
        resolved_skill_targets: tuple[str, ...] | None = None
        target_resolver = getattr(outer_tool, "resolve_policy_targets", None)
        if callable(target_resolver) and policy is not None:
            resolved_skill_targets = await target_resolver(
                params,
                policy=policy,
                ports=ports,
                user_context=user_context,
            )
        policy_outcome = _evaluate_policy_for_call(
            policy,
            tool_name=tool_name,
            params=params,
            tool=outer_tool,
            metadata=outer_meta,
            resolved_skill_targets=resolved_skill_targets,
        )
        if policy_outcome == "deny":
            return PolicyDeniedDecision(tool_name=tool_name)

        effective_tool_name = tool_name
        effective_params = params
        resolved_deferred_tool: Tool | None = None
        resolved_deferred_entry: DeferredToolEntry | None = None
        if tool_name == "tool_call":
            outer_decision = self._manager.decide(
                role=role,
                tool_name="tool_call",
                params=params,
                level=level,
                metadata=ToolCallTool.metadata,
            )
            if outer_decision == PermissionValue.DENY:
                return False
            pool = deferred_pool_from_ports(ports)
            if pool is not None:
                entry, target_args, err = resolve_deferred_target(params, pool)
                if entry is None:
                    # Enforce MCP policy before ToolCallTool sees unknown targets so denied
                    # MCP servers/patterns cannot be probed or enumerated.
                    raw_name = str(params.get("name") or "").strip()
                    if raw_name and policy is not None:
                        candidates = [raw_name]
                        if raw_name.startswith("mcp__") and raw_name.count("__") >= 2:
                            _, slug, tool_part = raw_name.split("__", 2)
                            candidates.append(f"{slug}:{tool_part}")
                        if any(policy.evaluate("mcp", cand) == "deny" for cand in candidates):
                            return PolicyDeniedDecision(tool_name=raw_name)
                    return True
                effective_tool_name = entry.tool.name
                effective_params = target_args
                resolved_deferred_tool = entry.tool
                resolved_deferred_entry = entry
                target_outcome = evaluate_deferred_policy(policy, entry, target_args)
                if target_outcome == "deny":
                    return PolicyDeniedDecision(tool_name=entry.canonical_name)
                if target_outcome == "ask":
                    policy_outcome = "ask"
                elif target_outcome == "allow" and policy_outcome != "ask":
                    policy_outcome = "allow"
                if err is not None:
                    return True

        force_ask = policy_outcome == "ask"
        policy_allow = policy_outcome == "allow"

        effective_tool = resolved_deferred_tool or outer_tool
        effective_meta = (
            _resolve_meta(effective_tool, effective_params)
            if resolved_deferred_tool is not None
            else outer_meta
        )

        # 3. PermissionManager baseline decision (non_deniable / always_confirm / role / level).
        decision = self._manager.decide(
            role=role,
            tool_name=effective_tool_name,
            params=effective_params,
            level=level,
            metadata=effective_meta,
        )
        if decision == PermissionValue.DENY:
            return False
        # Skip confirmation popup for deferred calls whose arguments fail local schema validation.
        if (
            resolved_deferred_entry is not None
            and validate_tool_arguments(resolved_deferred_entry, effective_params) is not None
        ):
            return True
        if decision == PermissionValue.AUTO_APPROVE and not force_ask:
            return True

        always_confirm = (
            force_ask
            or (effective_meta is not None and effective_meta.permission_tier == "always_confirm")
            or (effective_tool_name in ALWAYS_CONFIRM_TOOLS)
        )
        # 4. Explicit declarative allow rule honors skipping confirmation (never overrides
        #    always_confirm, force_ask, or deny).
        if policy_allow and not always_confirm:
            return True

        user_id = user_context.get("user_id")
        session_id = (
            user_context.get("root_session_id")
            or ports.get("root_session_id")
            or user_context.get("session_id")
            or user_context.get("chat_session_id")
        )
        agent_id = user_context.get("agent_id")
        agent_name = user_context.get("agent_name")
        run_id = user_context.get("subagent_run_id") or user_context.get("run_id")
        allowlist_session_id = (
            f"{session_id}::agent:{agent_id}"
            if isinstance(session_id, str) and isinstance(agent_id, str) and agent_id
            else session_id
        )
        if not always_confirm and self._allowlist is not None and isinstance(user_id, str):
            if isinstance(allowlist_session_id, str) and await self._allowlist.is_allowed(
                scope=SCOPE_SESSION,
                user_id=user_id,
                session_id=allowlist_session_id,
                tool_name=effective_tool_name,
            ):
                return True
            if await self._allowlist.is_allowed(
                scope=SCOPE_GLOBAL,
                user_id=user_id,
                session_id=None,
                tool_name=effective_tool_name,
            ):
                return True

        # 5. Headless / background subagent auto_deny skips prompting and refuses immediately.
        if user_context.get("approval_policy") == "auto_deny":
            return False

        # 6. Interactive confirmation + post-approval AuthZ re-check.
        approved = await self._manager.request_user_confirm(
            role=role,
            tool_name=effective_tool_name,
            params=effective_params,
            level=level,
            user_id=user_id if isinstance(user_id, str) else None,
            session_id=session_id if isinstance(session_id, str) else None,
            agent_id=agent_id if isinstance(agent_id, str) and agent_id else None,
            agent_name=agent_name if isinstance(agent_name, str) and agent_name else None,
            run_id=run_id if isinstance(run_id, str) and run_id else None,
            force_confirm=force_ask,
            metadata=effective_meta,
        )
        if approved is True and self._context_resolver is not None:
            resolved = await self._context_resolver(user_context)
            if isinstance(resolved, AuthRevokedDecision):
                return resolved
            if resolved is None:
                return AuthRevokedDecision()
            try:
                post_role = Role(resolved.get("role", Role.USER.value))
            except ValueError:
                return False
            post_decision = self._manager.decide(
                role=post_role,
                tool_name=effective_tool_name,
                params=effective_params,
                level=resolved.get("tool_permission_level"),
                metadata=effective_meta,
            )
            return post_decision != PermissionValue.DENY
        return approved


def _lookup_tool(
    tool_name: str,
    active_lookup: Any,
    fallback_lookup: Callable[[str], Tool | None] | None,
) -> Tool | None:
    tool = active_lookup(tool_name) if callable(active_lookup) else None
    if tool is None and fallback_lookup is not None:
        tool = fallback_lookup(tool_name)
    return tool


def _resolve_meta(tool: Tool | None, params: dict[str, Any]) -> ToolMetadata | None:
    if tool is None:
        return None
    if isinstance(getattr(tool, "metadata", None), ToolMetadata) or callable(
        getattr(tool, "metadata_for", None)
    ):
        return resolve_tool_metadata(tool, params)
    return None


def _evaluate_policy_for_call(
    policy: Any,
    *,
    tool_name: str,
    params: dict[str, Any],
    tool: Tool | None = None,
    metadata: ToolMetadata | None = None,
    mcp_target: str | None = None,
    resolved_skill_targets: tuple[str, ...] | None = None,
) -> str:
    """Evaluate all relevant PolicyEvaluator domains for a tool invocation."""
    if policy is None or not hasattr(policy, "evaluate"):
        return "default"
    try:
        tool_outcome = str(policy.evaluate("tool", tool_name, params=params, metadata=metadata))
    except TypeError:
        tool_outcome = str(policy.evaluate("tool", tool_name))
    outcomes: list[str] = [tool_outcome]
    if mcp_target:
        outcomes.append(str(policy.evaluate("mcp", mcp_target)))
    if tool_name.startswith("mcp__"):
        binding = getattr(tool, "_binding", None)
        meta = getattr(binding, "metadata", None) or {}
        slug = str(meta.get("slug") or "").strip()
        remote = str(meta.get("remote_tool") or "").strip()
        if not slug or not remote:
            parts = tool_name.split("__", 2)
            if len(parts) == 3:
                slug, remote = parts[1], parts[2]
        canonical_mcp = f"{slug}:{remote}" if slug and remote else tool_name
        side_effect = bool(getattr(binding, "side_effect", False))
        if hasattr(policy, "is_mcp_binding_allowed") and not policy.is_mcp_binding_allowed(
            canonical_mcp, side_effect=side_effect
        ):
            return "deny"
        outcomes.append(str(policy.evaluate("mcp", canonical_mcp)))
        if canonical_mcp != tool_name:
            outcomes.append(str(policy.evaluate("mcp", tool_name)))
    elif tool_name == "skill_get":
        if resolved_skill_targets is not None:
            for target_sid in resolved_skill_targets:
                outcomes.append(str(policy.evaluate("skill", target_sid)))
        else:
            sid = str(params.get("skill_id") or params.get("skill") or "").strip()
            if sid:
                outcomes.append(str(policy.evaluate("skill", sid)))
    elif tool_name == "delegate":
        aid = str(params.get("agent_id") or "").strip() or "general"
        outcomes.append(str(policy.evaluate("delegate", aid)))
    if "deny" in outcomes:
        return "deny"
    if "ask" in outcomes:
        return "ask"
    if "allow" in outcomes:
        return "allow"
    return "default"
