"""Runtime view of composable plugin packs: enabled, credentials, L1."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.llm.encryption import EncryptionError
from core.plugins.mcp_pack_loader import load_official_mcp_packs
from core.plugins.mcp_pack_models import McpSkillPackManifest
from core.plugins.registry import PluginPackRegistry, get_default_plugin_pack_registry
from core.providers.plugin_packs import get_pack_ownership_index
from core.resources.mcp_spec import resolve_mcp_binding
from core.resources.models import ResourceBinding, ResourceScope, ResourceScopeType
from core.resources.repository import ResourceRepository
from core.resources.secrets import ResourceSecretStore
from core.skills.loader import load_skill_summary
from core.skills.models import SkillSummary

_PUBLIC = ResourceScope(type=ResourceScopeType.PUBLIC)
_LOG = logging.getLogger(__name__)
_MAX_L1_PLUGINS = 15
_MAX_L1_SKILLS_PER_PACK = 8

IconUrlBuilder = Callable[[str, str], str]


@dataclass(frozen=True)
class OfficialPackState:
    manifest: McpSkillPackManifest
    binding: ResourceBinding | None
    credentials: dict[str, Any] = field(repr=False)
    skill_summaries: tuple[SkillSummary, ...] = ()

    @property
    def plugin(self) -> ResourceBinding | None:
        """Canonical single ``kind='plugin'`` binding row."""
        return self.binding

    @property
    def mcp(self) -> ResourceBinding | None:
        """Projected ``kind='mcp_server'`` view when this pack provides MCP tools."""
        if self.binding is None or not self.manifest.has_mcp:
            return None
        return resolve_mcp_binding(self.binding)

    @property
    def enabled(self) -> bool:
        return bool(self.binding is not None and self.binding.enabled)

    @property
    def ready(self) -> bool:
        return self.ready_for(None)

    def credential_payload(self, user_payload: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.manifest.auth_scope == "user":
            return dict(user_payload or {})
        return dict(self.credentials)

    def ready_for(self, user_payload: dict[str, Any] | None = None) -> bool:
        return self.enabled and not self.manifest.needs_config(
            self.credential_payload(user_payload),
            platform_payload=self.credentials,
        )


async def _fetch_secrets_map(
    secret_store: ResourceSecretStore | None,
    refs: list[str],
) -> dict[str, dict[str, Any]]:
    if secret_store is None or not refs:
        return {}
    get_many = getattr(secret_store, "get_many", None)
    if callable(get_many):
        return await get_many(refs)
    out: dict[str, dict[str, Any]] = {}
    for ref in dict.fromkeys(refs):
        try:
            stored = await secret_store.get(ref)
        except EncryptionError:
            _LOG.warning("skipping undecryptable plugin pack secret ref=%s", ref)
            continue
        if stored:
            out[ref] = stored
    return out


async def list_official_pack_states(
    repo: ResourceRepository,
    *,
    secret_store: ResourceSecretStore | None,
    root: Path | str | None = None,
    registry: PluginPackRegistry | None = None,
    decrypt_platform_secrets_for: Collection[str] | None = None,
) -> list[OfficialPackState]:
    """Join memory-cached manifests with single-row public plugin bindings (1 SQL query)."""
    loaded_pairs: list[tuple[McpSkillPackManifest, tuple[SkillSummary, ...]]] = []
    active_registry = (
        registry
        if registry is not None
        else (None if root is not None else get_default_plugin_pack_registry())
    )
    if active_registry is not None and active_registry.is_loaded:
        for item in active_registry.list_all():
            loaded_pairs.append((item.manifest, item.skill_summaries))
    else:
        manifests, _diagnostics = load_official_mcp_packs(root)
        for manifest in manifests:
            loaded_pairs.append((manifest, ()))

    bindings_by_pack: dict[str, ResourceBinding] = {}
    for row in await repo.list_pack_bindings(scope=_PUBLIC, kind="plugin"):
        key = row.pack_ref or row.slug
        bindings_by_pack[key] = row

    decrypt_filter = (
        set(decrypt_platform_secrets_for) if decrypt_platform_secrets_for is not None else None
    )
    needed_refs: list[str] = []
    for manifest, _summaries in loaded_pairs:
        if decrypt_filter is not None and manifest.pack_id not in decrypt_filter:
            continue
        binding = bindings_by_pack.get(manifest.pack_id)
        if binding is not None and binding.credentials_ref:
            needed_refs.append(binding.credentials_ref)
    secrets_by_ref = await _fetch_secrets_map(secret_store, needed_refs)

    states: list[OfficialPackState] = []
    for manifest, summaries in loaded_pairs:
        binding = bindings_by_pack.get(manifest.pack_id)
        payload: dict[str, Any] = {}
        if (
            binding is not None
            and binding.credentials_ref
            and (decrypt_filter is None or manifest.pack_id in decrypt_filter)
        ):
            payload = secrets_by_ref.get(binding.credentials_ref, {})
        states.append(
            OfficialPackState(
                manifest=manifest,
                binding=binding,
                credentials=payload,
                skill_summaries=summaries,
            )
        )
    return states


async def get_official_pack_state(
    repo: ResourceRepository,
    pack_id: str,
    *,
    secret_store: ResourceSecretStore | None,
    root: Path | str | None = None,
    registry: PluginPackRegistry | None = None,
    load_platform_secret: bool = True,
) -> OfficialPackState | None:
    """Resolve a single plugin pack without decrypting every pack in the catalog."""
    manifest: McpSkillPackManifest | None = None
    summaries: tuple[SkillSummary, ...] = ()
    active_registry = (
        registry
        if registry is not None
        else (None if root is not None else get_default_plugin_pack_registry())
    )
    if active_registry is not None and active_registry.is_loaded:
        loaded = active_registry.get(pack_id)
        if loaded is None:
            return None
        manifest = loaded.manifest
        summaries = loaded.skill_summaries
    else:
        manifests, _diagnostics = load_official_mcp_packs(root)
        manifest = next((item for item in manifests if item.pack_id == pack_id), None)
        if manifest is None:
            return None

    binding = await repo.find_by_pack_ref(pack_id, kind="plugin", scope=_PUBLIC)
    if binding is None:
        candidate = await repo.find_by_slug(_PUBLIC, pack_id, kind="plugin")
        if candidate is not None and (candidate.pack_ref or candidate.slug) == pack_id:
            binding = candidate
    payload: dict[str, Any] = {}
    if (
        load_platform_secret
        and secret_store is not None
        and binding is not None
        and binding.credentials_ref
    ):
        try:
            stored = await secret_store.get(binding.credentials_ref)
        except EncryptionError:
            _LOG.warning(
                "failed to decrypt platform credentials for pack=%s ref=%s",
                pack_id,
                binding.credentials_ref,
            )
            stored = None
        if stored:
            payload = stored
    return OfficialPackState(
        manifest=manifest,
        binding=binding,
        credentials=payload,
        skill_summaries=summaries,
    )


def ready_skill_roots(
    states: list[OfficialPackState],
    *,
    user_payloads: dict[str, dict[str, Any]] | None = None,
) -> list[Path]:
    payloads = user_payloads or {}
    roots: list[Path] = []
    for state in states:
        if not state.ready_for(payloads.get(state.manifest.pack_id)):
            continue
        directory = state.manifest.skills_dir()
        if directory is not None:
            roots.append(directory)
    return roots


def ready_skill_summaries(
    states: list[OfficialPackState],
    *,
    user_payloads: dict[str, dict[str, Any]] | None = None,
) -> list[SkillSummary]:
    """Return pre-cached SkillSummaries for ready packs (0 disk scans when cached)."""
    payloads = user_payloads or {}
    out: list[SkillSummary] = []
    for state in states:
        if not state.ready_for(payloads.get(state.manifest.pack_id)):
            continue
        if state.skill_summaries:
            out.extend(state.skill_summaries)
        else:
            out.extend(pack_skill_summaries(state.manifest))
    return out


def pack_skill_summaries(manifest: McpSkillPackManifest) -> list[SkillSummary]:
    directory = manifest.skills_dir()
    if directory is None:
        return []
    return [load_skill_summary(path) for path in sorted(directory.glob("*/SKILL.md"))]


def plugin_pack_l1_fragment(
    states: list[OfficialPackState],
    *,
    locale: str | None = None,
    user_payloads: dict[str, dict[str, Any]] | None = None,
    unavailable: dict[str, str] | None = None,
) -> str:
    """Compact plugin capability summary for the system prompt (no duplicate skill bodies).

    Full skill descriptions are rendered once in ``[Available skills]``. Here we
    only bind each plugin's invocation contract (MCP ``tool_search``, protected
    egress ``plugin_ids``, and compact skill ID list) with zero disk scans.
    """
    payloads = user_payloads or {}
    blocked = unavailable or {}
    enabled = [state for state in states if state.enabled]
    if not enabled:
        return ""
    lines = ["[Installed plugins]"]
    for state in enabled[:_MAX_L1_PLUGINS]:
        manifest = state.manifest
        name = manifest.display_name(locale)
        desc = manifest.display_description(locale)
        pack_id = manifest.pack_id
        if not state.ready_for(payloads.get(pack_id)):
            oauth_state = manifest.user_oauth_status(state.credentials, payloads.get(pack_id))
            if oauth_state == "expired":
                lines.append(
                    f"- {name} (`{pack_id}`): oauth_expired — "
                    "authorization expired; ask the user to reconnect in Plugin Services."
                )
            elif oauth_state in {"unconfigured", "unauthorized"}:
                lines.append(
                    f"- {name} (`{pack_id}`): needs_config — "
                    "complete OAuth authorization in Plugin Services before tools are available."
                )
            else:
                lines.append(
                    f"- {name} (`{pack_id}`): needs_config — "
                    "fill plugin settings before tools are available."
                )
            continue
        reason = blocked.get(pack_id)
        if reason:
            lines.append(f"- {name} (`{pack_id}`): unavailable — {reason}. Tools were not mounted.")
        else:
            lines.append(f"- {name} (`{pack_id}`): {desc}")
            if manifest.has_mcp:
                lines.append(
                    f'  Discover and invoke tools via tool_search(group="{pack_id}") and tool_call.'
                )
            if manifest.has_egress_credentials:
                lines.append(
                    f'  Run skill scripts with bash/python plugin_ids=["{pack_id}"]. '
                    "Credentials are protected placeholders; never request or print real keys."
                )
        skill_ids = manifest.skill_ids
        if skill_ids:
            shown = ", ".join(skill_ids[:_MAX_L1_SKILLS_PER_PACK])
            if len(skill_ids) > _MAX_L1_SKILLS_PER_PACK:
                extra_count = len(skill_ids) - _MAX_L1_SKILLS_PER_PACK
                shown = f"{shown} (+{extra_count} more; use skill_search)"
            lines.append(f"  Skills (load via skill_get): {shown}")
    if len(enabled) > _MAX_L1_PLUGINS:
        extra = len(enabled) - _MAX_L1_PLUGINS
        lines.append(
            f"- (+{extra} more installed plugins; call tool_search(action='groups') to inspect all)"
        )
    return "\n".join(lines)


def is_mcp_skill_pack(binding: ResourceBinding) -> bool:
    return binding.kind == "plugin" and bool(binding.pack_ref)


def plugin_pack_id(binding: ResourceBinding) -> str | None:
    """Stable pack id when ``binding`` is a managed plugin pack row."""
    if not is_mcp_skill_pack(binding):
        return None
    return binding.pack_ref or binding.slug


def is_pack_owned_binding(binding: ResourceBinding) -> bool:
    """True when ``binding`` is managed by a plugin pack."""
    return bool(binding.pack_ref)


def official_pack_ids(root: Path | str | None = None) -> frozenset[str]:
    """Pack ids so catalog / local yaml overlays cannot steal the same slug."""
    return get_pack_ownership_index(root).pack_ids


def find_pack_state(states: list[OfficialPackState], pack_id: str) -> OfficialPackState | None:
    for state in states:
        if state.manifest.pack_id == pack_id:
            return state
    return None


def pack_summary_payload(
    state: OfficialPackState,
    *,
    locale: str | None = None,
    user_enabled: bool = False,
    user_credentials: dict[str, Any] | None = None,
    has_user_credentials: bool = False,
    icon_url_builder: IconUrlBuilder | None = None,
) -> dict[str, Any]:
    binding = state.binding
    manifest = state.manifest
    pack_id = manifest.pack_id
    icon_url = (
        icon_url_builder(pack_id, manifest.version)
        if manifest.icon_relpath and icon_url_builder is not None
        else None
    )
    needs = manifest.needs_config(
        state.credential_payload(user_credentials),
        platform_payload=state.credentials,
    )
    platform_configured = not manifest.platform_needs_config(state.credentials)
    oauth_status = manifest.user_oauth_status(state.credentials, user_credentials)
    return {
        "id": pack_id,
        "name": manifest.display_name(locale),
        "description": manifest.display_description(locale),
        "version": manifest.version,
        "enabled": bool(binding and binding.enabled),
        "user_enabled": bool(user_enabled),
        "has_credentials": bool(binding and binding.credentials_ref),
        "has_mcp": manifest.has_mcp,
        "has_skills": manifest.has_skills,
        "has_egress_credentials": manifest.has_egress_credentials,
        "has_user_credentials": bool(has_user_credentials),
        "platform_configured": platform_configured,
        "oauth_status": oauth_status,
        "oauth_client_scope": manifest.oauth_client_scope,
        "oauth_flow": manifest.oauth_flow,
        "needs_config": needs,
        "auth_scope": manifest.auth_scope,
        "auth_method": manifest.auth_method,
        "health_status": binding.health_status.value if binding is not None else "unknown",
        "health_message": binding.health_message if binding is not None else None,
        "icon_url": icon_url,
        "skill_count": len(manifest.skill_ids),
        "resource_id": binding.id if binding is not None else "",
        "mcp_resource_id": binding.id if (binding is not None and manifest.has_mcp) else "",
    }


def pack_detail_payload(
    state: OfficialPackState,
    *,
    locale: str | None = None,
    user_enabled: bool = False,
    user_credentials: dict[str, Any] | None = None,
    has_user_credentials: bool = False,
    oauth_redirect_uri: str | None = None,
    icon_url_builder: IconUrlBuilder | None = None,
) -> dict[str, Any]:
    payload = pack_summary_payload(
        state,
        locale=locale,
        user_enabled=user_enabled,
        user_credentials=user_credentials,
        has_user_credentials=has_user_credentials,
        icon_url_builder=icon_url_builder,
    )
    manifest = state.manifest
    if manifest.auth_method == "oauth" and oauth_redirect_uri is not None:
        payload["oauth_redirect_uri"] = oauth_redirect_uri
    payload["config_fields"] = [
        {
            "key": cfg_field.key,
            "label": (
                cfg_field.label_zh
                if (locale or "").lower().startswith("zh") and cfg_field.label_zh
                else cfg_field.label
            ),
            "secret": cfg_field.secret,
            "required": cfg_field.required,
            "hint": cfg_field.display_hint(locale),
            "placeholder": cfg_field.placeholder,
            "setup_url": cfg_field.setup_url,
        }
        for cfg_field in manifest.config_fields
    ]
    summaries = state.skill_summaries or tuple(pack_skill_summaries(manifest))
    payload["skills"] = [
        {
            "skill_id": skill.skill_id,
            "name": skill.name,
            "description": skill.description,
        }
        for skill in summaries
    ]
    zh = (locale or "").lower().startswith("zh")
    examples = manifest.examples_en
    if zh and manifest.examples_zh:
        examples = manifest.examples_zh
    payload["examples"] = list(examples)
    mcp_config = dict(manifest.mcp_config)
    payload["mcp"] = (
        {
            "transport": mcp_config.get("transport"),
            "url": mcp_config.get("url"),
            "timeout_ms": mcp_config.get("timeout_ms"),
            "headers": mcp_config.get("headers") or {},
        }
        if manifest.has_mcp
        else None
    )
    return payload
