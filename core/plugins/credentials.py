"""Resolve explicitly requested script credentials against current user opt-ins."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from core.plugins.mcp_pack_models import OAUTH_RESERVED_PLACEHOLDERS
from core.plugins.mcp_pack_runtime import (
    OfficialPackState,
    get_official_pack_state,
)
from core.plugins.registry import PluginPackRegistry
from core.providers.oauth import OAuthError
from core.providers.secret_egress import EgressCredential, SecretEgressContext

OAuthTokenRefresher = Callable[[str, str], Awaitable[dict[str, Any] | None]]


class PluginCredentialResolver:
    def __init__(
        self,
        resources,
        secrets,
        opt_ins,
        *,
        oauth_refresher: OAuthTokenRefresher | None = None,
        pack_root: Path | str | None = None,
        registry: PluginPackRegistry | None = None,
        preloaded_states: Sequence[OfficialPackState] | None = None,
    ) -> None:
        self._resources = resources
        self._secrets = secrets
        self._opt_ins = opt_ins
        self._oauth_refresher = oauth_refresher
        self._pack_root = pack_root
        self._registry = registry
        # Kept only as a manifest fallback when resources is absent in unit tests;
        # live DB binding enabled-state & platform secrets are always re-checked per exec.
        self._preloaded_manifests = (
            {s.manifest.pack_id: s.manifest for s in preloaded_states}
            if preloaded_states is not None
            else None
        )

    async def resolve(self, *, user_id: str, session_id: str, pack_ids) -> SecretEgressContext:
        if (
            not user_id
            or not isinstance(pack_ids, (list, tuple))
            or len(pack_ids) > 16
            or any(not isinstance(pack_id, str) or not pack_id for pack_id in pack_ids)
        ):
            raise ValueError("invalid plugin credential request")
        credentials: list[EgressCredential] = []
        variables: set[str] = set()
        for pack_id in dict.fromkeys(pack_ids):
            state = await get_official_pack_state(
                self._resources,
                pack_id,
                secret_store=self._secrets,
                root=self._pack_root,
                registry=self._registry,
                load_platform_secret=True,
            )
            opt_in = await self._opt_ins.get(user_id, pack_id)
            if state is None or not opt_in or not opt_in.enabled:
                raise ValueError("requested plugin is not enabled for this user")
            if not state.manifest.has_egress_credentials:
                raise ValueError("requested plugin does not provide protected script credentials")
            payload = (
                await self._secrets.get(opt_in.credentials_ref) if opt_in.credentials_ref else {}
            )
            if (
                state.manifest.auth_method == "oauth"
                and opt_in.credentials_ref
                and self._oauth_refresher is not None
            ):
                try:
                    refreshed = await self._oauth_refresher(pack_id, opt_in.credentials_ref)
                    if refreshed is not None:
                        payload = refreshed
                except OAuthError as exc:
                    raise ValueError(str(exc)) from exc
            if not state.ready_for(payload):
                raise ValueError("plugin credentials are not configured or plugin is disabled")
            values = state.credential_payload(payload)
            field_required = {f.key: f.required for f in state.manifest.config_fields}
            for binding in state.manifest.credential_bindings:
                if binding.env in variables:
                    raise ValueError("requested plugins have conflicting credential variables")
                value = str(values.get(binding.key) or "")
                is_required = (
                    True
                    if (
                        state.manifest.auth_method == "oauth"
                        and binding.key in OAUTH_RESERVED_PLACEHOLDERS
                    )
                    else field_required.get(binding.key, True)
                )
                if not value and not is_required:
                    continue
                if (
                    not value
                    or not value.isascii()
                    or any(ord(c) < 32 or ord(c) == 127 for c in value)
                ):
                    raise ValueError("plugin credential must be a nonempty ASCII header value")
                variables.add(binding.env)
                credentials.append(EgressCredential(pack_id, binding, value))
        return SecretEgressContext(user_id, session_id, tuple(credentials))
