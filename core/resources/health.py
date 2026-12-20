"""Resource health probes that avoid leaking credentials."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse

from core.config.models import McpConfig
from core.providers.mcp import McpClientError, McpClientPort
from core.providers.remote_compute import RemoteComputeError, RemoteComputeProvider
from core.remote_compute.spec import (
    compute_host_credentials_from_secret,
    compute_host_spec_from_binding,
)
from core.resources.mcp_secrets import lookup_for_binding
from core.resources.mcp_spec import build_server_spec, resolve_mcp_binding, select_tools
from core.resources.models import ResourceBinding, ResourceHealthStatus
from core.resources.secrets import ResourceSecretStore
from core.tools.paths import PathEscapeError, resolve_workspace_path, user_scope


@dataclass(frozen=True)
class ResourceHealthResult:
    status: ResourceHealthStatus
    message: str | None = None


class ResourceHealthChecker:
    def __init__(
        self,
        *,
        storage_root: str,
        mcp_client: McpClientPort | None = None,
        mcp_config: McpConfig | None = None,
        secret_lookup: Callable[[str], str | None] | None = None,
        secret_store: ResourceSecretStore | None = None,
        remote_compute: RemoteComputeProvider | None = None,
    ) -> None:
        self._storage_root = storage_root
        self._mcp_client = mcp_client
        self._mcp_config = mcp_config or McpConfig()
        self._secret_lookup = secret_lookup or (lambda _name: None)
        self._secret_store = secret_store
        self._remote_compute = remote_compute

    async def check_async(self, binding: ResourceBinding) -> ResourceHealthResult:
        """Probe with network where a port is available; falls back to ``check``."""
        mcp_binding = resolve_mcp_binding(binding)
        if binding.enabled and mcp_binding is not None and self._mcp_client is not None:
            return await self._probe_mcp_server(mcp_binding)
        if binding.enabled and binding.kind == "compute_host" and self._remote_compute is not None:
            return await self._probe_compute_host(binding)
        return self.check(binding)

    def check(self, binding: ResourceBinding) -> ResourceHealthResult:
        if not binding.enabled:
            return ResourceHealthResult(ResourceHealthStatus.DEGRADED, "resource disabled")
        if binding.kind == "workspace_path":
            return self._check_workspace_path(binding)
        if binding.kind == "skill":
            return self._check_skill(binding)
        if binding.kind == "http_api":
            return self._check_http_api(binding)
        if (mcp_binding := resolve_mcp_binding(binding)) is not None:
            return self._check_mcp_server(mcp_binding)
        if binding.kind == "cloud_service":
            return self._check_cloud_service(binding)
        if binding.kind == "software_package":
            return self._check_software_package(binding)
        if binding.kind == "team_profile":
            return self._check_team_profile(binding)
        if binding.kind == "compute_host":
            return self._check_compute_host(binding)
        if binding.kind == "plugin":
            return ResourceHealthResult(ResourceHealthStatus.OK, "plugin pack enabled")
        return ResourceHealthResult(
            ResourceHealthStatus.UNKNOWN,
            f"health probe not implemented for {binding.kind}",
        )

    def _check_workspace_path(self, binding: ResourceBinding) -> ResourceHealthResult:
        path = str(binding.config.get("path") or "")
        if not path:
            return ResourceHealthResult(ResourceHealthStatus.ERROR, "workspace path missing")
        try:
            resolved = resolve_workspace_path(
                self._storage_root,
                _workspace_scope_for_binding(binding),
                path,
            )
        except PathEscapeError as exc:
            return ResourceHealthResult(ResourceHealthStatus.ERROR, str(exc))
        if not resolved.exists():
            return ResourceHealthResult(ResourceHealthStatus.DEGRADED, "path does not exist")
        return ResourceHealthResult(ResourceHealthStatus.OK, "path exists")

    def _check_skill(self, binding: ResourceBinding) -> ResourceHealthResult:
        from core.resources.models import ResourceScopeType
        from core.skills.paths import locate_platform_skill_dir
        from core.skills.versioning import user_skill_dir

        skill_id = str(binding.config.get("skill_id") or binding.slug)
        if not skill_id:
            return ResourceHealthResult(ResourceHealthStatus.ERROR, "skill_id missing")
        if binding.scope.type == ResourceScopeType.USER and binding.scope.user_id:
            user_md = (
                user_skill_dir(self._storage_root, binding.scope.user_id, skill_id) / "SKILL.md"
            )
            if user_md.is_file():
                return ResourceHealthResult(ResourceHealthStatus.OK, "skill found")
            return ResourceHealthResult(ResourceHealthStatus.DEGRADED, "SKILL.md not found")
        if locate_platform_skill_dir(self._storage_root, skill_id) is not None:
            return ResourceHealthResult(ResourceHealthStatus.OK, "skill found")
        return ResourceHealthResult(ResourceHealthStatus.DEGRADED, "SKILL.md not found")

    @staticmethod
    def _check_http_api(binding: ResourceBinding) -> ResourceHealthResult:
        raw_url = str(binding.config.get("base_url") or binding.config.get("openapi_url") or "")
        if not raw_url:
            return ResourceHealthResult(ResourceHealthStatus.ERROR, "base_url missing")
        parsed = urlparse(raw_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return ResourceHealthResult(ResourceHealthStatus.ERROR, "invalid URL")
        oauth = _oauth_status(binding)
        if oauth is not None:
            return oauth
        return ResourceHealthResult(
            ResourceHealthStatus.UNKNOWN,
            "URL format valid; network probe skipped",
        )

    @staticmethod
    def _check_mcp_server(binding: ResourceBinding) -> ResourceHealthResult:
        transport = str(binding.config.get("transport") or "")
        if transport not in {"stdio", "http", "sse"}:
            return ResourceHealthResult(
                ResourceHealthStatus.ERROR,
                "transport must be stdio/http/sse",
            )
        if transport == "stdio" and not binding.config.get("command"):
            return ResourceHealthResult(ResourceHealthStatus.DEGRADED, "stdio command missing")
        if transport in {"http", "sse"} and not binding.config.get("url"):
            return ResourceHealthResult(ResourceHealthStatus.DEGRADED, "remote MCP url missing")
        return ResourceHealthResult(
            ResourceHealthStatus.UNKNOWN,
            "configuration valid; MCP probe skipped",
        )

    async def _probe_mcp_server(self, binding: ResourceBinding) -> ResourceHealthResult:
        """initialize + tools/list through the port; messages never include secrets."""
        static = self._check_mcp_server(binding)
        if static.status == ResourceHealthStatus.ERROR:
            return static
        assert self._mcp_client is not None
        try:
            lookup = await lookup_for_binding(
                binding,
                secret_store=self._secret_store,
                env_lookup=self._secret_lookup,
            )
            spec = build_server_spec(binding, self._mcp_config, secret_lookup=lookup)
            discovered = await self._mcp_client.discover(spec)
        except McpClientError as exc:
            if binding.pack_ref and exc.code == "invalid_spec":
                return ResourceHealthResult(ResourceHealthStatus.DEGRADED, "needs_config")
            status = (
                ResourceHealthStatus.DEGRADED
                if exc.code in {"transport_disabled", "command_not_allowed", "client_unavailable"}
                else ResourceHealthStatus.ERROR
            )
            return ResourceHealthResult(status, f"{exc.code}: {exc.args[0]}")
        visible = select_tools(
            discovered.tools,
            tool_filter=spec.tool_filter,
            max_tools=self._mcp_config.max_tools_per_server,
        )
        if not visible:
            return ResourceHealthResult(
                ResourceHealthStatus.DEGRADED,
                "connected but no tools visible (check tool_filter)",
            )
        server = discovered.server_name or "server"
        return ResourceHealthResult(
            ResourceHealthStatus.OK,
            f"{server}: {len(visible)}/{len(discovered.tools)} tools visible",
        )

    @staticmethod
    def _check_cloud_service(binding: ResourceBinding) -> ResourceHealthResult:
        service_type = str(binding.config.get("service_type") or "")
        if not service_type:
            return ResourceHealthResult(ResourceHealthStatus.ERROR, "service_type missing")
        base_url = binding.config.get("base_url")
        if base_url:
            parsed = urlparse(str(base_url))
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                return ResourceHealthResult(ResourceHealthStatus.ERROR, "invalid service URL")
        oauth = _oauth_status(binding)
        if oauth is not None:
            return oauth
        return ResourceHealthResult(
            ResourceHealthStatus.UNKNOWN,
            "cloud service configuration valid; network probe skipped",
        )

    @staticmethod
    def _check_software_package(binding: ResourceBinding) -> ResourceHealthResult:
        package = str(binding.config.get("package") or "")
        if not package:
            return ResourceHealthResult(ResourceHealthStatus.ERROR, "package missing")
        return ResourceHealthResult(
            ResourceHealthStatus.UNKNOWN,
            "software package configuration valid; runtime probe skipped",
        )

    @staticmethod
    def _check_team_profile(binding: ResourceBinding) -> ResourceHealthResult:
        team_id = str(binding.config.get("team_id") or "")
        if not team_id:
            return ResourceHealthResult(ResourceHealthStatus.ERROR, "team_id missing")
        return ResourceHealthResult(ResourceHealthStatus.UNKNOWN, "team profile references pending")

    @staticmethod
    def _check_compute_host(binding: ResourceBinding) -> ResourceHealthResult:
        try:
            spec = compute_host_spec_from_binding(binding)
        except RemoteComputeError as exc:
            return ResourceHealthResult(ResourceHealthStatus.ERROR, str(exc))
        if not binding.credentials_ref:
            return ResourceHealthResult(
                ResourceHealthStatus.DEGRADED,
                f"credentials missing for {spec.auth_type}",
            )
        return ResourceHealthResult(
            ResourceHealthStatus.UNKNOWN,
            "compute host configuration valid; SSH probe skipped",
        )

    async def _probe_compute_host(self, binding: ResourceBinding) -> ResourceHealthResult:
        static = self._check_compute_host(binding)
        if static.status in {ResourceHealthStatus.ERROR, ResourceHealthStatus.DEGRADED}:
            return static
        assert self._remote_compute is not None
        try:
            spec = compute_host_spec_from_binding(binding)
            secret = (
                await self._secret_store.get(binding.credentials_ref)
                if self._secret_store is not None
                else None
            )
            creds = compute_host_credentials_from_secret(spec, secret)
            result = await self._remote_compute.probe(spec, creds, trust_on_first_use=False)
        except RemoteComputeError as exc:
            status = (
                ResourceHealthStatus.DEGRADED
                if exc.code in {"host_key_untrusted", "missing_credentials"}
                else ResourceHealthStatus.ERROR
            )
            return ResourceHealthResult(status, f"{exc.code}: {exc}")
        if not result.reachable:
            return ResourceHealthResult(ResourceHealthStatus.ERROR, result.error or "unreachable")
        summary_parts = [result.hostname or spec.host]
        if result.cpus:
            summary_parts.append(f"{result.cpus} CPU")
        if result.gpus:
            summary_parts.append(f"{len(result.gpus)} GPU")
        if result.schedulers:
            summary_parts.append("/".join(result.schedulers))
        return ResourceHealthResult(ResourceHealthStatus.OK, " · ".join(summary_parts))


def _oauth_status(binding: ResourceBinding) -> ResourceHealthResult | None:
    """Report authorization state for OAuth-configured connectors, else None."""
    if not binding.config.get("authorize_url"):
        return None
    if binding.credentials_ref:
        return ResourceHealthResult(ResourceHealthStatus.OK, "OAuth authorized")
    return ResourceHealthResult(
        ResourceHealthStatus.DEGRADED,
        "OAuth not authorized; connect the account to enable this resource",
    )


def _workspace_scope_for_binding(binding: ResourceBinding):
    return user_scope(binding.scope.user_id or "public")
