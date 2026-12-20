"""SSH keypair generation, in-memory key parsing, and TOFU host key verification."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

import asyncssh
from core.providers.remote_compute import (
    ComputeHostCredentials,
    ComputeHostSpec,
    GeneratedKeyPair,
    HostKeyStatus,
    RemoteComputeError,
)


def generate_ed25519_keypair(*, comment: str = "atlas") -> GeneratedKeyPair:
    """Generate a dedicated Ed25519 keypair entirely in memory."""
    safe_comment = "".join(ch for ch in (comment or "atlas") if ch.isalnum() or ch in "@._-:")
    key = asyncssh.generate_private_key("ssh-ed25519", comment=safe_comment or "atlas")
    private_pem = key.export_private_key("openssh").decode("utf-8")
    public_openssh = key.export_public_key("openssh").decode("utf-8").strip()
    fingerprint = key.get_fingerprint("sha256")
    return GeneratedKeyPair(
        private_key_pem=private_pem,
        public_key_openssh=public_openssh,
        fingerprint=fingerprint,
        algorithm="ssh-ed25519",
    )


def load_private_key(private_key_pem: str, *, passphrase: str = "") -> asyncssh.SSHKey:
    """Parse an OpenSSH/PEM private key in memory without touching disk."""
    raw = (private_key_pem or "").strip()
    if not raw:
        raise RemoteComputeError("missing_credentials", "SSH private key is empty")
    try:
        return asyncssh.import_private_key(raw, passphrase=passphrase or None)
    except (asyncssh.KeyImportError, ValueError, TypeError) as exc:
        raise RemoteComputeError(
            "invalid_credentials",
            f"invalid SSH private key or passphrase: {exc}",
        ) from exc


def inspect_private_key(private_key_pem: str, *, passphrase: str = "") -> tuple[str, str]:
    """Validate a private key and return ``(public_key_openssh, sha256_fingerprint)``."""
    key = load_private_key(private_key_pem, passphrase=passphrase)
    return key.export_public_key("openssh").decode("utf-8").strip(), key.get_fingerprint("sha256")


def credential_fingerprint(creds: ComputeHostCredentials) -> str:
    """Stable hash of credentials for connection-pool keying (never stores secrets)."""
    hasher = hashlib.sha256()
    hasher.update(creds.auth_type.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(creds.private_key.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(creds.passphrase.encode("utf-8"))
    hasher.update(b"\0")
    hasher.update(creds.password.encode("utf-8"))
    return hasher.hexdigest()[:16]


@dataclass
class HostKeyAudit:
    observed_fingerprint: str = ""
    status: HostKeyStatus = "untrusted"


class _TofuClient(asyncssh.SSHClient):
    """Custom SSHClient enforcing pinned host-key verification and optional TOFU."""

    def __init__(
        self,
        *,
        expected_fingerprint: str | None,
        trust_on_first_use: bool,
        audit: HostKeyAudit,
        password: str = "",
    ) -> None:
        super().__init__()
        self._expected = (expected_fingerprint or "").strip() or None
        self._tofu = trust_on_first_use
        self._audit = audit
        self._password = password

    def validate_host_public_key(
        self,
        host: str,
        addr: str,
        port: int,
        key: asyncssh.SSHKey,
    ) -> bool:
        del host, addr, port
        observed = key.get_fingerprint("sha256")
        self._audit.observed_fingerprint = observed
        if self._expected:
            if observed == self._expected:
                self._audit.status = "matched"
                return True
            self._audit.status = "mismatch"
            return False
        if self._tofu:
            self._audit.status = "trusted_new"
            return True
        self._audit.status = "untrusted"
        return False

    def kbdint_auth_requested(self) -> str | None:
        return "" if self._password else None

    def kbdint_challenge_received(
        self,
        name: str,
        instructions: str,
        lang: str,
        prompts: list[tuple[str, bool]],
    ) -> list[str]:
        del name, instructions, lang
        return [self._password for _ in prompts]


def build_connect_kwargs(
    spec: ComputeHostSpec,
    creds: ComputeHostCredentials,
    *,
    pinned_ip: str,
    trust_on_first_use: bool,
    connect_timeout: float,
) -> tuple[dict[str, Any], HostKeyAudit]:
    """Assemble ``asyncssh.connect`` arguments for keys or password auth."""
    audit = HostKeyAudit()
    kwargs: dict[str, Any] = {
        "host": pinned_ip,
        "port": spec.port,
        "username": spec.username,
        # Empty known_hosts (NOT None!): None disables host-key validation entirely in asyncssh,
        # whereas an empty SSHKnownHosts forces _TofuClient.validate_host_public_key to run.
        "known_hosts": asyncssh.import_known_hosts(""),
        "agent_path": None,  # Never inherit server-local ssh-agent.
        "connect_timeout": connect_timeout,
        "login_timeout": connect_timeout,
        "keepalive_interval": 30,
        "keepalive_count_max": 3,
    }
    password_for_kbdint = ""
    if creds.auth_type == "password":
        if not creds.password:
            raise RemoteComputeError("missing_credentials", "SSH password is empty")
        kwargs["password"] = creds.password
        kwargs["client_keys"] = []
        kwargs["preferred_auth"] = ["password", "keyboard-interactive"]
        password_for_kbdint = creds.password
    else:
        key = load_private_key(creds.private_key, passphrase=creds.passphrase)
        kwargs["client_keys"] = [key]
        kwargs["password"] = None
        kwargs["preferred_auth"] = ["publickey"]

    kwargs["client_factory"] = lambda: _TofuClient(
        expected_fingerprint=spec.host_key_fingerprint,
        trust_on_first_use=trust_on_first_use,
        audit=audit,
        password=password_for_kbdint,
    )
    return kwargs, audit
