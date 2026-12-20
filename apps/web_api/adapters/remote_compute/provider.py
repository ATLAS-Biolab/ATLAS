"""Concrete ``RemoteComputeProvider`` backed by ``asyncssh``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TypeVar

import asyncssh
from apps.web_api.adapters.remote_compute.auth import generate_ed25519_keypair, inspect_private_key
from apps.web_api.adapters.remote_compute.runner import (
    cancel_remote_job,
    fetch_remote_log,
    install_authorized_key,
    poll_remote_job,
    run_exec,
    run_probe,
    submit_remote_job,
)
from apps.web_api.adapters.remote_compute.transport import (
    SshConnectionPool,
    sftp_pull_files,
    sftp_push_files,
)
from core.config.models import RemoteComputeConfig
from core.providers.remote_compute import (
    ComputeHostCredentials,
    ComputeHostSpec,
    GeneratedKeyPair,
    HostProbeResult,
    RemoteComputeError,
    RemoteComputeProvider,
    RemoteExecResult,
    RemoteJobHandle,
    RemoteJobSpec,
    RemoteJobStatus,
    RemoteSyncResult,
)

_T = TypeVar("_T")
_CONN_DROP_ERRORS = (
    asyncssh.ChannelOpenError,
    asyncssh.ConnectionLost,
    asyncssh.DisconnectError,
    BrokenPipeError,
    ConnectionResetError,
)


class AsyncSshRemoteComputeProvider(RemoteComputeProvider):
    """Built-in AsyncSSH compute provider for ATLAS."""

    name = "ssh"

    def __init__(self, config: RemoteComputeConfig | None = None) -> None:
        self._config = config or RemoteComputeConfig()
        self._pool = SshConnectionPool(self._config)

    @property
    def config(self) -> RemoteComputeConfig:
        return self._config

    def generate_keypair(self, *, comment: str = "atlas") -> GeneratedKeyPair:
        return generate_ed25519_keypair(comment=comment)

    def inspect_private_key(self, private_key_pem: str, *, passphrase: str = "") -> tuple[str, str]:
        return inspect_private_key(private_key_pem, passphrase=passphrase)

    async def _with_pooled(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        op: Callable[[asyncssh.SSHClientConnection], Awaitable[_T]],
    ) -> _T:
        async with self._pool.borrow(spec, creds, trust_on_first_use=False, reuse=True) as (
            conn,
            _,
        ):
            try:
                return await op(conn)
            except _CONN_DROP_ERRORS as exc:
                await self._pool.evict(conn)
                raise RemoteComputeError(
                    "connect_failed",
                    f"SSH connection lost for {spec.host}:{spec.port}: {exc}",
                ) from exc

    async def probe(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        trust_on_first_use: bool = False,
    ) -> HostProbeResult:
        async with self._pool.borrow(
            spec,
            creds,
            trust_on_first_use=trust_on_first_use,
            reuse=not trust_on_first_use,
        ) as (conn, audit):
            try:
                return await run_probe(
                    conn,
                    spec,
                    audit,
                    timeout_s=self._config.connect_timeout_seconds,
                )
            except _CONN_DROP_ERRORS as exc:
                await self._pool.evict(conn)
                raise RemoteComputeError(
                    "connect_failed",
                    f"SSH connection lost during probe for {spec.host}:{spec.port}: {exc}",
                ) from exc

    async def install_public_key(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        public_key_openssh: str,
    ) -> None:
        await self._with_pooled(
            spec,
            creds,
            lambda conn: install_authorized_key(conn, public_key_openssh),
        )

    async def exec(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        command: str,
        workdir: str | None = None,
        timeout_s: float | None = None,
        env: dict[str, str] | None = None,
    ) -> RemoteExecResult:
        effective_timeout = min(
            max(1.0, float(timeout_s or self._config.exec_default_timeout_seconds)),
            float(self._config.exec_max_timeout_seconds),
        )
        return await self._with_pooled(
            spec,
            creds,
            lambda conn: run_exec(
                conn,
                command=command,
                workdir=workdir or spec.workdir,
                timeout_s=effective_timeout,
                max_output_bytes=self._config.max_output_bytes,
                env=env,
            ),
        )

    async def submit_job(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        job: RemoteJobSpec,
    ) -> RemoteJobHandle:
        return await self._with_pooled(spec, creds, lambda conn: submit_remote_job(conn, spec, job))

    async def poll_job(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        handle: RemoteJobHandle,
    ) -> RemoteJobStatus:
        return await self._with_pooled(spec, creds, lambda conn: poll_remote_job(conn, handle))

    async def cancel_job(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        handle: RemoteJobHandle,
    ) -> None:
        await self._with_pooled(spec, creds, lambda conn: cancel_remote_job(conn, handle))

    async def fetch_log(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        handle: RemoteJobHandle,
        *,
        tail_kb: int = 64,
    ) -> str:
        return await self._with_pooled(
            spec, creds, lambda conn: fetch_remote_log(conn, handle, tail_kb=tail_kb)
        )

    async def push_files(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        local_paths: list[tuple[Path, str]],
        remote_dir: str,
    ) -> RemoteSyncResult:
        return await self._with_pooled(
            spec,
            creds,
            lambda conn: sftp_push_files(
                conn,
                local_paths=local_paths,
                remote_dir=remote_dir,
                max_file_bytes=self._config.max_sync_file_bytes,
            ),
        )

    async def pull_files(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        remote_paths: list[str],
        local_dir: Path,
        max_bytes: int | None = None,
    ) -> RemoteSyncResult:
        return await self._with_pooled(
            spec,
            creds,
            lambda conn: sftp_pull_files(
                conn,
                remote_paths=remote_paths,
                local_dir=local_dir,
                max_bytes=max_bytes,
                max_file_bytes=self._config.max_sync_file_bytes,
            ),
        )

    async def close_host(self, resource_id: str) -> None:
        await self._pool.close_host(resource_id)

    async def close_all(self) -> None:
        await self._pool.close_all()
