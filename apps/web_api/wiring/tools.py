"""Single source of truth for assembling ``ToolRegistry`` instances (Stage 4)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from core.providers.container import SandboxRuntime
from core.providers.hpc import HpcClient
from core.providers.web_search import WebSearchClient
from core.runtime.composition import (
    ToolPoolConfig,
    build_tool_pool,
    derive_pool_capabilities,
    filter_registry_by_capabilities,
    resolve_effective_execution,
)
from core.session.models import SessionKind
from core.tools.base import ToolServices
from core.tools.registry import ToolRegistry


@dataclass(frozen=True)
class ToolRegistryBuilder:
    """Centralized builder delegating to shared ``core.runtime.composition.build_tool_pool``."""

    container_runtime: SandboxRuntime | None
    hpc_client: HpcClient | None
    hpc_enabled: bool
    remote_compute_enabled: bool
    web_search_client: WebSearchClient | None = None
    image_gen_enabled: bool = False
    allow_exec_tools: bool | None = None
    services: ToolServices | None = None
    load_entry_points: bool = True
    storage_root: str = ""
    extra_ports: Mapping[str, Any] | None = None

    def _pool_config(self) -> ToolPoolConfig:
        effective_allow_exec, effective_runtime = resolve_effective_execution(
            ToolPoolConfig(
                container_runtime=self.container_runtime,
                allow_exec_tools=self.allow_exec_tools,
            )
        )
        effective_hpc = self.hpc_client if self.hpc_enabled else None
        return ToolPoolConfig(
            container_runtime=effective_runtime,
            hpc_client=effective_hpc,
            hpc_enabled=bool(self.hpc_enabled and effective_hpc is not None),
            remote_compute_enabled=self.remote_compute_enabled,
            web_search_client=self.web_search_client,
            image_gen_enabled=self.image_gen_enabled,
            allow_exec_tools=effective_allow_exec,
            include_builtin_tools=True,
            load_entry_points=self.load_entry_points,
            services=self.services,
        )

    def build_default(self) -> ToolRegistry:
        """Build the container-wide default tool catalog (capability-filtered SSOT)."""
        pool_cfg = self._pool_config()
        registry = build_tool_pool(
            pool_cfg,
            session_kind="chat",
            subagent=False,
            tool_names=None,
            include_expand_tool=False,
        )
        caps = derive_pool_capabilities(
            pool_cfg,
            ports=self.extra_ports,
            storage_root=self.storage_root,
            subagent=False,
        )
        return filter_registry_by_capabilities(registry, caps)

    def build_for_session(
        self,
        *,
        session_kind: SessionKind = "chat",
        subagent: bool = False,
        tool_names: list[str] | None = None,
    ) -> ToolRegistry:
        """Build a session-scoped registry with consistent assistant & subagent policies."""
        return build_tool_pool(
            self._pool_config(),
            session_kind=session_kind,
            subagent=subagent,
            tool_names=tool_names,
            include_expand_tool=False,
        )
