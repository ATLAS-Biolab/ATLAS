"""Unified declarative capability & policy evaluator (monotonic deny > ask > allow)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any, Literal

from core.agents.models import (
    AgentProfile,
    AgentRoleKind,
    ApprovalPolicy,
    MemoryAccess,
    PermissionDomain,
    PermissionRule,
)
from core.agents.tool_groups import (
    SKILL_SURFACE_TOOLS,
    is_hard_denied_for_delegated,
)
from core.memory.models import MEMORY_TOOL_NAME
from core.tools.base import Tool, ToolMetadata, resolve_tool_metadata

EvalOutcome = Literal["allow", "ask", "deny", "default"]


def tighten_approval_policy(
    profile: ApprovalPolicy,
    override: ApprovalPolicy | None = None,
    *,
    parent: ApprovalPolicy | None = None,
) -> ApprovalPolicy:
    """Resolve and monotonically tighten approval_policy (auto_deny can never widen)."""
    if parent == "auto_deny" or profile == "auto_deny" or override == "auto_deny":
        return "auto_deny"
    return "bubble"


@dataclass(frozen=True)
class PolicyEvaluator:
    """Evaluates action visibility & execution rights across tool / mcp / skill / delegate.

    Precedence (strictly monotonic, tools list is the single source of truth):
      1. Platform hard guard (DELEGATED_HARD_DENY_TOOLS, skill surface gates, nesting cap)
      2. Explicit tool allowlist (when not primary and not wildcard-inheriting ``"*"``)
      3. Explicit ``deny`` rules (any matching deny wins)
      4. Explicit ``ask`` / ``allow`` rules (last-match-wins); else ``default``
    """

    role_kind: AgentRoleKind = "specialist"
    rules: tuple[PermissionRule, ...] = ()
    skills_mode: Literal["none", "explicit", "catalog"] = "none"
    allowed_skill_ids: frozenset[str] = frozenset()
    depth: int = 1
    in_team_run: bool = False
    # Explicit tool allowlist (None means primary or wildcard "*" inheriting parent pool).
    explicit_tool_names: frozenset[str] | None = None
    extra_allowed_tools: frozenset[str] = field(default_factory=frozenset)
    memory_access: MemoryAccess | None = None

    def evaluate(
        self,
        domain: PermissionDomain,
        target: str,
        *,
        params: dict[str, Any] | None = None,
        metadata: ToolMetadata | None = None,
    ) -> EvalOutcome:
        name = str(target or "").strip()
        if not name:
            return "deny"

        if domain == "tool":
            return self._evaluate_tool(name, params=params, metadata=metadata)
        if domain == "skill":
            return self._evaluate_skill(name)
        if domain == "mcp":
            return self._evaluate_mcp(name)
        if domain == "delegate":
            return self._evaluate_delegate(name)
        return "deny"

    def is_visible(
        self,
        domain: PermissionDomain,
        target: str,
        *,
        metadata: ToolMetadata | None = None,
    ) -> bool:
        """Return True iff *target* may appear in LLM schemas / catalogs."""
        return self.evaluate(domain, target, metadata=metadata) != "deny"

    def is_skill_allowed(self, skill_id: str) -> bool:
        return self.evaluate("skill", skill_id) != "deny"

    def is_delegate_allowed(self, agent_id: str) -> bool:
        return self.evaluate("delegate", agent_id) != "deny"

    def filter_tools(self, tools: Sequence[Tool]) -> list[Tool]:
        """Prune denied tools out of the LLM-visible tool list."""
        visible: list[Tool] = []
        for tool in tools:
            raw_meta = getattr(tool, "metadata", None)
            if callable(getattr(tool, "metadata_for", None)):
                # Dual-mode tools (e.g. ssh_job status/logs vs cancel) remain visible in
                # readonly schemas and are enforced with actual params at call time.
                meta: ToolMetadata | None = ToolMetadata(
                    read_only=True,
                    concurrency_safe=True,
                    permission_tier="auto",
                )
            else:
                meta = raw_meta if isinstance(raw_meta, ToolMetadata) else None
            if self.is_visible("tool", tool.name, metadata=meta):
                visible.append(tool)
        return visible

    def filter_delegate_targets(self, agents: Iterable[AgentProfile]) -> list[AgentProfile]:
        """Return only directly delegatable profiles permitted by delegate rules."""
        return [
            agent
            for agent in agents
            if agent.is_directly_delegatable and self.is_delegate_allowed(agent.agent_id)
        ]

    # ── Domain evaluators ───────────────────────────────────────────────────

    def _evaluate_tool(
        self,
        name: str,
        *,
        params: dict[str, Any] | None = None,
        metadata: ToolMetadata | None = None,
    ) -> EvalOutcome:
        del metadata
        # 1. Platform hard guard (unconditional single-level delegation + delegated denials)
        if is_hard_denied_for_delegated(
            name,
            role_kind=self.role_kind,
            depth=self.depth,
            in_team_run=self.in_team_run,
        ):
            return "deny"

        # Personal memory ceiling: monotonic, never widens hard deny
        if name == MEMORY_TOOL_NAME:
            effective_mem: MemoryAccess = (
                self.memory_access
                if self.memory_access is not None
                else ("read_write" if self.role_kind == "primary" else "none")
            )
            if effective_mem == "none":
                return "deny"
            if effective_mem == "read_only" and params is not None:
                op = str(params.get("operation") or "").strip()
                if op and op != "read":
                    return "deny"

        # Skill surface is governed strictly by skills_mode
        if name in SKILL_SURFACE_TOOLS:
            if self.skills_mode == "none":
                return "deny"
            if self.skills_mode == "explicit" and name == "skill_search":
                return "deny"
            if self._matches_deny("tool", name):
                return "deny"
            # Explicit whitelist mode allows skill_get even if not repeated in tools list
            if self.skills_mode == "explicit" and name == "skill_get":
                return self._rule_outcome("tool", name, default="allow")

        # 2. Explicit tool allowlist (SSOT; deferred canonical names, mcp__*,
        # and extra_allowed_tools bypass the bare builtin allowlist).
        if (
            self.explicit_tool_names is not None
            and name not in self.explicit_tool_names
            and name not in self.extra_allowed_tools
            and not name.startswith("mcp__")
            and ":" not in name
        ):
            return "deny"

        # 3. Explicit deny rules (monotonic: any matching deny wins)
        if self._matches_deny("tool", name):
            return "deny"

        # 4. Explicit ask / allow rules
        return self._rule_outcome("tool", name, default="default")

    def _evaluate_skill(self, skill_id: str) -> EvalOutcome:
        if self.skills_mode == "none":
            return "deny"
        if self._matches_deny("skill", skill_id):
            return "deny"
        if self.skills_mode == "explicit" and skill_id not in self.allowed_skill_ids:
            return "deny"
        return self._rule_outcome("skill", skill_id, default="allow")

    def _evaluate_mcp(self, mcp_target: str) -> EvalOutcome:
        if self._matches_deny("mcp", mcp_target):
            return "deny"
        return self._rule_outcome("mcp", mcp_target, default="default")

    def is_mcp_binding_allowed(self, mcp_target: str, *, side_effect: bool = False) -> bool:
        """Evaluate MCP visibility against declarative deny rules."""
        del side_effect
        return self.evaluate("mcp", mcp_target) != "deny"

    def allows_dynamic_mcp(self) -> bool:
        """Whether this policy allows dynamic session-mounted MCP & deferred meta-tools.

        Separates static ``mcp_binding`` (what is pre-bound by default) from
        capability policy (whether the agent is allowed to use dynamic MCP /
        ``tool_search`` / ``tool_call`` at runtime).
        """
        if self._matches_deny("mcp", "*"):
            return False
        return (
            self._evaluate_tool("tool_search") != "deny"
            and self._evaluate_tool("tool_call") != "deny"
        )

    def _evaluate_delegate(self, agent_id: str) -> EvalOutcome:
        if self.role_kind != "primary" or self.depth >= 1:
            return "deny"
        if self._matches_deny("tool", "delegate"):
            return "deny"
        if self._matches_deny("delegate", agent_id):
            return "deny"
        # If there are explicit delegate allow rules, treat them as an allowlist
        delegate_allows = [
            rule for rule in self.rules if rule.domain == "delegate" and rule.effect == "allow"
        ]
        if delegate_allows:
            if any(fnmatchcase(agent_id, rule.pattern) for rule in delegate_allows):
                return self._rule_outcome("delegate", agent_id, default="allow")
            return "deny"
        return self._rule_outcome("delegate", agent_id, default="default")

    def _matches_deny(self, domain: PermissionDomain, target: str) -> bool:
        return any(
            rule.domain == domain and rule.effect == "deny" and fnmatchcase(target, rule.pattern)
            for rule in self.rules
        )

    def _rule_outcome(
        self,
        domain: PermissionDomain,
        target: str,
        *,
        default: EvalOutcome,
    ) -> EvalOutcome:
        matched: EvalOutcome | None = None
        for rule in self.rules:
            if rule.domain == domain and fnmatchcase(target, rule.pattern):
                matched = rule.effect
        return matched if matched is not None else default


def resolve_policy_metadata(
    tool: Tool | None, params: dict[str, Any] | None
) -> ToolMetadata | None:
    """Resolve parameter-aware ToolMetadata for policy checks when *tool* declares it."""
    if tool is None:
        return None
    if isinstance(getattr(tool, "metadata", None), ToolMetadata) or callable(
        getattr(tool, "metadata_for", None)
    ):
        return resolve_tool_metadata(tool, params)
    return None
