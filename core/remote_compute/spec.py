"""Pure helpers converting ``compute_host`` ResourceBindings into provider specs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from core.providers.remote_compute import (
    AuthType,
    ComputeHostCredentials,
    ComputeHostSpec,
    RemoteComputeError,
    RemoteJobHandle,
    SchedulerMode,
)
from core.resources.models import ResourceBinding, ResourceScopeType

if TYPE_CHECKING:
    from core.hpc.jobs import HpcJobRecord
    from core.resources.repository import ResourceRepository
    from core.resources.secrets import ResourceSecretStore

_VALID_AUTH_TYPES: frozenset[str] = frozenset({"generated_key", "private_key", "password"})
_VALID_SCHEDULERS: frozenset[str] = frozenset({"auto", "slurm", "none"})


def compute_host_spec_from_binding(binding: ResourceBinding) -> ComputeHostSpec:
    """Extract a validated ``ComputeHostSpec`` from a ``compute_host`` binding."""
    if binding.kind != "compute_host":
        raise RemoteComputeError(
            "invalid_host",
            f"resource {binding.slug!r} is not a compute_host",
        )
    cfg = binding.config or {}
    host = str(cfg.get("host") or "").strip()
    username = str(cfg.get("username") or "").strip()
    if not host or not username:
        raise RemoteComputeError(
            "invalid_host",
            f"compute_host {binding.slug!r} is missing host or username",
        )
    raw_port = cfg.get("port", 22)
    try:
        port = int(raw_port) if raw_port not in (None, "") else 22
    except (TypeError, ValueError) as exc:
        raise RemoteComputeError("invalid_host", "SSH port must be an integer") from exc
    if not 1 <= port <= 65535:
        raise RemoteComputeError("invalid_host", "SSH port must be between 1 and 65535")

    auth_raw = str(cfg.get("auth_type") or "generated_key").strip().lower()
    if auth_raw not in _VALID_AUTH_TYPES:
        raise RemoteComputeError("invalid_host", f"unsupported auth_type: {auth_raw!r}")
    auth_type: AuthType = auth_raw  # type: ignore[assignment]

    sched_raw = str(cfg.get("scheduler") or "auto").strip().lower()
    if sched_raw not in _VALID_SCHEDULERS:
        sched_raw = "auto"
    scheduler: SchedulerMode = sched_raw  # type: ignore[assignment]

    workdir = str(cfg.get("workdir") or "~").strip() or "~"
    host_key_fp = str(cfg.get("host_key_fingerprint") or "").strip() or None
    public_key = str(cfg.get("public_key") or "").strip() or None
    key_fp = str(cfg.get("key_fingerprint") or "").strip() or None
    notes = str(cfg.get("notes") or "").strip()
    probe = cfg.get("probe") if isinstance(cfg.get("probe"), dict) else None
    return ComputeHostSpec(
        resource_id=binding.id,
        slug=binding.slug,
        name=binding.name,
        host=host,
        port=port,
        username=username,
        auth_type=auth_type,
        workdir=workdir,
        scheduler=scheduler,
        host_key_fingerprint=host_key_fp,
        public_key=public_key,
        key_fingerprint=key_fp,
        notes=notes,
        probe=probe,
        owner_user_id=binding.scope.user_id,
    )


def compute_host_credentials_from_secret(
    spec: ComputeHostSpec,
    secret_payload: dict[str, Any] | None,
) -> ComputeHostCredentials:
    """Resolve decrypted secret payload into ``ComputeHostCredentials``."""
    payload = secret_payload or {}
    if spec.auth_type == "password":
        password = str(payload.get("password") or "")
        if not password:
            raise RemoteComputeError(
                "missing_credentials",
                f"compute_host {spec.slug!r} has no SSH password configured",
            )
        return ComputeHostCredentials(auth_type="password", password=password)

    private_key = str(payload.get("private_key") or "")
    passphrase = str(payload.get("passphrase") or "")
    if not private_key:
        if spec.auth_type == "generated_key":
            raise RemoteComputeError(
                "missing_credentials",
                f"compute_host {spec.slug!r} has no generated key yet; generate a keypair first",
            )
        raise RemoteComputeError(
            "missing_credentials",
            f"compute_host {spec.slug!r} has no SSH private key configured",
        )
    return ComputeHostCredentials(
        auth_type=spec.auth_type,
        private_key=private_key,
        passphrase=passphrase,
    )


def format_compute_host_summary(binding: ResourceBinding) -> str:
    """Single-line non-secret summary for Composer ``@`` injection and listings."""
    cfg = binding.config or {}
    host = str(cfg.get("host") or "").strip()
    port = cfg.get("port") or 22
    username = str(cfg.get("username") or "").strip()
    workdir = str(cfg.get("workdir") or "~/atlas_workspace").strip()
    scheduler = str(cfg.get("scheduler") or "auto").strip()
    parts = [f"[compute_host:{binding.slug}] {binding.name}"]
    meta: list[str] = []
    if username and host:
        meta.append(f"{username}@{host}:{port}")
    elif host:
        meta.append(f"{host}:{port}")
    meta.append(f"workdir={workdir}")
    meta.append(f"scheduler={scheduler}")
    probe = cfg.get("probe") if isinstance(cfg.get("probe"), dict) else None
    if probe:
        if probe.get("cpus"):
            meta.append(f"cpus={probe['cpus']}")
        if probe.get("memory_gb"):
            meta.append(f"mem={probe['memory_gb']}GB")
        gpus = probe.get("gpus") or []
        if isinstance(gpus, list) and gpus:
            meta.append(f"gpus={','.join(str(g) for g in gpus[:4])}")
        scheds = probe.get("schedulers") or []
        if isinstance(scheds, list) and scheds:
            meta.append(f"detected_schedulers={','.join(str(s) for s in scheds)}")
    parts.append("(" + ", ".join(meta) + ")")
    notes = str(cfg.get("notes") or "").strip()
    if notes:
        parts.append(f"notes: {notes[:200]}")
    return " ".join(parts)


def remote_job_handle_from_record(record: HpcJobRecord) -> RemoteJobHandle:
    """Extract a validated ``RemoteJobHandle`` from a ``remote_ssh`` job index record."""
    raw_handle = record.input.get("remote_handle") if isinstance(record.input, dict) else None
    if not isinstance(raw_handle, dict):
        raise RemoteComputeError(
            "invalid_handle",
            f"remote SSH job {record.job_id!r} is missing remote_handle metadata",
        )
    return RemoteJobHandle.from_dict(raw_handle)


async def resolve_remote_ssh_job_target(
    record: HpcJobRecord,
    *,
    resources: ResourceRepository | None,
    resource_secrets: ResourceSecretStore | None,
    user_id: str | None = None,
) -> tuple[ComputeHostSpec, ComputeHostCredentials, RemoteJobHandle]:
    """Resolve ``(spec, creds, handle)`` for a recorded ``remote_ssh`` job.

    Enforces tenant ownership (``PUBLIC`` or ``scope.user_id == user_id``) and
    ``binding.enabled`` so a tampered ``.hpc/jobs.json`` cannot read or cancel
    jobs against another user's SSH credentials.
    """
    handle = remote_job_handle_from_record(record)
    if resources is None or resource_secrets is None:
        raise RemoteComputeError(
            "not_configured",
            "resource repository or secret store unavailable for remote SSH job",
        )
    binding = await resources.find_by_id(handle.host_id) if handle.host_id else None
    if binding is None:
        raise RemoteComputeError(
            "host_not_found",
            f"compute_host {handle.host_slug or handle.host_id!r} no longer exists",
        )
    if not binding.enabled:
        raise RemoteComputeError(
            "host_forbidden",
            f"compute_host {handle.host_slug or handle.host_id!r} is disabled",
        )
    if binding.scope.type != ResourceScopeType.PUBLIC and (
        not user_id or binding.scope.user_id != user_id
    ):
        raise RemoteComputeError(
            "host_forbidden",
            f"compute_host {handle.host_slug or handle.host_id!r} is not accessible to user",
        )
    spec = compute_host_spec_from_binding(binding)
    secret_payload = await resource_secrets.get(binding.credentials_ref)
    creds = compute_host_credentials_from_secret(spec, secret_payload)
    return spec, creds, handle
