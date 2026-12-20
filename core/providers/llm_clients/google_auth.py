"""Google Cloud Service Account JWT signing and OAuth access-token cache."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from core.llm.catalog import google_project_endpoint
from core.llm.errors import LlmApiError
from core.llm.personal import ModelAccessError
from core.providers.llm_clients.egress import http_client_kwargs

GOOGLE_OAUTH_TOKEN_URI = "https://oauth2.googleapis.com/token"
GOOGLE_CLOUD_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
GOOGLE_JWT_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:jwt-bearer"
GOOGLE_TOKEN_TTL_SECONDS = 3600
GOOGLE_REFRESH_MARGIN_SECONDS = 300
MAX_SERVICE_ACCOUNT_JSON_CHARS = 16384
MAX_CACHED_TOKENS = 512


class InvalidServiceAccountError(ValueError):
    """Raised when a Google Cloud Service Account JSON payload is invalid."""


@dataclass(frozen=True)
class GoogleServiceAccount:
    """Validated minimal fields extracted from a Google Cloud Service Account JSON."""

    project_id: str
    client_email: str
    private_key: str
    private_key_id: str | None = None
    token_uri: str = GOOGLE_OAUTH_TOKEN_URI

    def __repr__(self) -> str:
        # Never expose private_key in logs or tracebacks.
        return (
            f"GoogleServiceAccount(project_id={self.project_id!r}, "
            f"client_email={self.client_email!r})"
        )


def is_service_account_json(raw: str | None) -> bool:
    """Return True if the credential string looks like a JSON object."""
    return bool(raw and raw.lstrip().startswith("{"))


def parse_service_account_json(raw: str) -> GoogleServiceAccount:
    """Validate and extract essential fields from a GCP Service Account JSON string.

    Strictly pins ``token_uri`` to Google's official OAuth token endpoint so
    user-supplied credentials cannot trigger SSRF against arbitrary hosts.
    """
    if not isinstance(raw, str) or not 0 < len(raw) <= MAX_SERVICE_ACCOUNT_JSON_CHARS:
        raise InvalidServiceAccountError("invalid service account payload length")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InvalidServiceAccountError("invalid service account JSON") from exc
    if not isinstance(data, dict):
        raise InvalidServiceAccountError("service account JSON must be an object")
    if data.get("type") != "service_account":
        raise InvalidServiceAccountError("unsupported credential type")

    raw_project = data.get("project_id")
    project_id = raw_project.strip() if isinstance(raw_project, str) else ""
    if not google_project_endpoint(project_id):
        raise InvalidServiceAccountError("invalid project_id in service account")

    raw_email = data.get("client_email")
    client_email = raw_email.strip() if isinstance(raw_email, str) else ""
    if (
        not 3 <= len(client_email) <= 254
        or "@" not in client_email
        or any(not 33 <= ord(char) <= 126 for char in client_email)
    ):
        raise InvalidServiceAccountError("invalid client_email in service account")

    raw_uri = data.get("token_uri")
    if raw_uri is not None:
        if not isinstance(raw_uri, str):
            raise InvalidServiceAccountError("invalid token_uri in service account")
        token_uri = raw_uri.strip() or GOOGLE_OAUTH_TOKEN_URI
        if token_uri != GOOGLE_OAUTH_TOKEN_URI:
            raise InvalidServiceAccountError("untrusted token_uri in service account")
    else:
        token_uri = GOOGLE_OAUTH_TOKEN_URI

    raw_kid = data.get("private_key_id")
    private_key_id: str | None = None
    if raw_kid is not None:
        if not isinstance(raw_kid, str):
            raise InvalidServiceAccountError("invalid private_key_id in service account")
        kid = raw_kid.strip()
        if kid:
            if len(kid) > 128 or any(not 33 <= ord(char) <= 126 for char in kid):
                raise InvalidServiceAccountError("invalid private_key_id in service account")
            private_key_id = kid

    raw_key = data.get("private_key")
    if not isinstance(raw_key, str) or not raw_key.strip():
        raise InvalidServiceAccountError("missing private_key in service account")
    private_key = raw_key.strip() + "\n"
    _load_rsa_private_key(private_key)

    return GoogleServiceAccount(
        project_id=project_id,
        client_email=client_email,
        private_key=private_key,
        private_key_id=private_key_id,
        token_uri=token_uri,
    )


def serialize_service_account(sa: GoogleServiceAccount) -> str:
    """Serialize only the essential Service Account fields into compact JSON."""
    payload: dict[str, str] = {
        "type": "service_account",
        "project_id": sa.project_id,
        "client_email": sa.client_email,
        "private_key": sa.private_key,
        "token_uri": sa.token_uri,
    }
    if sa.private_key_id:
        payload["private_key_id"] = sa.private_key_id
    return json.dumps(payload, separators=(",", ":"))


def build_service_account_jwt(sa: GoogleServiceAccount, *, now: int | None = None) -> str:
    """Create an RS256-signed OAuth 2.0 JWT assertion for Google Cloud Vertex AI."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    issued_at = int(time.time()) if now is None else int(now)
    header: dict[str, str] = {"alg": "RS256", "typ": "JWT"}
    if sa.private_key_id:
        header["kid"] = sa.private_key_id
    claims: dict[str, Any] = {
        "iss": sa.client_email,
        "sub": sa.client_email,
        "scope": GOOGLE_CLOUD_SCOPE,
        "aud": GOOGLE_OAUTH_TOKEN_URI,
        "iat": issued_at,
        "exp": issued_at + GOOGLE_TOKEN_TTL_SECONDS,
    }
    signing_input = f"{_b64url_json(header)}.{_b64url_json(claims)}".encode("ascii")
    key = _load_rsa_private_key(sa.private_key)
    signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input.decode('ascii')}.{_b64url(signature)}"


