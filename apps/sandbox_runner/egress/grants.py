"""Per-process grants and credential substitution. Contains no network IO."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import time
from contextlib import suppress
from dataclasses import dataclass, field
from urllib.parse import quote

from core.providers.secret_egress import (
    EgressCredential,
    SecretEgressContext,
    validate_credential_binding,
)


class EgressDenied(ValueError):
    def __init__(self) -> None:
        super().__init__("protected egress request refused")


@dataclass(repr=False)
class ProcessGrant:
    context: SecretEgressContext
    expires: float
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    active: bool = True
    bindings: dict[str, EgressCredential] = field(default_factory=dict)
    connections: set = field(default_factory=set)
    expiry_handle: object = field(default=None, repr=False)

    def __post_init__(self) -> None:
        variables: set[str] = set()
        for item in self.context.credentials:
            validate_credential_binding(item.binding)
            if item.binding.env in variables or not item.value or not item.value.isascii():
                raise EgressDenied()
            if any(ord(c) < 32 or ord(c) == 127 for c in item.value):
                raise EgressDenied()
            variables.add(item.binding.env)
            self.bindings[f"atlas-secret-v1-{secrets.token_hex(32)}"] = item

    @property
    def valid(self) -> bool:
        return self.active and time.monotonic() < self.expires

    @property
    def hosts(self) -> set[str]:
        return {host for item in self.bindings.values() for host in item.binding.hosts}

    def environment(self, proxy_url: str, public_ca: str) -> dict[str, str]:
        auth = f"atlas:{self.token}@"
        url = proxy_url.replace("://", f"://{auth}", 1)
        return {
            **{item.binding.env: sentinel for sentinel, item in self.bindings.items()},
            "HTTPS_PROXY": url,
            "https_proxy": url,
            "HTTP_PROXY": url,
            "http_proxy": url,
            "NO_PROXY": "",
            "no_proxy": "",
            "NODE_USE_ENV_PROXY": "1",
            "ATLAS_SECRET_EGRESS_CA": public_ca,
        }

    def replace_headers(
        self, host: str, headers: list[tuple[bytes, bytes]]
    ) -> list[tuple[bytes, bytes]]:
        if not self.valid:
            raise EgressDenied()
        output: list[tuple[bytes, bytes]] = []
        seen: set[bytes] = set()
        for key, raw in headers:
            name = key.lower()
            if name in seen:
                raise EgressDenied()
            seen.add(name)
            value = raw.decode("ascii")
            for sentinel, item in self.bindings.items():
                if sentinel not in value:
                    continue
                if host not in item.binding.hosts or name.decode() not in item.binding.headers:
                    raise EgressDenied()
                value = value.replace(sentinel, item.value)
            if "atlas-secret-v1-" in value:
                raise EgressDenied()
            if name not in {
                b"proxy-authorization",
                b"proxy-connection",
                b"connection",
                b"accept-encoding",
            }:
                output.append((key, value.encode("ascii")))
        return output

    def check_response(self, body: bytes) -> None:
        for item in self.bindings.values():
            value = item.value
            variants = {
                value.encode(),
                quote(value, safe="").encode(),
                base64.b64encode(value.encode()),
                base64.urlsafe_b64encode(value.encode()),
                json.dumps(value, ensure_ascii=True)[1:-1].encode(),
            }
            if any(variant and variant in body for variant in variants):
                raise EgressDenied()
        # JSON unicode escapes can hide ASCII credentials from a byte scan.
        try:
            parsed = json.loads(body)
        except (ValueError, UnicodeError):
            return
        decoded = json.dumps(parsed, ensure_ascii=False).encode()
        if any(item.value.encode() in decoded for item in self.bindings.values()):
            raise EgressDenied()

    def revoke(self) -> None:
        self.active = False
        if self.expiry_handle:
            self.expiry_handle.cancel()
        for connection in tuple(self.connections):
            connection.close()
        self.connections.clear()
        self.bindings.clear()


class GrantStore:
    def __init__(self, maximum: int) -> None:
        self.maximum = maximum
        self._grants: dict[bytes, ProcessGrant] = {}

    def issue(self, context: SecretEgressContext, ttl: float) -> ProcessGrant:
        for digest, grant in tuple(self._grants.items()):
            if not grant.valid:
                self.revoke(grant)
                self._grants.pop(digest, None)
        if len(self._grants) >= self.maximum or not context.user_id or not context.credentials:
            raise EgressDenied()
        grant = ProcessGrant(context, time.monotonic() + ttl)
        self._grants[hashlib.sha256(grant.token.encode()).digest()] = grant
        with suppress(RuntimeError):
            grant.expiry_handle = asyncio.get_running_loop().call_later(ttl, self.revoke, grant)
        return grant

    def authenticate(self, header: str) -> ProcessGrant:
        try:
            scheme, encoded = header.split(" ", 1)
            if scheme.lower() != "basic":
                raise EgressDenied()
            username, token = base64.b64decode(encoded, validate=True).decode("ascii").split(":", 1)
            grant = self._grants.get(hashlib.sha256(token.encode()).digest())
            if (
                username != "atlas"
                or not grant
                or not grant.valid
                or not hmac.compare_digest(token, grant.token)
            ):
                raise EgressDenied()
            return grant
        except (ValueError, UnicodeError) as exc:
            raise EgressDenied() from exc

    def revoke(self, grant: ProcessGrant) -> None:
        grant.revoke()
        self._grants.pop(hashlib.sha256(grant.token.encode()).digest(), None)

    def revoke_user(self, user_id: str, pack_id: str) -> None:
        for grant in tuple(self._grants.values()):
            if (not user_id or grant.context.user_id == user_id) and any(
                c.pack_id == pack_id for c in grant.context.credentials
            ):
                self.revoke(grant)

    def close(self) -> None:
        for grant in tuple(self._grants.values()):
            self.revoke(grant)
