"""Explicit separation of cross-turn session state vs. per-turn tool/mount scope.

``QuerySession`` previously interleaved session-lifetime state (sticky MCP mounts,
KV-cache prompt pins, model selection) with turn-local state (one-shot model
override, frozen tool registry, deferred pool, active turn handle). This module
gives each responsibility an explicit owner:

- :class:`SessionToolMountState` — cross-turn sticky resource mounts and suppressions.
- :class:`SessionPromptPinState` — cross-turn KV-cache prompt prefix pins.
- :class:`PreparedTurnTools` / :class:`TurnToolAssembler` — per-turn frozen tool
  registry + isolated ``DeferredToolPool`` construction (preserving strict
  allowlists for review mode and role-scoped subagents).
- :class:`ActiveTurnScope` — per-turn live handle for mid-turn dynamic mounts
  without mutating top-level ``ctx.tools`` or leaking into strict-allowlist turns.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from core.orchestration.composer_tools import build_composer_tool
from core.resources.mcp_discovery import McpToolInvoker
from core.resources.models import ResolvedToolBinding
from core.tools.base import Tool
from core.tools.builtin.deferred_tools import DEFERRED_POOL_PORT, ToolCallTool, ToolSearchTool
from core.tools.deferred_pool import DeferredToolPool
from core.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from core.orchestration.composer_injector import ComposerInjectionResult
    from core.orchestration.query_context import QueryContext


def policy_allows_dynamic_mcp(policy: Any | None) -> bool:
    """True unless a ``PolicyEvaluator`` explicitly denies dynamic MCP/tool proxies."""
    if policy is None:
        return True
    checker = getattr(policy, "allows_dynamic_mcp", None)
    if callable(checker):
        return bool(checker())
    return True


@dataclass
class MountedResourceTools:
    """Session-sticky resource tool group mounted via ``/mcp`` or ``skill_get``."""

    slug: str
    name: str
    bindings: list[ResolvedToolBinding]
    description: str = ""
    error: str | None = None


@dataclass(frozen=True)
class PreparedTurnTools:
    """Frozen per-turn tool surface; unpacks as ``(registry, deferred_pool)``."""

    registry: ToolRegistry
    deferred_pool: DeferredToolPool
    allows_dynamic_mounts: bool = True

    def __iter__(self) -> Iterator[Any]:
        yield self.registry
        yield self.deferred_pool

    def __len__(self) -> int:
        return 2

    def __getitem__(self, index: int) -> Any:
        if index == 0:
            return self.registry
        if index == 1:
            return self.deferred_pool
        raise IndexError(index)


class ActiveTurnScope:
    """Turn-local execution scope holding the frozen registry and mutable deferred pool."""

    __slots__ = ("ctx", "registry", "deferred_pool", "allows_dynamic_mounts")

    def __init__(
        self,
        *,
        ctx: QueryContext,
        registry: ToolRegistry,
        deferred_pool: DeferredToolPool,
        allows_dynamic_mounts: bool,
    ) -> None:
        self.ctx = ctx
        self.registry = registry
        self.deferred_pool = deferred_pool
        self.allows_dynamic_mounts = bool(allows_dynamic_mounts)

    def apply_dynamic_mount(
        self,
        slug: str,
        bindings: list[ResolvedToolBinding],
        *,
        mcp_invoker: McpToolInvoker | None,
        name: str | None = None,
        description: str = "",
        error: str | None = None,
    ) -> bool:
        """Mount tools into this turn's deferred pool without mutating ``ctx.tools``.

        Strict-allowlist turns (review mode, subagents, or policies forbidding
        dynamic MCP) reject mid-turn expansion so their tool surface never grows.
        """
        if not self.allows_dynamic_mounts:
            return False
        if self.registry.get("tool_call") is None and self.registry.get("tool_search") is None:
            return False
        source = (
            "mcp"
            if (not bindings or any(b.kind == "mcp_server" for b in bindings))
            else (bindings[0].kind or "extended")
        )
        self.deferred_pool.register_group(
            slug,
            [build_composer_tool(b, mcp_invoker=mcp_invoker) for b in bindings],
            display_name=name or slug,
            description=description,
            source=source,
            error=error,
        )
        return True

    def remove_dynamic_mount(self, slug: str) -> None:
        self.deferred_pool.remove_group(slug)


@dataclass
class SessionToolMountState:
    """Cross-turn sticky resource tool mounts and user suppressions for a session."""

    sticky_bindings: dict[str, MountedResourceTools] = field(default_factory=dict)
    suppressed: set[str] = field(default_factory=set)

    def mount(
        self,
        slug: str,
        bindings: list[ResolvedToolBinding],
        *,
        name: str | None = None,
        description: str = "",
        error: str | None = None,
    ) -> MountedResourceTools:
        self.suppressed.discard(slug)
        mounted = MountedResourceTools(
            slug=slug,
            name=name or slug,
            bindings=list(bindings),
            description=description,
            error=error,
        )
        self.sticky_bindings[slug] = mounted
        return mounted

    def unmount(self, slug: str) -> bool:
        self.suppressed.add(slug)
        return self.sticky_bindings.pop(slug, None) is not None

    def drop(self, slug: str) -> bool:
        """Remove sticky tools without suppressing future remounts (user opt-out)."""
        return self.sticky_bindings.pop(slug, None) is not None

    def is_suppressed(self, slug: str) -> bool:
        return slug in self.suppressed

    def slugs(self) -> list[str]:
        return list(self.sticky_bindings)

    def resources(self) -> list[MountedResourceTools]:
        return list(self.sticky_bindings.values())

    def sticky_mcp_bindings(self) -> list[ResolvedToolBinding]:
        out: list[ResolvedToolBinding] = []
        for mounted in self.sticky_bindings.values():
            out.extend(mounted.bindings)
        return out

    def build_deferred_pool(
        self,
        composer_context: ComposerInjectionResult | None,
        *,
        mcp_invoker: McpToolInvoker | None,
    ) -> DeferredToolPool:
        """Build a fresh turn-local ``DeferredToolPool`` from sticky mounts + one-shot @-mentions.

        One-shot ``composer_context.tool_bindings`` are never written back to
        ``sticky_bindings`` so they cannot leak into subsequent turns.
        """
        pool = DeferredToolPool()
        grouped: dict[str, dict[str, ResolvedToolBinding]] = {}
        group_meta: dict[str, tuple[str, str, str | None]] = {}
        for mounted in self.sticky_bindings.values():
            bucket = grouped.setdefault(mounted.slug, {})
            group_meta[mounted.slug] = (mounted.name, mounted.description, mounted.error)
            for binding in mounted.bindings:
                bucket[binding.name] = binding
        if composer_context is not None:
            for binding in composer_context.tool_bindings:
                meta = binding.metadata or {}
                slug = str(meta.get("slug") or "").strip() or str(binding.kind or "extended")
                bucket = grouped.setdefault(slug, {})
                group_meta.setdefault(slug, (slug, "", None))
                bucket[binding.name] = binding
        for slug, bindings_by_name in grouped.items():
            display_name, description, error = group_meta.get(slug, (slug, "", None))
            bindings_list = list(bindings_by_name.values())
            tools = [build_composer_tool(b, mcp_invoker=mcp_invoker) for b in bindings_list]
            source = (
                "mcp"
                if (not bindings_list or any(b.kind == "mcp_server" for b in bindings_list))
                else (bindings_list[0].kind or "extended")
            )
            pool.register_group(
                slug,
                tools,
                display_name=display_name,
                description=description,
                source=source,
                error=error,
            )
        return pool


class TurnToolAssembler:
    """Pure per-turn tool registry & deferred pool builder."""

    @staticmethod
    def prepare(
        *,
        base_registry: ToolRegistry,
        mounts: SessionToolMountState,
        user_context: dict[str, Any] | None,
        default_ports: dict[str, Any],
        composer_context: ComposerInjectionResult | None = None,
        tools: list[Tool] | None = None,
        project_id: str | None = None,
        mcp_invoker: McpToolInvoker | None = None,
        mcp_enabled: bool = False,
    ) -> PreparedTurnTools:
        ctx = user_context or {}
        ports = ctx.get("_ports") or {}
        policy = ports.get("policy_evaluator") or default_ports.get("policy_evaluator")
        allows_dynamic_mcp = policy_allows_dynamic_mcp(policy)
        pre_pool = ports.get(DEFERRED_POOL_PORT, default_ports.get(DEFERRED_POOL_PORT))

        if isinstance(pre_pool, DeferredToolPool):
            pool = pre_pool.clone()
        elif tools is not None or not allows_dynamic_mcp:
            pool = DeferredToolPool()
        else:
            pool = mounts.build_deferred_pool(composer_context, mcp_invoker=mcp_invoker)

        is_project = bool(
            project_id
            or ctx.get("project_id")
            or getattr(ctx.get("workspace_scope"), "kind", None) == "member"
        )
        registry = TurnToolAssembler.build_registry(
            base_registry=base_registry,
            tools=tools,
            deferred_pool=pool,
            is_project_session=is_project,
            policy=policy,
            mcp_enabled=mcp_enabled,
        )
        allows_dynamic_mounts = (
            tools is None
            and allows_dynamic_mcp
            and (registry.get("tool_call") is not None or registry.get("tool_search") is not None)
        )
        return PreparedTurnTools(
            registry=registry,
            deferred_pool=pool,
            allows_dynamic_mounts=allows_dynamic_mounts,
        )

    @staticmethod
    def build_registry(
        *,
        base_registry: ToolRegistry,
        tools: list[Tool] | None,
        deferred_pool: DeferredToolPool | None = None,
        is_project_session: bool = False,
        policy: Any | None = None,
        mcp_enabled: bool = False,
    ) -> ToolRegistry:
        has_deferred = deferred_pool is not None and not deferred_pool.is_empty
        allows_dynamic_mcp = policy_allows_dynamic_mcp(policy)
        if tools is None:
            registry = base_registry.clone()
            if not is_project_session and registry.get("shared_publish") is not None:
                registry.unregister("shared_publish")
            if has_deferred or (mcp_enabled and allows_dynamic_mcp):
                if registry.get("tool_search") is None:
                    registry.register(ToolSearchTool())
                if registry.get("tool_call") is None:
                    registry.register(ToolCallTool())
            if policy is not None and callable(getattr(policy, "filter_tools", None)):
                allowed_names = {t.name for t in policy.filter_tools(registry.list())}
                for registered in list(registry.list()):
                    if registered.name not in allowed_names:
                        registry.unregister(registered.name)
            return registry

        # Explicit allowlist (review_mode and role-scoped subagents): never expand.
        registry = ToolRegistry()
        for tool in tools:
            registry.register(tool)
        return registry


@dataclass
class SessionPromptPinState:
    """Cross-turn KV-cache prompt prefix pin table keyed by ``session_id``."""

    last_prompt_meta: dict[str, tuple[str | None, str]] = field(default_factory=dict)
    composer_system: dict[str, str] = field(default_factory=dict)
    latest_composer_system: dict[str, str] = field(default_factory=dict)
    skills_catalog: dict[str, str] = field(default_factory=dict)
    latest_skills_catalog: dict[str, str] = field(default_factory=dict)

    def clear_session(self, session_id: str) -> None:
        self.composer_system.pop(session_id, None)
        self.latest_composer_system.pop(session_id, None)
        self.skills_catalog.pop(session_id, None)
        self.latest_skills_catalog.pop(session_id, None)


__all__ = [
    "ActiveTurnScope",
    "MountedResourceTools",
    "PreparedTurnTools",
    "SessionPromptPinState",
    "SessionToolMountState",
    "TurnToolAssembler",
    "policy_allows_dynamic_mcp",
]