class GoogleAccessTokenCache:
    """In-memory async cache exchanging Service Account JSON for short-lived Bearer tokens."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        timeout: float = 20.0,
        egress_proxy: str = "",
    ) -> None:
        self._clock = clock
        self._timeout = timeout
        self._egress_proxy = egress_proxy
        self._entries: dict[str, tuple[str, float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                **http_client_kwargs(
                    timeout=self._timeout,
                    base_url=GOOGLE_OAUTH_TOKEN_URI,
                    egress_proxy=self._egress_proxy,
                    trust_env=False,
                )
            )
        return self._client

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        if client is not None and not client.is_closed:
            await client.aclose()

    async def get_token(
        self,
        cache_key: str,
        sa: GoogleServiceAccount,
        *,
        force_refresh: bool = False,
    ) -> str:
        if not force_refresh:
            cached = self._valid_cached(cache_key)
            if cached is not None:
                return cached
        lock = self._locks.setdefault(cache_key, asyncio.Lock())
        async with lock:
            if not force_refresh:
                cached = self._valid_cached(cache_key)
                if cached is not None:
                    return cached
            token, ttl = await self._exchange_token(sa)
            self._evict_if_needed()
            self._entries[cache_key] = (token, self._clock() + ttl)
            return token

    def invalidate(self, cache_key: str) -> None:
        self._entries.pop(cache_key, None)
        lock = self._locks.get(cache_key)
        if lock is not None and not lock.locked():
            self._locks.pop(cache_key, None)

    def invalidate_prefix(self, prefix: str) -> None:
        for key in [k for k in self._entries if k.startswith(prefix)]:
            self._entries.pop(key, None)
        for key in [k for k in self._locks if k.startswith(prefix)]:
            if not self._locks[key].locked():
                self._locks.pop(key, None)

    def _valid_cached(self, cache_key: str) -> str | None:
        entry = self._entries.get(cache_key)
        if entry is None:
            return None
        token, expires_at = entry
        if expires_at - self._clock() > GOOGLE_REFRESH_MARGIN_SECONDS:
            return token
        return None

    def _evict_if_needed(self) -> None:
        if len(self._entries) < MAX_CACHED_TOKENS:
            return
        now = self._clock()
        expired = [k for k, (_, exp) in self._entries.items() if exp <= now]
        for key in expired:
            self.invalidate(key)
        while len(self._entries) >= MAX_CACHED_TOKENS:
            oldest = next(iter(self._entries))
            self.invalidate(oldest)

    async def _exchange_token(self, sa: GoogleServiceAccount) -> tuple[str, float]:
        try:
            assertion = build_service_account_jwt(sa)
        except InvalidServiceAccountError:
            raise ModelAccessError("byok_credential_invalid", 422) from None
        try:
            client = self._get_client()
            response = await client.post(
                GOOGLE_OAUTH_TOKEN_URI,
                data={
                    "grant_type": GOOGLE_JWT_GRANT_TYPE,
                    "assertion": assertion,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        except httpx.TransportError:
            raise LlmApiError("personal_provider_error", error_class="transient") from None
        if response.status_code in {400, 401, 403}:
            raise ModelAccessError("byok_credential_invalid", 422)
        if not response.is_success:
            raise LlmApiError("personal_provider_error", status_code=response.status_code)
        try:
            payload = response.json()
        except ValueError:
            raise ModelAccessError("byok_credential_invalid", 422) from None
        access_token = payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(access_token, str) or not access_token.strip():
            raise ModelAccessError("byok_credential_invalid", 422)
        raw_ttl = payload.get("expires_in", GOOGLE_TOKEN_TTL_SECONDS)
        try:
            ttl = float(raw_ttl)
        except (TypeError, ValueError):
            ttl = float(GOOGLE_TOKEN_TTL_SECONDS)
        ttl = max(60.0, min(ttl, 86400.0))
        return access_token.strip(), ttl


def _load_rsa_private_key(pem: str):
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    try:
        key = load_pem_private_key(pem.encode("utf-8"), password=None)
    except Exception as exc:  # noqa: BLE001
        raise InvalidServiceAccountError("invalid RSA private_key PEM") from exc
    if not isinstance(key, RSAPrivateKey):
        raise InvalidServiceAccountError("service account private_key must be RSA")
    return key


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_json(obj: dict[str, Any]) -> str:
    return _b64url(json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8"))
