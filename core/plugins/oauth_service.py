"""OAuth 2.0 Authorization Code (+ PKCE), RFC 8628 Device Flow & distributed-safe refresh.

Implements plugin-pack OAuth in the domain layer using ``OAuthClientPort`` (R3).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from core.distributed.coordinator import DistributedCoordinator, DistributedLockError
from core.plugins.mcp_pack_models import McpSkillPackManifest, PackOAuthConfig, _parse_iso_utc
from core.plugins.mcp_pack_runtime import (
    OfficialPackState,
    get_official_pack_state,
)
from core.plugins.registry import PluginPackRegistry
from core.providers.oauth import (
    OAuthClientPort,
    OAuthError,
    OAuthScopeDiscoverySpec,
    OAuthTokenResponse,
)
from core.resources.plugin_pack_opt_ins import PluginPackOptInStore
from core.resources.repository import ResourceRepository
from core.resources.secrets import ResourceSecretStore

log = logging.getLogger(__name__)

_STATE_PREFIX = "pack_oauth_state:"
_DEVICE_PREFIX = "pack_oauth_device:"
_STATE_TTL_SECONDS = 600
_DEVICE_GC_TTL_SECONDS = 3600
_REFRESH_SKEW_SECONDS = 300
_DISTRIBUTED_LOCK_TTL_SECONDS = 45.0
_DISTRIBUTED_LOCK_WAIT_SECONDS = 25.0
_DISTRIBUTED_LOCK_POLL_SECONDS = 0.05


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


_OAUTH_TOKEN_KEYS = frozenset(
    {
        "access_token",
        "refresh_token",
        "token_type",
        "expires_at",
        "refresh_expires_at",
        "scope",
        "oauth_expired",
    }
)


def _token_payload(
    tokens: OAuthTokenResponse,
    *,
    now: datetime,
    previous: dict[str, Any] | None = None,
) -> dict[str, str]:
    prior = previous or {}
    # Preserve non-token fields (such as user-scoped client_id / client_secret).
    payload: dict[str, str] = {
        str(k): str(v)
        for k, v in prior.items()
        if v is not None and str(k) not in _OAUTH_TOKEN_KEYS
    }
    payload.update(
        {
            "access_token": tokens.access_token,
            "token_type": tokens.token_type or "Bearer",
            "oauth_expired": "false",
        }
    )
    refresh_token = tokens.refresh_token or str(prior.get("refresh_token") or "").strip()
    if refresh_token:
        payload["refresh_token"] = refresh_token
    if tokens.expires_in is not None and tokens.expires_in > 0:
        payload["expires_at"] = (now + timedelta(seconds=tokens.expires_in)).isoformat()
    if tokens.refresh_expires_in is not None and tokens.refresh_expires_in > 0:
        payload["refresh_expires_at"] = (
            now + timedelta(seconds=tokens.refresh_expires_in)
        ).isoformat()
    elif tokens.refresh_token is None and prior.get("refresh_expires_at"):
        payload["refresh_expires_at"] = str(prior["refresh_expires_at"])
    scope = tokens.scope or str(prior.get("scope") or "").strip()
    if scope:
        payload["scope"] = scope
    return payload


def _needs_refresh(payload: dict[str, Any], *, now: datetime) -> bool:
    if str(payload.get("oauth_expired") or "").strip().lower() == "true":
        return True
    access = str(payload.get("access_token") or "").strip()
    if not access:
        return True
    expires_at = _parse_iso_utc(payload.get("expires_at"))
    if expires_at is None:
        return False
    return expires_at <= now + timedelta(seconds=_REFRESH_SKEW_SECONDS)


class PluginPackOAuthService:
    """Manage user-level OAuth flows and distributed-safe refresh locks for plugin packs."""

    def __init__(
        self,
        *,
        resources: ResourceRepository,
        secret_store: ResourceSecretStore,
        opt_ins: PluginPackOptInStore,
        oauth_client: OAuthClientPort | None,
        clock: Callable[[], datetime] | None = None,
        pack_root: Path | str | None = None,
        registry: PluginPackRegistry | None = None,
        distributed: DistributedCoordinator | None = None,
    ) -> None:
        self._resources = resources
        self._secrets = secret_store
        self._opt_ins = opt_ins
        self._client = oauth_client
        self._clock = clock or (lambda: datetime.now(UTC))
        self._pack_root = pack_root
        self._registry = registry
        self._distributed = distributed
        # Refcounted per-credential local locks: entries are evicted when waiters reach 0.
        self._local_locks: dict[str, tuple[asyncio.Lock, int]] = {}

    def set_distributed(self, distributed: DistributedCoordinator | None) -> None:
        """Bind or replace the active ``DistributedCoordinator`` (called at startup)."""
        self._distributed = distributed

    async def start_authorization(
        self,
        *,
        pack_id: str,
        user_id: str,
        redirect_uri: str,
    ) -> tuple[str, str]:
        """Mint one-time CSRF state (+ PKCE) and build the provider authorize URL."""
        self._require_client()
        await self._sweep_expired_ephemeral_sessions()
        state = await self._load_oauth_pack(pack_id)
        if not state.enabled:
            raise OAuthError("config_error", "plugin pack is disabled")
        client_id, client_secret = await self._resolve_client_credentials(state, user_id=user_id)
        oauth = state.manifest.oauth
        assert oauth is not None
        if oauth.flow == "device_code":
            raise OAuthError("config_error", "plugin pack uses device authorization flow")
        effective_scopes = await self._resolve_effective_scopes(
            oauth, client_id=client_id, client_secret=client_secret
        )

        csrf_state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48) if oauth.pkce else ""
        await self._secrets.put(
            {
                "pack_id": pack_id,
                "user_id": user_id,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
                "created_at": self._clock().isoformat(),
            },
            owner_user_id=user_id,
            ref=f"{_STATE_PREFIX}{csrf_state}",
        )
        params: list[tuple[str, str]] = [
            ("response_type", "code"),
            ("client_id", client_id),
            ("redirect_uri", redirect_uri),
            ("state", csrf_state),
        ]
        if effective_scopes:
            params.append(("scope", " ".join(effective_scopes)))
        if verifier:
            params.append(("code_challenge", _pkce_challenge(verifier)))
            params.append(("code_challenge_method", "S256"))
        for key, value in oauth.extra_authorize_params:
            params.append((key, value))
        sep = "&" if "?" in oauth.authorize_url else "?"
        return f"{oauth.authorize_url}{sep}{urlencode(params)}", csrf_state

    async def complete_authorization(
        self,
        *,
        code: str,
        state: str,
        expected_user_id: str | None = None,
        verify_owner: Callable[[str], bool] | None = None,
    ) -> tuple[str, str]:
        """Validate one-time state, exchange authorization code, and persist user tokens."""
        client = self._require_client()
        state_ref = f"{_STATE_PREFIX}{state}"
        pop = getattr(self._secrets, "pop", None)
        if callable(pop):
            stored = await pop(state_ref)
        else:
            stored = await self._secrets.get(state_ref)
            await self._secrets.delete(state_ref)
        if not stored:
            raise OAuthError("exchange_failed", "invalid or expired oauth state")
        created_at = _parse_iso_utc(stored.get("created_at"))
        now = self._clock()
        if created_at is None or (now - created_at).total_seconds() > _STATE_TTL_SECONDS:
            raise OAuthError("exchange_failed", "oauth state expired")

        pack_id = str(stored.get("pack_id") or "")
        user_id = str(stored.get("user_id") or "")
        redirect_uri = str(stored.get("redirect_uri") or "")
        verifier = str(stored.get("code_verifier") or "") or None
        if not pack_id or not user_id or not redirect_uri:
            raise OAuthError("exchange_failed", "corrupted oauth state")
        if expected_user_id is not None and user_id != expected_user_id:
            raise OAuthError(
                "session_mismatch",
                "oauth state does not match authenticated user",
            )
        if verify_owner is not None and not verify_owner(user_id):
            raise OAuthError(
                "session_mismatch",
                "oauth callback browser binding mismatch",
            )

        pack_state = await self._load_oauth_pack(pack_id)
        if not pack_state.enabled:
            raise OAuthError("config_error", "plugin pack is disabled")
        existing = await self._opt_ins.get(user_id, pack_id)
        prior_payload = (
            await self._secrets.get(existing.credentials_ref)
            if existing and existing.credentials_ref
            else None
        )
        client_id, client_secret = await self._resolve_client_credentials(
            pack_state, user_id=user_id, user_payload=prior_payload
        )
        oauth = pack_state.manifest.oauth
        assert oauth is not None

        tokens = await client.exchange_code(
            token_url=oauth.token_url,
            code=code,
            client_id=client_id,
            client_secret=client_secret,
            redirect_uri=redirect_uri,
            code_verifier=verifier,
            request_format=oauth.token_request_format,
            client_auth_method=oauth.client_auth_method,
            dialect=oauth.response_dialect,
        )
        await self._persist_authorized_tokens(
            pack_id=pack_id,
            user_id=user_id,
            tokens=tokens,
            now=now,
            existing_ref=existing.credentials_ref if existing else None,
            fallback_prior=prior_payload,
        )
        return pack_id, user_id

    async def start_device_authorization(
        self,
        *,
        pack_id: str,
        user_id: str,
    ) -> dict[str, Any]:
        """Start RFC 8628 Device Authorization flow (no redirect URI required)."""
        client = self._require_client()
        await self._sweep_expired_ephemeral_sessions()
        state = await self._load_oauth_pack(pack_id)
        if not state.enabled:
            raise OAuthError("config_error", "plugin pack is disabled")
        oauth = state.manifest.oauth
        assert oauth is not None
        if oauth.flow != "device_code" or not oauth.device_authorization_url:
            raise OAuthError("config_error", f"plugin pack '{pack_id}' does not use device flow")
        client_id, client_secret = await self._resolve_client_credentials(state, user_id=user_id)
        effective_scopes = await self._resolve_effective_scopes(
            oauth, client_id=client_id, client_secret=client_secret
        )
        device = await client.start_device_authorization(
            device_authorization_url=oauth.device_authorization_url,
            client_id=client_id,
            client_secret=client_secret,
            scopes=effective_scopes,
            client_auth_method=oauth.client_auth_method,
            dialect=oauth.response_dialect,
        )
        now = self._clock()
        expires_at = now + timedelta(seconds=device.expires_in)
        session_id = secrets.token_urlsafe(24)
        await self._secrets.put(
            {
                "pack_id": pack_id,
                "user_id": user_id,
                "device_code": device.device_code,
                "expires_at": expires_at.isoformat(),
                "interval": str(device.interval),
            },
            owner_user_id=user_id,
            ref=f"{_DEVICE_PREFIX}{session_id}",
        )
        return {
            "device_session_id": session_id,
            "user_code": device.user_code,
            "verification_uri": device.verification_uri,
            "verification_uri_complete": device.verification_uri_complete,
            "expires_in": device.expires_in,
            "interval": device.interval,
        }

    async def poll_device_authorization(
        self,
        *,
        pack_id: str,
        user_id: str,
        device_session_id: str,
    ) -> dict[str, Any]:
        """Poll RFC 8628 token endpoint once; persist tokens and opt in when approved."""
        client = self._require_client()
        ref_key = f"{_DEVICE_PREFIX}{device_session_id}"
        stored = await self._secrets.get(ref_key)
        if not stored:
            raise OAuthError("exchange_failed", "device authorization session expired or invalid")
        if stored.get("pack_id") != pack_id or stored.get("user_id") != user_id:
            raise OAuthError("exchange_failed", "device authorization session does not match user")
        now = self._clock()
        expires_at = _parse_iso_utc(stored.get("expires_at"))
        if expires_at is None or expires_at <= now:
            await self._secrets.delete(ref_key)
            raise OAuthError("exchange_failed", "device authorization expired; please retry")

        pack_state = await self._load_oauth_pack(pack_id)
        if not pack_state.enabled:
            raise OAuthError("config_error", "plugin pack is disabled")
        existing = await self._opt_ins.get(user_id, pack_id)
        prior_payload = (
            await self._secrets.get(existing.credentials_ref)
            if existing and existing.credentials_ref
            else None
        )
        client_id, client_secret = await self._resolve_client_credentials(
            pack_state, user_id=user_id, user_payload=prior_payload
        )
        oauth = pack_state.manifest.oauth
        assert oauth is not None
        device_code = str(stored.get("device_code") or "").strip()
        interval = max(2, int(stored.get("interval") or 5))
        try:
            result = await client.poll_device_token(
                token_url=oauth.token_url,
                device_code=device_code,
                client_id=client_id,
                client_secret=client_secret,
                request_format=oauth.token_request_format,
                client_auth_method=oauth.client_auth_method,
                dialect=oauth.response_dialect,
            )
        except OAuthError as exc:
            if exc.reauth_required or exc.code == "exchange_failed":
                await self._secrets.delete(ref_key)
            raise
        if result.status == "pending":
            return {"status": "pending", "interval": interval}
        if result.status == "slow_down":
            next_interval = result.interval or (interval + 5)
            await self._secrets.put(
                {**{k: str(v) for k, v in stored.items()}, "interval": str(next_interval)},
                owner_user_id=user_id,
                ref=ref_key,
            )
            return {"status": "pending", "interval": next_interval}
        assert result.tokens is not None
        await self._secrets.delete(ref_key)
        await self._persist_authorized_tokens(
            pack_id=pack_id,
            user_id=user_id,
            tokens=result.tokens,
            now=now,
            existing_ref=existing.credentials_ref if existing else None,
            fallback_prior=prior_payload,
        )
        return {"status": "authorized"}

    async def _persist_authorized_tokens(
        self,
        *,
        pack_id: str,
        user_id: str,
        tokens: OAuthTokenResponse,
        now: datetime,
        existing_ref: str | None,
        fallback_prior: dict[str, Any] | None,
    ) -> str:
        """Persist fresh OAuth tokens serialized against concurrent refresh/disconnect."""
        if existing_ref:
            async with self._acquire_refresh_lock(existing_ref):
                latest_prior = await self._secrets.get(existing_ref)
                payload = _token_payload(
                    tokens,
                    now=now,
                    previous=latest_prior if latest_prior is not None else fallback_prior,
                )
                ref = await self._secrets.put(payload, owner_user_id=user_id, ref=existing_ref)
                await self._opt_ins.set_credentials_ref(user_id, pack_id, ref)
                await self._opt_ins.set_enabled(user_id, pack_id, True)
                return ref
        payload = _token_payload(tokens, now=now, previous=fallback_prior)
        ref = await self._secrets.put(payload, owner_user_id=user_id, ref=None)
        await self._opt_ins.set_credentials_ref(user_id, pack_id, ref)
        await self._opt_ins.set_enabled(user_id, pack_id, True)
        return ref

    async def disconnect(self, *, pack_id: str, user_id: str) -> str | None:
        """Remove the user's OAuth tokens and disable the pack for that user.

        For ``client_scope="user"`` packs, user-entered ``client_id`` / ``client_secret``
        are preserved so re-authorizing takes one click without re-typing app credentials.
        Serialized with the refresh lock so an in-flight refresh cannot resurrect tokens.
        """
        pack_state = await self._load_oauth_pack(pack_id)
        record = await self._opt_ins.get(user_id, pack_id)
        old_ref = record.credentials_ref if record else None
        if old_ref:
            async with self._acquire_refresh_lock(old_ref):
                if pack_state.manifest.oauth_client_scope == "user":
                    current = await self._secrets.get(old_ref) or {}
                    kept = {
                        str(k): str(v)
                        for k, v in current.items()
                        if v is not None and str(k) not in _OAUTH_TOKEN_KEYS
                    }
                    if kept:
                        await self._secrets.put(kept, owner_user_id=user_id, ref=old_ref)
                        await self._opt_ins.set_enabled(user_id, pack_id, False)
                        return old_ref
                await self._secrets.delete(old_ref)
                await self._opt_ins.set_credentials_ref(user_id, pack_id, None)
                await self._opt_ins.set_enabled(user_id, pack_id, False)
                return old_ref
        await self._opt_ins.set_credentials_ref(user_id, pack_id, None)
        await self._opt_ins.set_enabled(user_id, pack_id, False)
        return old_ref

    async def ensure_fresh_access_token(
        self,
        pack_id: str,
        credentials_ref: str,
    ) -> dict[str, Any] | None:
        """Refresh expiring OAuth tokens under a cross-instance lock (rotating-token safe)."""
        pack_state = await self._find_pack(pack_id)
        if pack_state is None or pack_state.manifest.auth_method != "oauth":
            return None
        current = await self._secrets.get(credentials_ref)
        if not current:
            return None
        if (
            not str(current.get("access_token") or "").strip()
            and not str(current.get("refresh_token") or "").strip()
            and str(current.get("oauth_expired") or "").strip().lower() != "true"
        ):
            # Never authorized yet (e.g. only client_id/client_secret saved); don't mark expired.
            return None
        now = self._clock()
        if not _needs_refresh(current, now=now):
            return current

        async with self._acquire_refresh_lock(credentials_ref):
            # Double-check after acquiring lock: a peer replica may have rotated tokens.
            latest = await self._secrets.get(credentials_ref)
            if not latest:
                return None
            now = self._clock()
            if not _needs_refresh(latest, now=now):
                return latest
            return await self._refresh_locked(pack_state, credentials_ref, latest, now=now)

    @asynccontextmanager
    async def _acquire_refresh_lock(self, credentials_ref: str) -> AsyncIterator[None]:
        """Serialize token rotation locally (refcounted, leak-free) and across replicas."""
        lock, count = self._local_locks.get(credentials_ref) or (asyncio.Lock(), 0)
        self._local_locks[credentials_ref] = (lock, count + 1)
        try:
            async with lock:
                if self._distributed is None or self._distributed.mode != "redis":
                    yield
                    return
                lock_key = f"oauth_refresh:{credentials_ref}"
                deadline = asyncio.get_running_loop().time() + _DISTRIBUTED_LOCK_WAIT_SECONDS
                while True:
                    cm = self._distributed.lock(lock_key, ttl=_DISTRIBUTED_LOCK_TTL_SECONDS)
                    try:
                        await cm.__aenter__()
                    except DistributedLockError:
                        if asyncio.get_running_loop().time() >= deadline:
                            raise OAuthError(
                                "refresh_failed",
                                "timed out waiting for concurrent OAuth refresh lock",
                                reauth_required=False,
                            ) from None
                        await asyncio.sleep(_DISTRIBUTED_LOCK_POLL_SECONDS)
                        continue
                    except Exception as exc:  # noqa: BLE001 — fail closed on lock backend failure
                        log.warning(
                            "distributed oauth lock backend failed for %s: %s",
                            credentials_ref,
                            exc,
                        )
                        raise OAuthError(
                            "network_error",
                            "OAuth refresh lock backend unavailable",
                            reauth_required=False,
                        ) from exc
                    try:
                        yield
                    finally:
                        await cm.__aexit__(None, None, None)
                    return
        finally:
            cur_lock, cur_count = self._local_locks[credentials_ref]
            if cur_count <= 1:
                self._local_locks.pop(credentials_ref, None)
            else:
                self._local_locks[credentials_ref] = (cur_lock, cur_count - 1)

    async def _sweep_expired_ephemeral_sessions(self) -> None:
        """Best-effort GC for abandoned OAuth CSRF state & device code rows."""
        sweep = getattr(self._secrets, "delete_expired_by_prefix", None)
        if sweep is None:
            return
        now = self._clock()
        try:
            await sweep(
                _STATE_PREFIX,
                older_than_iso=(now - timedelta(seconds=_STATE_TTL_SECONDS * 2)).isoformat(),
            )
            await sweep(
                _DEVICE_PREFIX,
                older_than_iso=(now - timedelta(seconds=_DEVICE_GC_TTL_SECONDS)).isoformat(),
            )
        except Exception:  # noqa: BLE001 — cleanup must never break auth start
            log.debug("ephemeral oauth state GC failed", exc_info=True)

    async def _refresh_locked(
        self,
        pack_state: OfficialPackState,
        credentials_ref: str,
        latest: dict[str, Any],
        *,
        now: datetime,
    ) -> dict[str, Any]:
        if str(latest.get("oauth_expired") or "").strip().lower() == "true":
            raise OAuthError(
                "refresh_failed",
                "OAuth authorization expired; please reconnect the plugin in Plugin Services.",
                reauth_required=True,
            )
        refresh_tok = str(latest.get("refresh_token") or "").strip()
        refresh_exp = _parse_iso_utc(latest.get("refresh_expires_at"))
        if not refresh_tok or (refresh_exp is not None and refresh_exp <= now):
            await self._mark_expired(credentials_ref, latest)
            raise OAuthError(
                "refresh_failed",
                "OAuth refresh token expired; please reconnect the plugin in Plugin Services.",
                reauth_required=True,
            )
        client = self._require_client()
        client_id, client_secret = await self._resolve_client_credentials(
            pack_state, user_payload=latest
        )
        oauth = pack_state.manifest.oauth
        assert oauth is not None
        try:
            tokens = await client.refresh_token(
                token_url=oauth.token_url,
                refresh_token=refresh_tok,
                client_id=client_id,
                client_secret=client_secret,
                request_format=oauth.token_request_format,
                client_auth_method=oauth.client_auth_method,
                dialect=oauth.response_dialect,
            )
        except OAuthError as exc:
            if exc.reauth_required:
                await self._mark_expired(
                    credentials_ref, latest, expected_refresh_token=refresh_tok
                )
            raise
        # Guard against concurrent disconnect or re-authorization (e.g. if a lock expired).
        current_after = await self._secrets.get(credentials_ref)
        if not current_after:
            raise OAuthError(
                "refresh_failed",
                "OAuth authorization was disconnected during refresh",
                reauth_required=True,
            )
        current_refresh = str(current_after.get("refresh_token") or "").strip()
        if not current_refresh:
            raise OAuthError(
                "refresh_failed",
                "OAuth authorization was disconnected during refresh",
                reauth_required=True,
            )
        if current_refresh != refresh_tok:
            return current_after
        updated = _token_payload(tokens, now=now, previous=current_after)
        await self._secrets.put(updated, ref=credentials_ref)
        log.info("refreshed oauth token for plugin pack %s", pack_state.manifest.pack_id)
        return updated

    async def _mark_expired(
        self,
        credentials_ref: str,
        latest: dict[str, Any],
        *,
        expected_refresh_token: str | None = None,
    ) -> None:
        current = await self._secrets.get(credentials_ref)
        if not current:
            return
        if expected_refresh_token is not None:
            cur_refresh = str(current.get("refresh_token") or "").strip()
            if not cur_refresh or cur_refresh != expected_refresh_token:
                return
        marked = {
            **{k: str(v) for k, v in current.items() if v is not None},
            "access_token": "",
            "oauth_expired": "true",
        }
        await self._secrets.put(marked, ref=credentials_ref)

    def _require_client(self) -> OAuthClientPort:
        if self._client is None:
            raise OAuthError("config_error", "OAuth client is not configured")
        return self._client

    async def _resolve_effective_scopes(
        self,
        oauth: PackOAuthConfig,
        *,
        client_id: str,
        client_secret: str,
    ) -> tuple[str, ...]:
        """Resolve effective OAuth scopes using declarative app scope discovery when configured."""
        discovery = oauth.scope_discovery
        optional_scopes = oauth.optional_scopes
        if discovery is None or (not discovery.include_all and not optional_scopes):
            return oauth.scopes
        client = self._client
        if client is None or not hasattr(client, "discover_granted_scopes"):
            return oauth.scopes
        creds = {"client_id": client_id, "client_secret": client_secret}
        token_payload = {wire: creds[src] for wire, src in discovery.request_fields}
        spec = OAuthScopeDiscoverySpec(
            token_url=discovery.token_url,
            token_payload=token_payload,
            token_field=discovery.token_field,
            scopes_url=discovery.scopes_url,
            scope_type=discovery.scope_type,
            items_field=discovery.items_field,
            name_field=discovery.name_field,
            status_field=discovery.status_field,
            granted_status=discovery.granted_status,
            type_field=discovery.type_field,
        )
        try:
            granted = await client.discover_granted_scopes(spec, dialect=oauth.response_dialect)
        except OAuthError as exc:
            log.warning("oauth scope discovery fell back to default scopes: %s", exc)
            return oauth.scopes
        if not granted:
            return oauth.scopes
        selected: list[str] = []
        if discovery.include_all:
            if "offline_access" in oauth.scopes:
                selected.append("offline_access")
            for scope in sorted(granted):
                if scope not in selected:
                    selected.append(scope)
        else:
            for scope in oauth.scopes:
                if (scope == "offline_access" or scope in granted) and scope not in selected:
                    selected.append(scope)
            for scope in optional_scopes:
                if scope in granted and scope not in selected:
                    selected.append(scope)
        non_meta = [s for s in selected if s != "offline_access"]
        return tuple(selected) if non_meta else oauth.scopes

    async def _find_pack(self, pack_id: str) -> OfficialPackState | None:
        return await get_official_pack_state(
            self._resources,
            pack_id,
            secret_store=self._secrets,
            root=self._pack_root,
            registry=self._registry,
        )

    async def _load_oauth_pack(self, pack_id: str) -> OfficialPackState:
        state = await self._find_pack(pack_id)
        if state is None:
            raise OAuthError("config_error", f"plugin pack '{pack_id}' not found")
        if state.manifest.auth_method != "oauth" or state.manifest.oauth is None:
            raise OAuthError("config_error", f"plugin pack '{pack_id}' does not use OAuth")
        return state

    async def _resolve_client_credentials(
        self,
        state: OfficialPackState,
        *,
        user_id: str | None = None,
        user_payload: dict[str, Any] | None = None,
    ) -> tuple[str, str]:
        manifest: McpSkillPackManifest = state.manifest
        if manifest.oauth_client_scope == "user":
            payload = user_payload
            if payload is None and user_id:
                record = await self._opt_ins.get(user_id, manifest.pack_id)
                if record and record.credentials_ref:
                    payload = await self._secrets.get(record.credentials_ref)
            source = payload or {}
            client_id = str(source.get("client_id") or "").strip()
            client_secret = str(source.get("client_secret") or "").strip()
            if not client_id or not client_secret:
                raise OAuthError(
                    "config_error",
                    "please enter your OAuth app credentials before authorizing",
                )
            return client_id, client_secret
        if manifest.platform_needs_config(state.credentials):
            raise OAuthError(
                "config_error",
                "platform administrator has not configured OAuth client credentials yet",
            )
        client_id = str(state.credentials.get("client_id") or "").strip()
        client_secret = str(state.credentials.get("client_secret") or "").strip()
        if not client_id or not client_secret:
            raise OAuthError(
                "config_error",
                "platform administrator has not configured OAuth client credentials yet",
            )
        return client_id, client_secret
