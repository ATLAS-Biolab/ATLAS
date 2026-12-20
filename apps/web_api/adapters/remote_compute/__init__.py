"""Built-in AsyncSSH remote compute adapter (R3: transport outside ``core/``)."""

from apps.web_api.adapters.remote_compute.auth import (
    HostKeyAudit,
    generate_ed25519_keypair,
    inspect_private_key,
)
from apps.web_api.adapters.remote_compute.provider import AsyncSshRemoteComputeProvider
from apps.web_api.adapters.remote_compute.ssrf import resolve_and_pin_host
from apps.web_api.adapters.remote_compute.transport import SshConnectionPool

__all__ = [
    "AsyncSshRemoteComputeProvider",
    "HostKeyAudit",
    "SshConnectionPool",
    "generate_ed25519_keypair",
    "inspect_private_key",
    "resolve_and_pin_host",
]
