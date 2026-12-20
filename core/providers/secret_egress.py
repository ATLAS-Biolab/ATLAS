"""Trusted-only credentials passed to sandbox adapters, never to agent environments."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class CredentialBinding:
    key: str
    env: str
    hosts: tuple[str, ...]
    headers: tuple[str, ...]


@dataclass(frozen=True)
class EgressCredential:
    pack_id: str
    binding: CredentialBinding
    value: str = field(repr=False)


@dataclass(frozen=True)
class SecretEgressContext:
    user_id: str
    session_id: str
    credentials: tuple[EgressCredential, ...] = field(repr=False)

    def to_payload(self) -> dict:
        """Service-to-service transport only. Never store this payload in a tool result."""
        return {
            "user_id": self.user_id,
            "session_id": self.session_id,
            "credentials": [
                {
                    "pack_id": item.pack_id,
                    "key": item.binding.key,
                    "env": item.binding.env,
                    "hosts": list(item.binding.hosts),
                    "headers": list(item.binding.headers),
                    "value": item.value,
                }
                for item in self.credentials
            ],
        }


_HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*$")
_ENV = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
_HEADER = re.compile(r"^[a-z][a-z0-9-]{0,127}$")
_RESERVED_ENV = frozenset(
    {
        "PATH",
        "HOME",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "PYTHONPATH",
        "PYTHONHOME",
        "NODE_OPTIONS",
        "NODE_PATH",
        "NODE_USE_ENV_PROXY",
        "NODE_EXTRA_CA_CERTS",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "CURL_CA_BUNDLE",
        "REQUESTS_CA_BUNDLE",
        "GIT_SSL_CAINFO",
    }
)
_RESERVED_HEADERS = frozenset(
    {
        "host",
        "connection",
        "content-length",
        "transfer-encoding",
        "upgrade",
        "expect",
        "proxy-authorization",
        "proxy-authenticate",
        "proxy-connection",
        "trailer",
        "te",
    }
)


def normalize_credential_host(value: str) -> str:
    host = value.lower()
    if not _HOST.fullmatch(host) or host.endswith((".local", ".internal", ".localhost")):
        raise ValueError("credential hosts must be exact public DNS names without ports")
    return host


def validate_credential_binding(binding: CredentialBinding) -> None:
    if (
        not _ENV.fullmatch(binding.env)
        or binding.env in _RESERVED_ENV
        or binding.env.startswith("ATLAS_")
    ):
        raise ValueError("credential env must be an unreserved uppercase variable")
    if not binding.hosts or not binding.headers:
        raise ValueError("credential hosts and headers must not be empty")
    for host in binding.hosts:
        normalize_credential_host(host)
    for header in binding.headers:
        if not _HEADER.fullmatch(header) or header in _RESERVED_HEADERS:
            raise ValueError("credential header is invalid or reserved")
