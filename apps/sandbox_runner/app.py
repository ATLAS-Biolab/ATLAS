"""Internal sandbox runner; the only ATLAS service allowed to hold Docker access."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import socket
import subprocess
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from core.config.exec_timeouts import DEFAULT_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS
from core.config.models import SecretEgressConfig
from core.jobs.callback import default_callback_url
from core.providers.container import SandboxResourceLimits, SandboxWorkspace
from core.providers.secret_egress import CredentialBinding, EgressCredential, SecretEgressContext
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from apps.sandbox_runner.backends.docker import DockerRuntime
from apps.sandbox_runner.egress.execution import (
    ClientDisconnectedError,
    ProtectedExecution,
    while_connected,
)
from apps.sandbox_runner.egress.grants import EgressDenied

_LOG = logging.getLogger(__name__)
_PACK_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{20,64}$")


class WorkspaceDto(BaseModel):
    # 不接受 project：沙箱绝不挂载整个项目根，项目会话只挂成员盘 + 只读 /shared。
    kind: Literal["user", "session", "member"]
    id: str
    user_id: str | None = None
    plugin_pack_ids: list[str] = Field(default_factory=list)
    plugin_pack_digests: list[list[str]] = Field(default_factory=list)
    skill_filter_active: bool = False
    community_skill_ids: list[str] = Field(default_factory=list)
    disabled_platform_skill_ids: list[str] = Field(default_factory=list)
    visible_platform_skill_ids: list[str] = Field(default_factory=list)
    user_skill_ids: list[str] = Field(default_factory=list)
    disabled_user_skill_ids: list[str] = Field(default_factory=list)
    agent_skill_ids: list[str] = Field(default_factory=list)
    skill_strict_allowlist: bool = False

    def to_domain(self) -> SandboxWorkspace:
        return SandboxWorkspace(
            kind=self.kind,
            id=self.id,
            user_id=self.user_id,
            plugin_pack_ids=tuple(
                item for item in self.plugin_pack_ids if item and _PACK_ID_RE.match(item)
            ),
            plugin_pack_digests=tuple(
                (str(pair[0]), str(pair[1]))
                for pair in self.plugin_pack_digests
                if (
                    len(pair) == 2
                    and _PACK_ID_RE.match(str(pair[0]))
                    and _DIGEST_RE.match(str(pair[1]))
                )
            ),
            skill_filter_active=bool(self.skill_filter_active),
            community_skill_ids=tuple(item for item in self.community_skill_ids if item),
            disabled_platform_skill_ids=tuple(
                item for item in self.disabled_platform_skill_ids if item
            ),
            visible_platform_skill_ids=tuple(
                item for item in self.visible_platform_skill_ids if item
            ),
            user_skill_ids=tuple(item for item in self.user_skill_ids if item),
            disabled_user_skill_ids=tuple(item for item in self.disabled_user_skill_ids if item),
            agent_skill_ids=tuple(item for item in self.agent_skill_ids if item),
            skill_strict_allowlist=bool(self.skill_strict_allowlist),
        )


class LimitsDto(BaseModel):
    cpu: float = Field(gt=0)
    memory_mb: int = Field(ge=16)
    pids: int = Field(ge=16)

    def to_domain(self) -> SandboxResourceLimits:
        return SandboxResourceLimits(cpu=self.cpu, memory_mb=self.memory_mb, pids=self.pids)


class EgressCredentialDto(BaseModel):
    model_config = {"extra": "forbid"}
    pack_id: str
    key: str
    env: str
    hosts: list[str]
    headers: list[str]
    value: SecretStr


class SecretEgressDto(BaseModel):
    model_config = {"extra": "forbid"}
    user_id: str
    session_id: str
    credentials: list[EgressCredentialDto] = Field(min_length=1, max_length=32)

    def to_domain(self) -> SecretEgressContext:
        return SecretEgressContext(
            self.user_id,
            self.session_id,
            tuple(
                EgressCredential(
                    c.pack_id,
                    CredentialBinding(c.key, c.env, tuple(c.hosts), tuple(c.headers)),
                    c.value.get_secret_value(),
                )
                for c in self.credentials
            ),
        )


class RevokeCredentialsDto(BaseModel):
    user_id: str
    pack_id: str


class ExecRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace: WorkspaceDto
    command: list[str] = Field(min_length=1)
    profile_id: str | None = Field(default=None, max_length=64)
    stdin: str | None = None
    env: dict[str, str] | None = None
    secret_egress: SecretEgressDto | None = Field(default=None, repr=False)
    workdir: str | None = "/workspace"
    timeout_seconds: float = Field(default=DEFAULT_TIMEOUT_SECONDS, gt=0)
    limits: LimitsDto


class BackgroundExecRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace: WorkspaceDto
    command: list[str] = Field(min_length=1)
    profile_id: str | None = Field(default=None, max_length=64)
    env: dict[str, str] | None = None
    secret_egress: SecretEgressDto | None = Field(default=None, repr=False)
    workdir: str | None = "/workspace"
    timeout_seconds: float = Field(default=DEFAULT_TIMEOUT_SECONDS, gt=0)
    limits: LimitsDto
    job_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,52}$")
    session_id: str = ""
    callback_url: str = ""
    callback_token: str = ""


class CancelJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_kind: Literal["user", "session", "member"]
    workspace_id: str = Field(min_length=1)


class FilesystemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace: WorkspaceDto
    operation: str
    profile_id: str | None = Field(default=None, max_length=64)
    parameters: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=DEFAULT_TIMEOUT_SECONDS, gt=0)
    limits: LimitsDto


def _timeout_policy() -> tuple[float, float]:
    try:
        from core.config import load_settings

        cfg = load_settings().container
        default = float(cfg.timeout_seconds or DEFAULT_TIMEOUT_SECONDS)
        maximum = float(cfg.max_timeout_seconds or MAX_TIMEOUT_SECONDS)
        return default, max(maximum, default)
    except Exception:  # noqa: BLE001 — runner must still boot if yaml is missing
        return DEFAULT_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS


_DEFAULT_CONTAINER_SECRET_EGRESS_HOST = "sandbox-runner"
_DEFAULT_HOST_SECRET_EGRESS_HOST = "host.docker.internal"
_DEFAULT_CONTAINER_SECRET_EGRESS_PORT = 8766


_CONTAINER_ID_RE = re.compile(r"/docker/containers/([0-9a-f]{12,64})/")


def _running_in_container() -> bool:
    return (
        Path("/.dockerenv").exists()
        or Path("/run/.containerenv").exists()
        or bool(os.getenv("KUBERNETES_SERVICE_HOST"))
    )


def _container_id_candidates() -> list[str]:
    candidates: list[str] = []
    for raw in (os.getenv("HOSTNAME", ""), socket.gethostname()):
        cleaned = raw.strip()
        if cleaned and cleaned not in candidates:
            candidates.append(cleaned)
    mountinfo = Path("/proc/self/mountinfo")
    if mountinfo.is_file():
        try:
            text = mountinfo.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            text = ""
        for match in _CONTAINER_ID_RE.finditer(text):
            cid = match.group(1)
            if cid not in candidates:
                candidates.append(cid)
    return candidates


def _resolve_mount_source(target: Path, mounts: list[dict[str, Any]]) -> str | None:
    """Map an in-container path onto its Docker daemon host source path."""
    resolved = target.expanduser().resolve()
    matches: list[tuple[int, str]] = []
    for entry in mounts:
        if not isinstance(entry, dict):
            continue
        raw_dest = str(entry.get("Destination") or "").strip()
        raw_src = str(entry.get("Source") or "").strip()
        if not raw_dest or not raw_src:
            continue
        dest = Path(raw_dest)
        try:
            rel = resolved.relative_to(dest)
        except ValueError:
            continue
        mapped = Path(raw_src) / rel if rel != Path(".") else Path(raw_src)
        matches.append((len(dest.parts), str(mapped)))
    if not matches:
        return None
    matches.sort(key=lambda item: item[0], reverse=True)
    return matches[0][1]


def _discover_container_mounts() -> list[dict[str, Any]]:
    for cid in _container_id_candidates():
        try:
            proc = subprocess.run(
                ["docker", "inspect", "--format", "{{json .Mounts}}", cid],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if proc.returncode != 0 or not proc.stdout.strip():
            continue
        try:
            parsed = json.loads(proc.stdout)
        except ValueError:
            continue
        if isinstance(parsed, list):
            return [entry for entry in parsed if isinstance(entry, dict)]
    return []


def _discover_container_host_path(
    target: Path, *, mounts: list[dict[str, Any]] | None = None
) -> str | None:
    resolved_mounts = _discover_container_mounts() if mounts is None else mounts
    discovered = _resolve_mount_source(target, resolved_mounts)
    if discovered:
        _LOG.info("auto-discovered sandbox host mount: %s -> %s", target, discovered)
    return discovered


def _resolve_secret_egress_config(
    cfg: SecretEgressConfig, *, in_container: bool | None = None
) -> SecretEgressConfig:
    """Resolve auto host/port defaults based on container vs bare-host deployment."""
    inside = _running_in_container() if in_container is None else in_container
    host = cfg.advertised_host.strip() or (
        _DEFAULT_CONTAINER_SECRET_EGRESS_HOST if inside else _DEFAULT_HOST_SECRET_EGRESS_HOST
    )
    port = cfg.port if cfg.port > 0 else (_DEFAULT_CONTAINER_SECRET_EGRESS_PORT if inside else 0)
    return replace(cfg, advertised_host=host, port=port)


def create_app() -> FastAPI:
    from core.config import load_settings

    settings = load_settings()
    container_cfg = settings.container
    token = container_cfg.sandbox_token.strip()
    if not token:
        raise RuntimeError("ATLAS_SANDBOX_TOKEN is required")
    default_timeout, max_timeout = _timeout_policy()
    max_memory_limit = container_cfg.memory_limit
    max_cpu = float(container_cfg.cpu_limit)
    max_pids = int(container_cfg.pids_limit)
    max_memory_mb = _memory_limit_mb(max_memory_limit)
    in_container = _running_in_container()
    egress_config = _resolve_secret_egress_config(
        container_cfg.secret_egress, in_container=in_container
    )
    egress_proxy_cfg = container_cfg.egress_proxy
    from apps.sandbox_runner.plugin_assets import prepare_plugin_assets

    storage_root = Path(os.getenv("ATLAS_SANDBOX_STORAGE_ROOT", settings.storage.root))
    shared_conda_root = Path(
        os.getenv("ATLAS_SANDBOX_SHARED_CONDA_ROOT", container_cfg.shared_conda_root)
    )
    host_storage_root_env = (os.getenv("ATLAS_SANDBOX_HOST_STORAGE_ROOT") or "").strip() or None
    host_shared_conda_root_env = (
        os.getenv("ATLAS_SANDBOX_HOST_SHARED_CONDA_ROOT") or ""
    ).strip() or None
    if in_container and (host_storage_root_env is None or host_shared_conda_root_env is None):
        container_mounts = _discover_container_mounts()
        if host_storage_root_env is None:
            host_storage_root_env = _discover_container_host_path(
                storage_root, mounts=container_mounts
            )
        if host_shared_conda_root_env is None:
            host_shared_conda_root_env = _discover_container_host_path(
                shared_conda_root, mounts=container_mounts
            )
    host_storage_root = Path(host_storage_root_env or str(storage_root))
    bundled_root = Path(__file__).resolve().parents[2]
    # Single canonical runtime store: web_api ingests plugin packs into
    # {storage_root}/plugins/<pack_id>/<digest>/. Never pass container-internal /app
    # as a Docker host bind-mount path; only export local dev connectors if present
    # and the shared CAS index has not been created yet.
    repo_root: Path | None = None
    host_repo_root: Path | None = None
    if (
        not (storage_root / "plugins" / "index.json").is_file()
        and (bundled_root / "plugins" / "official-connectors").is_dir()
    ):
        repo_root, host_repo_root = prepare_plugin_assets(
            bundled_root, storage_root, host_storage_root
        )
    env_image_override = (os.getenv("ATLAS_SANDBOX_IMAGE") or "").strip() or None
    profiles = container_cfg.profile_map(default_image_override=env_image_override)
    default_image = profiles["default"].image
    runtime = DockerRuntime(
        default_image=default_image,
        profiles=profiles,
        storage_root=str(storage_root),
        host_storage_root=host_storage_root_env,
        shared_conda_root=str(shared_conda_root),
        host_shared_conda_root=host_shared_conda_root_env,
        repo_root=os.getenv("ATLAS_SANDBOX_REPO_ROOT") or (str(repo_root) if repo_root else None),
        host_repo_root=(
            os.getenv("ATLAS_SANDBOX_HOST_REPO_ROOT")
            or (str(host_repo_root) if host_repo_root else None)
        ),
        timeout_seconds=default_timeout,
        max_timeout_seconds=max_timeout,
        memory_limit=max_memory_limit,
        cpu_limit=max_cpu,
        pids_limit=max_pids,
        shm_size=container_cfg.shm_size,
        tmpfs_size=container_cfg.tmpfs_size,
        nofile_limit=container_cfg.nofile_limit,
        network_mode=container_cfg.network_mode,
        oci_runtime=container_cfg.oci_runtime or None,
        credential_network=egress_config.network if egress_config.enabled else None,
        credential_host=egress_config.advertised_host if egress_config.enabled else None,
        credential_network_auto_create=egress_config.enabled and not in_container,
        gvisor_dns_servers=container_cfg.gvisor_dns_servers,
        egress_mode=egress_proxy_cfg.mode,
        egress_proxy_network=(
            egress_proxy_cfg.network if egress_proxy_cfg.mode == "proxy" else None
        ),
        egress_proxy_host=(
            egress_proxy_cfg.advertised_host if egress_proxy_cfg.mode == "proxy" else None
        ),
        egress_proxy_port=egress_proxy_cfg.port,
        run_uid=int(os.getenv("ATLAS_SANDBOX_UID", "10001")),
        run_gid=int(os.getenv("ATLAS_SANDBOX_GID", "10001")),
        max_output_bytes=container_cfg.exec_max_output_bytes,
        max_spill_bytes=container_cfg.exec_max_spill_bytes,
        warm_pool_enabled=container_cfg.warm_pool_enabled,
        warm_pool_idle_ttl_seconds=container_cfg.warm_pool_idle_ttl_seconds,
        warm_pool_max_containers=container_cfg.warm_pool_max_containers,
        warm_pool_max_age_seconds=container_cfg.warm_pool_max_age_seconds,
    )
    proxy = None
    execution = ProtectedExecution(runtime, None, max_timeout)

    @asynccontextmanager
    async def lifespan(app):
        nonlocal proxy
        _LOG.info(
            "sandbox policy: oci_runtime=%s cpu=%s memory=%s (%dMB) pids=%d tmpfs=%s shm=%s "
            "network=%s egress_mode=%s egress_proxy_network=%s warm_pool=%s",
            container_cfg.oci_runtime or "default",
            max_cpu,
            max_memory_limit,
            max_memory_mb,
            max_pids,
            container_cfg.tmpfs_size,
            container_cfg.shm_size,
            container_cfg.network_mode,
            egress_proxy_cfg.mode,
            egress_proxy_cfg.network if egress_proxy_cfg.mode == "proxy" else "-",
            container_cfg.warm_pool_enabled,
        )
        try:
            recovered = await runtime.recover_background_jobs(
                callback_url=default_callback_url(),
                callback_token=token,
            )
            if recovered:
                _LOG.info("recovered %d background sandbox job(s) on startup", recovered)
        except Exception:  # noqa: BLE001 — startup recovery is best-effort
            _LOG.warning("failed to recover background sandbox jobs on startup", exc_info=True)
        try:
            removed_warm = await runtime.cleanup_warm_containers()
            if removed_warm:
                _LOG.info("cleaned up %d orphaned warm container(s) on startup", removed_warm)
        except Exception:  # noqa: BLE001 — startup sweep is best-effort
            _LOG.warning("failed to clean up orphaned warm containers on startup", exc_info=True)
        try:
            removed = await runtime.cleanup_exited_containers()
            if removed:
                _LOG.info("cleaned up %d exited sandbox container(s) on startup", removed)
        except Exception:  # noqa: BLE001 — startup sweep is best-effort
            _LOG.warning("failed to clean up exited sandbox containers on startup", exc_info=True)
        try:
            await runtime.ensure_egress_network()
        except Exception:  # noqa: BLE001 — exec() retries network creation lazily
            _LOG.warning("failed to pre-create sandbox egress network on startup", exc_info=True)
        if egress_config.enabled:
            from apps.sandbox_runner.egress.server import SecretEgressProxy

            proxy = SecretEgressProxy(egress_config)
            await proxy.start()
            execution.proxy = proxy
        try:
            yield
        finally:
            await execution.close()
            await runtime.close()

    app = FastAPI(title="ATLAS Sandbox Runner", docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if isinstance(exc.body, dict) and exc.body.get("secret_egress") is not None:
            return JSONResponse(
                status_code=422, content={"detail": "invalid protected execution request"}
            )
        return await request_validation_exception_handler(request, exc)

    async def authorize(authorization: str | None = Header(default=None)) -> None:
        supplied = authorization or ""
        if not secrets.compare_digest(supplied, f"Bearer {token}"):
            raise HTTPException(status_code=401, detail="invalid sandbox token")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/exec", dependencies=[Depends(authorize)])
    @app.post("/v1/exec/protected", dependencies=[Depends(authorize)])
    async def execute(request: ExecRequest, connection: Request) -> dict[str, Any]:
        workdir = request.workdir or "/workspace"
        if not _allowed_sandbox_path(workdir):
            raise HTTPException(
                status_code=422,
                detail="workdir must stay under /workspace, /data, /shared, /public, or /skills",
            )
        _validate_limits(
            request.limits,
            max_cpu=max_cpu,
            max_memory_mb=max_memory_mb,
            max_pids=max_pids,
        )
        try:
            runtime.resolve_profile(request.profile_id)
            operation = execution.exec(
                image=None,
                profile_id=request.profile_id,
                command=request.command,
                workspace=request.workspace.to_domain(),
                stdin=request.stdin,
                env=request.env,
                secret_egress=request.secret_egress.to_domain() if request.secret_egress else None,
                workdir=workdir,
                timeout_seconds=request.timeout_seconds,
                limits=request.limits.to_domain(),
            )
            return await while_connected(
                connection,
                operation,
                disconnect_error=EgressDenied if request.secret_egress else ClientDisconnectedError,
            )
        except ClientDisconnectedError as exc:
            raise HTTPException(status_code=499, detail="client disconnected") from exc
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/v1/exec/background", dependencies=[Depends(authorize)])
    @app.post("/v1/exec/background/protected", dependencies=[Depends(authorize)])
    async def execute_background(request: BackgroundExecRequest) -> dict[str, Any]:
        workdir = request.workdir or "/workspace"
        if not _allowed_sandbox_path(workdir):
            raise HTTPException(
                status_code=422,
                detail="workdir must stay under /workspace, /data, /shared, /public, or /skills",
            )
        _validate_limits(
            request.limits,
            max_cpu=max_cpu,
            max_memory_mb=max_memory_mb,
            max_pids=max_pids,
        )
        try:
            runtime.resolve_profile(request.profile_id)
            return await execution.start_background(
                image=None,
                profile_id=request.profile_id,
                command=request.command,
                workspace=request.workspace.to_domain(),
                job_id=request.job_id,
                timeout_seconds=request.timeout_seconds,
                workdir=workdir,
                env=request.env,
                secret_egress=request.secret_egress.to_domain() if request.secret_egress else None,
                limits=request.limits.to_domain(),
                callback_url=request.callback_url or default_callback_url(),
                callback_token=request.callback_token or token,
                session_id=request.session_id or None,
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/v1/egress/revoke", dependencies=[Depends(authorize)])
    async def revoke_credentials(request: RevokeCredentialsDto):
        if proxy is not None:
            proxy.grants.revoke_user(request.user_id, request.pack_id)
        return {"revoked": True}

    @app.get("/v1/jobs/{job_id}", dependencies=[Depends(authorize)])
    async def poll_job(
        job_id: str,
        workspace_kind: Literal["user", "session", "member"] = Query(...),
        workspace_id: str = Query(..., min_length=1),
    ) -> dict[str, Any]:
        return await runtime.poll_job(
            job_id,
            workspace=SandboxWorkspace(kind=workspace_kind, id=workspace_id),
        )

    @app.post("/v1/jobs/{job_id}/cancel", dependencies=[Depends(authorize)])
    async def cancel_job(job_id: str, request: CancelJobRequest) -> dict[str, Any]:
        return await execution.cancel_job(
            job_id,
            workspace=SandboxWorkspace(kind=request.workspace_kind, id=request.workspace_id),
        )

    @app.post("/v1/filesystem", dependencies=[Depends(authorize)])
    async def filesystem(request: FilesystemRequest) -> dict[str, Any]:
        if request.operation not in {
            "read",
            "write",
            "edit",
            "multi_edit",
            "ls",
            "tree",
            "grep",
            "glob",
        }:
            raise HTTPException(status_code=422, detail="unknown filesystem operation")
        _validate_limits(
            request.limits,
            max_cpu=max_cpu,
            max_memory_mb=max_memory_mb,
            max_pids=max_pids,
        )
        try:
            runtime.resolve_profile(request.profile_id)
            return await runtime.filesystem(
                workspace=request.workspace.to_domain(),
                operation=request.operation,
                parameters=request.parameters,
                profile_id=request.profile_id,
                timeout_seconds=request.timeout_seconds,
                limits=request.limits.to_domain(),
            )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return app


def _validate_limits(
    limits: LimitsDto,
    *,
    max_cpu: float,
    max_memory_mb: int,
    max_pids: int,
) -> None:
    exceeded: list[str] = []
    if limits.cpu > max_cpu:
        exceeded.append(f"cpu={limits.cpu}>{max_cpu}")
    if limits.memory_mb > max_memory_mb:
        exceeded.append(f"memory_mb={limits.memory_mb}>{max_memory_mb}")
    if limits.pids > max_pids:
        exceeded.append(f"pids={limits.pids}>{max_pids}")
    if exceeded:
        _LOG.warning(
            "sandbox resource limits exceed policy (%s); "
            "requested=(cpu=%s, memory_mb=%s, pids=%s) max=(cpu=%s, memory_mb=%s, pids=%s)",
            ", ".join(exceeded),
            limits.cpu,
            limits.memory_mb,
            limits.pids,
            max_cpu,
            max_memory_mb,
            max_pids,
        )
        raise HTTPException(status_code=422, detail="sandbox resource limits exceed policy")


def _allowed_sandbox_path(path: str) -> bool:
    value = str(path or "").replace("\\", "/").strip()
    if value == "/workspace" or value.startswith("/workspace/"):
        return ".." not in value.split("/")
    if value == "/data" or value.startswith("/data/"):
        return ".." not in value.split("/")
    if value == "/skills" or value.startswith("/skills/"):
        return ".." not in value.split("/")
    if value == "/public" or value.startswith("/public/"):
        return ".." not in value.split("/")
    if value == "/shared" or value.startswith("/shared/"):
        return ".." not in value.split("/")
    return False


def _memory_limit_mb(value: str) -> int:
    normalized = value.strip().lower()
    for suffix, multiplier in (("gb", 1024), ("g", 1024), ("mb", 1), ("m", 1)):
        if normalized.endswith(suffix):
            return int(float(normalized[: -len(suffix)]) * multiplier)
    return int(normalized) // (1024 * 1024)
