"""Docker CLI SandboxBackend implementation (lives outside core/)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.config.exec_timeouts import DEFAULT_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS
from core.config.models import (
    DEFAULT_EXEC_MAX_OUTPUT_BYTES,
    DEFAULT_EXEC_MAX_SPILL_BYTES,
    SandboxProfileConfig,
)
from core.container.jobs import BackgroundJobManager, build_bounded_exec_payload
from core.container.output_cap import communicate_bounded
from core.jobs.callback import post_job_finished
from core.paths import project_root
from core.providers.container import SandboxResourceLimits, SandboxWorkspace
from core.providers.secret_egress import SecretEgressContext
from core.skills.mounts import skill_bind_mounts
from core.tools.output_budget import (
    TOOL_OUTPUTS_VIRTUAL_PREFIX,
    ensure_safe_spill_dir,
)

from apps.sandbox_runner.backends.docker.background import (
    DockerBackgroundController,
    cleanup_exited_containers,
    force_remove,
    force_remove_many,
)
from apps.sandbox_runner.backends.docker.network import (
    DEFAULT_GVISOR_DNS_SERVERS,
    DockerNetworkManager,
)
from apps.sandbox_runner.backends.docker.spec import (
    DockerSpecBuilder,
    compute_mount_fingerprint,
    mount_inode_stamps,
    workspace_path,
)
from apps.sandbox_runner.backends.docker.warm_pool import (
    WARM_CONTAINER_ENTRYPOINT,
    WarmContainerPool,
    is_warm_container_gone,
    is_warm_container_unhealthy,
)

# Hard bound on JSON RPC stdout returned by atlas_fs.py to prevent runner/API OOM.
MAX_FILESYSTEM_RPC_BYTES = 4 * 1024 * 1024


class DockerRuntime:
    """Docker CLI sandbox backend with profile whitelist, restart recovery, and warm pool."""

    uses_workspace_mount = True
    supports_secret_egress = False

    def __init__(
        self,
        *,
        default_image: str = "atlas-sandbox:latest",
        profiles: dict[str, SandboxProfileConfig] | None = None,
        storage_root: str = "./data/workspace",
        host_storage_root: str | None = None,
        shared_conda_root: str = "./data/sandbox/conda",
        host_shared_conda_root: str | None = None,
        repo_root: str | None = None,
        host_repo_root: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_timeout_seconds: float = MAX_TIMEOUT_SECONDS,
        memory_limit: str = "1g",
        cpu_limit: float = 1.0,
        pids_limit: int = 256,
        shm_size: str = "512m",
        tmpfs_size: str = "512m",
        nofile_limit: int = 4096,
        network_mode: str = "bridge",
        oci_runtime: str | None = None,
        credential_network: str | None = None,
        credential_host: str | None = None,
        credential_network_auto_create: bool = False,
        gvisor_dns_servers: tuple[str, ...] = DEFAULT_GVISOR_DNS_SERVERS,
        egress_mode: str = "legacy_bridge",
        egress_proxy_network: str | None = None,
        egress_proxy_host: str | None = None,
        egress_proxy_port: int = 8767,
        run_uid: int | None = None,
        run_gid: int | None = None,
        max_output_bytes: int = DEFAULT_EXEC_MAX_OUTPUT_BYTES,
        max_spill_bytes: int = DEFAULT_EXEC_MAX_SPILL_BYTES,
        warm_pool_enabled: bool = False,
        warm_pool_idle_ttl_seconds: float = 300.0,
        warm_pool_max_containers: int = 32,
        warm_pool_max_age_seconds: float = 3600.0,
    ) -> None:
        self._default_image = default_image
        self._profiles: dict[str, SandboxProfileConfig] = dict(profiles or {})
        if "default" not in self._profiles:
            self._profiles["default"] = SandboxProfileConfig(id="default", image=default_image)
        self._storage_root = Path(storage_root).expanduser().resolve()
        self._host_storage_root = Path(host_storage_root or storage_root).expanduser().resolve()
        self._shared_conda_root = Path(shared_conda_root).expanduser().resolve()
        self._host_shared_conda_root = (
            Path(host_shared_conda_root or shared_conda_root).expanduser().resolve()
        )
        self._repo_root = Path(repo_root).expanduser().resolve() if repo_root else project_root()
        self._host_repo_root = (
            Path(host_repo_root).expanduser().resolve() if host_repo_root else self._repo_root
        )
        self._timeout_seconds = max(float(timeout_seconds), 1.0)
        self._max_timeout_seconds = max(float(max_timeout_seconds), self._timeout_seconds)

        detected_uid = os.getuid()
        detected_gid = os.getgid()
        self._run_uid_val = int(run_uid if run_uid is not None else (detected_uid or 10001))
        self._run_gid_val = int(run_gid if run_gid is not None else (detected_gid or 10001))
        if self._run_uid_val == 0 or self._run_gid_val == 0:
            raise ValueError("sandbox containers cannot run as root")

        self._max_output_bytes = max(0, int(max_output_bytes))
        self._max_spill_bytes = max(0, int(max_spill_bytes))

        self._network = DockerNetworkManager(
            network_mode=network_mode,
            oci_runtime=oci_runtime,
            credential_network=credential_network,
            credential_host=credential_host,
            credential_network_auto_create=credential_network_auto_create,
            shared_conda_root=self._shared_conda_root,
            host_shared_conda_root=self._host_shared_conda_root,
            gvisor_dns_servers=gvisor_dns_servers,
            egress_mode=egress_mode,
            egress_proxy_network=egress_proxy_network,
            egress_proxy_host=egress_proxy_host,
            egress_proxy_port=egress_proxy_port,
        )
        for profile in self._profiles.values():
            if (
                profile.network_mode
                and self._network.credential_network
                and profile.network_mode == self._network.credential_network
            ):
                raise ValueError(
                    f"sandbox profile {profile.id!r} cannot reuse protected credential network"
                )
        self._spec = DockerSpecBuilder(
            storage_root=self._storage_root,
            host_storage_root=self._host_storage_root,
            shared_conda_root=self._shared_conda_root,
            host_shared_conda_root=self._host_shared_conda_root,
            repo_root=self._repo_root,
            host_repo_root=self._host_repo_root,
            cpu_limit=cpu_limit,
            memory_limit=memory_limit,
            pids_limit=pids_limit,
            shm_size=shm_size,
            tmpfs_size=tmpfs_size,
            nofile_limit=nofile_limit,
            oci_runtime=oci_runtime,
            run_uid=self._run_uid_val,
            run_gid=self._run_gid_val,
            prepare_gvisor_resolv=self._network.prepare_gvisor_resolv_file,
        )
        self._job_manager = BackgroundJobManager()
        self._jobs = self._job_manager.jobs
        self._bg_tasks = self._job_manager.bg_tasks
        self._background = DockerBackgroundController(
            storage_root=self._storage_root,
            spec=self._spec,
            job_manager=self._job_manager,
            default_timeout_seconds=self._timeout_seconds,
            build_docker_args=self._docker_args,
            callback_poster=lambda **kwargs: post_job_finished(**kwargs),
            force_remove_fn=lambda name: self._force_remove(name),
        )

        self._warm_pool: WarmContainerPool | None = (
            WarmContainerPool(
                idle_ttl_seconds=warm_pool_idle_ttl_seconds,
                max_containers=warm_pool_max_containers,
                max_age_seconds=warm_pool_max_age_seconds,
                force_remove=self._force_remove,
            )
            if warm_pool_enabled
            else None
        )

    # Compatibility attribute accessors preserved for inspection & unit tests.
    @property
    def _network_mode(self) -> str:
        return self._network.network_mode

    @property
    def _oci_runtime(self) -> str | None:
        return self._spec.oci_runtime

    @property
    def _credential_network(self) -> str | None:
        return self._network.credential_network

    @property
    def _credential_host_ip(self) -> str | None:
        return self._network.credential_host_ip

    @property
    def _ensured_network(self) -> bool:
        return self._network.network_mode in self._network.ensured_networks

    @property
    def _owner_walks(self) -> dict[str, asyncio.Task[None]]:
        return self._spec._owner_walks  # noqa: SLF001

    @property
    def _run_uid(self) -> int:
        return self._spec.run_uid

    @_run_uid.setter
    def _run_uid(self, value: int) -> None:
        self._spec.run_uid = value

    @property
    def _run_gid(self) -> int:
        return self._spec.run_gid

    @_run_gid.setter
    def _run_gid(self, value: int) -> None:
        self._spec.run_gid = value

    @staticmethod
    def is_available() -> bool:
        return shutil.which("docker") is not None

    def resolve_profile(
        self, profile_id: str | None, *, image_override: str | None = None
    ) -> SandboxProfileConfig:
        """Resolve whitelisted profile_id; fail closed on unknown profile or raw image override."""
        key = (profile_id or "default").strip() or "default"
        profile = self._profiles.get(key)
        if profile is None:
            raise ValueError(f"unknown sandbox profile: {key!r}")
        if image_override and image_override.strip() != profile.image:
            raise ValueError(
                f"raw image override is not permitted; register a whitelisted profile instead: {image_override!r}"
            )
        return profile

    async def ensure_egress_network(self, *, network_name: str | None = None) -> None:
        target = network_name or self._network.execution_network(None)
        is_internal_proxy = (
            self._network.egress_mode == "proxy"
            and self._network.egress_proxy_network is not None
            and target == self._network.egress_proxy_network
        )
        await self._network.ensure_egress_network(
            network_name=target,
            is_available=self.is_available(),
            internal=is_internal_proxy,
        )

    async def _ensure_credential_host_ip(self) -> None:
        await self._network.ensure_credential_host_ip(is_available=self.is_available())

    async def _ensure_egress_proxy_host_ip(self) -> None:
        await self._network.ensure_egress_proxy_host_ip(is_available=self.is_available())

    def _prepare_conda_mounts(self) -> None:
        self._spec.prepare_conda_mounts()

    def _workspace_path(self, root: Path, workspace: SandboxWorkspace) -> Path:
        return workspace_path(root, workspace)

    async def _prepare_mounts(self, workspace: SandboxWorkspace) -> None:
        await self._spec.prepare_mounts(workspace)

    async def _prepare_workspace(self, path: Path) -> None:
        await self._spec._prepare_workspace(path)  # noqa: SLF001

    async def _ensure_workspace_owner(self, ws_path: Path) -> None:
        await self._spec._ensure_workspace_owner(ws_path)  # noqa: SLF001

    def _prepare_job_log_dir(self, ws_path: Path, job_id: str) -> Path:
        return self._spec.prepare_job_log_dir(ws_path, job_id)

    def _data_mount_args(self, workspace: SandboxWorkspace) -> list[str]:
        from apps.sandbox_runner.backends.docker.spec import personal_data_dir

        local = personal_data_dir(self._storage_root, workspace)
        if local is None:
            return []
        local.mkdir(parents=True, exist_ok=True)
        host = self._host_storage_root / local.relative_to(self._storage_root)
        return ["-v", f"{host}:/data:rw"]

    async def _reclaim_job_slot(self, job_id: str) -> None:
        async def _reclaim(rec: dict[str, Any]) -> None:
            name = rec.get("container_name")
            if name:
                await self._force_remove(str(name))

        manager = getattr(self, "_job_manager", None)
        if manager is None:
            manager = BackgroundJobManager()
            manager.jobs = self._jobs
        await manager.reclaim_slot(job_id, on_reclaim=_reclaim)

    def _resolve_timeout(self, timeout_seconds: float | None) -> float:
        requested = self._timeout_seconds if timeout_seconds is None else float(timeout_seconds)
        return min(max(requested, 1.0), self._max_timeout_seconds)

    def _can_use_warm_pool(
        self,
        *,
        secret_egress: SecretEgressContext | None,
        env: dict[str, str] | None,
        kind: str,
    ) -> bool:
        """Single source of truth for warm container eligibility."""
        if self._warm_pool is None:
            return False
        if secret_egress is not None:
            return False
        if env and "ATLAS_SECRET_EGRESS_CA" in env:
            return False
        return kind in {"foreground", "filesystem"}

    async def cleanup_exited_containers(self) -> int:
        """Remove exited/dead ATLAS-managed containers; skips recovered uncollected jobs."""
        uncollected = {
            str(rec["container_name"])
            for rec in self._jobs.values()
            if rec.get("recovered") and not rec.get("callback_sent") and rec.get("container_name")
        }
        return await cleanup_exited_containers(
            is_available=self.is_available(), skip_names=uncollected
        )

    async def cleanup_warm_containers(self) -> int:
        """Clean up orphaned warm containers left behind by a previous runner process."""
        if not self.is_available():
            return 0
        if self._warm_pool is not None:
            return await self._warm_pool.cleanup_orphaned_warm_containers()
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "ps",
            "-aq",
            "--filter",
            "label=atlas.managed=true",
            "--filter",
            "label=atlas.kind=warm",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await proc.communicate()
        if proc.returncode != 0:
            return 0
        ids = [
            line.strip()
            for line in stdout.decode("utf-8", errors="replace").splitlines()
            if line.strip()
        ]
        if not ids:
            return 0
        await self._force_remove_many(ids)
        return len(ids)

    async def close(self) -> None:
        if self._warm_pool is not None:
            await self._warm_pool.close()

    async def exec(
        self,
        *,
        image: str | None = None,
        profile_id: str | None = None,
        command: list[str],
        workspace: SandboxWorkspace,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
        workdir: str | None = None,
        timeout_seconds: float | None = None,
        limits: SandboxResourceLimits | None = None,
        secret_egress: SecretEgressContext | None = None,
        _cap_output: bool = True,
        _max_output_bytes_override: int | None = None,
        _network_override: str | None = None,
        _kind: str = "foreground",
    ) -> dict[str, Any]:
        if secret_egress is not None:
            raise RuntimeError("secret egress is not supported by direct DockerRuntime")
        if not self.is_available():
            raise RuntimeError("docker CLI not available")
        profile = self.resolve_profile(profile_id, image_override=image)
        runtime_image = profile.image
        exec_network = (
            "none"
            if _network_override == "none"
            else self._network.execution_network(env, profile_network=profile.network_mode)
        )
        if (
            exec_network not in {"bridge", "none"}
            and exec_network != self._network.credential_network
        ):
            await self.ensure_egress_network(network_name=exec_network)
        if exec_network == self._network.credential_network and self._network.credential_network:
            if self._network.credential_network_auto_create:
                await self.ensure_egress_network(network_name=exec_network)
            await self._ensure_credential_host_ip()
        if (
            exec_network == self._network.egress_proxy_network
            and self._network.egress_proxy_network
        ):
            await self._ensure_egress_proxy_host_ip()
        await self._prepare_mounts(workspace)
        timeout = self._resolve_timeout(timeout_seconds)

        if self._can_use_warm_pool(secret_egress=secret_egress, env=env, kind=_kind):
            warm_res = await self._exec_via_warm_pool(
                profile=profile,
                workspace=workspace,
                command=command,
                stdin=stdin,
                env=env,
                workdir=workdir,
                timeout=timeout,
                limits=limits,
                exec_network=exec_network,
                cap_output=_cap_output,
                max_output_bytes_override=_max_output_bytes_override,
                kind=_kind,
            )
            if warm_res is not None:
                return warm_res

        return await self._exec_ephemeral(
            profile=profile,
            runtime_image=runtime_image,
            workspace=workspace,
            command=command,
            stdin=stdin,
            env=env,
            workdir=workdir,
            timeout=timeout,
            limits=limits,
            exec_network=exec_network,
            network_override=_network_override,
            cap_output=_cap_output,
            max_output_bytes_override=_max_output_bytes_override,
            kind=_kind,
        )

    async def _exec_via_warm_pool(
        self,
        *,
        profile: SandboxProfileConfig,
        workspace: SandboxWorkspace,
        command: list[str],
        stdin: str | None,
        env: dict[str, str] | None,
        workdir: str | None,
        timeout: float,
        limits: SandboxResourceLimits | None,
        exec_network: str,
        cap_output: bool,
        max_output_bytes_override: int | None,
        kind: str,
    ) -> dict[str, Any] | None:
        assert self._warm_pool is not None
        cpu_limit, memory_limit, pids_limit = self._spec.resolve_effective_limits(
            limits,
            profile_cpu=profile.cpu_limit,
            profile_memory=profile.memory_limit,
            profile_pids=profile.pids_limit,
        )
        mounts = await asyncio.to_thread(
            self._spec.build_mounts, workspace, skill_mounts_fn=skill_bind_mounts
        )
        mount_inodes = await asyncio.to_thread(
            mount_inode_stamps,
            mounts,
            storage_root=self._storage_root,
            host_storage_root=self._host_storage_root,
        )
        gvisor_net_args = self._network.gvisor_network_args(exec_network)
        lease_key = compute_mount_fingerprint(
            purpose=kind,
            image=profile.image,
            network=exec_network,
            gvisor_net_args=gvisor_net_args,
            cpu_limit=cpu_limit,
            memory_limit=memory_limit,
            pids_limit=pids_limit,
            workspace=workspace,
            mounts=mounts,
            mount_inodes=mount_inodes,
        )

        async def _start_warm(container_name: str) -> bool:
            run_args = self._spec.build_run_args(
                image=profile.image,
                workspace=workspace,
                command=WARM_CONTAINER_ENTRYPOINT,
                workdir="/workspace",
                env=self._network.proxy_env_for_network(exec_network) or None,
                cpu_limit=cpu_limit,
                memory_limit=memory_limit,
                pids_limit=pids_limit,
                network=exec_network,
                gvisor_net_args=gvisor_net_args,
                mounts=mounts,
                detached=True,
                container_name=container_name,
                kind="warm",
                extra_labels={
                    "atlas.lease_key": lease_key,
                    "atlas.profile": profile.id,
                    "atlas.warm_purpose": kind,
                },
            )
            proc = await asyncio.create_subprocess_exec(
                *run_args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, stderr_bytes = await asyncio.wait_for(
                    proc.communicate(), timeout=min(timeout, 30.0)
                )
            except BaseException:
                proc.kill()
                await proc.wait()
                raise
            if proc.returncode != 0:
                if exec_network not in {
                    "bridge",
                    "none",
                } and f"network {exec_network} not found" in stderr_bytes.decode(
                    "utf-8", errors="replace"
                ):
                    self._network.mark_network_missing(exec_network)
                return False
            return True

        for attempt in range(2):
            lease = await self._warm_pool.acquire(
                lease_key=lease_key,
                image=profile.image,
                start_container=_start_warm,
                exclusive=(kind == "foreground"),
            )
            if lease is None:
                return None

            released = False
            try:
                exec_args = self._spec.build_exec_in_warm_args(
                    container_name=lease.container_name,
                    command=command,
                    workdir=workdir,
                    env=env,
                    stdin=stdin is not None,
                )
                ws_path = workspace_path(self._storage_root, workspace)
                spill_factory = (
                    self._make_spill_factory(ws_path)
                    if (cap_output and max_output_bytes_override is None)
                    else None
                )
                effective_max_output = (
                    max_output_bytes_override
                    if max_output_bytes_override is not None
                    else (self._max_output_bytes if cap_output else 0)
                )
                proc = await asyncio.create_subprocess_exec(
                    *exec_args,
                    stdin=asyncio.subprocess.PIPE if stdin is not None else None,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    stdout_res, stderr_res = await communicate_bounded(
                        proc,
                        stdin_bytes=stdin.encode("utf-8") if stdin is not None else None,
                        timeout=timeout,
                        max_output_bytes=effective_max_output,
                        max_spill_bytes=self._max_spill_bytes,
                        spill_factory=spill_factory,
                    )
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                    await self._warm_pool.release(lease, broken=True, refresh_last_used=False)
                    released = True
                    return {
                        "exit_code": 124,
                        "stdout": "",
                        "stderr": "sandbox execution timed out",
                        "runtime": "docker",
                        "image": profile.image,
                    }
                except asyncio.CancelledError:
                    proc.kill()
                    await proc.wait()
                    await self._warm_pool.release(lease, broken=True, refresh_last_used=False)
                    released = True
                    raise

                exit_code = proc.returncode or 0
                gone = is_warm_container_gone(
                    exit_code, stderr_res.text, stdout_bytes=stdout_res.total_bytes
                )
                if gone:
                    await self._warm_pool.release(lease, broken=True, refresh_last_used=False)
                    released = True
                    if attempt == 0:
                        continue
                    return build_bounded_exec_payload(
                        exit_code=exit_code,
                        stdout_res=stdout_res,
                        stderr_res=stderr_res,
                        runtime_name="docker",
                        image=profile.image,
                    )

                unhealthy = is_warm_container_unhealthy(exit_code, stderr_res.text)
                await self._warm_pool.release(
                    lease,
                    broken=unhealthy,
                    refresh_last_used=(exit_code == 0 and not unhealthy),
                )
                released = True
                payload = build_bounded_exec_payload(
                    exit_code=exit_code,
                    stdout_res=stdout_res,
                    stderr_res=stderr_res,
                    runtime_name="docker",
                    image=profile.image,
                )
                payload["warm_container"] = lease.container_name
                return payload
            finally:
                if not released:
                    await self._warm_pool.release(lease, broken=True, refresh_last_used=False)
        return None

    async def _exec_ephemeral(
        self,
        *,
        profile: SandboxProfileConfig,
        runtime_image: str,
        workspace: SandboxWorkspace,
        command: list[str],
        stdin: str | None,
        env: dict[str, str] | None,
        workdir: str | None,
        timeout: float,
        limits: SandboxResourceLimits | None,
        exec_network: str,
        network_override: str | None,
        cap_output: bool,
        max_output_bytes_override: int | None,
        kind: str,
    ) -> dict[str, Any]:
        container_name = f"atlas-sandbox-{uuid4().hex[:12]}"
        args = await asyncio.to_thread(
            self._prepare_exec_args,
            image=runtime_image,
            profile=profile,
            workspace=workspace,
            command=command,
            workdir=workdir,
            env=env,
            limits=limits,
            container_name=container_name,
            stdin=stdin is not None,
            network_override=network_override,
            kind=kind,
        )
        ws_path = workspace_path(self._storage_root, workspace)
        spill_factory = (
            self._make_spill_factory(ws_path)
            if (cap_output and max_output_bytes_override is None)
            else None
        )
        effective_max_output = (
            max_output_bytes_override
            if max_output_bytes_override is not None
            else (self._max_output_bytes if cap_output else 0)
        )
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE if stdin is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_res, stderr_res = await communicate_bounded(
                proc,
                stdin_bytes=stdin.encode("utf-8") if stdin is not None else None,
                timeout=timeout,
                max_output_bytes=effective_max_output,
                max_spill_bytes=self._max_spill_bytes,
                spill_factory=spill_factory,
            )
        except TimeoutError:
            proc.kill()
            await proc.wait()
            await self._force_remove(container_name)
            return {
                "exit_code": 124,
                "stdout": "",
                "stderr": "sandbox execution timed out",
                "runtime": "docker",
                "image": runtime_image,
            }
        except asyncio.CancelledError:
            proc.kill()
            await proc.wait()
            await self._force_remove(container_name)
            raise
        if (
            proc.returncode
            and exec_network not in {"bridge", "none"}
            and f"network {exec_network} not found" in stderr_res.text
        ):
            self._network.mark_network_missing(exec_network)
        return build_bounded_exec_payload(
            exit_code=proc.returncode or 0,
            stdout_res=stdout_res,
            stderr_res=stderr_res,
            runtime_name="docker",
            image=runtime_image,
        )

    def _make_spill_factory(self, ws_path: Path):
        exec_spill_id = f"exec_{uuid4().hex[:8]}"

        def _spill_factory(stream_name: str):
            jobs_root = ws_path / ".jobs"
            spill_dir = ensure_safe_spill_dir(ws_path)
            if spill_dir is None:
                raise OSError("unsafe symlink in workspace spill path")
            filename = f"{exec_spill_id}_{stream_name}.log"
            host_path = spill_dir / filename
            if host_path.is_symlink():
                raise OSError("unsafe symlink at spill target")
            virtual_path = f"{TOOL_OUTPUTS_VIRTUAL_PREFIX}/{filename}"

            def _on_close(path: Path) -> None:
                if (
                    not jobs_root.is_symlink()
                    and not spill_dir.is_symlink()
                    and not path.is_symlink()
                ):
                    self._spec.chown_run_user(jobs_root, spill_dir, path)

            return host_path, virtual_path, _on_close

        return _spill_factory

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
        payload = json.dumps(
            {"operation": operation, "parameters": parameters},
            ensure_ascii=False,
        )
        result = await self.exec(
            image=None,
            profile_id=profile_id,
            command=["python", "/opt/atlas/bin/atlas_fs.py"],
            workspace=workspace,
            stdin=payload,
            workdir="/workspace",
            timeout_seconds=timeout_seconds,
            limits=limits,
            _cap_output=False,
            _max_output_bytes_override=MAX_FILESYSTEM_RPC_BYTES,
            _network_override="none",
            _kind="filesystem",
        )
        if result["exit_code"] != 0:
            return {
                **result,
                "ok": False,
                "error": result.get("stderr") or "sandbox filesystem operation failed",
            }
        if result.get("stdout_truncated"):
            return {
                **result,
                "ok": False,
                "error": (
                    f"sandbox filesystem response exceeded {MAX_FILESYSTEM_RPC_BYTES // (1024 * 1024)} "
                    "MiB limit; narrow offset/limit or inspect with a streaming script"
                ),
            }
        try:
            body = json.loads(str(result.get("stdout") or "{}"))
        except json.JSONDecodeError:
            return {**result, "ok": False, "error": "invalid sandbox filesystem response"}
        return {**result, **body}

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
        limits: SandboxResourceLimits | None = None,
        callback_url: str | None = None,
        callback_token: str | None = None,
        session_id: str | None = None,
        secret_egress: SecretEgressContext | None = None,
    ) -> dict[str, Any]:
        if secret_egress is not None:
            raise RuntimeError("secret egress is not supported by direct DockerRuntime")
        if not self.is_available():
            raise RuntimeError("docker CLI not available")
        profile = self.resolve_profile(profile_id, image_override=image)
        exec_network = self._network.execution_network(env, profile_network=profile.network_mode)
        if (
            exec_network not in {"bridge", "none"}
            and exec_network != self._network.credential_network
        ):
            await self.ensure_egress_network(network_name=exec_network)
        if exec_network == self._network.credential_network and self._network.credential_network:
            if self._network.credential_network_auto_create:
                await self.ensure_egress_network(network_name=exec_network)
            await self._ensure_credential_host_ip()
        if (
            exec_network == self._network.egress_proxy_network
            and self._network.egress_proxy_network
        ):
            await self._ensure_egress_proxy_host_ip()
        await self._prepare_mounts(workspace)
        return await self._background.start(
            profile=profile,
            command=command,
            workspace=workspace,
            job_id=job_id,
            timeout=self._resolve_timeout(timeout_seconds),
            workdir=workdir,
            env=env,
            limits=limits,
            callback_url=callback_url,
            callback_token=callback_token,
            session_id=session_id,
        )

    async def poll_job(
        self, job_id: str, *, workspace: SandboxWorkspace | None = None
    ) -> dict[str, Any]:
        return self._job_manager.poll(job_id, workspace=workspace)

    async def cancel_job(
        self, job_id: str, *, workspace: SandboxWorkspace | None = None
    ) -> dict[str, Any]:
        async def _stop(record: dict[str, Any]) -> None:
            await self._force_remove(str(record["container_name"]))

        return await self._job_manager.cancel(
            job_id, workspace=workspace, on_stop=_stop, poster=post_job_finished
        )

    async def recover_background_jobs(
        self, *, callback_url: str = "", callback_token: str = ""
    ) -> int:
        """Recover running or uncollected exited background jobs from Docker container labels."""
        return await self._background.recover(
            is_available=self.is_available(),
            callback_url=callback_url,
            callback_token=callback_token,
        )

    async def _await_background(self, job_id: str, timeout: float) -> None:
        await self._background.await_job(job_id, timeout)

    def _prepare_exec_args(
        self,
        *,
        image: str | None,
        workspace: SandboxWorkspace,
        command: list[str],
        workdir: str | None,
        env: dict[str, str] | None,
        limits: SandboxResourceLimits | None,
        container_name: str,
        stdin: bool = False,
        network_override: str | None = None,
        kind: str = "foreground",
        profile: SandboxProfileConfig | None = None,
    ) -> list[str]:
        return self._docker_args(
            image=image,
            profile=profile,
            workspace=workspace,
            command=command,
            workdir=workdir,
            env=env,
            limits=limits,
            detached=False,
            container_name=container_name,
            stdin=stdin,
            network_override=network_override,
            kind=kind,
        )

    def _prepare_background_args(
        self,
        *,
        workspace_path: Path,
        job_id: str,
        image: str | None,
        workspace: SandboxWorkspace,
        command: list[str],
        workdir: str | None,
        env: dict[str, str] | None,
        limits: SandboxResourceLimits | None,
        container_name: str,
        kind: str = "background",
        session_id: str = "",
        log_path: str = "",
        timeout_seconds: float | None = None,
        started_at: int | None = None,
        has_secret_egress: bool = False,
        profile: SandboxProfileConfig | None = None,
    ) -> list[str]:
        return self._background.prepare_background_args(
            ws_path=workspace_path,
            job_id=job_id,
            image=image,
            workspace=workspace,
            command=command,
            workdir=workdir,
            env=env,
            limits=limits,
            container_name=container_name,
            kind=kind,
            session_id=session_id,
            log_path=log_path,
            timeout_seconds=timeout_seconds,
            started_at=started_at,
            has_secret_egress=has_secret_egress,
            profile=profile,
        )

    def _docker_args(
        self,
        *,
        image: str | None,
        workspace: SandboxWorkspace,
        command: list[str],
        workdir: str | None,
        env: dict[str, str] | None,
        limits: SandboxResourceLimits | None,
        detached: bool,
        container_name: str,
        stdin: bool = False,
        network_override: str | None = None,
        kind: str = "foreground",
        job_id: str | None = None,
        extra_labels: dict[str, str] | None = None,
        profile: SandboxProfileConfig | None = None,
    ) -> list[str]:
        runtime_image = profile.image if profile else self._default_image
        if image and image.strip() != runtime_image:
            raise ValueError(
                f"raw image override is not permitted; register a whitelisted profile instead: {image!r}"
            )
        cpu_limit, memory_limit, pids_limit = self._spec.resolve_effective_limits(
            limits,
            profile_cpu=profile.cpu_limit if profile else None,
            profile_memory=profile.memory_limit if profile else None,
            profile_pids=profile.pids_limit if profile else None,
        )
        network = (
            "none"
            if network_override == "none"
            else self._network.execution_network(
                env, profile_network=profile.network_mode if profile else None
            )
        )
        mounts = self._spec.build_mounts(workspace, skill_mounts_fn=skill_bind_mounts)
        effective_env = dict(self._network.proxy_env_for_network(network))
        if env:
            effective_env.update(env)
        return self._spec.build_run_args(
            image=runtime_image,
            workspace=workspace,
            command=command,
            workdir=workdir,
            env=effective_env or None,
            cpu_limit=cpu_limit,
            memory_limit=memory_limit,
            pids_limit=pids_limit,
            network=network,
            gvisor_net_args=self._network.gvisor_network_args(network),
            mounts=mounts,
            detached=detached,
            container_name=container_name,
            stdin=stdin,
            kind=kind,
            job_id=job_id,
            extra_labels=extra_labels,
        )

    @staticmethod
    async def _force_remove(container_name: str) -> None:
        await force_remove(container_name)

    @staticmethod
    async def _force_remove_many(container_ids: list[str]) -> None:
        await force_remove_many(container_ids)

    async def revoke_plugin_credentials(self, user_id: str, pack_id: str) -> None:
        del user_id, pack_id
