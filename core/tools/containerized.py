"""Containerized tool base class."""

from __future__ import annotations

from typing import Any

from core.container.host import HostRuntime
from core.filesystem.access import is_shared_virtual_path
from core.providers.container import SandboxRuntime, SandboxWorkspace
from core.skills.mounts import (
    agent_skill_ids_from_ports,
    effective_plugin_pack_ids_from_ports,
    sandbox_workspace_from_ctx,
    skill_visibility_scope_from_ports,
)
from core.tools.base import ToolExecutionContext
from core.tools.paths import (
    PathEscapeError,
    is_data_virtual_path,
    materialize_virtual_paths,
    resolve_workspace_path,
    workspace_root,
)


class ContainerizedTool:
    runtime: SandboxRuntime

    def __init__(
        self,
        runtime: SandboxRuntime | None = None,
        *,
        storage_quota: Any | None = None,
        plugin_credential_resolver: Any | None = None,
    ) -> None:
        self.runtime = runtime or HostRuntime()
        self._storage_quota = storage_quota
        self._plugin_credential_resolver = plugin_credential_resolver

    def resolve_path(self, ctx: ToolExecutionContext, path: str):
        resolver = ctx.tool_services.workspace_resolver
        if resolver is not None:
            return resolver.resolve_path(
                ctx.workspace_scope,
                path,
                user_id=ctx.user_id,
                allowed_plugin_ids=effective_plugin_pack_ids_from_ports(ctx.ports),
                skill_scope=skill_visibility_scope_from_ports(ctx.ports),
            )
        return resolve_workspace_path(
            ctx.storage_root,
            ctx.workspace_scope,
            path,
            user_id=ctx.user_id,
            allowed_plugin_ids=effective_plugin_pack_ids_from_ports(ctx.ports),
            skill_scope=skill_visibility_scope_from_ports(ctx.ports),
        )

    def _shell_command(self, command: str) -> list[str]:
        if getattr(self.runtime, "uses_workspace_mount", False):
            return ["sh", "-lc", command]
        return ["/bin/bash", "-lc", command]

    @staticmethod
    def _workspace(ctx: ToolExecutionContext) -> SandboxWorkspace:
        return sandbox_workspace_from_ctx(ctx)

    def _container_workdir(self, ctx: ToolExecutionContext, workdir: str | None) -> str | None:
        is_shared = workdir is not None and is_shared_virtual_path(workdir)
        if not getattr(self.runtime, "uses_workspace_mount", False):
            if is_shared:
                raise PathEscapeError("/shared requires the sandbox runtime (read-only mount)")
            # HostRuntime: always pin cwd to the real workspace (or a subpath).
            target = workdir or "/workspace"
            return str(self.resolve_path(ctx, target))
        if workdir is None:
            return "/workspace"
        if is_shared:
            self.resolve_path(ctx, workdir)
            return workdir
        if is_data_virtual_path(workdir):
            self.resolve_path(ctx, workdir)
            return workdir
        if workdir == "/skills" or workdir.startswith("/skills/"):
            from core.skills.mounts import validate_skills_virtual_path

            self.resolve_path(ctx, workdir)
            return validate_skills_virtual_path(workdir)
        if workdir == "/public" or workdir.startswith("/public/"):
            from core.filesystem.access import validate_public_virtual_path

            return validate_public_virtual_path(workdir)
        resolved = self.resolve_path(ctx, workdir)
        host_root = workspace_root(ctx.storage_root, ctx.workspace_scope).resolve()
        rel = resolved.resolve().relative_to(host_root)
        return "/workspace" if not rel.parts else f"/workspace/{rel.as_posix()}"

    def _materialize_command(self, ctx: ToolExecutionContext, command: list[str]) -> list[str]:
        """On HostRuntime, expand virtual /workspace|/public|/skills inside argv strings."""
        if getattr(self.runtime, "uses_workspace_mount", False):
            return command
        storage = str(workspace_root(ctx.storage_root, ctx.workspace_scope).resolve())
        rewritten: list[str] = []
        for part in command:
            if not isinstance(part, str):
                rewritten.append(part)
                continue
            # Already a host path under this workspace — never rewrite again.
            if part == storage or part.startswith(storage + "/"):
                rewritten.append(part)
                continue
            rewritten.append(
                materialize_virtual_paths(
                    part,
                    ctx.storage_root,
                    ctx.workspace_scope,
                    user_id=ctx.user_id,
                    allowed_plugin_ids=effective_plugin_pack_ids_from_ports(ctx.ports),
                    allowed_agent_skill_ids=agent_skill_ids_from_ports(ctx.ports),
                )
            )
        return rewritten

    @staticmethod
    def _profile_id(ctx: ToolExecutionContext) -> str | None:
        return ctx.turn_identity.sandbox_profile_id

    async def exec_in_container(
        self,
        ctx: ToolExecutionContext,
        command: list[str],
        *,
        workdir: str | None = None,
        stdin: str | None = None,
        plugin_ids: list[str] | None = None,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        protected = await self._credential_context(ctx, plugin_ids)
        profile_id = self._profile_id(ctx)
        return await self.runtime.exec(
            **({"secret_egress": protected} if protected else {}),
            **({"profile_id": profile_id} if profile_id else {}),
            command=self._materialize_command(ctx, command),
            image=None,
            workspace=self._workspace(ctx),
            stdin=stdin,
            env=None,
            workdir=self._container_workdir(ctx, workdir),
            timeout_seconds=timeout_seconds,
        )

    async def start_background_in_container(
        self,
        ctx: ToolExecutionContext,
        command: list[str],
        *,
        job_id: str,
        plugin_ids: list[str] | None = None,
        workdir: str | None = None,
        timeout_seconds: float | None = None,
        callback_url: str | None = None,
        callback_token: str | None = None,
    ) -> dict[str, Any]:
        protected = await self._credential_context(ctx, plugin_ids)
        profile_id = self._profile_id(ctx)
        return await self.runtime.start_background(
            **({"secret_egress": protected} if protected else {}),
            **({"profile_id": profile_id} if profile_id else {}),
            command=self._materialize_command(ctx, command),
            image=None,
            workspace=self._workspace(ctx),
            job_id=job_id,
            workdir=self._container_workdir(ctx, workdir),
            timeout_seconds=timeout_seconds,
            callback_url=callback_url,
            callback_token=callback_token,
            session_id=ctx.session_id,
        )

    async def _credential_context(self, ctx: ToolExecutionContext, plugin_ids):
        if not plugin_ids:
            return None
        vis = skill_visibility_scope_from_ports(ctx.ports)
        if vis is not None and vis.strict_allowlist:
            allowed_packs = set(effective_plugin_pack_ids_from_ports(ctx.ports))
            if any(pid not in allowed_packs for pid in plugin_ids):
                raise ValueError("requested plugin is not permitted for this agent")
        resolver = (
            self._plugin_credential_resolver
            if self._plugin_credential_resolver is not None
            else ctx.tool_services.plugin_credential_resolver
        )
        if resolver is None:
            raise RuntimeError("protected plugin credentials require a compatible sandbox runner")
        context = await resolver.resolve(
            user_id=ctx.user_id, session_id=ctx.session_id, pack_ids=plugin_ids
        )
        if not context.credentials:
            return None
        if not self.runtime.supports_secret_egress:
            raise RuntimeError("protected plugin credentials require a compatible sandbox runner")
        return context
