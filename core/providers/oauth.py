"""OAuth 2.0 client port for plugin packs — core sees Protocol only (R3)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

OAuthRequestFormat = Literal["form", "json"]
OAuthClientAuthMethod = Literal["body", "basic"]
OAuthFlow = Literal["authorization_code", "device_code"]
OAuthErrorCode = Literal[
    "config_error",
    "exchange_failed",
    "refresh_failed",
    "invalid_response",
    "network_error",
]


@dataclass(frozen=True)
class OAuthResponseEnvelope:
    """Declarative JSON envelope mapping for providers wrapping payloads (e.g. code/msg/data)."""

    code_field: str | None = None
    ok_code: int | str = 0
    message_field: str | None = None
    data_field: str | None = None


@dataclass(frozen=True)
class OAuthResponseDialect:
    """Provider-specific response envelope and permanent re-auth error codes from manifest."""

    envelope: OAuthResponseEnvelope | None = None
    reauth_error_codes: tuple[int | str, ...] = ()


@dataclass(frozen=True)
class OAuthScopeDiscoverySpec:
    """Declarative app-level scope discovery specification."""

    token_url: str
    token_payload: dict[str, str]
    token_field: str
    scopes_url: str
    scope_type: str | None = None
    items_field: str = "scopes"
    name_field: str = "scope_name"
    status_field: str | None = None
    granted_status: int | str | bool | None = None
    type_field: str = "scope_type"


@dataclass(frozen=True)
class OAuthDeviceAuthResponse:
    """Response from an RFC 8628 Device Authorization endpoint."""

    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_in: int = 300
    interval: int = 5


@dataclass(frozen=True)
class OAuthDevicePollResult:
    """Single poll outcome for an RFC 8628 Device Authorization token request."""

    status: Literal["pending", "slow_down", "authorized"]
    tokens: OAuthTokenResponse | None = None
    interval: int | None = None


@dataclass(frozen=True)
class OAuthTokenResponse:
    """Normalized token set returned by an OAuth 2.0 token endpoint."""

    access_token: str
    token_type: str = "Bearer"
    expires_in: int | None = None
    refresh_token: str | None = None
    refresh_expires_in: int | None = None
    scope: str | None = None


class OAuthError(Exception):
    """Structured OAuth failure (never embeds client_secret or raw tokens)."""

    def __init__(
        self,
        code: OAuthErrorCode,
        message: str,
        *,
        reauth_required: bool = False,
    ) -> None:
        super().__init__(message)
        self.code: OAuthErrorCode = code
        self.reauth_required = reauth_required

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"[{self.code}] {super().__str__()}"


@runtime_checkable
class OAuthClientPort(Protocol):
    """Outbound HTTP token exchange / refresh adapter (implemented in BFF)."""

    async def exchange_code(
        self,
        *,
        token_url: str,
        code: str,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        code_verifier: str | None = None,
        request_format: OAuthRequestFormat = "form",
        client_auth_method: OAuthClientAuthMethod = "body",
        dialect: OAuthResponseDialect | None = None,
    ) -> OAuthTokenResponse: ...

    async def refresh_token(
        self,
        *,
        token_url: str,
        refresh_token: str,
        client_id: str,
        client_secret: str,
        request_format: OAuthRequestFormat = "form",
        client_auth_method: OAuthClientAuthMethod = "body",
        dialect: OAuthResponseDialect | None = None,
    ) -> OAuthTokenResponse: ...

    async def start_device_authorization(
        self,
        *,
        device_authorization_url: str,
        client_id: str,
        client_secret: str,
        scopes: tuple[str, ...] = (),
        client_auth_method: OAuthClientAuthMethod = "body",
        dialect: OAuthResponseDialect | None = None,
    ) -> OAuthDeviceAuthResponse: ...

    async def poll_device_token(
        self,
        *,
        token_url: str,
        device_code: str,
        client_id: str,
        client_secret: str,
        request_format: OAuthRequestFormat = "form",
        client_auth_method: OAuthClientAuthMethod = "body",
        dialect: OAuthResponseDialect | None = None,
    ) -> OAuthDevicePollResult: ...

    async def discover_granted_scopes(
        self,
        spec: OAuthScopeDiscoverySpec,
        *,
        dialect: OAuthResponseDialect | None = None,
    ) -> frozenset[str]: ...
