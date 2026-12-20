"""Load composable plugin packs (schema_version=2)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import jsonschema

from core.paths import project_root
from core.plugins.credential_bindings import parse_credential_bindings
from core.plugins.mcp_pack_models import (
    AUTH_METHODS,
    AUTH_SCOPES,
    DEFAULT_AUTH_METHOD,
    DEFAULT_AUTH_SCOPE,
    OAUTH_RESERVED_PLACEHOLDERS,
    AuthMethod,
    AuthScope,
    McpSkillPackManifest,
    PackConfigField,
    PackOAuthConfig,
    PackOAuthScopeDiscovery,
    PluginLoadDiagnostic,
    official_connectors_root,
)
from core.providers.oauth import OAuthResponseEnvelope
from core.resources.mcp_spec import placeholder_names

ICON_MAX_BYTES = 256 * 1024
_ICON_SUFFIXES = {".svg", ".png", ".webp", ".jpg", ".jpeg"}
_TRANSPORT = {
    "http": "http",
    "streamablehttp": "http",
    "sse": "sse",
    "stdio": "stdio",
}

PackLoadResult = tuple[list[McpSkillPackManifest], list[PluginLoadDiagnostic]]


@lru_cache(maxsize=2)
def _schema(name: str) -> dict[str, Any]:
    path = project_root() / "contracts" / "plugins" / name
    return json.loads(path.read_text(encoding="utf-8"))


def load_official_mcp_packs(root: Path | str | None = None) -> PackLoadResult:
    base = Path(root) if root is not None else official_connectors_root()
    manifests: list[McpSkillPackManifest] = []
    diagnostics: list[PluginLoadDiagnostic] = []
    if not base.is_dir():
        return manifests, diagnostics
    for plugin_json in sorted(base.glob("*/plugin.json")):
        try:
            manifests.append(load_mcp_skill_pack(plugin_json.parent))
        except ValueError as exc:
            diagnostics.append(PluginLoadDiagnostic(path=plugin_json, error=str(exc)))
    return manifests, diagnostics


def load_mcp_skill_pack(
    pack_dir: Path | str,
    *,
    expect_dir_name: bool = True,
    digest: str = "",
) -> McpSkillPackManifest:
    directory = Path(pack_dir).resolve()
    plugin_path = directory / "plugin.json"
    data = _read_json(plugin_path)
    _validate(data, "mcp_skill_pack.plugin.schema.json", plugin_path)
    pack_id = str(data["id"])
    if expect_dir_name and directory.name != pack_id:
        raise ValueError(f"{plugin_path}: directory name must equal id '{pack_id}'")
    _reject_code_plugin_fields(data, plugin_path)

    fields = tuple(_config_field(item) for item in (data.get("config") or []))
    auth_scope, auth_method = _auth(data, has_fields=bool(fields))
    oauth_cfg = _oauth_config(
        data.get("oauth"),
        auth_scope=auth_scope,
        auth_method=auth_method,
        fields=fields,
        origin=plugin_path,
    )

    mcp_config: dict[str, Any] = {}
    mcp_rel = str(data.get("mcp") or "").strip()
    if mcp_rel:
        mcp_path = _safe_file(directory, mcp_rel, plugin_path)
        mcp_data = _read_json(mcp_path)
        _validate(mcp_data, "mcp_json.schema.json", mcp_path)
        mcp_config = mcp_json_to_binding_config(mcp_data)
        _assert_placeholders_declared(mcp_config, fields, mcp_path, auth_method=auth_method)

    skills_rel = str(data.get("skills") or "").strip()
    if not mcp_rel and not skills_rel:
        raise ValueError(f"{plugin_path}: pack must declare at least one of 'mcp' or 'skills'")
    if skills_rel:
        norm_skills = skills_rel.removeprefix("./").rstrip("/")
        if norm_skills != "skills":
            raise ValueError(
                f"{plugin_path}: 'skills' must be './skills' or './skills/' (got {skills_rel!r})"
            )

    raw_bindings = data.get("credential_bindings") or []
    if raw_bindings and not skills_rel:
        raise ValueError(f"{plugin_path}: credential_bindings requires 'skills'")
    credential_bindings = parse_credential_bindings(
        raw_bindings,
        fields,
        auth_method=auth_method,
    )

    icon_rel = _optional_icon(directory, data.get("icon"), plugin_path)
    icon_dark = _optional_icon(directory, data.get("icon_dark"), plugin_path)
    skill_ids = _scan_skill_ids(directory, skills_rel, plugin_path)
    retired_skill_ids = _retired_skill_ids(data)
    overlap = set(skill_ids) & set(retired_skill_ids)
    if overlap:
        raise ValueError(
            f"{plugin_path}: retired_skill_ids collides with live skill '{sorted(overlap)[0]}'"
        )

    return McpSkillPackManifest(
        pack_id=pack_id,
        name=str(data["name"]),
        name_zh=str(data.get("name_zh") or ""),
        version=str(data["version"]),
        description=str(data["description"]),
        description_zh=str(data.get("description_zh") or ""),
        path=directory,
        mcp_config=mcp_config,
        credential_bindings=credential_bindings,
        config_fields=fields,
        icon_relpath=icon_rel,
        icon_dark_relpath=icon_dark,
        examples_zh=tuple(str(item) for item in (data.get("examples_zh") or [])),
        examples_en=tuple(str(item) for item in (data.get("examples_en") or [])),
        skill_ids=skill_ids,
        retired_skill_ids=retired_skill_ids,
        skills_relpath=skills_rel.removeprefix("./").rstrip("/") or None,
        auth_scope=auth_scope,
        auth_method=auth_method,
        oauth=oauth_cfg,
        digest=digest,
    )


def mcp_json_to_binding_config(data: dict[str, Any]) -> dict[str, Any]:
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or not servers:
        raise ValueError("mcp.json: mcpServers must contain one server")
    _name, raw = next(iter(servers.items()))
    if not isinstance(raw, dict):
        raise ValueError("mcp.json: server entry must be an object")
    kind = str(raw.get("type") or "").strip()
    transport = _TRANSPORT.get(kind.lower())
    if not transport:
        raise ValueError(f"mcp.json: unsupported type '{kind}'")
    timeout = raw.get("timeout_ms") if raw.get("timeout_ms") is not None else raw.get("timeout")
    config: dict[str, Any] = {"transport": transport}
    if transport == "stdio":
        raise ValueError(
            "mcp.json: host 'stdio' transport is prohibited in multi-tenant plugin packs"
        )
    else:
        raw_url = str(raw.get("url") or "").strip()
        config["url"] = raw.get("url")
        if raw.get("headers"):
            config["headers"] = dict(raw["headers"])
        if raw.get("env"):
            config["env"] = dict(raw["env"])
        if raw.get("allowed_url_hosts"):
            config["allowed_url_hosts"] = _validate_allowed_hosts(raw["allowed_url_hosts"])
        elif "${" in raw_url:
            raise ValueError("mcp.json: templated MCP url requires non-empty allowed_url_hosts")
    if timeout is not None:
        config["timeout_ms"] = int(timeout)
    return config


def _validate_allowed_hosts(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("mcp.json: allowed_url_hosts must be a non-empty array")
    hosts: list[str] = []
    for item in raw:
        host = str(item or "").strip().lower()
        if (
            not host
            or "://" in host
            or "/" in host
            or ":" in host
            or "*" in host
            or any(ch.isspace() for ch in host)
        ):
            raise ValueError(f"mcp.json: invalid allowed_url_hosts entry '{item}'")
        if host not in hosts:
            hosts.append(host)
    return hosts


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ValueError(f"{path}: file not found")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path}: must be a JSON object")
    return data


def _validate(data: dict[str, Any], schema_name: str, path: Path) -> None:
    try:
        jsonschema.validate(instance=data, schema=_schema(name=schema_name))
    except jsonschema.ValidationError as exc:
        raise ValueError(f"{path}: {exc.message}") from exc


def _reject_code_plugin_fields(data: dict[str, Any], path: Path) -> None:
    for key in ("tools", "entry_point", "namespace"):
        if data.get(key):
            raise ValueError(f"{path}: '{key}' is not allowed on plugin pack manifests")


def _safe_file(pack_dir: Path, rel: str, origin: Path) -> Path:
    target = _safe_relative(pack_dir, rel, origin)
    if not target.is_file():
        raise ValueError(f"{origin}: missing file {rel}")
    return target


def _safe_relative(pack_dir: Path, rel: str, origin: Path) -> Path:
    text = (rel or "").strip()
    if not text.startswith("./") or ".." in Path(text).parts:
        raise ValueError(f"{origin}: path must be relative and stay inside the pack: {rel}")
    target = (pack_dir / text).resolve()
    if not target.is_relative_to(pack_dir.resolve()):
        raise ValueError(f"{origin}: path escapes pack directory: {rel}")
    return target


def _optional_icon(pack_dir: Path, rel: Any, origin: Path) -> str | None:
    if not rel:
        return None
    target = _safe_relative(pack_dir, str(rel), origin)
    if not target.is_file():
        return None
    if target.suffix.lower() not in _ICON_SUFFIXES:
        raise ValueError(f"{origin}: unsupported icon type {target.suffix}")
    if target.stat().st_size > ICON_MAX_BYTES:
        raise ValueError(f"{origin}: icon exceeds {ICON_MAX_BYTES} bytes")
    return str(rel).removeprefix("./")


def _auth(data: dict[str, Any], *, has_fields: bool) -> tuple[AuthScope, AuthMethod]:
    raw = data.get("auth")
    if raw is None:
        return DEFAULT_AUTH_SCOPE, (DEFAULT_AUTH_METHOD if has_fields else "none")
    if not isinstance(raw, dict):
        raise ValueError("plugin.json: auth must be an object")
    scope = str(raw.get("scope") or DEFAULT_AUTH_SCOPE).strip().lower()
    method = str(raw.get("method") or DEFAULT_AUTH_METHOD).strip().lower()
    if scope not in AUTH_SCOPES:
        raise ValueError(f"plugin.json: auth.scope must be one of {AUTH_SCOPES}")
    if method not in AUTH_METHODS:
        raise ValueError(f"plugin.json: auth.method must be one of {AUTH_METHODS}")
    return scope, method  # type: ignore[return-value]


def _config_field(item: Any) -> PackConfigField:
    if not isinstance(item, dict):
        raise ValueError("config entries must be objects")
    setup_url = str(item.get("setup_url") or "").strip()
    if setup_url:
        _assert_setup_url(setup_url)
    return PackConfigField(
        key=str(item["key"]),
        label=str(item["label"]),
        label_zh=str(item.get("label_zh") or ""),
        secret=bool(item.get("secret", True)),
        required=bool(item.get("required", True)),
        hint=str(item.get("hint") or ""),
        hint_zh=str(item.get("hint_zh") or ""),
        placeholder=str(item.get("placeholder") or ""),
        setup_url=setup_url,
    )


def _oauth_config(
    raw: Any,
    *,
    auth_scope: AuthScope,
    auth_method: AuthMethod,
    fields: tuple[PackConfigField, ...],
    origin: Path,
) -> PackOAuthConfig | None:
    if auth_method != "oauth":
        if raw is not None:
            raise ValueError(f"{origin}: oauth block is only allowed when auth.method is 'oauth'")
        return None
    if auth_scope != "user":
        raise ValueError(f"{origin}: auth.method=oauth requires auth.scope='user'")
    if not isinstance(raw, dict):
        raise ValueError(f"{origin}: auth.method=oauth requires an oauth configuration object")
    flow = str(raw.get("flow") or "authorization_code").strip().lower()
    if flow not in {"authorization_code", "device_code"}:
        raise ValueError(f"{origin}: oauth.flow must be authorization_code or device_code")
    authorize_url = str(raw.get("authorize_url") or "").strip()
    device_authorization_url = str(raw.get("device_authorization_url") or "").strip() or None
    token_url = str(raw.get("token_url") or "").strip()
    if flow == "device_code":
        _assert_https_url(device_authorization_url or "", "oauth.device_authorization_url")
    else:
        _assert_https_url(authorize_url, "oauth.authorize_url")
    _assert_https_url(token_url, "oauth.token_url")
    declared = {field.key for field in fields}
    for required_key in ("client_id", "client_secret"):
        if required_key not in declared:
            raise ValueError(f"{origin}: oauth packs must declare '{required_key}' in config[]")
    if declared & OAUTH_RESERVED_PLACEHOLDERS:
        bad = sorted(declared & OAUTH_RESERVED_PLACEHOLDERS)[0]
        raise ValueError(f"{origin}: '{bad}' is managed by OAuth and must not appear in config[]")
    scopes = tuple(str(item).strip() for item in (raw.get("scopes") or []) if str(item).strip())
    optional_scopes = tuple(
        str(item).strip() for item in (raw.get("optional_scopes") or []) if str(item).strip()
    )
    discovery = _oauth_scope_discovery(raw.get("scope_discovery"), origin)
    envelope = _oauth_response_envelope(raw.get("response_envelope"), origin)
    reauth_codes = _oauth_reauth_error_codes(raw.get("reauth_error_codes"), origin)
    fmt = str(raw.get("token_request_format") or "form").strip().lower()
    if fmt not in {"form", "json"}:
        raise ValueError(f"{origin}: oauth.token_request_format must be form or json")
    client_auth = str(raw.get("client_auth_method") or "body").strip().lower()
    if client_auth not in {"body", "basic"}:
        raise ValueError(f"{origin}: oauth.client_auth_method must be body or basic")
    client_scope = str(raw.get("client_scope") or "platform").strip().lower()
    if client_scope not in {"platform", "user"}:
        raise ValueError(f"{origin}: oauth.client_scope must be platform or user")
    extra_raw = raw.get("extra_authorize_params") or {}
    if not isinstance(extra_raw, dict):
        raise ValueError(f"{origin}: oauth.extra_authorize_params must be an object")
    extra = tuple((str(k), str(v)) for k, v in extra_raw.items())
    return PackOAuthConfig(
        token_url=token_url,
        authorize_url=authorize_url,
        flow=flow,  # type: ignore[arg-type]
        device_authorization_url=device_authorization_url,
        scopes=scopes,
        optional_scopes=optional_scopes,
        scope_discovery=discovery,
        response_envelope=envelope,
        reauth_error_codes=reauth_codes,
        token_request_format=fmt,  # type: ignore[arg-type]
        pkce=bool(raw.get("pkce", True)),
        client_auth_method=client_auth,  # type: ignore[arg-type]
        client_scope=client_scope,  # type: ignore[arg-type]
        extra_authorize_params=extra,
    )


def _oauth_response_envelope(raw: Any, origin: Path) -> OAuthResponseEnvelope | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{origin}: oauth.response_envelope must be an object")
    code_field = str(raw.get("code_field") or "").strip() or None
    ok_code_raw = raw.get("ok_code", 0)
    if not isinstance(ok_code_raw, (int, str)) or isinstance(ok_code_raw, bool):
        raise ValueError(f"{origin}: oauth.response_envelope.ok_code must be int or str")
    message_field = str(raw.get("message_field") or "").strip() or None
    data_field = str(raw.get("data_field") or "").strip() or None
    return OAuthResponseEnvelope(
        code_field=code_field,
        ok_code=ok_code_raw,
        message_field=message_field,
        data_field=data_field,
    )


def _oauth_reauth_error_codes(raw: Any, origin: Path) -> tuple[int | str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError(f"{origin}: oauth.reauth_error_codes must be an array")
    codes: list[int | str] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, (int, str)):
            raise ValueError(f"{origin}: oauth.reauth_error_codes entries must be int or str")
        codes.append(item)
    return tuple(codes)


def _oauth_scope_discovery(raw: Any, origin: Path) -> PackOAuthScopeDiscovery | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{origin}: oauth.scope_discovery must be an object")
    token_url = str(raw.get("token_url") or "").strip()
    scopes_url = str(raw.get("scopes_url") or "").strip()
    _assert_https_url(token_url, "oauth.scope_discovery.token_url")
    _assert_https_url(scopes_url, "oauth.scope_discovery.scopes_url")
    token_field = str(raw.get("token_field") or "").strip()
    if not token_field:
        raise ValueError(f"{origin}: oauth.scope_discovery.token_field is required")
    req_raw = raw.get("request_fields")
    if not isinstance(req_raw, dict) or not req_raw:
        raise ValueError(f"{origin}: oauth.scope_discovery.request_fields must be non-empty")
    req_fields: list[tuple[str, str]] = []
    for wire_name, src_key in req_raw.items():
        key = str(src_key or "").strip()
        if key not in {"client_id", "client_secret"}:
            raise ValueError(
                f"{origin}: oauth.scope_discovery.request_fields must map to "
                "client_id or client_secret"
            )
        req_fields.append((str(wire_name), key))
    scope_type = str(raw.get("scope_type") or "").strip() or None
    items_field = str(raw.get("items_field") or "scopes").strip() or "scopes"
    name_field = str(raw.get("name_field") or "scope_name").strip() or "scope_name"
    status_field = str(raw.get("status_field") or "").strip() or None
    granted_status = raw.get("granted_status")
    type_field = str(raw.get("type_field") or "scope_type").strip() or "scope_type"
    return PackOAuthScopeDiscovery(
        token_url=token_url,
        request_fields=tuple(req_fields),
        token_field=token_field,
        scopes_url=scopes_url,
        scope_type=scope_type,
        include_all=bool(raw.get("include_all", False)),
        items_field=items_field,
        name_field=name_field,
        status_field=status_field,
        granted_status=granted_status,
        type_field=type_field,
    )


def _assert_https_url(url: str, label: str) -> None:
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or any(ch.isspace() for ch in url)
    ):
        raise ValueError(f"{label} must be an https URL")


def _assert_setup_url(url: str) -> None:
    _assert_https_url(url, "config setup_url")


def _placeholder_keys(config: dict[str, Any]) -> set[str]:
    texts = [str(config.get("url") or "")]
    texts.extend(str(value) for value in (config.get("headers") or {}).values())
    texts.extend(str(value) for value in (config.get("env") or {}).values())
    return placeholder_names(*texts)


def _assert_placeholders_declared(
    mcp_config: dict[str, Any],
    fields: tuple[PackConfigField, ...],
    mcp_path: Path,
    *,
    auth_method: AuthMethod = DEFAULT_AUTH_METHOD,
) -> None:
    declared = {field.key for field in fields}
    if auth_method == "oauth":
        declared |= set(OAUTH_RESERVED_PLACEHOLDERS)
    missing = sorted(_placeholder_keys(mcp_config) - declared)
    if missing:
        raise ValueError(f"{mcp_path}: ${{{missing[0]}}} is not declared in plugin.json config")


def _scan_skill_ids(pack_dir: Path, skills_rel: str, origin: Path) -> tuple[str, ...]:
    if not skills_rel.strip():
        return ()
    skills_dir = _safe_relative(pack_dir, skills_rel, origin)
    if not skills_dir.is_dir():
        raise ValueError(f"{origin}: declared skills directory not found: {skills_rel}")
    ids: list[str] = []
    for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
        ids.append(skill_md.parent.name)
    return tuple(ids)


def _retired_skill_ids(data: dict[str, Any]) -> tuple[str, ...]:
    raw = data.get("retired_skill_ids") or []
    if not isinstance(raw, list):
        return ()
    ids: list[str] = []
    seen: set[str] = set()
    for item in raw:
        skill_id = str(item or "").strip()
        if not skill_id or skill_id in seen:
            continue
        seen.add(skill_id)
        ids.append(skill_id)
    return tuple(ids)
