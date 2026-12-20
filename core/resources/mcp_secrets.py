"""Async helper: credentials-store lookup for one MCP binding."""

from __future__ import annotations

from core.resources.mcp_spec import SecretLookup, compose_secret_lookup
from core.resources.models import ResourceBinding, ResourceScopeType
from core.resources.secrets import ResourceSecretStore


async def lookup_for_binding(
    binding: ResourceBinding,
    *,
    secret_store: ResourceSecretStore | None,
    env_lookup: SecretLookup | None,
    credentials_ref: str | None = None,
) -> SecretLookup:
    """Resolve secrets for an MCP binding.

    Only admin-managed ``PUBLIC`` non-pack bindings may fall back to process
    environment variables. User-scoped bindings and official packs must never
    read ``os.environ`` (prevents cross-tenant/host secret exfiltration).

    ``credentials_ref`` overrides the binding's platform vault (per-user tokens).
    """
    payload = None
    ref = credentials_ref or binding.credentials_ref
    if secret_store is not None and ref:
        payload = await secret_store.get(ref)
    allow_env = (not binding.pack_ref) and binding.scope.type == ResourceScopeType.PUBLIC
    return compose_secret_lookup(
        payload,
        env_lookup=env_lookup,
        allow_env=allow_env,
    )
