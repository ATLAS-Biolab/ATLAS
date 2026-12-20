"""Remote SSH compute provider contracts (user BYO compute hosts).

Thin domain Port: ``core/`` never imports ``asyncssh`` or any SSH
transport implementation. The built-in ``AsyncSshRemoteComputeProvider`` lives in
``apps/web_api/adapters/remote_compute/`` and is injected at the composition root.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from core.providers.hpc import JobResources, JobState

AuthType = Literal["generated_key", "private_key", "password"]
SchedulerMode = Literal["auto", "slurm", "none"]
HostKeyStatus = Literal["matched", "trusted_new", "untrusted", "mismatch"]


class RemoteComputeError(RuntimeError):
    """Structured error raised by ``RemoteComputeProvider`` implementations.

    ``code`` is machine-readable (never contains secret material).
    """

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = dict(details or {})


@dataclass(frozen=True)
class GeneratedKeyPair:
    private_key_pem: str = field(repr=False)
    public_key_openssh: str
    fingerprint: str
    algorithm: str = "ssh-ed25519"


@dataclass(frozen=True)
class ComputeHostCredentials:
    auth_type: AuthType
    private_key: str = field(default="", repr=False)
    passphrase: str = field(default="", repr=False)
    password: str = field(default="", repr=False)


@dataclass(frozen=True)
class ComputeHostSpec:
    resource_id: str
    slug: str
    name: str
    host: str
    port: int = 22
    username: str = ""
    auth_type: AuthType = "generated_key"
    workdir: str = "~"
    scheduler: SchedulerMode = "auto"
    host_key_fingerprint: str | None = None
    public_key: str | None = None
    key_fingerprint: str | None = None
    notes: str = ""
    probe: dict[str, Any] | None = None
    owner_user_id: str | None = None


@dataclass(frozen=True)
class HostProbeResult:
    reachable: bool
    host_key_fingerprint: str = ""
    host_key_status: HostKeyStatus = "untrusted"
    hostname: str = ""
    os_info: str = ""
    cpus: int | None = None
    memory_gb: float | None = None
    disk_free_gb: float | None = None
    gpus: tuple[str, ...] = ()
    cuda_version: str | None = None
    schedulers: tuple[str, ...] = ()
    slurm_partitions: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    workdir: str = ""
    error: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["gpus"] = list(self.gpus)
        payload["schedulers"] = list(self.schedulers)
        payload["slurm_partitions"] = list(self.slurm_partitions)
        payload["tools"] = list(self.tools)
        return payload


@dataclass(frozen=True)
class RemoteExecResult:
    exit_code: int
    stdout: str
    stderr: str
    truncated: bool = False
    timed_out: bool = False
    duration_s: float = 0.0


@dataclass(frozen=True)
class RemoteJobSpec:
    job_id: str
    job_name: str
    command: str
    workdir: str = ""
    scheduler: SchedulerMode = "auto"
    resources: JobResources = field(default_factory=JobResources)
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RemoteJobHandle:
    job_id: str
    host_id: str
    host_slug: str
    backend: Literal["slurm", "detached"]
    backend_job_id: str
    remote_run_dir: str
    log_path: str
    workdir: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RemoteJobHandle:
        backend_raw = str(data.get("backend") or "detached").strip().lower()
        backend: Literal["slurm", "detached"] = "slurm" if backend_raw == "slurm" else "detached"
        return cls(
            job_id=str(data.get("job_id") or ""),
            host_id=str(data.get("host_id") or ""),
            host_slug=str(data.get("host_slug") or ""),
            backend=backend,
            backend_job_id=str(data.get("backend_job_id") or ""),
            remote_run_dir=str(data.get("remote_run_dir") or ""),
            log_path=str(data.get("log_path") or ""),
            workdir=str(data.get("workdir") or ""),
        )


@dataclass(frozen=True)
class RemoteJobStatus:
    state: JobState
    message: str = ""
    exit_code: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RemoteSyncResult:
    direction: Literal["push", "pull"]
    files: tuple[str, ...] = ()
    total_bytes: int = 0
    bytes_written: int = 0
    skipped: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "direction": self.direction,
            "files": list(self.files),
            "total_bytes": self.total_bytes,
            "bytes_written": self.bytes_written,
            "skipped": list(self.skipped),
            "errors": list(self.errors),
        }


@runtime_checkable
class RemoteComputeProvider(Protocol):
    name: str

    def generate_keypair(self, *, comment: str = "atlas") -> GeneratedKeyPair: ...

    def inspect_private_key(
        self, private_key_pem: str, *, passphrase: str = ""
    ) -> tuple[str, str]: ...

    async def probe(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        trust_on_first_use: bool = False,
    ) -> HostProbeResult: ...

    async def install_public_key(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        public_key_openssh: str,
    ) -> None: ...

    async def exec(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        command: str,
        workdir: str | None = None,
        timeout_s: float | None = None,
        env: dict[str, str] | None = None,
    ) -> RemoteExecResult: ...

    async def submit_job(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        job: RemoteJobSpec,
    ) -> RemoteJobHandle: ...

    async def poll_job(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        handle: RemoteJobHandle,
    ) -> RemoteJobStatus: ...

    async def cancel_job(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        handle: RemoteJobHandle,
    ) -> None: ...

    async def fetch_log(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        handle: RemoteJobHandle,
        *,
        tail_kb: int = 64,
    ) -> str: ...

    async def push_files(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        local_paths: list[tuple[Path, str]],
        remote_dir: str,
    ) -> RemoteSyncResult: ...

    async def pull_files(
        self,
        spec: ComputeHostSpec,
        creds: ComputeHostCredentials,
        *,
        remote_paths: list[str],
        local_dir: Path,
        max_bytes: int | None = None,
    ) -> RemoteSyncResult: ...

    async def close_host(self, resource_id: str) -> None: ...

    async def close_all(self) -> None: ...
