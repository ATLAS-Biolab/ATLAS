"""Unified AgentProfile, capability/governance specs, and delegation contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from core.agents.policy import PolicyEvaluator
    from core.prompts.compiler import PromptSpec
    from core.tools.base import Tool
    from core.tools.paths import WorkspaceScope

# Platform main-session agent (Admin-managed; not callable via delegate).
MAIN_AGENT_ID = "atlas"
MAIN_AGENT_CATEGORY = "main"
# Wildcard entry in AgentProfile.tools meaning "inherit caller's active tool pool".
INHERIT_TOOLS_WILDCARD = "*"

AgentRoleKind = Literal["primary", "specialist", "generic", "team_member", "internal"]
RuntimeKind = Literal["local", "remote_a2a"]
ApprovalPolicy = Literal["bubble", "auto_deny"]
MemoryAccess = Literal["none", "read_only", "read_write"]
ContextMode = Literal["fresh", "fork_prefix", "resume"]
DeliveryMode = Literal["caller", "parent_inbox"]
PermissionDomain = Literal["tool", "mcp", "skill", "delegate"]
PermissionEffect = Literal["allow", "ask", "deny"]

VALID_ROLE_KINDS = frozenset({"primary", "specialist", "generic", "team_member", "internal"})
VALID_RUNTIME_KINDS = frozenset({"local", "remote_a2a"})
VALID_APPROVAL_POLICIES = frozenset({"bubble", "auto_deny"})
VALID_MEMORY_ACCESS = frozenset({"none", "read_only", "read_write"})
_MEMORY_ACCESS_RANK: dict[MemoryAccess, int] = {
    "none": 0,
    "read_only": 1,
    "read_write": 2,
}


def resolve_effective_memory_access(
    declared: MemoryAccess | None,
    *,
    role_kind: AgentRoleKind | None,
    is_review: bool = False,
    is_job_wake: bool = False,
    session_id: str = "",
    parent_memory_access: MemoryAccess | None = None,
) -> MemoryAccess:
    """Resolve effective personal-memory access ceiling monotonically.

    Platform hard denials (non-primary/subagent, review, job_wake, non-user-facing
    session IDs) always collapse to ``"none"`` regardless of profile declaration.
    Unset ``declared=None`` preserves existing role/surface defaults.
    """
    from core.session.ids import is_user_facing_chat_session_id

    if role_kind != "primary" or is_review or is_job_wake:
        return "none"
    if session_id and not is_user_facing_chat_session_id(session_id):
        return "none"
    effective: MemoryAccess = "read_write"
    for ceiling in (declared, parent_memory_access):
        if (
            ceiling in VALID_MEMORY_ACCESS
            and _MEMORY_ACCESS_RANK[ceiling] < _MEMORY_ACCESS_RANK[effective]
        ):
            effective = ceiling
    return effective


def category_to_role_kind(category: str | None) -> AgentRoleKind:
    mapping: dict[str, AgentRoleKind] = {
        "main": "primary",
        "primary": "primary",
        "worker": "specialist",
        "specialist": "specialist",
        "generic": "generic",
        "team_member": "team_member",
        "team_orchestration": "internal",
        "internal": "internal",
    }
    return mapping.get((category or "").strip(), "specialist")


def role_kind_to_category(role_kind: str | None) -> str:
    mapping = {
        "primary": "main",
        "specialist": "worker",
        "generic": "worker",
        "team_member": "team_member",
        "internal": "team_orchestration",
    }
    return mapping.get((role_kind or "").strip(), "worker")


def can_bind_private_agent_skills(
    *,
    scope: str,
    is_primary: bool,
    is_admin: bool = True,
) -> bool:
    """Single source of truth for whether an agent may bind private ``skills/agents/`` packages."""
    return bool(is_admin and scope == "public" and not is_primary)


@dataclass(frozen=True)
class SkillBindingSpec:
    """Skill binding contract (honored identically by primary and delegated runs)."""

    mode: Literal["none", "explicit", "catalog"] = "none"
    ids: tuple[str, ...] = ()
    preload: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"mode": self.mode, "ids": list(self.ids), "preload": self.preload}

    @classmethod
    def from_raw(cls, raw: Any, *, fallback_ids: list[str] | None = None) -> SkillBindingSpec:
        if isinstance(raw, cls):
            return raw
        if isinstance(raw, dict):
            mode_raw = str(raw.get("mode") or "none").strip()
            mode: Literal["none", "explicit", "catalog"] = (
                mode_raw if mode_raw in {"none", "explicit", "catalog"} else "none"  # type: ignore[assignment]
            )
            ids_raw = raw.get("ids") if isinstance(raw.get("ids"), list | tuple) else []
            ids = tuple(str(i).strip() for i in ids_raw if str(i).strip())
            preload = bool(raw.get("preload", False))
            return cls(mode=mode, ids=ids, preload=preload)
        cleaned = tuple(str(i).strip() for i in (fallback_ids or []) if str(i).strip())
        if cleaned:
            return cls(mode="explicit", ids=cleaned, preload=False)
        return cls()


@dataclass(frozen=True)
class McpBindingSpec:
    """MCP server binding contract."""

    mode: Literal["none", "explicit", "inherit"] = "none"
    slugs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"mode": self.mode, "slugs": list(self.slugs)}

    @classmethod
    def from_raw(cls, raw: Any) -> McpBindingSpec:
        if isinstance(raw, cls):
            return raw
        if isinstance(raw, dict):
            mode_raw = str(raw.get("mode") or "none").strip()
            mode: Literal["none", "explicit", "inherit"] = (
                mode_raw if mode_raw in {"none", "explicit", "inherit"} else "none"  # type: ignore[assignment]
            )
            slugs_raw = raw.get("slugs") if isinstance(raw.get("slugs"), list | tuple) else []
            slugs = tuple(str(s).strip() for s in slugs_raw if str(s).strip())
            return cls(mode=mode, slugs=slugs)
        return cls()


@dataclass(frozen=True)
class PermissionRule:
    """Declarative glob rule governing tool / mcp / skill / delegate actions."""

    domain: PermissionDomain
    pattern: str
    effect: PermissionEffect
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "domain": self.domain,
            "pattern": self.pattern,
            "effect": self.effect,
        }
        if self.reason:
            data["reason"] = self.reason
        return data

    @classmethod
    def from_raw(cls, raw: Any) -> PermissionRule | None:
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, dict):
            return None
        domain = str(raw.get("domain") or "").strip()
        pattern = str(raw.get("pattern") or "").strip()
        effect = str(raw.get("effect") or "").strip()
        if domain not in {"tool", "mcp", "skill", "delegate"}:
            return None
        if not pattern or effect not in {"allow", "ask", "deny"}:
            return None
        return cls(
            domain=domain,  # type: ignore[arg-type]
            pattern=pattern,
            effect=effect,  # type: ignore[arg-type]
            reason=str(raw.get("reason") or "").strip(),
        )


@dataclass(frozen=True)
class AgentLimits:
    """Internal/legacy read-only per-agent tightening ceilings (None inherits platform policy)."""

    max_iterations: int | None = None
    timeout_seconds: int | None = None
    max_summary_chars: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_iterations": self.max_iterations,
            "timeout_seconds": self.timeout_seconds,
            "max_summary_chars": self.max_summary_chars,
        }

    @classmethod
    def from_raw(cls, raw: Any, *, strict: bool = False) -> AgentLimits:
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, dict):
            if strict:
                raise ValueError("limits must be a JSON object")
            return cls()
        allowed = {"max_iterations", "timeout_seconds", "max_summary_chars"}
        if strict:
            unknown = sorted(set(raw) - allowed)
            if unknown:
                raise ValueError(f"unsupported limits field(s): {', '.join(unknown)}")

        def _opt_int(key: str) -> int | None:
            val = raw.get(key)
            if val is None or (isinstance(val, str) and not val.strip()):
                return None
            if isinstance(val, (bool, float)):
                if strict:
                    raise ValueError(f"limits.{key} must be a non-negative integer")
                return None
            try:
                parsed = int(val)
            except (TypeError, ValueError) as exc:
                if strict:
                    raise ValueError(f"limits.{key} must be a non-negative integer") from exc
                return None
            if parsed < 0:
                if strict:
                    raise ValueError(f"limits.{key} must be >= 0")
                return 0
            return parsed

        return cls(
            max_iterations=_opt_int("max_iterations"),
            timeout_seconds=_opt_int("timeout_seconds"),
            max_summary_chars=_opt_int("max_summary_chars"),
        )


@dataclass(frozen=True)
class AgentProfile:
    """Single source of truth for primary, specialist, generic, team, and internal agents."""

    agent_id: str
    name: str
    instructions: str
    description: str = ""
    # Tool specs (SSOT): bare tool names, group:<name>,
    # or "*" to inherit caller's active tool pool. Empty list means zero tools for sub-agents.
    tools: list[str] = field(default_factory=list)
    # Legacy/convenience bound skill IDs (always synced with skill_binding.ids)
    skills: list[str] = field(default_factory=list)
    role: str | None = None
    model: str | None = None
    thinking_enabled: bool | None = None
    thinking_effort: str | None = None

    # Classification & tenancy
    role_kind: AgentRoleKind | None = None
    category: str = ""  # Legacy compat mirror: main | worker | team_member | team_orchestration
    scope: str = "public"  # "public" | "user"
    created_by: str | None = None
    is_active: bool = True

    # Unified harness governance & bindings
    runtime_kind: RuntimeKind = "local"
    remote_config: dict[str, Any] = field(default_factory=dict)
    approval_policy: ApprovalPolicy = "bubble"
    memory_access: MemoryAccess | None = None
    skill_binding: SkillBindingSpec | None = None
    mcp_binding: McpBindingSpec = field(default_factory=McpBindingSpec)
    permission_rules: tuple[PermissionRule, ...] = ()
    limits: AgentLimits = field(default_factory=AgentLimits)

    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        # 1. Reconcile role_kind <-> legacy category
        if self.role_kind is None:
            resolved_kind = category_to_role_kind(self.category or "worker")
        else:
            resolved_kind = self.role_kind
        resolved_cat = role_kind_to_category(resolved_kind)
        object.__setattr__(self, "role_kind", resolved_kind)
        object.__setattr__(self, "category", resolved_cat)

        # 2. Clean tools list
        cleaned_tools = [str(item).strip() for item in (self.tools or []) if str(item).strip()]
        object.__setattr__(self, "tools", cleaned_tools)

        # 2b. Validate optional memory_access ceiling
        if self.memory_access is not None:
            cleaned_mem = str(self.memory_access).strip()
            if not cleaned_mem:
                object.__setattr__(self, "memory_access", None)
            elif cleaned_mem not in VALID_MEMORY_ACCESS:
                raise ValueError(
                    f"invalid memory_access {self.memory_access!r}; "
                    "expected one of: none, read_only, read_write"
                )
            else:
                object.__setattr__(self, "memory_access", cleaned_mem)

        # 3. Reconcile skill_binding <-> skills list
        cleaned_skills = [str(item).strip() for item in (self.skills or []) if str(item).strip()]
        if self.skill_binding is None:
            if resolved_kind == "primary":
                binding = SkillBindingSpec(mode="catalog", ids=tuple(cleaned_skills), preload=False)
            elif cleaned_skills:
                binding = SkillBindingSpec(
                    mode="explicit", ids=tuple(cleaned_skills), preload=False
                )
            else:
                binding = SkillBindingSpec(mode="none", ids=(), preload=False)
        else:
            binding = self.skill_binding
            if not binding.ids and cleaned_skills:
                binding = SkillBindingSpec(
                    mode=binding.mode, ids=tuple(cleaned_skills), preload=binding.preload
                )
        object.__setattr__(self, "skill_binding", binding)
        object.__setattr__(self, "skills", list(binding.ids))

        # 4. Normalize permission_rules tuple
        if not isinstance(self.permission_rules, tuple):
            normalized_rules = tuple(
                rule
                for item in (self.permission_rules or ())
                if (rule := PermissionRule.from_raw(item)) is not None
            )
            object.__setattr__(self, "permission_rules", normalized_rules)

    @property
    def inherits_parent_tools(self) -> bool:
        return INHERIT_TOOLS_WILDCARD in self.tools

    @property
    def effective_role(self) -> str:
        return self.role or self.agent_id

    @property
    def is_main(self) -> bool:
        return self.role_kind == "primary"

    @property
    def is_primary(self) -> bool:
        return self.role_kind == "primary"

    @property
    def is_directly_delegatable(self) -> bool:
        return self.is_active and self.role_kind in {"specialist", "generic"}


# Backwards-compatible alias used across core/apps/tests during transition.
AgentConfig = AgentProfile


@dataclass(frozen=True)
class InvocationOverlay:
    """Layer 2: per-run dynamic overlay (can add authorized resources or tighten guards)."""

    extra_skills: tuple[str, ...] = ()
    extra_mcp_slugs: tuple[str, ...] = ()
    approval_policy_override: ApprovalPolicy | None = None
    max_iterations_override: int | None = None
    timeout_seconds_override: int | None = None
    extra_rules: tuple[PermissionRule, ...] = ()
    extra_ports: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SpawnRequest:
    """Unified request to launch or resume an agent run via AgentOrchestratorPort."""

    agent_id: str
    task: str
    user_id: str
    username: str
    parent_session_id: str | None
    workspace_scope: WorkspaceScope
    language: str = "zh-CN"
    project_id: str | None = None
    parent_run_id: str | None = None
    depth: int = 1
    context_mode: ContextMode = "fresh"
    resume_run_id: str | None = None
    persistent_session_id: str | None = None
    overlay: InvocationOverlay = field(default_factory=InvocationOverlay)
    delivery: DeliveryMode = "caller"
    # Snapshotted parent turn orchestration policy (None falls back to runner/manager provider).
    orchestration_config: Any = None
    # Trusted caller role kind for defense-in-depth nesting checks (None when omitted by callers).
    caller_role_kind: str | None = None


@dataclass(frozen=True)
class DelegateResult:
    """Structured result returned from a delegated agent run."""

    run_id: str
    session_id: str
    agent_id: str
    agent_name: str
    status: Literal["succeeded", "failed", "cancelled", "timed_out", "interrupted"]
    summary: str
    truncated: bool = False
    full_output_path: str | None = None
    modified_files: tuple[str, ...] = ()
    metrics: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_payload(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "agent_id": self.agent_id,
            "agent_name": self.agent_name,
            "status": self.status,
            "output": self.summary,
        }
        if self.truncated:
            data["truncated"] = True
        if self.full_output_path:
            data["full_output_path"] = self.full_output_path
        if self.modified_files:
            data["modified_files"] = list(self.modified_files)
        if self.metrics:
            data["metrics"] = dict(self.metrics)
        if self.error:
            data["error"] = self.error
        return data


@dataclass(frozen=True)
class AgentExecutionSpec:
    """Immutable compiled blueprint consumed by QuerySession (zero if-subagent branches)."""

    profile: AgentProfile
    system_prompt: str
    tools: tuple[Tool, ...]
    policy: PolicyEvaluator
    skills_mode: Literal["none", "explicit", "catalog"]
    allowed_skill_ids: frozenset[str]
    preloaded_skill_prompt: str
    must_get_skills: bool
    model_override: str | None
    thinking_enabled: bool | None
    thinking_effort: str | None
    approval_policy: ApprovalPolicy
    max_iterations: int
    timeout_seconds: int | None
    max_summary_chars: int
    language: str
    project_id: str | None
    username: str
    runtime_context_block: str = ""
    deferred_tools: tuple[Tool, ...] = ()
    # Resolved SkillSummary objects for skills_mode="explicit" runs (passed into child ports).
    resolved_explicit_skills: tuple[Any, ...] = ()
    # Canonical declarative prompt recipe + explicit L1 skill digest consumed by QuerySession.
    prompt_spec: PromptSpec | None = None
    explicit_skills_catalog: str = ""
    # Tools pruned at assembly time because declared ``tool.requires`` capabilities were absent.
    unavailable_tools: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # Effective monotonic personal-memory ceiling resolved at compile time.
    memory_access: MemoryAccess = "none"
