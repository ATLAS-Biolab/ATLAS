"""Generic RFC 6749/7636/8628 ``OAuthClientPort`` adapter built on ``httpx`` (R3).

Zero vendor-specific codes or field names live here: any wrapped JSON envelope or
provider-specific re-auth error codes are supplied declaratively via
``OAuthResponseDialect`` and ``OAuthScopeDiscoverySpec`` from ``plugin.json``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx
from core.providers.oauth import (
    OAuthClientAuthMethod,
    OAuthDeviceAuthResponse,
    OAuthDevicePollResult,
    OAuthError,
    OAuthErrorCode,
    OAuthRequestFormat,
    OAuthResponseDialect,
    OAuthScopeDiscoverySpec,
    OAuthTokenResponse,
)

log = logging.getLogger(__name__)

# Standard RFC 6749 / RFC 8628 permanent grant/refresh error strings.
_STANDARD_REAUTH_ERRORS = frozenset(
    {
        "invalid_grant",
        "unauthorized_client",
        "access_denied",
        "invalid_token",
        "expired_token",
    }
)


def _int_or_none(raw: Any) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _unwrap_envelope(
    body: dict[str, Any],
    *,
    error_code: OAuthErrorCode,
    dialect: OAuthResponseDialect | None,
) -> dict[str, Any]:
    """Validate declarative response envelope (if configured) and return inner payload."""
    envelope = dialect.envelope if dialect is not None else None
    reauth_codes = (
        {str(code).strip().lower() for code in dialect.reauth_error_codes}
        if dialect is not None
        else set()
    )
    if envelope is not None and envelope.code_field and envelope.code_field in body:
        raw_code = body.get(envelope.code_field)
        code_mismatch = (type(raw_code) is bool) != (
            type(envelope.ok_code) is bool
        ) or raw_code != envelope.ok_code
        if code_mismatch:
            msg_field = envelope.message_field
            msg = str(
                (body.get(msg_field) if msg_field else None)
                or body.get("error_description")
                or body.get("error")
                or f"error code {raw_code}"
            )
            err_key = str(body.get("error") or "").strip().lower()
            raw_code_key = str(raw_code).strip().lower()
            reauth = raw_code_key in reauth_codes or err_key in _STANDARD_REAUTH_ERRORS
            raise OAuthError(
                error_code,
                f"OAuth provider rejected request: {msg}",
                reauth_required=reauth,
            )
    if body.get("error"):
        err_key = str(body.get("error") or "").strip().lower()
        desc = str(body.get("error_description") or err_key)
        reauth = err_key in _STANDARD_REAUTH_ERRORS or err_key in reauth_codes
        raise OAuthError(
            error_code,
            f"OAuth provider rejected request: {desc}",
            reauth_required=reauth,
        )
    if envelope is not None and envelope.data_field:
        inner = body.get(envelope.data_field)
        if isinstance(inner, dict):
            return inner
    return body


def _parse_token_response(
    body: Any,
    *,
    error_code: OAuthErrorCode,
    token_field: str = "access_token",
    expires_in_field: str | None = "expires_in",
    dialect: OAuthResponseDialect | None = None,
) -> OAuthTokenResponse:
    if not isinstance(body, dict):
        raise OAuthError("invalid_response", "OAuth token endpoint returned non-object JSON")
    data = _unwrap_envelope(body, error_code=error_code, dialect=dialect)
    raw_token = data.get(token_field) if token_field in data else body.get(token_field)
    access_token = str(raw_token or "").strip()
    if not access_token:
        raise OAuthError("invalid_response", f"OAuth token response missing {token_field}")
    refresh_token = str(data.get("refresh_token") or "").strip() or None
    token_type = str(data.get("token_type") or "Bearer").strip() or "Bearer"
    scope = str(data.get("scope") or "").strip() or None
    raw_expires = None
    if expires_in_field:
        raw_expires = (
            data.get(expires_in_field) if expires_in_field in data else body.get(expires_in_field)
        )
    return OAuthTokenResponse(
        access_token=access_token,
        token_type=token_type,
        expires_in=_int_or_none(raw_expires),
        refresh_token=refresh_token,
        refresh_expires_in=_int_or_none(
            data.get("refresh_expires_in") or data.get("refresh_token_expires_in")
        ),
        scope=scope,
    )


class OAuthHttpClient:
    """Async ``httpx`` implementation of ``OAuthClientPort``."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 12.0,
        total_timeout_seconds: float | None = None,
    ) -> None:
        self._timeout = httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds))
        self._total_timeout = (
            total_timeout_seconds
            if total_timeout_seconds is not None
            else max(timeout_seconds + 8.0, 20.0)
        )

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
    ) -> OAuthTokenResponse:
        params: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        }
        if code_verifier:
            params["code_verifier"] = code_verifier
        return await self._post(
            token_url=token_url,
            params=params,
            client_id=client_id,
            client_secret=client_secret,
            request_format=request_format,
            client_auth_method=client_auth_method,
            error_code="exchange_failed",
            dialect=dialect,
        )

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
    ) -> OAuthTokenResponse:
        params: dict[str, str] = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
        return await self._post(
            token_url=token_url,
            params=params,
            client_id=client_id,
            client_secret=client_secret,
            request_format=request_format,
            client_auth_method=client_auth_method,
            error_code="refresh_failed",
            dialect=dialect,
        )

    async def start_device_authorization(
        self,
        *,
        device_authorization_url: str,
        client_id: str,
        client_secret: str,
        scopes: tuple[str, ...] = (),
        client_auth_method: OAuthClientAuthMethod = "body",
        dialect: OAuthResponseDialect | None = None,
    ) -> OAuthDeviceAuthResponse:
        payload: dict[str, str] = {}
        if scopes:
            payload["scope"] = " ".join(scopes)
        auth: tuple[str, str] | None = None
        if client_auth_method == "basic":
            auth = (client_id, client_secret)
        else:
            payload["client_id"] = client_id
            payload["client_secret"] = client_secret
        status_code, body = await self._raw_post(
            url=device_authorization_url,
            payload=payload,
            auth=auth,
            request_format="form",
            error_code="exchange_failed",
        )
        if not isinstance(body, dict):
            raise OAuthError("invalid_response", "OAuth device endpoint returned non-object JSON")
        data = _unwrap_envelope(body, error_code="exchange_failed", dialect=dialect)
        if status_code >= 400:
            raise OAuthError(
                "exchange_failed",
                f"OAuth device start failed: HTTP {status_code}",
            )
        device_code = str(data.get("device_code") or "").strip()
        user_code = str(data.get("user_code") or "").strip()
        verification_uri = str(data.get("verification_uri") or "").strip()
        verification_uri_complete = (
            str(data.get("verification_uri_complete") or "").strip() or verification_uri
        )
        if not device_code or not verification_uri_complete:
            raise OAuthError(
                "invalid_response", "OAuth device response missing device_code or verification_uri"
            )
        return OAuthDeviceAuthResponse(
            device_code=device_code,
            user_code=user_code,
            verification_uri=verification_uri or verification_uri_complete,
            verification_uri_complete=verification_uri_complete,
            expires_in=_int_or_none(data.get("expires_in")) or 300,
            interval=_int_or_none(data.get("interval")) or 5,
        )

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
    ) -> OAuthDevicePollResult:
        payload: dict[str, str] = {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": device_code,
        }
        auth: tuple[str, str] | None = None
        if client_auth_method == "basic":
            auth = (client_id, client_secret)
        else:
            payload["client_id"] = client_id
            payload["client_secret"] = client_secret
        status_code, body = await self._raw_post(
            url=token_url,
            payload=payload,
            auth=auth,
            request_format=request_format,
            error_code="exchange_failed",
        )
        if isinstance(body, dict):
            envelope = dialect.envelope if dialect is not None else None
            inner = (
                body.get(envelope.data_field)
                if envelope is not None and envelope.data_field
                else None
            )
            sources = [s for s in (body, inner) if isinstance(s, dict)]
            for src in sources:
                err_key = str(src.get("error") or "").strip().lower()
                if err_key == "authorization_pending":
                    return OAuthDevicePollResult(status="pending")
                if err_key == "slow_down":
                    return OAuthDevicePollResult(
                        status="slow_down",
                        interval=_int_or_none(src.get("interval")),
                    )
        if status_code >= 400:
            _parse_token_response(body, error_code="exchange_failed", dialect=dialect)
            raise OAuthError(
                "exchange_failed",
                f"OAuth provider returned HTTP {status_code}",
                reauth_required=status_code in {400, 401},
            )
        tokens = _parse_token_response(body, error_code="exchange_failed", dialect=dialect)
        return OAuthDevicePollResult(status="authorized", tokens=tokens)

    async def discover_granted_scopes(
        self,
        spec: OAuthScopeDiscoverySpec,
        *,
        dialect: OAuthResponseDialect | None = None,
    ) -> frozenset[str]:
        app_token = await self._send_post(
            token_url=spec.token_url,
            payload=dict(spec.token_payload),
            auth=None,
            request_format="json",
            error_code="exchange_failed",
            token_field=spec.token_field,
            expires_in_field=None,
            dialect=dialect,
        )
        headers = {
            "Authorization": f"Bearer {app_token.access_token}",
            "Accept": "application/json",
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await asyncio.wait_for(
                    client.get(spec.scopes_url, headers=headers),
                    timeout=self._total_timeout,
                )
        except (httpx.HTTPError, TimeoutError) as exc:
            log.warning("oauth scope discovery failed: %s", type(exc).__name__)
            raise OAuthError(
                "network_error",
                f"OAuth scope discovery unreachable ({type(exc).__name__})",
                reauth_required=False,
            ) from exc
        if resp.status_code >= 400:
            raise OAuthError(
                "exchange_failed",
                f"OAuth scope discovery returned HTTP {resp.status_code}",
            )
        try:
            body = resp.json()
        except ValueError as exc:
            raise OAuthError("invalid_response", "OAuth scope discovery returned non-JSON") from exc
        if not isinstance(body, dict):
            return frozenset()
        data = _unwrap_envelope(body, error_code="exchange_failed", dialect=dialect)
        raw_scopes = data.get(spec.items_field) if isinstance(data, dict) else None
        if not isinstance(raw_scopes, list):
            return frozenset()
        granted: set[str] = set()
        for item in raw_scopes:
            if not isinstance(item, dict):
                continue
            if spec.status_field and spec.granted_status is not None:
                status = item.get(spec.status_field)
                if (
                    status is None
                    or (type(status) is bool) != (type(spec.granted_status) is bool)
                    or status != spec.granted_status
                ):
                    continue
            if spec.scope_type:
                actual_type = str(item.get(spec.type_field) or "").strip().lower()
                if actual_type != spec.scope_type.lower():
                    continue
            name = str(item.get(spec.name_field) or item.get("scope") or "").strip()
            if name:
                granted.add(name)
        return frozenset(granted)

    async def _raw_post(
        self,
        *,
        url: str,
        payload: dict[str, str],
        auth: tuple[str, str] | None,
        request_format: OAuthRequestFormat,
        error_code: OAuthErrorCode,
    ) -> tuple[int, Any]:
        headers = {"Accept": "application/json"}
        kwargs: dict[str, Any] = {"headers": headers, "auth": auth}
        if request_format == "json":
            kwargs["json"] = payload
        else:
            kwargs["data"] = payload
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await asyncio.wait_for(
                    client.post(url, **kwargs),
                    timeout=self._total_timeout,
                )
        except (httpx.HTTPError, TimeoutError) as exc:
            log.warning("oauth token request failed (%s): %s", error_code, type(exc).__name__)
            raise OAuthError(
                "network_error",
                f"OAuth provider unreachable ({type(exc).__name__})",
                reauth_required=False,
            ) from exc
        try:
            body = resp.json()
        except ValueError as exc:
            if resp.status_code >= 500:
                raise OAuthError(
                    "network_error",
                    f"OAuth provider returned HTTP {resp.status_code}",
                    reauth_required=False,
                ) from exc
            raise OAuthError(
                "invalid_response",
                f"OAuth provider returned non-JSON HTTP {resp.status_code}",
                reauth_required=resp.status_code in {400, 401},
            ) from exc
        if resp.status_code >= 500:
            raise OAuthError(
                "network_error",
                f"OAuth provider returned HTTP {resp.status_code}",
                reauth_required=False,
            )
        return resp.status_code, body

    async def _post(
        self,
        *,
        token_url: str,
        params: dict[str, str],
        client_id: str,
        client_secret: str,
        request_format: OAuthRequestFormat,
        client_auth_method: OAuthClientAuthMethod,
        error_code: OAuthErrorCode,
        dialect: OAuthResponseDialect | None = None,
    ) -> OAuthTokenResponse:
        payload = dict(params)
        auth: tuple[str, str] | None = None
        if client_auth_method == "basic":
            auth = (client_id, client_secret)
        else:
            payload["client_id"] = client_id
            payload["client_secret"] = client_secret
        return await self._send_post(
            token_url=token_url,
            payload=payload,
            auth=auth,
            request_format=request_format,
            error_code=error_code,
            dialect=dialect,
        )

    async def _send_post(
        self,
        *,
        token_url: str,
        payload: dict[str, str],
        auth: tuple[str, str] | None,
        request_format: OAuthRequestFormat,
        error_code: OAuthErrorCode,
        token_field: str = "access_token",
        expires_in_field: str | None = "expires_in",
        dialect: OAuthResponseDialect | None = None,
    ) -> OAuthTokenResponse:
        status_code, body = await self._raw_post(
            url=token_url,
            payload=payload,
            auth=auth,
            request_format=request_format,
            error_code=error_code,
        )
        if status_code >= 400:
            _parse_token_response(
                body,
                error_code=error_code,
                token_field=token_field,
                expires_in_field=expires_in_field,
                dialect=dialect,
            )
            raise OAuthError(
                error_code,
                f"OAuth provider returned HTTP {status_code}",
                reauth_required=status_code in {400, 401},
            )
        return _parse_token_response(
            body,
            error_code=error_code,
            token_field=token_field,
            expires_in_field=expires_in_field,
            dialect=dialect,
        )
