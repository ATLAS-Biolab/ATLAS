"""HTTP adapter for the isolated sandbox runner."""

from __future__ import annotations

from typing import Any

import httpx
from core.config.exec_timeouts import clamp_timeout_seconds
from core.config.models import ContainerConfig
from core.jobs.callback import default_callback_url
from core.providers.container import (
    SandboxResourceLimits,
    SandboxWorkspace,
    sandbox_workspace_payload,
)
from core.providers.secret_egress import SecretEgressContext

_BACKGROUND_HTTP_TIMEOUT = 30.0
_HTTP_BUFFER_SECONDS = 10.0


class SandboxRuntimeClient:
    """ContainerRuntime implementation that fails closed on runner errors."""

    uses_workspace_mount = True
    supports_secret_egress = True

    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        timeout_seconds: float = 900.0,
        max_timeout_seconds: float = 3600.0,
        callback_base_url: str = "",
        limits: SandboxResourceLimits | None = None,
    ) -> None:
        if not base_url:
            raise ValueError("sandbox runner URL is required")
        self._base_url = base_url.strip().rstrip("/")
        self._token = str(token or "").strip()
        self._timeout_seconds = float(timeout_seconds)
        self._max_timeout_seconds = max(float(max_timeout_seconds), self._timeout_seconds)
        self._callback_base_url = str(callback_base_url or "").rstrip("/")
        self._limits = limits or SandboxResourceLimits(cpu=1.0, memory_mb=1024, pids=256)

    def _clamp(self, timeout_seconds: float | None) -> float:
        return clamp_timeout_seconds(
            timeout_seconds,
            default=self._timeout_seconds,
            maximum=self._max_timeout_seconds,
        )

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
    ) -> dict[str, Any]:
        # 严禁 API 透传任意不可信镜像名；仅允许通过服务端白名单 profile_id 选型。
        del image
        timeout = self._clamp(timeout_seconds)
        return await self._request(
            "POST",
            "/v1/exec/protected" if secret_egress else "/v1/exec",
            {
                "workspace": sandbox_workspace_payload(workspace),
                "command": command,
                **({"profile_id": profile_id} if profile_id else {}),
                "stdin": stdin,
                "env": env,
                **({"secret_egress": secret_egress.to_payload()} if secret_egress else {}),
                "workdir": workdir or "/workspace",
                "timeout_seconds": timeout,
                "limits": self._limits_payload(limits or self._limits),
            },
            http_timeout=timeout + _HTTP_BUFFER_SECONDS,
        )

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
    ) -> dict[str, Any]:
        del image
        timeout = self._clamp(timeout_seconds)
        callback = callback_url or (
            f"{self._callback_base_url}/internal/sandbox-jobs/completed"
            if self._callback_base_url
            else default_callback_url()
        )
        return await self._request(
            "POST",
            "/v1/exec/background/protected" if secret_egress else "/v1/exec/background",
            {
                "workspace": sandbox_workspace_payload(workspace),
                "command": command,
                **({"profile_id": profile_id} if profile_id else {}),
                "env": env,
                **({"secret_egress": secret_egress.to_payload()} if secret_egress else {}),
                "workdir": workdir or "/workspace",
                "timeout_seconds": timeout,
                "limits": self._limits_payload(limits or self._limits),
                "job_id": job_id,
                "session_id": session_id or "",
                "callback_url": callback,
                "callback_token": callback_token or self._token,
            },
            http_timeout=_BACKGROUND_HTTP_TIMEOUT,
        )

    async def revoke_plugin_credentials(self, user_id: str, pack_id: str) -> None:
        await self._request(
            "POST", "/v1/egress/revoke", {"user_id": user_id, "pack_id": pack_id}, http_timeout=10
        )

    async def poll_job(
        self, job_id: str, *, workspace: SandboxWorkspace | None = None
    ) -> dict[str, Any]:
        if workspace is None:
            raise ValueError("workspace is required to poll sandbox job")
        return await self._request(
            "GET",
            f"/v1/jobs/{job_id}",
            params={"workspace_kind": workspace.kind, "workspace_id": workspace.id},
            http_timeout=_BACKGROUND_HTTP_TIMEOUT,
        )

    async def cancel_job(
        self, job_id: str, *, workspace: SandboxWorkspace | None = None
    ) -> dict[str, Any]:
        if workspace is None:
            raise ValueError("workspace is required to cancel sandbox job")
        return await self._request(
            "POST",
            f"/v1/jobs/{job_id}/cancel",
            {"workspace_kind": workspace.kind, "workspace_id": workspace.id},
            http_timeout=_BACKGROUND_HTTP_TIMEOUT,
        )

    async def filesystem(
        self,
        *,
        workspace: SandboxWorkspace,
        operation: str,
        parameters: dict[str, Any],
        profile_id: str | None = None,
        timeout_seconds: float | None = None,
        limits: SandboxResourceLimits | None = None,
    ) -> dict[str, Any]:
        timeout = self._clamp(timeout_seconds)
        return await self._request(
            "POST",
            "/v1/filesystem",
            {
                "workspace": sandbox_workspace_payload(workspace),
                "operation": operation,
                **({"profile_id": profile_id} if profile_id else {}),
                "parameters": parameters,
                "timeout_seconds": timeout,
                "limits": self._limits_payload(limits or self._limits),
            },
            http_timeout=timeout + _HTTP_BUFFER_SECONDS,
        )

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    async def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        params: dict[str, str] | None = None,
        http_timeout: float,
    ) -> dict[str, Any]:
        try:
            # Internal sidecar: an HTTP(S)_PROXY meant for outbound LLM traffic must not apply.
            headers = self._auth_headers()
            async with httpx.AsyncClient(timeout=http_timeout, trust_env=False) as client:
                response = await client.request(
                    method,
                    f"{self._base_url}{path}",
                    json=payload,
                    params=params,
                    headers=headers,
                )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            if payload and payload.get("secret_egress"):
                # Legacy runners may echo unknown/invalid input fields in their errors.
                raise RuntimeError(
                    f"protected sandbox execution rejected ({exc.response.status_code})"
                ) from None
            raise RuntimeError(
                f"sandbox runner rejected {path} ({exc.response.status_code}): "
                f"{http_error_detail(exc.response)}"
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            if payload and payload.get("secret_egress"):
                raise RuntimeError("protected sandbox execution unavailable") from None
            raise RuntimeError(f"sandbox runner unavailable: {exc}") from exc
        if not isinstance(data, dict):
            raise RuntimeError("sandbox runner returned an invalid response")
        return data

    @staticmethod
    def _limits_payload(limits: SandboxResourceLimits | None) -> dict[str, Any] | None:
        if limits is None:
            return None
        return {
            "cpu": limits.cpu,
            "memory_mb": limits.memory_mb,
            "pids": limits.pids,
        }


def http_error_detail(response: httpx.Response) -> str:
    """Best-effort FastAPI/Starlette ``detail`` from a failed runner response."""
    try:
        data = response.json()
    except ValueError:
        text = (response.text or "").strip()
        return text[:500] if text else response.reason_phrase
    if isinstance(data, dict) and "detail" in data:
        detail = data["detail"]
        if isinstance(detail, str):
            return detail
        return str(detail)[:500]
    return (response.text or response.reason_phrase)[:500]


def build_agent_sandbox_runtime(config: ContainerConfig) -> SandboxRuntimeClient | None:
    """Build the sandbox runtime for the Agent-facing composition root.

    ``container.runtime == "disabled"`` returns ``None`` so Lite / non-exec deployments
    start without Docker while fail-closed omitting code-execution tools (never falling
    back to host shell execution).
    """
    if config.runtime == "disabled":
        return None
    if config.runtime != "sandbox":
        raise RuntimeError(
            "Web execution tools require the sandbox sidecar (container.runtime='sandbox'). "
            "Set container.runtime='disabled' to run without execution tools."
        )
    return SandboxRuntimeClient(
        base_url=config.sandbox_url,
        token=config.sandbox_token,
        timeout_seconds=config.timeout_seconds,
        max_timeout_seconds=config.max_timeout_seconds,
        callback_base_url=config.callback_base_url,
        limits=SandboxResourceLimits(
            cpu=config.cpu_limit,
            memory_mb=_memory_limit_mb(config.memory_limit),
            pids=config.pids_limit,
        ),
    )


def _memory_limit_mb(value: str) -> int:
    normalized = value.strip().lower()
    for suffix, multiplier in (("gb", 1024), ("g", 1024), ("mb", 1), ("m", 1)):
        if normalized.endswith(suffix):
            return int(float(normalized[: -len(suffix)]) * multiplier)
    return int(normalized) // (1024 * 1024)
