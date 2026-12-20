"""Composable plugin pack manifests (schema_version=2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from core.providers.oauth import (
    OAuthClientAuthMethod,
    OAuthFlow,
    OAuthRequestFormat,
    OAuthResponseDialect,
    OAuthResponseEnvelope,
)
from core.providers.plugin_packs import (
    allow_pack_skill_from_root,
    default_plugin_seed_root,
    get_pack_ownership_index,
    resolved_extra_roots,
)
from core.providers.secret_egress import CredentialBinding

AUTH_SCOPES = ("platform", "user")
AUTH_METHODS = ("none", "api_key", "oauth")
AuthScope = Literal["platform", "user"]
AuthMethod = Literal["none", "api_key", "oauth"]
OAuthClientScope = Literal["platform", "user"]
OAuthStatus = Literal["none", "unconfigured", "unauthorized", "authorized", "expired"]
DEFAULT_AUTH_SCOPE: AuthScope = "user"
DEFAULT_AUTH_METHOD: AuthMethod = "api_key"
OAUTH_RESERVED_PLACEHOLDERS = frozenset({"access_token"})


def _parse_iso_utc(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@dataclass(frozen=True)
class PluginLoadDiagnostic:
    path: Path
    error: str


@dataclass(frozen=True)
class PackOAuthScopeDiscovery:
    """Declarative app-level scope discovery config for resolving user OAuth scopes."""

    token_url: str
    request_fields: tuple[tuple[str, str], ...]
    token_field: str
    scopes_url: str
    scope_type: str | None = None
    include_all: bool = False
    items_field: str = "scopes"
    name_field: str = "scope_name"
    status_field: str | None = None
    granted_status: int | str | bool | None = None
    type_field: str = "scope_type"


@dataclass(frozen=True)
class PackOAuthConfig:
    """OAuth 2.0 Authorization Code or Device Flow metadata declared in ``plugin.json.oauth``."""

    token_url: str
    authorize_url: str = ""
    flow: OAuthFlow = "authorization_code"
    device_authorization_url: str | None = None
    scopes: tuple[str, ...] = ()
    optional_scopes: tuple[str, ...] = ()
    scope_discovery: PackOAuthScopeDiscovery | None = None
    response_envelope: OAuthResponseEnvelope | None = None
    reauth_error_codes: tuple[int | str, ...] = ()
    token_request_format: OAuthRequestFormat = "form"
    pkce: bool = True
    client_auth_method: OAuthClientAuthMethod = "body"
    client_scope: OAuthClientScope = "platform"
    extra_authorize_params: tuple[tuple[str, str], ...] = ()

    @property
    def response_dialect(self) -> OAuthResponseDialect | None:
        if self.response_envelope is None and not self.reauth_error_codes:
            return None
        return OAuthResponseDialect(
            envelope=self.response_envelope,
            reauth_error_codes=self.reauth_error_codes,
        )


@dataclass(frozen=True)
class PackConfigField:
    key: str
    label: str
    label_zh: str = ""
    secret: bool = True
    required: bool = True
    hint: str = ""
    hint_zh: str = ""
    placeholder: str = ""
    setup_url: str = ""

    def display_hint(self, locale: str | None = None) -> str:
        if (locale or "").lower().startswith("zh") and self.hint_zh:
            return self.hint_zh
        return self.hint


@dataclass(frozen=True)
class McpSkillPackManifest:
    """Composable plugin pack manifest (schema_version=2, orthogonal capabilities)."""

    pack_id: str
    name: str
    version: str
    description: str
    path: Path
    mcp_config: dict[str, Any]
    config_fields: tuple[PackConfigField, ...] = ()
    name_zh: str = ""
    description_zh: str = ""
    icon_relpath: str | None = None
    icon_dark_relpath: str | None = None
    examples_zh: tuple[str, ...] = ()
    examples_en: tuple[str, ...] = ()
    skill_ids: tuple[str, ...] = ()
    retired_skill_ids: tuple[str, ...] = ()
    skills_relpath: str | None = None
    auth_scope: AuthScope = DEFAULT_AUTH_SCOPE
    auth_method: AuthMethod = DEFAULT_AUTH_METHOD
    oauth: PackOAuthConfig | None = None
    credential_bindings: tuple[CredentialBinding, ...] = ()
    digest: str = ""

    @property
    def has_mcp(self) -> bool:
        return bool(self.mcp_config)

    @property
    def has_skills(self) -> bool:
        return bool(self.skills_relpath or self.skill_ids)

    @property
    def has_egress_credentials(self) -> bool:
        return bool(self.credential_bindings)

    @property
    def capabilities(self) -> tuple[str, ...]:
        caps: list[str] = []
        if self.has_mcp:
            caps.append("mcp")
        if self.has_skills:
            caps.append("skills")
        if self.has_egress_credentials:
            caps.append("egress_credentials")
        return tuple(caps)

    @property
    def credential_hosts(self) -> tuple[str, ...]:
        hosts: set[str] = set()
        for binding in self.credential_bindings:
            for host in binding.hosts:
                hosts.add(host.lower())
        return tuple(sorted(hosts))

    @property
    def mcp_hosts(self) -> tuple[str, ...]:
        if not self.mcp_config:
            return ()
        hosts: set[str] = set()
        for item in self.mcp_config.get("allowed_url_hosts") or ():
            text = str(item or "").strip().lower()
            if text:
                hosts.add(text)
        raw_url = str(self.mcp_config.get("url") or "").strip()
        if raw_url and "${" not in raw_url:
            host = (urlparse(raw_url).hostname or "").strip().lower()
            if host:
                hosts.add(host)
        return tuple(sorted(hosts))

    @property
    def has_unconstrained_mcp_url(self) -> bool:
        if not self.mcp_config:
            return False
        raw_url = str(self.mcp_config.get("url") or "").strip()
        return "${" in raw_url and not (self.mcp_config.get("allowed_url_hosts") or ())

    @property
    def oauth_hosts(self) -> tuple[str, ...]:
        if self.oauth is None:
            return ()
        urls: list[str] = [
            self.oauth.authorize_url,
            self.oauth.token_url,
            self.oauth.device_authorization_url,
        ]
        if self.oauth.scope_discovery is not None:
            urls.extend(
                [self.oauth.scope_discovery.token_url, self.oauth.scope_discovery.scopes_url]
            )
        hosts: set[str] = set()
        for raw in urls:
            text = str(raw or "").strip()
            if not text:
                continue
            host = (urlparse(text).hostname or "").strip().lower()
            if host:
                hosts.add(host)
        return tuple(sorted(hosts))

    def display_name(self, locale: str | None = None) -> str:
        if (locale or "").lower().startswith("zh") and self.name_zh:
            return self.name_zh
        return self.name

    def display_description(self, locale: str | None = None) -> str:
        if (locale or "").lower().startswith("zh") and self.description_zh:
            return self.description_zh
        return self.description

    @property
    def oauth_client_scope(self) -> OAuthClientScope | None:
        if self.auth_method != "oauth" or self.oauth is None:
            return None
        return self.oauth.client_scope

    @property
    def oauth_flow(self) -> OAuthFlow | None:
        if self.auth_method != "oauth" or self.oauth is None:
            return None
        return self.oauth.flow

    def _missing_required_fields(self, payload: dict[str, Any] | None) -> bool:
        values = payload or {}
        for field in self.config_fields:
            if not field.required:
                continue
            if not str(values.get(field.key) or "").strip():
                return True
        return False

    def platform_needs_config(self, platform_payload: dict[str, Any] | None) -> bool:
        """Whether platform-level credentials (or platform OAuth client) are missing."""
        if self.auth_method == "none":
            return False
        if self.auth_scope == "platform":
            return self._missing_required_fields(platform_payload)
        if self.auth_method == "oauth" and self.oauth_client_scope == "platform":
            return self._missing_required_fields(platform_payload)
        return False

    def user_client_needs_config(self, user_payload: dict[str, Any] | None) -> bool:
        """Whether a user-scoped OAuth pack is still missing the user's client_id/client_secret."""
        if self.auth_method != "oauth" or self.oauth_client_scope != "user":
            return False
        return self._missing_required_fields(user_payload)

    def user_oauth_status(
        self,
        platform_payload: dict[str, Any] | None,
        user_payload: dict[str, Any] | None,
        *,
        now: datetime | None = None,
    ) -> OAuthStatus:
        """OAuth lifecycle state for the current viewer."""
        if self.auth_method != "oauth":
            return "none"
        if self.oauth_client_scope == "user":
            if self.user_client_needs_config(user_payload):
                return "unconfigured"
            return _token_oauth_status(user_payload, now=now)
        if self.platform_needs_config(platform_payload):
            return "unconfigured"
        return _token_oauth_status(user_payload, now=now)

    def needs_config(
        self,
        payload: dict[str, Any] | None,
        *,
        platform_payload: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> bool:
        if self.auth_method == "none":
            return False
        if self.auth_method == "oauth":
            if self.oauth_client_scope == "user":
                return self.user_oauth_status(platform_payload, payload, now=now) != "authorized"
            if platform_payload is not None:
                return self.user_oauth_status(platform_payload, payload, now=now) != "authorized"
            return _token_oauth_status(payload, now=now) != "authorized"
        return self._missing_required_fields(payload)

    def icon_path(self, *, dark: bool = False) -> Path | None:
        rel = self.icon_dark_relpath if dark and self.icon_dark_relpath else self.icon_relpath
        if not rel:
            return None
        candidate = (self.path / rel).resolve()
        if not candidate.is_file() or not candidate.is_relative_to(self.path.resolve()):
            return None
        return candidate

    def skills_dir(self) -> Path | None:
        rel = self.skills_relpath or ("skills" if self.skill_ids else None)
        if not rel:
            return None
        candidate = (self.path / rel).resolve()
        if not candidate.is_dir() or not candidate.is_relative_to(self.path.resolve()):
            return None
        return candidate


def _token_oauth_status(
    user_payload: dict[str, Any] | None, *, now: datetime | None = None
) -> OAuthStatus:
    values = user_payload or {}
    if str(values.get("oauth_expired") or "").strip().lower() == "true":
        return "expired"
    access = str(values.get("access_token") or "").strip()
    refresh = str(values.get("refresh_token") or "").strip()
    if not access and not refresh:
        return "unauthorized"
    current = now or datetime.now(UTC)
    access_exp = _parse_iso_utc(values.get("expires_at"))
    refresh_exp = _parse_iso_utc(values.get("refresh_expires_at"))
    access_valid = bool(access) and (access_exp is None or access_exp > current)
    refresh_valid = bool(refresh) and (refresh_exp is None or refresh_exp > current)
    if access_valid or refresh_valid:
        return "authorized"
    return "expired"


def official_connectors_root() -> Path:
    return default_plugin_seed_root()


def is_plugin_pack_skill_path(path: Path, *, storage_root: Path | str | None = None) -> bool:
    """True when ``path`` lives under the CAS plugins store or seed connectors directory."""
    resolved = path.resolve()
    if storage_root is not None:
        cas_plugins = (Path(storage_root).expanduser().resolve() / "plugins").resolve()
        try:
            resolved.relative_to(cas_plugins)
            return True
        except ValueError:
            pass
    try:
        resolved.relative_to(official_connectors_root().resolve())
        return True
    except ValueError:
        pass
    parts = resolved.parts
    for idx in range(len(parts) - 3):
        if (
            parts[idx] == "plugins"
            and parts[idx + 3] == "skills"
            and len(parts[idx + 2]) >= 20
            and all(ch in "0123456789abcdef" for ch in parts[idx + 2])
        ):
            return True
    return False


def official_pack_skill_index(
    root: Path | str | None = None,
) -> tuple[frozenset[str], frozenset[str]]:
    """``(claimed_ids, retired_ids)`` from the active pack ownership index."""
    index = get_pack_ownership_index(root)
    return index.claimed_skill_ids, index.retired_skill_ids


def official_pack_skill_ids(root: Path | str | None = None) -> frozenset[str]:
    return get_pack_ownership_index(root).claimed_skill_ids


def official_retired_pack_skill_ids(root: Path | str | None = None) -> frozenset[str]:
    return get_pack_ownership_index(root).retired_skill_ids


__all__ = [
    "AUTH_METHODS",
    "AUTH_SCOPES",
    "DEFAULT_AUTH_METHOD",
    "DEFAULT_AUTH_SCOPE",
    "OAUTH_RESERVED_PLACEHOLDERS",
    "AuthMethod",
    "AuthScope",
    "McpSkillPackManifest",
    "OAuthClientScope",
    "OAuthStatus",
    "PackConfigField",
    "PackOAuthConfig",
    "PackOAuthScopeDiscovery",
    "PluginLoadDiagnostic",
    "allow_pack_skill_from_root",
    "is_plugin_pack_skill_path",
    "official_connectors_root",
    "official_pack_skill_ids",
    "official_pack_skill_index",
    "official_retired_pack_skill_ids",
    "resolved_extra_roots",
]
