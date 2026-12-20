"""HPC client contracts, router, and entry-point factory."""

from core.hpc.apps import (
    HpcApp,
    HpcAppCatalog,
    HpcAppCatalogPort,
    HpcAppFailed,
    HpcJobAccepted,
    HpcJobOutcome,
    attach_hpc_catalog_tools,
    hpc_canonical_app_id,
    hpc_submit_description,
    hpc_submit_schema_properties,
    resolve_hpc_app_catalog,
)
from core.hpc.factory import (
    HPC_CLIENT_ENTRY_POINT_GROUP,
    available_client_types,
    build_hpc_client,
    discover_hpc_client_entry_points,
    register_hpc_client_builder,
)
from core.hpc.follow import follow_until_terminal
from core.hpc.jobs import HpcJobIndexService, HpcJobRecord, client_owns_service
from core.hpc.mock import MockHpcClient
from core.hpc.router import CompositeHpcAppCatalog, HpcClientRouter

__all__ = [
    "CompositeHpcAppCatalog",
    "HPC_CLIENT_ENTRY_POINT_GROUP",
    "HpcApp",
    "HpcAppCatalog",
    "HpcAppCatalogPort",
    "HpcAppFailed",
    "HpcClientRouter",
    "HpcJobAccepted",
    "HpcJobIndexService",
    "HpcJobOutcome",
    "HpcJobRecord",
    "MockHpcClient",
    "attach_hpc_catalog_tools",
    "available_client_types",
    "build_hpc_client",
    "client_owns_service",
    "discover_hpc_client_entry_points",
    "follow_until_terminal",
    "hpc_canonical_app_id",
    "hpc_submit_description",
    "hpc_submit_schema_properties",
    "register_hpc_client_builder",
    "resolve_hpc_app_catalog",
]
