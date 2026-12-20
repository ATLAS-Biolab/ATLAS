"""Agent tool approval decisions and confirmation coordination.

Two orthogonal axes govern permissions across Atlas:
1. Platform / Project AuthZ (account state, ``Role.ADMIN`` / ``Role.USER``,
   ``ProjectAccessPolicy``) — enforced at routes & turn/tool boundaries.
2. Agent Capability & HITL Approval — capability boundaries live in
   ``PolicyEvaluator`` (``core/agents/policy.py``) and ``ToolMetadata.read_only``;
   this module governs the minimal two-level HITL approval matrix:
   - ``auto`` (default): agent executes directly; only ``always_confirm`` tools
     and explicit declarative ``ask`` rules prompt the user.
   - ``confirm``: sandbox-contained reads/writes/scripts still run directly;
     external high-risk actions (``permission_tier="confirm"`` such as HPC/SSH,
     ``shared_publish``, and mutating external MCP tools) prompt the user.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from core.auth.models import (
    PermissionRequest,
    PermissionValue,
    Role,
)
from core.auth.models import (
    TurnAuthRevokedError as TurnAuthRevokedError,
)
from core.tools.base import ToolMetadata
from core.tools.metadata_index import builtin_tool_metadata_index, lookup_builtin_tool_metadata


class _DerivedToolSet(AbstractSet[str]):
    """Read-only set view lazily derived from ToolMetadata SSOT (zero import-time cycles)."""

    __slots__ = ("_predicate",)

    def __init__(self, predicate: Callable[[ToolMetadata], bool]) -> None:
        self._predicate = predicate

    def _materialize(self) -> frozenset[str]:
        return frozenset(
            name for name, meta in builtin_tool_metadata_index().items() if self._predicate(meta)
        )

    def __contains__(self, item: object) -> bool:
        return item in self._materialize()

    def __iter__(self) -> Iterator[str]:
        return iter(self._materialize())

    def __len__(self) -> int:
        return len(self._materialize())

    def __repr__(self) -> str:
        return repr(self._materialize())


# HITL 通道（ask_user）：把控制权交还给用户，永不拒绝也不弹窗套娃。
NON_DENIABLE_TOOLS: AbstractSet[str] = _DerivedToolSet(
    lambda m: m.permission_tier == "non_deniable"
)

# 强制确认通道（project_create / project_dispatch）：跨项目人类拍板动作，永远逐次确认，
# 不吃 auto 模式、不吃 allow 规则、不写入免确认白名单。
ALWAYS_CONFIRM_TOOLS: AbstractSet[str] = _DerivedToolSet(
    lambda m: m.permission_tier == "always_confirm"
)


@dataclass(frozen=True, slots=True)
class AuthRevokedDecision:
    """Falsy decision distinguishing account/project revocation from tool denial."""

    reason: str = "account_disabled"

    def __bool__(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class PolicyDeniedDecision:
    """Falsy decision when Agent Profile PolicyEvaluator denies a tool."""

    tool_name: str = ""
    reason: str = "policy_denied"

    def __bool__(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class UserDeclinedDecision:
    """Falsy decision when the user explicitly declined a confirmation prompt."""

    reason: str = "user_declined"

    def __bool__(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class PermissionTimeoutDecision:
    """Falsy decision when a confirmation prompt timed out without user approval."""

    reason: str = "permission_timeout"

    def __bool__(self) -> bool:
        return False


USER_SKIPPED: Literal["user_skipped"] = "user_skipped"
ToolPermissionDecision = (
    bool
    | Literal["user_skipped"]
    | AuthRevokedDecision
    | PolicyDeniedDecision
    | UserDeclinedDecision
    | PermissionTimeoutDecision
)

# 用户审批模式（两档极简模型）：
# - auto:    默认直接干活；仅 always_confirm 与显式 ask 规则弹窗。
# - confirm: 沙箱内读写/脚本照常自动执行；仅逃出沙箱的外部高风险动作弹窗确认。
PermissionLevel = str
PERMISSION_LEVEL_AUTO = "auto"
PERMISSION_LEVEL_CONFIRM = "confirm"
DEFAULT_PERMISSION_LEVEL = PERMISSION_LEVEL_AUTO
_VALID_LEVELS = frozenset({PERMISSION_LEVEL_AUTO, PERMISSION_LEVEL_CONFIRM})


def normalize_level(level: str | None) -> str:
    if level in _VALID_LEVELS:
        return level
    return DEFAULT_PERMISSION_LEVEL


@runtime_checkable
class PermissionConfirmPort(Protocol):
    async def request_confirm(self, request: PermissionRequest) -> bool: ...


class PermissionManager:
    def __init__(
        self,
        *,
        role_permissions: dict[Role, dict[str, PermissionValue]] | None = None,
        confirm_port: PermissionConfirmPort | None = None,
        level: str = DEFAULT_PERMISSION_LEVEL,
    ) -> None:
        self._level = normalize_level(level)
        self._custom_role_permissions = role_permissions
        self._confirm_port = confirm_port
        self._active_confirm_runs: dict[str, int] = {}
        self._active_confirm_sessions: dict[str, int] = {}

    def has_pending_confirm(
        self, *, run_id: str | None = None, session_id: str | None = None
    ) -> bool:
        """True while ``request_user_confirm`` is awaiting a user decision."""
        if run_id and self._active_confirm_runs.get(run_id, 0) > 0:
            return True
        return bool(session_id and self._active_confirm_sessions.get(session_id, 0) > 0)

    def decide(
        self,
        *,
        role: Role,
        tool_name: str,
        params: dict[str, Any] | None = None,
        level: str | None = None,
        metadata: ToolMetadata | None = None,
    ) -> PermissionValue:
        effective_meta = (
            metadata if metadata is not None else lookup_builtin_tool_metadata(tool_name, params)
        )
        tier = effective_meta.permission_tier if effective_meta is not None else None
        # 1. HITL 通道不可拒绝。
        if tier == "non_deniable" or tool_name in NON_DENIABLE_TOOLS:
            return PermissionValue.AUTO_APPROVE
        # 2. 跨项目人类拍板动作永远询问。
        if tier == "always_confirm" or tool_name in ALWAYS_CONFIRM_TOOLS:
            return PermissionValue.ASK
        # 3. 显式注入的角色表（供自定义部署 / 单测按角色细控）。
        if self._custom_role_permissions is not None:
            role_map = self._custom_role_permissions.get(role, {})
            if tool_name in role_map:
                return role_map[tool_name]
            if "*" in role_map:
                return role_map["*"]
            return PermissionValue.DENY
        # 4. 标准用户/管理员：统一遵循本人审批模式（auto / confirm）× 工具风险档位。
        if role not in {Role.USER, Role.ADMIN}:
            return PermissionValue.DENY
        eff_level = normalize_level(level) if level is not None else self._level
        if eff_level == PERMISSION_LEVEL_AUTO:
            return PermissionValue.AUTO_APPROVE
        # confirm 模式：仅外部高风险工具（tier="confirm"）或未声明元数据的工具需确认。
        if tier == "auto":
            return PermissionValue.AUTO_APPROVE
        return PermissionValue.ASK

    async def request_user_confirm(
        self,
        *,
        role: Role,
        tool_name: str,
        params: dict[str, Any] | None = None,
        level: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        agent_id: str | None = None,
        agent_name: str | None = None,
        run_id: str | None = None,
        force_confirm: bool = False,
        metadata: ToolMetadata | None = None,
    ) -> ToolPermissionDecision:
        decision = self.decide(
            role=role,
            tool_name=tool_name,
            params=params,
            level=level,
            metadata=metadata,
        )
        if decision == PermissionValue.DENY:
            return False
        if decision == PermissionValue.AUTO_APPROVE and not force_confirm:
            return True
        if self._confirm_port is None:
            return False
        effective_meta = (
            metadata if metadata is not None else lookup_builtin_tool_metadata(tool_name, params)
        )
        tier = effective_meta.permission_tier if effective_meta is not None else None
        allow_remember = not (
            force_confirm or tier == "always_confirm" or tool_name in ALWAYS_CONFIRM_TOOLS
        )
        request = PermissionRequest(
            request_id=f"perm_{uuid.uuid4().hex[:12]}",
            tool_name=tool_name,
            operation="execute",
            parameters=dict(params or {}),
            user_id=user_id,
            session_id=session_id,
            agent_id=agent_id,
            agent_name=agent_name,
            run_id=run_id,
            timeout_seconds=None,
            allow_remember=allow_remember,
        )
        if run_id:
            self._active_confirm_runs[run_id] = self._active_confirm_runs.get(run_id, 0) + 1
        if session_id:
            self._active_confirm_sessions[session_id] = (
                self._active_confirm_sessions.get(session_id, 0) + 1
            )
        try:
            if tier == "always_confirm" or tool_name in ALWAYS_CONFIRM_TOOLS:
                approved = await self._confirm_port.request_confirm(request)
                return True if approved else USER_SKIPPED
            # 单一计时源：超时完全由 confirm_port（PermissionBridge）自身的 deadline 裁决，
            # 不在外层再套第二层硬编码 wait_for。
            confirm_outcome = getattr(self._confirm_port, "request_confirm_outcome", None)
            if callable(confirm_outcome):
                return await confirm_outcome(request)
            approved = await self._confirm_port.request_confirm(request)
            return True if approved else UserDeclinedDecision()
        finally:
            if run_id:
                remaining_run = self._active_confirm_runs.get(run_id, 0) - 1
                if remaining_run > 0:
                    self._active_confirm_runs[run_id] = remaining_run
                else:
                    self._active_confirm_runs.pop(run_id, None)
            if session_id:
                remaining_sess = self._active_confirm_sessions.get(session_id, 0) - 1
                if remaining_sess > 0:
                    self._active_confirm_sessions[session_id] = remaining_sess
                else:
                    self._active_confirm_sessions.pop(session_id, None)
