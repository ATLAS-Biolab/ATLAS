"""Sandbox runtime port for workspace-scoped tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from core.providers.secret_egress import SecretEgressContext


@dataclass(frozen=True)
class SandboxWorkspace:
    """Logical workspace identity; never a caller-controlled host path."""

    kind: str
    id: str
    # Owner of the ``/skills/user`` mount; ``member`` ids also carry it (project/user).
    user_id: str | None = None
    # Official plugin packs the current user opted into. Empty = none mounted.
    plugin_pack_ids: tuple[str, ...] = ()
    # Digest-pinned CAS pack mounts ``((pack_id, digest), ...)`` resolved from PluginPackStore.
    plugin_pack_digests: tuple[tuple[str, str], ...] = ()
    # Per-turn skill visibility filter (True when resolved from DB catalog/preferences).
    skill_filter_active: bool = False
    community_skill_ids: tuple[str, ...] = ()
    disabled_platform_skill_ids: tuple[str, ...] = ()
    visible_platform_skill_ids: tuple[str, ...] = ()
    user_skill_ids: tuple[str, ...] = ()
    disabled_user_skill_ids: tuple[str, ...] = ()
    # Dedicated private agent skills mounted RO at /skills/agents/<id> (empty for main).
    agent_skill_ids: tuple[str, ...] = ()
    # Strict opt-in allowlist mode for subagents (skills_mode="explicit" or "none").
    skill_strict_allowlist: bool = False

    def __post_init__(self) -> None:
        # Strict allowlist always implies active skill filtering (never fail open).
        if self.skill_strict_allowlist and not self.skill_filter_active:
            object.__setattr__(self, "skill_filter_active", True)


def sandbox_workspace_payload(workspace: SandboxWorkspace) -> dict[str, Any]:
    """JSON-safe workspace identity for the sandbox runner."""
    payload: dict[str, Any] = {
        "kind": workspace.kind,
        "id": workspace.id,
        "user_id": workspace.user_id,
        "plugin_pack_ids": list(workspace.plugin_pack_ids),
    }
    if workspace.plugin_pack_digests:
        payload["plugin_pack_digests"] = [
            [pack_id, digest] for pack_id, digest in workspace.plugin_pack_digests
        ]
    if workspace.skill_filter_active:
        payload["skill_filter_active"] = True
        payload["community_skill_ids"] = list(workspace.community_skill_ids)
        payload["visible_platform_skill_ids"] = list(workspace.visible_platform_skill_ids)
        payload["user_skill_ids"] = list(workspace.user_skill_ids)
        if not workspace.skill_strict_allowlist:
            payload["disabled_platform_skill_ids"] = list(workspace.disabled_platform_skill_ids)
            payload["disabled_user_skill_ids"] = list(workspace.disabled_user_skill_ids)
        if workspace.agent_skill_ids:
            payload["agent_skill_ids"] = list(workspace.agent_skill_ids)
        if workspace.skill_strict_allowlist:
            payload["skill_strict_allowlist"] = True
    return payload


@dataclass(frozen=True)
class SandboxResourceLimits:
    cpu: float
    memory_mb: int
    pids: int

    def __post_init__(self) -> None:
        if self.cpu <= 0 or self.memory_mb < 16 or self.pids < 16:
            raise ValueError("invalid sandbox resource limits")


@runtime_checkable
class SandboxRuntime(Protocol):
    """Execute code and filesystem operations in an isolated workspace."""

    supports_secret_egress: bool

    async def exec(
        self,
        *,
        image: str | None = None,
        profile_id: str | None = None,
        command: list[str],
        workspace: SandboxWorkspace,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
        secret_egress: SecretEgressContext | None = None,
        workdir: str | None = None,
        timeout_seconds: float | None = None,
        limits: SandboxResourceLimits | None = None,
    ) -> dict[str, Any]: ...

    async def start_background(
        self,
        *,
        image: str | None = None,
        profile_id: str | None = None,
        command: list[str],
        workspace: SandboxWorkspace,
        job_id: str,
        timeout_seconds: float | None = None,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        secret_egress: SecretEgressContext | None = None,
        limits: SandboxResourceLimits | None = None,
        callback_url: str | None = None,
        callback_token: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]: ...

    async def poll_job(
        self, job_id: str, *, workspace: SandboxWorkspace | None = None
    ) -> dict[str, Any]: ...

    async def cancel_job(
        self, job_id: str, *, workspace: SandboxWorkspace | None = None
    ) -> dict[str, Any]: ...

    async def filesystem(
        self,
        *,
        workspace: SandboxWorkspace,
        operation: str,
        parameters: dict[str, Any],
        profile_id: str | None = None,
        timeout_seconds: float | None = None,
        limits: SandboxResourceLimits | None = None,
    ) -> dict[str, Any]: ...

    async def revoke_plugin_credentials(self, user_id: str, pack_id: str) -> None: ...


@runtime_checkable
class SandboxBackend(SandboxRuntime, Protocol):
    """Pluggable execution backend hosted inside sandbox-runner (Docker / K8s / E2B / Modal)."""

    async def recover_background_jobs(
        self, *, callback_url: str = "", callback_token: str = ""
    ) -> int: ...

    async def cleanup_exited_containers(self) -> int: ...

    async def close(self) -> None: ...


# Backward-compatible name for existing provider injection points.
ContainerRuntime = SandboxRuntime
