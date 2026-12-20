"""Skill × MCP: activate a skill's ``requires.resources[]`` on the session (5.7f).

A skill declares *what* it needs by resource slug; this module turns that into
session-sticky tool mounts using the same path as Composer ``@`` MCP so the two
never diverge (MCP-10). It never talks to the network itself: discovery goes
through ``ResourceResolver.mcp_tool_bindings`` and mounting through the
``ResourceToolMount`` protocol (structurally satisfied by ``QuerySession``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from core.resources.models import ResolvedToolBinding
from core.resources.resolver import ResourceResolver
from core.skills.models import SKILL_REQUIREMENT_KINDS, SkillRequirement

RequirementStatus = Literal[
    "mounted",  # 本次激活挂载成功
    "already_mounted",  # 会话里已经挂着（@ MCP 或此前技能激活）
    "missing",  # 该部署没有注册这个 slug（或用户不可见 / 已禁用 / kind 不符）
    "no_tools",  # 资源存在但发现不到工具（客户端不可用、连接失败等）
    "limit",  # 超过 max_sticky_servers
    "unsupported",  # kind 不在 SKILL_REQUIREMENT_KINDS
    "unavailable",  # 运行时没有 activator（例如子代理 / 无 resolver）
]

_SATISFIED: frozenset[str] = frozenset({"mounted", "already_mounted"})


@dataclass(frozen=True)
class RequirementOutcome:
    requirement: SkillRequirement
    status: RequirementStatus
    name: str | None = None
    tools: tuple[str, ...] = ()
    error: str | None = None

    @property
    def satisfied(self) -> bool:
        return self.status in _SATISFIED

    def to_payload(self) -> dict[str, Any]:
        """JSON for ``skill_get`` output and WS/REST surfaces (no secrets involved)."""
        payload: dict[str, Any] = {
            "kind": self.requirement.kind,
            "slug": self.requirement.slug,
            "optional": self.requirement.optional,
            "status": self.status,
            "satisfied": self.satisfied,
        }
        if self.requirement.reason:
            payload["reason"] = self.requirement.reason
        if self.name:
            payload["name"] = self.name
        if self.tools:
            payload["tools"] = list(self.tools)
        if self.error:
            payload["error"] = self.error
        return payload


class ResourceToolMount(Protocol):
    """The slice of ``QuerySession`` the activator needs."""

    def mount_resource_tools(
        self,
        slug: str,
        bindings: list[ResolvedToolBinding],
        *,
        name: str | None = None,
        error: str | None = None,
    ) -> None: ...

    def mounted_resource_slugs(self) -> list[str]: ...


class SkillRequirementActivator:
    """Resolve + mount a skill's requirements for one user on one session.

    One instance per query turn (it captures ``user_id``); shared by the
    ``/skill`` / ``@skill`` invoke path and the ``skill_get`` tool via ports.
    """

    def __init__(
        self,
        *,
        resolver: ResourceResolver,
        mount: ResourceToolMount,
        user_id: str,
        max_sticky: int,
        opted_pack_ids: set[str] | None = None,
        pack_credential_refs: dict[str, str] | None = None,
        session_id: str | None = None,
    ) -> None:
        self._resolver = resolver
        self._mount = mount
        self._user_id = user_id
        self._max_sticky = max(1, int(max_sticky))
        # None = do not gate official packs (unit tests). Empty set = none opted in.
        self._opted_pack_ids = opted_pack_ids
        self._pack_credential_refs = pack_credential_refs or {}
        self._session_id = session_id

    async def activate(self, requires: Sequence[SkillRequirement]) -> list[RequirementOutcome]:
        outcomes: list[RequirementOutcome] = []
        for req in requires:
            outcomes.append(await self._activate_one(req))
        return outcomes

    async def _activate_one(self, req: SkillRequirement) -> RequirementOutcome:
        if req.kind not in SKILL_REQUIREMENT_KINDS:
            return RequirementOutcome(
                req, "unsupported", error=f"kind '{req.kind}' is not activatable"
            )
        mounted = self._mount.mounted_resource_slugs()
        if req.slug in mounted:
            return RequirementOutcome(req, "already_mounted", name=req.slug)
        binding = await self._resolver.find_accessible_by_slug(
            req.slug, user_id=self._user_id, kind=req.kind
        )
        if binding is None or binding.kind != req.kind or not binding.enabled:
            return RequirementOutcome(
                req, "missing", error=f"no enabled {req.kind} registered as '{req.slug}'"
            )
        pack_ref = binding.pack_ref
        if pack_ref and self._opted_pack_ids is not None and pack_ref not in self._opted_pack_ids:
            return RequirementOutcome(
                req,
                "missing",
                error=f"plugin pack '{pack_ref}' is not enabled for this user",
            )
        if len(mounted) >= self._max_sticky:
            return RequirementOutcome(
                req,
                "limit",
                name=binding.name,
                error=f"session already has {self._max_sticky} MCP servers mounted",
            )
        cred_ref = self._pack_credential_refs.get(pack_ref) if pack_ref else None
        tool_bindings, error = await self._resolver.mcp_tool_bindings(
            binding, credentials_ref=cred_ref, session_id=self._session_id
        )
        if not tool_bindings:
            return RequirementOutcome(
                req, "no_tools", name=binding.name, error=error or "server exposes no tools"
            )
        self._mount.mount_resource_tools(binding.slug, tool_bindings, name=binding.name)
        return RequirementOutcome(
            req,
            "mounted",
            name=binding.name,
            tools=tuple(tool.name for tool in tool_bindings),
        )


def unavailable_outcomes(requires: Sequence[SkillRequirement]) -> list[RequirementOutcome]:
    """Outcomes when no activator is wired (e.g. skill_get outside a live turn)."""
    return [
        RequirementOutcome(
            req,
            "unavailable",
            error="requirement activation is not available in this context",
        )
        for req in requires
    ]


def requirement_lines(skill_id: str, outcomes: Sequence[RequirementOutcome]) -> list[str]:
    """One human/LLM readable line per requirement, prefixed for cite dedup."""
    lines: list[str] = []
    for outcome in outcomes:
        req = outcome.requirement
        head = f"[skill:{skill_id} requires {req.spec}]"
        if outcome.status in ("mounted", "already_mounted"):
            tail = "available"
            if outcome.tools:
                shown = ", ".join(outcome.tools[:8])
                more = f" (+{len(outcome.tools) - 8} more)" if len(outcome.tools) > 8 else ""
                tail = f"available; tools: {shown}{more}"
            lines.append(f"{head} {tail}")
            continue
        flag = "optional" if req.optional else "REQUIRED"
        detail = outcome.error or outcome.status
        lines.append(
            f"{head} {flag} but {outcome.status}: {detail}. "
            "Do not pretend these tools exist; tell the user which capability is missing."
        )
    return lines


def requirement_hint(outcomes: Sequence[RequirementOutcome]) -> str:
    """Short guidance line for the ``skill_get`` payload."""
    if not outcomes:
        return "This skill declares no resource requirements."
    unmet = [o for o in outcomes if not o.satisfied and not o.requirement.optional]
    if not unmet:
        return (
            "All required resources are mounted for this session; inspect parameters with "
            "tool_search and invoke them with tool_call."
        )
    slugs = ", ".join(o.requirement.spec for o in unmet)
    return (
        f"Required resources are not available: {slugs}. Follow the skill only as far "
        "as it does not depend on them and tell the user what is missing."
    )
