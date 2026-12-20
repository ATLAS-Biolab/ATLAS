"""HPC client factory — build HpcClient backend(s) via entry_points + config.

Each external compute platform is packaged as an independent Python package
declaring an entry point in group ``atlas.hpc_clients``:

    [project.entry-points."atlas.hpc_clients"]
    my-slurm-cluster = "my_slurm_plugin:build_from_config"

The built-in ``mock`` client is registered here; external adapters are
discovered automatically via ``importlib.metadata.entry_points`` without any
bootstrap script or ``sys.path`` mutation.
"""

from __future__ import annotations

import importlib.metadata
import logging
from collections.abc import Callable

from core.config.models import HpcConfig
from core.hpc.mock import MockHpcClient
from core.hpc.router import HpcClientRouter
from core.providers.hpc import HpcClient

logger = logging.getLogger(__name__)

HPC_CLIENT_ENTRY_POINT_GROUP = "atlas.hpc_clients"
HpcClientBuilder = Callable[[str, dict], HpcClient]

_BUILDERS: dict[str, HpcClientBuilder] = {}


def register_hpc_client_builder(client_type: str, builder: HpcClientBuilder) -> None:
    """Register a builder for a facility ``client_type`` (idempotent overwrite)."""
    _BUILDERS[client_type.strip()] = builder


def discover_hpc_client_entry_points(*, force: bool = False) -> int:
    """Load installed ``atlas.hpc_clients`` entry points into the builder registry."""
    loaded = 0
    seen_names: set[str] = set()
    for ep in importlib.metadata.entry_points(group=HPC_CLIENT_ENTRY_POINT_GROUP):
        ep_name = ep.name.strip()
        if not ep_name:
            continue
        if ep_name in seen_names:
            logger.warning(
                "duplicate HPC client entry point %r (%s); ignoring shadow entry",
                ep_name,
                ep.value,
            )
            continue
        seen_names.add(ep_name)
        if ep_name == "mock" and not force:
            logger.warning(
                "HPC client entry point %r (%s) cannot shadow built-in 'mock'; skipped",
                ep_name,
                ep.value,
            )
            continue
        if not force and ep_name in _BUILDERS:
            continue
        try:
            builder = ep.load()
        except Exception:  # noqa: BLE001 — broken third-party plugin must not crash startup
            logger.warning(
                "failed to load HPC client entry point %r (%s)",
                ep_name,
                ep.value,
                exc_info=True,
            )
            continue
        if not callable(builder):
            logger.warning(
                "HPC client entry point %r (%s) is not callable; skipped",
                ep_name,
                ep.value,
            )
            continue
        register_hpc_client_builder(ep_name, builder)
        loaded += 1
    return loaded


def available_client_types() -> list[str]:
    discover_hpc_client_entry_points()
    return sorted(_BUILDERS)


def _resolve_builder(client_type: str) -> HpcClientBuilder:
    key = client_type.strip()
    builder = _BUILDERS.get(key)
    if builder is None:
        discover_hpc_client_entry_points()
        builder = _BUILDERS.get(key)
    if builder is None:
        raise ValueError(
            f"unknown hpc client_type: {client_type!r}; "
            f"available: {sorted(_BUILDERS)} "
            f"(install a plugin exposing entry_points group {HPC_CLIENT_ENTRY_POINT_GROUP!r})"
        )
    return builder


def build_hpc_client(config: HpcConfig) -> HpcClient:
    """Build the configured HpcClient (or ``HpcClientRouter`` when multiple backends exist).

    When ``config.enabled`` is False, always returns ``MockHpcClient`` without resolving
    optional external plugins so core OSS deployments boot cleanly with zero plugins.
    """
    if not config.enabled:
        return MockHpcClient()
    if not config.backends:
        client_type = config.client_type
        builder = _resolve_builder(client_type)
        return builder(client_type, {})

    clients: list[HpcClient] = []
    for backend in config.backends:
        builder = _resolve_builder(backend.client_type)
        name = backend.id or backend.client_type
        clients.append(builder(name, dict(backend.client_config)))

    if len(clients) == 1:
        return clients[0]
    return HpcClientRouter(clients)


def _build_mock(name: str, client_config: dict) -> HpcClient:
    del client_config
    client = MockHpcClient()
    if name:
        client.name = name
    return client


register_hpc_client_builder("mock", _build_mock)
