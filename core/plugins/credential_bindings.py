"""Validate manifest fields against the shared protected credential contract."""

from __future__ import annotations

from typing import Any

from core.plugins.mcp_pack_models import (
    DEFAULT_AUTH_METHOD,
    OAUTH_RESERVED_PLACEHOLDERS,
    AuthMethod,
)
from core.providers.secret_egress import CredentialBinding
from core.providers.secret_egress import normalize_credential_host as normalize_host
from core.providers.secret_egress import validate_credential_binding as validate_binding


def parse_credential_bindings(
    raw: list[dict[str, Any]],
    fields,
    *,
    auth_method: AuthMethod = DEFAULT_AUTH_METHOD,
) -> tuple[CredentialBinding, ...]:
    declared = {field.key: field for field in fields}
    result: list[CredentialBinding] = []
    seen: set[str] = set()
    for item in raw:
        binding = CredentialBinding(
            key=str(item["key"]),
            env=str(item["env"]),
            hosts=tuple(normalize_host(str(host)) for host in item["hosts"]),
            headers=tuple(str(header).lower() for header in item["headers"]),
        )
        validate_binding(binding)
        is_managed_token = auth_method == "oauth" and binding.key in OAUTH_RESERVED_PLACEHOLDERS
        if not is_managed_token and (
            binding.key not in declared or not declared[binding.key].secret
        ):
            raise ValueError("credential binding must reference a secret config field")
        if binding.env in seen:
            raise ValueError("duplicate credential env")
        seen.add(binding.env)
        result.append(binding)
    return tuple(result)
