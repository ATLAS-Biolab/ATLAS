"""Compute wiring: swappable HPC provider plugin + built-in BYO SSH provider."""

from __future__ import annotations

from dataclasses import dataclass

from core.config.models import AtlasSettings
from core.hpc import HpcJobIndexService, build_hpc_client
from core.providers.hpc import HpcClient
from core.providers.remote_compute import RemoteComputeProvider

from apps.web_api.adapters.remote_compute import AsyncSshRemoteComputeProvider


@dataclass(frozen=True)
class ComputeStack:
    hpc_client: HpcClient
    hpc_job_index: HpcJobIndexService
    remote_compute: RemoteComputeProvider | None


def build_compute_stack(settings: AtlasSettings, *, storage_root: str) -> ComputeStack:
    """Assemble swappable HPC client (via entry_points) and built-in SSH compute provider."""
    hpc_client = build_hpc_client(settings.hpc)
    remote_compute: RemoteComputeProvider | None = (
        AsyncSshRemoteComputeProvider(settings.remote_compute)
        if settings.remote_compute.enabled
        else None
    )
    hpc_job_index = HpcJobIndexService(storage_root=storage_root)
    return ComputeStack(
        hpc_client=hpc_client,
        hpc_job_index=hpc_job_index,
        remote_compute=remote_compute,
    )
