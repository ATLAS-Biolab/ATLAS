"""Resource catalog REST routes."""

from __future__ import annotations

import contextlib
import json
import secrets as _secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode

from core.agents.models import AgentConfig
from core.auth.models import is_admin_role
from core.plugins.mcp_pack_models import is_plugin_pack_skill_path, official_pack_skill_ids
from core.plugins.mcp_pack_runtime import (
    is_mcp_skill_pack,
    is_pack_owned_binding,
    official_pack_ids,
    plugin_pack_id,
)
from core.projects.models import ProjectAccessPolicy
from core.projects.repository import ProjectRepository
from core.resources import (
    DuplicateResourceSlugError,
    OfficialResourceCatalog,
    ResourceBinding,
    ResourceHealthStatus,
    ResourceKind,
    ResourceRepository,
    ResourceScope,
    ResourceScopeType,
    ResourceSecretStore,
    official_template_to_binding,
    resource_kind_forms,
    sanitize_config,
)
from core.resources.agent_bindings import find_agent_binding, merge_agent_bindings
from core.resources.health import ResourceHealthChecker
from core.resources.kind_forms_i18n import localize_catalog_entry
from core.resources.mcp_discovery import McpDiscoveryService
from core.resources.mcp_spec import resolve_mcp_binding
from core.resources.platform_skills import (
    bindings_from_skill_summaries,
    get_loadable_skill_binding_by_resource_id,
    list_loadable_skill_bindings,
    list_user_layer_skill_bindings,
    merge_skill_bindings,
    should_hide_skill_binding,
    skill_id_of_binding,
)
from core.session.ids import as_chat_session_id
from core.session.repository import SessionRepository
from core.skills import load_skill_file, load_skills
from core.skills.catalog_repo import catalog_entry_key
from core.skills.catalog_sync import resolve_skill_install_target, sync_disk_skill_to_catalog
from core.skills.community import CommunitySkillError, load_community_skill
from core.skills.ids import InvalidSkillIdError, assert_valid_skill_id
from core.skills.install import (
    MAX_COMPANION_PREVIEW_BYTES,
    MAX_PACKAGE_BYTES,
    MAX_ZIP_BYTES,
    SkillInstallError,
    SkillNameConflictError,
    delete_user_skill,
    extract_skill_zip_payload,
    install_skill_from_text,
)
from core.skills.models import SkillDocument, SkillSummary
from core.skills.package_digest import build_package_manifest, package_updated_at
from core.skills.package_write import SkillPackageWriteError
from core.skills.paths import platform_disabled_skills_root
from core.skills.platform_engagement import (
    PlatformEngagementError,
    PlatformEngagementRepository,
)
from core.skills.settings import user_setting_key
from core.skills.sync import is_system_template
from core.skills.user_publish import install_user_skill_package_sync
from core.skills.user_revisions import (
    UserSkillRevision,
    UserSkillRevisionRepository,
    compute_user_revision_diff,
    ensure_baseline_user_revision,
    purge_user_skill_revisions_disk,
    read_user_revision_identity,
    record_user_skill_revision,
    rollback_user_skill_revision_sync,
)
from core.skills.versioning import (
    SkillVersionError,
    find_user_fork_id,
    fork_skill_to_user,
    fork_status,
    get_user_skill_version_view,
    list_user_skill_versions,
    parse_forked_from,
    parse_semver,
    user_skill_dir,
)
from core.skills.visibility import resolve_user_visible_skills
from core.tools.builtin.skill_tools import list_skill_companions
from core.tools.paths import PathEscapeError, WorkspaceScope, session_scope, user_scope
from core.tools.runtime_packages import load_runtime_package_catalog
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from apps.web_api.adapters.mcp import env_secret_lookup
from apps.web_api.auth_cookie import (
    clear_oauth_flow_cookie,
    oauth_callback_response,
    public_origin,
    set_oauth_flow_cookie,
    verify_oauth_flow_cookie,
)
from apps.web_api.i18n import api_text, request_locale
from apps.web_api.routes.sessions import require_user
from apps.web_api.skill_io import (
    UploadTooLargeError,
    read_upload_bounded,
    run_heavy_skill_io,
    run_skill_io,
)

_OAUTH_STATE_PREFIX = "oauth_state:"
_OAUTH_STATE_TTL_SECONDS = 600

router = APIRouter(prefix="/api/resources", tags=["resources"])
composer_router = APIRouter(prefix="/api/composer", tags=["composer"])


class ResourceCreateRequest(BaseModel):
    kind: ResourceKind
    name: str = Field(min_length=1)
    slug: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    scope: ResourceScope
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)
    # Plaintext secret payload (API keys, passwords, OAuth client secret). Never
    # returned; encrypted into the secret store and referenced via credentials_ref.
    credentials: dict[str, str] | None = None


class ResourcePatchRequest(BaseModel):
    name: str | None = None
    enabled: bool | None = None
    config: dict[str, Any] | None = None
    credentials: dict[str, str] | None = None


class SkillInstallRequest(BaseModel):
    content: str | None = None
    url: str | None = None
    overwrite: bool = False


class SkillEnabledBody(BaseModel):
    enabled: bool
    layer: Literal["user", "platform", "community"] | None = None


def get_resources(request: Request) -> ResourceRepository:
    return request.app.state.container.resources


def get_secrets(request: Request) -> ResourceSecretStore:
    return request.app.state.container.resource_secrets


def _storage_root(request: Request) -> str:
    return request.app.state.container.filesystem.storage_root


def get_projects(request: Request) -> ProjectRepository:
    return request.app.state.container.projects


def get_sessions(request: Request) -> SessionRepository:
    return request.app.state.container.sessions


def _public_payload(binding: ResourceBinding) -> dict:
    payload = binding.model_dump(mode="json", exclude={"credentials_ref"}, exclude_none=True)
    payload["config"] = sanitize_config(payload.get("config") or {})
    payload["has_credentials"] = bool(binding.credentials_ref)
    return payload


def get_resource_catalog(request: Request | None = None) -> OfficialResourceCatalog:
    if request is not None:
        catalog = getattr(request.app.state.container, "resource_catalog", None)
        if isinstance(catalog, OfficialResourceCatalog):
            return catalog
    return OfficialResourceCatalog(path="none", fallback_to_builtin=False)


def _official_public_bindings(
    *, request: Request | None = None, tag: str | None = None
) -> list[ResourceBinding]:
    pack_ids = official_pack_ids()
    return [
        official_template_to_binding(template)
        for template in get_resource_catalog(request).list(tag=tag)
        if template.slug not in pack_ids
    ]


async def _opted_plugin_pack_ids(request: Request, user_id: str) -> set[str]:
    """Packs the current user turned on in 插件服务. Closed packs stay out of @."""
    store = getattr(request.app.state.container, "plugin_pack_opt_ins", None)
    if store is None:
        return set()
    return await store.enabled_pack_ids(user_id)


def _is_skill_admin(user) -> bool:
    return is_admin_role(user.role)


def _skill_catalog(request: Request):
    return getattr(request.app.state.container, "skill_catalog", None)


def _user_skill_prefs(request: Request):
    return getattr(request.app.state.container, "user_skill_prefs", None)


def _user_skill_revisions(request: Request) -> UserSkillRevisionRepository | None:
    return getattr(request.app.state.container, "user_skill_revisions", None)


def _live_user_skill_state_sync(
    storage_root: str, user_id: str, skill_id: str
) -> tuple[str, str] | None:
    """Return ``(version, package_digest)`` for a live personal skill, or ``None`` if absent."""
    skill_dir = user_skill_dir(storage_root, user_id, skill_id)
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    doc = load_skill_file(skill_md)
    manifest = build_package_manifest(skill_dir)
    return doc.version, manifest.package_digest


def _current_user_revision_id(
    revisions: list[UserSkillRevision],
    current_version: str | None,
    current_digest: str | None,
) -> str | None:
    if not current_digest:
        return None
    for rev in revisions:
        if rev.package_digest == current_digest and (
            not current_version or rev.version == current_version
        ):
            return rev.revision_id
    return None


async def _reject_unpublished_platform_skill(request: Request, user, skill_id: str) -> None:
    catalog = _skill_catalog(request)
    if catalog is None:
        return
    row = await catalog.get(catalog_entry_key("platform", skill_id))
    if row is None:
        return
    if row.status == "deleted":
        raise HTTPException(status_code=404, detail="skill not found")
    if row.status != "active" and not _is_skill_admin(user):
        raise HTTPException(status_code=404, detail="skill not found")


async def _check_scope_access(
    scope: ResourceScope,
    user,
    *,
    write: bool = False,
    request: Request | None = None,
    project_id: str | None = None,
) -> None:
    if scope.type == ResourceScopeType.USER:
        if scope.user_id != user.id:
            raise HTTPException(status_code=403, detail="resource access denied")
        return
    del request, project_id
    if write and not is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="admin role required")


async def _check_resource_access(
    binding: ResourceBinding,
    user,
    *,
    write: bool = False,
    request: Request | None = None,
) -> None:
    project_id = str((binding.config or {}).get("project_id") or "").strip() or None
    await _check_scope_access(
        binding.scope,
        user,
        write=write,
        request=request,
        project_id=project_id,
    )


def _build_scope(
    scope_type: str | None,
    scope_user_id: str | None,
    current_user_id: str,
) -> ResourceScope:
    if scope_type is None or scope_type == ResourceScopeType.USER.value:
        return ResourceScope(
            type=ResourceScopeType.USER,
            user_id=scope_user_id or current_user_id,
        )
    if scope_type == ResourceScopeType.PUBLIC.value:
        return ResourceScope(type=ResourceScopeType.PUBLIC)
    raise HTTPException(status_code=400, detail="invalid scope_type")


async def _get_binding_or_404(
    resources: ResourceRepository,
    resource_id: str,
    *,
    storage_root: str | None = None,
    user_id: str | None = None,
    agents: list[AgentConfig] | None = None,
    skill_catalog: Any | None = None,
    user_skill_prefs: Any | None = None,
    community_skills: Any | None = None,
    official_catalog: OfficialResourceCatalog | None = None,
) -> ResourceBinding:
    loadable_ids: set[str] | None = None
    platform_loadable_ids: set[str] | None = None
    user_loadable_ids: set[str] | None = None
    db_skill_bindings: list[ResourceBinding] | None = None
    if storage_root is not None:
        if skill_catalog is not None:
            visible = await resolve_user_visible_skills(
                storage_root,
                catalog_repo=skill_catalog,
                prefs_repo=user_skill_prefs,
                community_repo=community_skills,
                user_id=user_id,
            )
            loadable_ids = {skill.skill_id for skill in visible}
            platform_loadable_ids = {
                skill.skill_id for skill in visible if skill.layer in {"platform", "community"}
            }
            user_loadable_ids = {skill.skill_id for skill in visible if skill.layer == "user"}
            db_skill_bindings = bindings_from_skill_summaries(visible, user_id=user_id)
        else:
            loadable_ids = await run_skill_io(
                lambda: {skill.skill_id for skill in load_skills(storage_root, user_id=user_id)}
            )
    catalog_lookup = (
        official_catalog
        if official_catalog is not None
        else OfficialResourceCatalog(path="none", fallback_to_builtin=False)
    )
    template = catalog_lookup.get_by_resource_id(resource_id)
    if template is not None:
        official = official_template_to_binding(template)
        check_ids = platform_loadable_ids if platform_loadable_ids is not None else loadable_ids
        if not should_hide_skill_binding(official, None, user_id=user_id, loadable_ids=check_ids):
            return official
    binding = await resources.find_by_id(resource_id)
    if binding is not None:
        check_ids = (
            user_loadable_ids
            if binding.scope.type == ResourceScopeType.USER and user_loadable_ids is not None
            else (
                platform_loadable_ids
                if binding.scope.type == ResourceScopeType.PUBLIC
                and platform_loadable_ids is not None
                else loadable_ids
            )
        )
        if not should_hide_skill_binding(binding, None, user_id=user_id, loadable_ids=check_ids):
            return binding
    if db_skill_bindings is not None:
        for item in db_skill_bindings:
            if item.id == resource_id:
                return item
    elif storage_root is not None:
        skill_binding = await run_skill_io(
            get_loadable_skill_binding_by_resource_id,
            resource_id,
            storage_root,
            user_id=user_id,
        )
        if skill_binding is not None:
            return skill_binding
    if agents:
        agent_binding = find_agent_binding(agents, resource_id)
        if agent_binding is not None:
            return agent_binding
    raise HTTPException(status_code=404, detail="resource not found")


@router.get("")
async def list_resources(
    request: Request,
    scope_type: str | None = Query(default=None),
    scope_user_id: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    enabled: bool | None = Query(default=None),
    tag: str | None = Query(default=None),
    resources: ResourceRepository = Depends(get_resources),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    scope = _build_scope(scope_type, scope_user_id, user.id)
    await _check_scope_access(scope, user)
    bindings = [
        b
        for b in await resources.list_for_scope(scope, enabled_only=(enabled is True))
        if b.kind != "agent_profile"
    ]
    agents = await request.app.state.container.agent_catalog.list_visible(user.id)
    storage_root = _storage_root(request)
    is_public_scope = scope.type == ResourceScopeType.PUBLIC
    initial_bindings = (
        [*_official_public_bindings(request=request, tag=tag), *bindings]
        if is_public_scope
        else bindings
    )

    def _resolve_resource_skills_sync():
        merged = initial_bindings
        if is_public_scope:
            merged = merge_skill_bindings(
                initial_bindings,
                storage_root,
                user_id=user.id,
            )
        loaded_ids = {skill.skill_id for skill in load_skills(storage_root, user_id=user.id)}
        return merged, loaded_ids

    catalog = _skill_catalog(request)
    if catalog is not None:
        visible = await resolve_user_visible_skills(
            storage_root,
            catalog_repo=catalog,
            prefs_repo=_user_skill_prefs(request),
            community_repo=getattr(request.app.state.container, "community_skills", None),
            user_id=user.id,
        )
        loadable_ids = (
            {skill.skill_id for skill in visible if skill.layer in {"platform", "community"}}
            if is_public_scope
            else {skill.skill_id for skill in visible if skill.layer == "user"}
        )
        if is_public_scope:
            covered = {
                str(b.config.get("skill_id") or b.slug)
                for b in initial_bindings
                if b.kind == "skill"
            }
            extra_skill_bindings = [
                b
                for b in bindings_from_skill_summaries(
                    [s for s in visible if s.layer == "platform"],
                    user_id=user.id,
                )
                if skill_id_of_binding(b) not in covered
            ]
            bindings = [*initial_bindings, *extra_skill_bindings]
        else:
            bindings = initial_bindings
    else:
        bindings, loadable_ids = await run_skill_io(_resolve_resource_skills_sync)
    bindings = [
        b
        for b in bindings
        if not should_hide_skill_binding(b, None, user_id=user.id, loadable_ids=loadable_ids)
    ]
    bindings = merge_agent_bindings(bindings, agents, scope=scope.type)
    # Official MCP packs have their own REST + UI; hide parent/child rows here.
    bindings = [b for b in bindings if not is_pack_owned_binding(b)]
    if kind is not None:
        bindings = [b for b in bindings if b.kind == kind]
    if enabled is not None:
        bindings = [b for b in bindings if b.enabled == enabled]
    if tag is not None:
        bindings = [b for b in bindings if tag in b.tags]
    locale = request_locale(request)
    items = [localize_catalog_entry(_public_payload(b), locale) for b in bindings]
    return {"items": items, "total": len(bindings)}


@router.post("")
async def create_resource(
    request: Request,
    body: ResourceCreateRequest,
    resources: ResourceRepository = Depends(get_resources),
    secrets: ResourceSecretStore = Depends(get_secrets),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    await _check_scope_access(body.scope, user, write=True, request=request)
    if body.kind == "agent_profile":
        raise HTTPException(
            status_code=400,
            detail="agent_profile is managed via /api/agents; resource center is a read-only projection",
        )
    if body.kind == "team_profile":
        raise HTTPException(
            status_code=400,
            detail="team_profile is reserved for v1.5/v2 and disabled in v1",
        )
    credentials_ref: str | None = None
    payload = _clean_credentials(body.credentials)
    config = dict(body.config)
    if body.kind == "compute_host":
        payload = _filter_compute_host_secrets(config, payload)
        if payload:
            _prepare_compute_host_credentials(request, config, payload)
    if payload:
        credentials_ref = await secrets.put(payload, owner_user_id=user.id)
    try:
        binding = await resources.create_binding(
            kind=body.kind,
            name=body.name,
            slug=body.slug,
            scope=body.scope,
            config=config,
            credentials_ref=credentials_ref,
            enabled=body.enabled,
        )
    except DuplicateResourceSlugError as exc:
        if credentials_ref:
            await secrets.delete(credentials_ref)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"resource": _public_payload(binding)}


def _compute_host_allowed_secret_keys(config: dict[str, Any]) -> set[str]:
    auth_type = str(config.get("auth_type") or "generated_key").strip()
    if auth_type == "password":
        return {"password"}
    return {"private_key", "passphrase"}


def _filter_compute_host_secrets(config: dict[str, Any], payload: dict[str, str]) -> dict[str, str]:
    allowed = _compute_host_allowed_secret_keys(config)
    return {k: v for k, v in payload.items() if k in allowed and v != ""}


async def _sync_compute_host_secrets(
    request: Request,
    binding: ResourceBinding,
    merged_config: dict[str, Any],
    payload: dict[str, str],
    secrets: ResourceSecretStore,
    fields: dict[str, Any],
) -> None:
    """Persist compute_host credentials while pruning secrets from prior auth_type."""
    allowed = _compute_host_allowed_secret_keys(merged_config)
    if str(merged_config.get("auth_type") or "").strip() == "password":
        merged_config.pop("public_key", None)
        merged_config.pop("key_fingerprint", None)
    existing_raw = await secrets.get(binding.credentials_ref) if binding.credentials_ref else None
    existing = {
        k: str(v) for k, v in (existing_raw or {}).items() if isinstance(v, str) and v != ""
    }
    next_secret = {k: v for k, v in existing.items() if k in allowed}
    if "private_key" in payload and "passphrase" not in payload:
        # New private key replaces any passphrase that belonged to the previous key.
        next_secret.pop("passphrase", None)
    for k, v in payload.items():
        if k in allowed:
            next_secret[k] = v

    if payload and next_secret:
        _prepare_compute_host_credentials(request, merged_config, next_secret)
        fields["config"] = json.dumps(merged_config)

    if next_secret == existing:
        return
    if next_secret:
        ref = await secrets.put(
            next_secret,
            owner_user_id=binding.scope.user_id,
            ref=binding.credentials_ref,
        )
        if ref != binding.credentials_ref:
            fields["credentials_ref"] = ref
    elif binding.credentials_ref:
        await secrets.delete(binding.credentials_ref)
        fields["credentials_ref"] = None


def _prepare_compute_host_credentials(
    request: Request,
    config: dict[str, Any],
    payload: dict[str, str],
) -> None:
    """Enforce strong encryption key and inspect user-supplied SSH private keys."""
    from core.llm.encryption import EncryptionError, assert_strong_encryption_key
    from core.providers.remote_compute import RemoteComputeError

    container = request.app.state.container
    try:
        assert_strong_encryption_key(
            secret=container.settings.llm.encryption_key.strip() or None,
            allow_dev_key=container.settings.remote_compute.allow_dev_encryption_key,
        )
    except EncryptionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    private_key = payload.get("private_key", "")
    if private_key:
        provider = getattr(container, "remote_compute", None)
        if provider is not None:
            try:
                pub, fp = provider.inspect_private_key(
                    private_key, passphrase=payload.get("passphrase", "")
                )
            except RemoteComputeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            config["public_key"] = pub
            config["key_fingerprint"] = fp


def _clean_credentials(credentials: dict[str, str] | None) -> dict[str, str]:
    if not credentials:
        return {}
    return {k: v for k, v in credentials.items() if isinstance(v, str) and v != ""}


@router.get("/kinds")
async def list_resource_kinds(request: Request, auth_ctx=Depends(require_user)) -> dict:
    """Declarative form descriptors that drive the guided creation UI."""
    del auth_ctx
    forms = resource_kind_forms(request_locale(request))
    return {"items": forms, "total": len(forms)}


@router.get("/options")
async def list_resource_options(
    request: Request,
    source: str | None = Query(default=None),
    resources: ResourceRepository = Depends(get_resources),
    auth_ctx=Depends(require_user),
) -> dict:
    """Dynamic option lists for form fields (skills/tools/plugins/agent_profiles)."""
    _, user = auth_ctx
    container = request.app.state.container
    result: dict[str, list[dict[str, Any]]] = {}
    wanted = {source} if source else {"skills", "tools", "plugins", "agent_profiles"}
    if "skills" in wanted:
        catalog = _skill_catalog(request)
        if catalog is not None:
            skills = await resolve_user_visible_skills(
                _storage_root(request),
                catalog_repo=catalog,
                prefs_repo=_user_skill_prefs(request),
                community_repo=getattr(container, "community_skills", None),
                user_id=user.id,
            )
        else:
            skills = await run_skill_io(load_skills, _storage_root(request), user_id=user.id)
        result["skills"] = [
            {"value": s.skill_id, "label": s.name, "description": s.description} for s in skills
        ]
    if "tools" in wanted:
        result["tools"] = [
            {"value": t.name, "label": t.name, "description": getattr(t, "description", "")}
            for t in container.tool_registry.list()
        ]
    if "plugins" in wanted:
        result["plugins"] = []
    if "agent_profiles" in wanted:
        # Tenant-safe SSOT: load only profiles visible to the requesting user (TENANT-1 / H4).
        visible_agents = await container.agent_catalog.list_visible(user.id, delegatable_only=True)
        result["agent_profiles"] = [
            {
                "value": a.agent_id,
                "label": a.name,
                "description": a.description,
                "role_kind": a.role_kind,
            }
            for a in visible_agents
        ]
    if "team_templates" in wanted:
        result["team_templates"] = []
    return result


async def _create_skill_binding(
    resources: ResourceRepository, user_id: str, skill: SkillDocument
) -> None:
    """Create or sync resource_binding so the skill is discoverable via @mention."""
    scope = ResourceScope(type=ResourceScopeType.USER, user_id=user_id)
    display_name = skill.name or skill.skill_id
    try:
        await resources.create_binding(
            kind="skill",
            name=display_name,
            slug=skill.skill_id,
            scope=scope,
            config={"skill_id": skill.skill_id},
        )
    except DuplicateResourceSlugError:
        existing = await resources.find_by_slug(scope, skill.skill_id, kind="skill")
        if existing is not None:
            updates: dict[str, Any] = {}
            if not existing.enabled:
                updates["enabled"] = 1
            if display_name and existing.name != display_name:
                updates["name"] = display_name
            if updates:
                await resources.update(existing.id, **updates)


async def _delete_skill_binding(resources: ResourceRepository, user_id: str, skill_id: str) -> None:
    """Remove the user-scope skill binding created at install time (if any)."""
    scope = ResourceScope(type=ResourceScopeType.USER, user_id=user_id)
    existing = await resources.find_by_slug(scope, skill_id)
    if existing is not None and existing.kind == "skill":
        await resources.delete(existing.id)


@router.post("/skills/install")
async def install_skill(
    request: Request,
    body: SkillInstallRequest,
    resources: ResourceRepository = Depends(get_resources),
    auth_ctx=Depends(require_user),
) -> dict:
    """Install a SKILL.md into the user's private skill space from text or URL."""
    _, user = auth_ctx
    content = body.content
    if not content and body.url:
        content = await _fetch_text(body.url)
    if not content:
        raise HTTPException(status_code=400, detail="content or url is required")
    storage_root = _storage_root(request)
    catalog = _skill_catalog(request)
    rev_repo = _user_skill_revisions(request)
    prev_digest: str | None = None
    try:
        target_skill_id, auto_generate_id = await resolve_skill_install_target(
            catalog,
            content,
            layer="user",
            owner_user_id=user.id,
            overwrite=body.overwrite,
        )
        if target_skill_id is not None:
            prev_state = await run_skill_io(
                _live_user_skill_state_sync, storage_root, user.id, target_skill_id
            )
            prev_digest = prev_state[1] if prev_state is not None else None
            await ensure_baseline_user_revision(
                storage_root,
                rev_repo,
                owner_user_id=user.id,
                skill_id=target_skill_id,
                source="upload_md",
            )
        skill = await run_skill_io(
            install_skill_from_text,
            storage_root,
            user.id,
            content,
            overwrite=body.overwrite,
            target_skill_id=target_skill_id,
            auto_generate_id=auto_generate_id,
        )
    except SkillNameConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SkillInstallError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        await sync_disk_skill_to_catalog(
            storage_root,
            catalog,
            layer="user",
            skill_id=skill.skill_id,
            owner_user_id=user.id,
            status="active",
        )
    except SkillNameConflictError as exc:
        if target_skill_id is None:
            with contextlib.suppress(SkillInstallError):
                await run_heavy_skill_io(delete_user_skill, storage_root, user.id, skill.skill_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await _create_skill_binding(resources, user.id, skill)
    new_state = await run_skill_io(
        _live_user_skill_state_sync, storage_root, user.id, skill.skill_id
    )
    new_digest = new_state[1] if new_state is not None else None
    if target_skill_id is None or (new_digest is not None and new_digest != prev_digest):
        await record_user_skill_revision(
            storage_root,
            rev_repo,
            owner_user_id=user.id,
            skill_id=skill.skill_id,
            source="upload_md",
            note="通过 Markdown 安装" if target_skill_id is None else "通过 Markdown 覆盖更新",
        )
    return {
        "skill": {
            "skill_id": skill.skill_id,
            "name": skill.name,
            "description": skill.description,
        }
    }


@router.post("/skills/install-file")
async def install_skill_file(
    request: Request,
    file: UploadFile = File(...),
    overwrite: bool = Query(False),
    resources: ResourceRepository = Depends(get_resources),
    auth_ctx=Depends(require_user),
) -> dict:
    """Install a skill from an uploaded .md file or .zip archive."""
    _, user = auth_ctx
    storage_root = _storage_root(request)
    filename = (file.filename or "").lower()
    catalog = _skill_catalog(request)
    rev_repo = _user_skill_revisions(request)
    rev_source = "upload_zip" if filename.endswith(".zip") else "upload_md"
    changed = True
    target_skill_id: str | None = None

    try:
        if filename.endswith(".zip"):
            data = await read_upload_bounded(file, _MAX_ZIP_SIZE)
            content, companions = await run_heavy_skill_io(_extract_user_zip_payload, data)
            target_skill_id, auto_generate_id = await resolve_skill_install_target(
                catalog,
                content,
                layer="user",
                owner_user_id=user.id,
                overwrite=overwrite,
            )
            if target_skill_id is not None:
                await ensure_baseline_user_revision(
                    storage_root,
                    rev_repo,
                    owner_user_id=user.id,
                    skill_id=target_skill_id,
                    source="upload_zip",
                )
            # Atomically installs SKILL.md and companions off the event loop.
            skill, changed = await run_heavy_skill_io(
                install_user_skill_package_sync,
                storage_root,
                user.id,
                content,
                companions,
                overwrite=overwrite,
                target_skill_id=target_skill_id,
                auto_generate_id=auto_generate_id,
            )
        elif filename.endswith(".md") or filename.endswith(".markdown"):
            raw = await read_upload_bounded(file, MAX_PACKAGE_BYTES)
            content = raw.decode("utf-8", errors="replace")
            target_skill_id, auto_generate_id = await resolve_skill_install_target(
                catalog,
                content,
                layer="user",
                owner_user_id=user.id,
                overwrite=overwrite,
            )
            prev_digest: str | None = None
            if target_skill_id is not None:
                prev_state = await run_skill_io(
                    _live_user_skill_state_sync, storage_root, user.id, target_skill_id
                )
                prev_digest = prev_state[1] if prev_state is not None else None
                await ensure_baseline_user_revision(
                    storage_root,
                    rev_repo,
                    owner_user_id=user.id,
                    skill_id=target_skill_id,
                    source="upload_md",
                )
            skill = await run_heavy_skill_io(
                install_skill_from_text,
                storage_root,
                user.id,
                content,
                overwrite=overwrite,
                target_skill_id=target_skill_id,
                auto_generate_id=auto_generate_id,
            )
            if target_skill_id is not None:
                new_state = await run_skill_io(
                    _live_user_skill_state_sync, storage_root, user.id, skill.skill_id
                )
                changed = new_state is not None and new_state[1] != prev_digest
        else:
            raise HTTPException(status_code=400, detail="unsupported file type: use .md or .zip")
    except UploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except SkillNameConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SkillInstallError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await file.close()

    try:
        await sync_disk_skill_to_catalog(
            storage_root,
            catalog,
            layer="user",
            skill_id=skill.skill_id,
            owner_user_id=user.id,
            status="active",
        )
    except SkillNameConflictError as exc:
        if target_skill_id is None:
            with contextlib.suppress(SkillInstallError):
                await run_heavy_skill_io(delete_user_skill, storage_root, user.id, skill.skill_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await _create_skill_binding(resources, user.id, skill)
    if changed:
        rev_note = (
            ("通过压缩包安装" if target_skill_id is None else "通过压缩包覆盖更新")
            if rev_source == "upload_zip"
            else ("通过 Markdown 安装" if target_skill_id is None else "通过 Markdown 覆盖更新")
        )
        await record_user_skill_revision(
            storage_root,
            rev_repo,
            owner_user_id=user.id,
            skill_id=skill.skill_id,
            source=rev_source,
            note=rev_note,
        )
    return {
        "skill": {
            "skill_id": skill.skill_id,
            "name": skill.name,
            "description": skill.description,
        }
    }


_MAX_ZIP_SIZE = MAX_ZIP_BYTES


def _extract_user_zip_payload(data: bytes) -> tuple[str, list[tuple[str, bytes]]]:
    """Validate and extract SKILL.md + companions from a zip archive with zip-bomb bounds."""
    return extract_skill_zip_payload(data, max_zip_bytes=_MAX_ZIP_SIZE)


@router.patch("/skills/{skill_id}/enabled")
async def set_user_skill_enabled(
    request: Request,
    skill_id: str,
    body: SkillEnabledBody,
    auth_ctx=Depends(require_user),
) -> dict:
    """Enable or disable a personal, platform, or community skill for the current user."""
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    catalog = _skill_catalog(request)
    prefs_repo = _user_skill_prefs(request)
    community_repo = getattr(request.app.state.container, "community_skills", None)
    storage_root = _storage_root(request)

    async def _has_user_skill() -> bool:
        if catalog is not None:
            row = await catalog.get(catalog_entry_key("user", skill_id, owner_user_id=user.id))
            if row is not None and row.status != "deleted":
                return True
        skill_file = user_skill_dir(storage_root, user.id, skill_id) / "SKILL.md"
        return bool(await run_skill_io(skill_file.is_file))

    async def _has_active_platform_skill() -> bool:
        if catalog is not None:
            row = await catalog.get(catalog_entry_key("platform", skill_id))
            return row is not None and row.status == "active" and row.visibility == "public"
        return False

    async def _has_published_community_skill() -> bool:
        if community_repo is None:
            return False
        return (await community_repo.get(skill_id)) is not None

    target_layer = body.layer
    if target_layer is None:
        if await _has_user_skill():
            target_layer = "user"
        elif await _has_active_platform_skill():
            target_layer = "platform"
        elif await _has_published_community_skill():
            target_layer = "community"
        else:
            raise HTTPException(status_code=404, detail="skill not found")
    elif target_layer == "user":
        if not await _has_user_skill():
            raise HTTPException(status_code=404, detail="user skill not found")
    elif target_layer == "platform":
        if not await _has_active_platform_skill():
            raise HTTPException(status_code=404, detail="platform skill not found")
    elif target_layer == "community" and not await _has_published_community_skill():
        raise HTTPException(status_code=404, detail="community skill not found")

    if prefs_repo is None:
        raise HTTPException(status_code=503, detail="user skill preferences unavailable")
    pref = await prefs_repo.set_enabled(user.id, skill_id, layer=target_layer, enabled=body.enabled)
    extra: dict[str, Any] = {}
    if target_layer == "community" and community_repo is not None:
        count = await prefs_repo.count_enabled_users(skill_id, layer="community")
        await community_repo.set_enabled_user_count(skill_id, count)
        extra["enabled_user_count"] = count
    setting_key = (
        user_setting_key(user.id, skill_id)
        if target_layer == "user"
        else f"pref:{user.id}:{target_layer}:{skill_id}"
    )
    return {
        "setting": {
            "setting_key": setting_key,
            "skill_id": skill_id,
            "layer": target_layer,
            "enabled": pref.enabled,
            "updated_at": pref.updated_at,
            "updated_by": user.id,
            **extra,
        }
    }


@router.delete("/skills/{skill_id}")
async def delete_skill(
    request: Request,
    skill_id: str,
    resources: ResourceRepository = Depends(get_resources),
    auth_ctx=Depends(require_user),
) -> dict:
    """Delete a user-layer skill directory and its resource binding."""
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
        await run_heavy_skill_io(delete_user_skill, _storage_root(request), user.id, skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SkillInstallError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    catalog = _skill_catalog(request)
    if catalog is not None:
        await catalog.set_status(
            catalog_entry_key("user", skill_id, owner_user_id=user.id), "deleted"
        )
    prefs_repo = _user_skill_prefs(request)
    if prefs_repo is not None:
        await prefs_repo.delete(user.id, skill_id, layer="user")
    rev_repo = _user_skill_revisions(request)
    if rev_repo is not None:
        await rev_repo.delete_all_for_skill(user.id, skill_id)
    await run_heavy_skill_io(
        purge_user_skill_revisions_disk, _storage_root(request), user.id, skill_id
    )
    await _delete_skill_binding(resources, user.id, skill_id)
    return {"ok": True}


def _require_platform_star_writer(user: Any) -> None:
    if not bool(user.is_active) or bool(user.is_banned):
        raise HTTPException(
            status_code=403,
            detail="account is not allowed to write Skill engagement",
        )


async def _require_platform_engagement_target(
    request: Request,
    user: Any,
    skill_id: str,
) -> SkillDocument:
    try:
        assert_valid_skill_id(skill_id)
        await _reject_unpublished_platform_skill(request, user, skill_id)
        skill = await run_skill_io(
            _resolve_skill_document,
            _storage_root(request),
            user.id,
            skill_id,
            "platform",
        )
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if skill.visibility != "public":
        raise HTTPException(status_code=404, detail="skill not found")
    return skill


def platform_engagement_repo(request: Request) -> PlatformEngagementRepository:
    repo = getattr(request.app.state.container, "platform_engagement", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="platform engagement unavailable")
    return repo


async def _check_platform_star_rate(request: Request, user_id: str) -> None:
    limiter = getattr(request.app.state.container, "community_star_rate_limiter", None)
    if limiter is None:
        raise HTTPException(status_code=503, detail="star rate limiter unavailable")
    if not await limiter.allow(f"platform:star:user:{user_id}"):
        raise HTTPException(status_code=429, detail="star write rate limit exceeded")


def _raise_platform_engagement(exc: PlatformEngagementError) -> None:
    raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/platform/skills/{skill_id}/star")
async def star_platform_skill(
    request: Request,
    skill_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    _require_platform_star_writer(user)
    await _check_platform_star_rate(request, user.id)
    await _require_platform_engagement_target(request, user, skill_id)
    try:
        starred, star_count = await platform_engagement_repo(request).put_star(skill_id, user.id)
    except PlatformEngagementError as exc:
        _raise_platform_engagement(exc)
        raise  # pragma: no cover
    return {"skill_id": skill_id, "starred": starred, "star_count": star_count}


@router.delete("/platform/skills/{skill_id}/star")
async def unstar_platform_skill(
    request: Request,
    skill_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    _require_platform_star_writer(user)
    await _check_platform_star_rate(request, user.id)
    await _require_platform_engagement_target(request, user, skill_id)
    try:
        starred, star_count = await platform_engagement_repo(request).delete_star(skill_id, user.id)
    except PlatformEngagementError as exc:
        _raise_platform_engagement(exc)
        raise  # pragma: no cover
    return {"skill_id": skill_id, "starred": starred, "star_count": star_count}


@router.get("/skills")
async def list_skill_documents(
    request: Request,
    include_deleted: bool = Query(False),
    include_versions: bool = Query(False),
    auth_ctx=Depends(require_user),
) -> dict:
    """SKILL.md catalog for the current user (platform + user + enabled community, DB hot-path)."""
    _, user = auth_ctx
    root = _storage_root(request)
    container = request.app.state.container

    # Per-user runtime stats (use_count / success_rate) to annotate the catalog.
    usage_repo = container.skill_usage
    usage_map = {}
    if usage_repo is not None:
        usage_map = {item.skill_id: item for item in await usage_repo.list_for_user(user.id)}

    def _usage_fields(sid: str) -> dict[str, Any]:
        usage = usage_map.get(sid)
        if usage is None:
            return {"use_count": 0, "success_rate": None, "last_used_at": None}
        return {
            "use_count": usage.use_count,
            "success_rate": round(usage.success_rate, 4),
            "last_used_at": usage.last_used_at,
        }

    is_admin = _is_skill_admin(user)

    catalog = _skill_catalog(request)
    if catalog is None:
        raise HTTPException(status_code=503, detail="skill catalog unavailable")
    prefs_repo = _user_skill_prefs(request)
    user_prefs = await prefs_repo.list_all_for_user(user.id) if prefs_repo is not None else {}

    engagement = platform_engagement_repo(request)
    await engagement.ensure_forks_synced(root)
    platform_copy_counts = await engagement.list_copy_counts()
    platform_star_counts = await engagement.list_star_counts()
    platform_starred = await engagement.starred_ids(user.id)

    items: list[dict[str, Any]] = []
    pack_owned = official_pack_skill_ids()

    if catalog is not None:
        platform_rows = await catalog.list_by_layer(
            "platform",
            include_deleted=include_deleted and is_admin,
        )
        user_rows = await catalog.list_by_layer(
            "user",
            owner_user_id=user.id,
            include_deleted=False,
        )
        enabled_comm_ids = {
            sid
            for (pref_layer, sid), flag in user_prefs.items()
            if pref_layer == "community" and flag
        }
        forked_comm_ids: set[str] = set()
        user_forks_by_origin: dict[str, str] = {}
        for row in user_rows:
            parsed = parse_forked_from(row.forked_from)
            if parsed is not None:
                if parsed[0] in {"public", "platform"}:
                    user_forks_by_origin[parsed[1]] = row.skill_id
                elif parsed[0] == "community":
                    forked_comm_ids.add(parsed[1])

        needed_comm_ids = sorted(enabled_comm_ids | forked_comm_ids)
        community_rows = (
            list((await catalog.list_by_ids("community", needed_comm_ids)).values())
            if needed_comm_ids
            else []
        )
        platform_by_id = {row.skill_id: row for row in platform_rows if row.status != "deleted"}
        community_by_id = {row.skill_id: row for row in community_rows if row.status == "published"}

        active_platform_rows = [
            row
            for row in platform_rows
            if row.skill_id not in pack_owned and row.status != "deleted"
        ]
        versions_by_user_skill: dict[str, list[str]] = {}
        if include_versions and user_rows:
            versions_by_user_skill = await run_skill_io(
                lambda: {
                    row.skill_id: list_user_skill_versions(root, user.id, row.skill_id)
                    for row in user_rows
                }
            )

        for row in active_platform_rows:
            sid = row.skill_id
            global_enabled = row.status == "active"
            if not global_enabled and not is_admin:
                continue
            user_enabled = user_prefs.get(("platform", sid), True)
            effective_enabled = global_enabled and user_enabled
            item: dict[str, Any] = {
                "skill_id": sid,
                "name": row.name,
                "description": row.description,
                "version": row.version,
                "priority": row.priority,
                "forked_from": row.forked_from,
                "layer": "platform",
                "tags": list(row.tags),
                "visibility": row.visibility,
                "enabled": effective_enabled,
                "global_enabled": global_enabled,
                "user_enabled": user_enabled,
                "is_system_template": row.is_system_template or is_system_template(sid),
                "has_companions": row.has_companions,
                "updated_at": row.updated_at or None,
                **_usage_fields(sid),
            }
            item["copy_count"] = platform_copy_counts.get(sid, 0)
            item["star_count"] = platform_star_counts.get(sid, 0)
            item["starred"] = sid in platform_starred
            fork_id = user_forks_by_origin.get(sid)
            item["forked"] = fork_id is not None
            if fork_id:
                item["user_fork_id"] = fork_id
            items.append(item)

        for row in user_rows:
            sid = row.skill_id
            if sid in pack_owned or row.status != "active":
                continue
            enabled = user_prefs.get(("user", sid), True) is not False
            item = {
                "skill_id": sid,
                "name": row.name,
                "description": row.description,
                "version": row.version,
                "priority": row.priority,
                "forked_from": row.forked_from,
                "layer": "user",
                "tags": list(row.tags),
                "visibility": row.visibility,
                "enabled": enabled,
                "has_companions": row.has_companions,
                "versions": versions_by_user_skill.get(sid, []),
                "updated_at": row.updated_at or None,
                **_usage_fields(sid),
            }
            parsed = parse_forked_from(row.forked_from)
            if parsed is not None:
                origin_layer, origin_id, origin_ver = parsed
                upstream = (
                    community_by_id.get(origin_id)
                    if origin_layer == "community"
                    else platform_by_id.get(origin_id)
                )
                if upstream is not None:
                    item["upstream_version"] = upstream.version
                    try:
                        item["behind_upstream"] = parse_semver(upstream.version) > parse_semver(
                            origin_ver
                        )
                    except SkillVersionError:
                        item["behind_upstream"] = False
            items.append(item)

        # Directly-enabled community skills (default OFF; opt-in via layer='community').
        if enabled_comm_ids:
            community_repo = getattr(container, "community_skills", None)
            listings_by_id = (
                await community_repo.list_by_ids(enabled_comm_ids)
                if community_repo is not None
                else {}
            )
            for row in community_rows:
                sid = row.skill_id
                if row.status != "published" or sid not in enabled_comm_ids:
                    continue
                listing = listings_by_id.get(sid)
                items.append(
                    {
                        "skill_id": sid,
                        "name": row.name,
                        "description": row.description,
                        "version": row.version,
                        "priority": row.priority,
                        "forked_from": row.forked_from,
                        "layer": "community",
                        "tags": list(row.tags),
                        "visibility": row.visibility,
                        "enabled": True,
                        "global_enabled": True,
                        "user_enabled": True,
                        "has_companions": row.has_companions,
                        "publisher_user_id": (
                            listing.publisher_user_id if listing is not None else row.owner_user_id
                        ),
                        "publisher_username": (
                            listing.publisher_username if listing is not None else ""
                        ),
                        "copy_count": listing.copy_count if listing is not None else 0,
                        "star_count": listing.star_count if listing is not None else 0,
                        "enabled_user_count": (
                            listing.enabled_user_count if listing is not None else 0
                        ),
                        "updated_at": (
                            row.updated_at or (listing.updated_at if listing is not None else None)
                        ),
                        **_usage_fields(sid),
                    }
                )

        if include_deleted and is_admin:
            for row in platform_rows:
                if row.status == "deleted":
                    items.append(
                        {
                            "skill_id": row.skill_id,
                            "name": row.name or row.skill_id,
                            "description": row.description,
                            "version": row.version,
                            "priority": row.priority,
                            "forked_from": row.forked_from,
                            "layer": "platform",
                            "tags": list(row.tags),
                            "visibility": row.visibility,
                            "enabled": False,
                            "global_enabled": False,
                            "user_enabled": False,
                            "deleted": True,
                            "is_system_template": row.is_system_template
                            or is_system_template(row.skill_id),
                            "forked": row.skill_id in user_forks_by_origin,
                            "user_fork_id": user_forks_by_origin.get(row.skill_id),
                            "updated_at": row.updated_at or None,
                            **_usage_fields(row.skill_id),
                        }
                    )
        return {"items": items, "total": len(items)}


@router.post("/skills/{skill_id}/fork")
async def fork_skill(
    request: Request,
    skill_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    """Fork a platform skill into the user layer (`forked_from` provenance)."""
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
        await _reject_unpublished_platform_skill(request, user, skill_id)
        skill = await run_heavy_skill_io(
            fork_skill_to_user,
            _storage_root(request),
            user.id,
            skill_id,
            include_disabled=_is_skill_admin(user),
        )
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SkillVersionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await sync_disk_skill_to_catalog(
        _storage_root(request),
        _skill_catalog(request),
        layer="user",
        skill_id=skill.skill_id,
        owner_user_id=user.id,
        status="active",
    )
    await record_user_skill_revision(
        _storage_root(request),
        _user_skill_revisions(request),
        owner_user_id=user.id,
        skill_id=skill.skill_id,
        source="fork",
        note=f"复制自平台技能 {skill_id}",
    )
    engagement = platform_engagement_repo(request)
    await engagement.record_fork(skill_id, user.id)
    copy_count = await engagement.copy_count(skill_id)
    return {
        "skill": {
            "skill_id": skill.skill_id,
            "name": skill.name,
            "version": skill.version,
            "forked_from": skill.forked_from,
            "layer": "user",
            "copy_count": copy_count,
        }
    }


@router.get("/skills/{skill_id}/versions/{version}")
async def get_skill_version(
    request: Request,
    skill_id: str,
    version: str,
    auth_ctx=Depends(require_user),
) -> dict:
    """Return a user-layer snapshot and its unified diff against the current SKILL.md."""
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
        view = await run_skill_io(
            get_user_skill_version_view, _storage_root(request), user.id, skill_id, version
        )
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SkillVersionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "skill_id": view.skill_id,
        "version": view.version,
        "current_version": view.current_version,
        "is_current": view.is_current,
        "content": view.content,
        "body": view.body,
        "name": view.name,
        "description": view.description,
        "diff_vs_current": view.diff_vs_current,
    }


@router.get("/skills/{skill_id}/revisions")
async def list_user_skill_revisions(
    request: Request,
    skill_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    """List archived whole-package revisions for one of the current user's personal skills."""
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    revisions = _user_skill_revisions(request)
    if revisions is None:
        raise HTTPException(status_code=503, detail="user skill revisions unavailable")
    current = await run_skill_io(
        _live_user_skill_state_sync, _storage_root(request), user.id, skill_id
    )
    if current is None:
        raise HTTPException(status_code=404, detail="skill not found")
    current_version, current_digest = current
    items = await revisions.list_revisions(user.id, skill_id)
    current_rev_id = _current_user_revision_id(items, current_version, current_digest)
    return {
        "skill_id": skill_id,
        "current_version": current_version,
        "current_digest": current_digest,
        "items": [rev.to_dict(is_current=(rev.revision_id == current_rev_id)) for rev in items],
        "total": len(items),
    }


@router.get("/skills/{skill_id}/revisions/{revision_id}/diff")
async def get_user_skill_revision_diff(
    request: Request,
    skill_id: str,
    revision_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    """Compare one archived personal skill revision against the active package."""
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    revisions = _user_skill_revisions(request)
    if revisions is None:
        raise HTTPException(status_code=503, detail="user skill revisions unavailable")
    current = await run_skill_io(
        _live_user_skill_state_sync, _storage_root(request), user.id, skill_id
    )
    if current is None:
        raise HTTPException(status_code=404, detail="skill not found")
    current_version, current_digest = current
    found = await revisions.get_revision(user.id, skill_id, revision_id)
    if found is None:
        raise HTTPException(status_code=404, detail="revision not found")
    all_revs = await revisions.list_revisions(user.id, skill_id)
    current_rev_id = _current_user_revision_id(all_revs, current_version, current_digest)
    try:
        diff = await run_heavy_skill_io(compute_user_revision_diff, _storage_root(request), found)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="revision archive not found") from exc
    except SkillPackageWriteError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return diff.to_dict(is_current=(found.revision_id == current_rev_id))


@router.post("/skills/{skill_id}/revisions/{revision_id}/rollback")
async def rollback_user_skill_to_revision(
    request: Request,
    skill_id: str,
    revision_id: str,
    resources: ResourceRepository = Depends(get_resources),
    auth_ctx=Depends(require_user),
) -> dict:
    """Atomically restore a historical personal skill revision as a new patch version."""
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    revisions = _user_skill_revisions(request)
    if revisions is None:
        raise HTTPException(status_code=503, detail="user skill revisions unavailable")
    storage_root = _storage_root(request)
    current = await run_skill_io(_live_user_skill_state_sync, storage_root, user.id, skill_id)
    if current is None:
        raise HTTPException(status_code=404, detail="skill not found")
    current_version, current_digest = current
    found = await revisions.get_revision(user.id, skill_id, revision_id)
    if found is None:
        raise HTTPException(status_code=404, detail="revision not found")
    try:
        _, restored_name = await run_skill_io(read_user_revision_identity, storage_root, found)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="revision archive not found") from exc
    except (SkillInstallError, SkillPackageWriteError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    catalog = _skill_catalog(request)
    if catalog is not None:
        conflict = await catalog.find_by_name(
            restored_name or skill_id,
            layer="user",
            owner_user_id=user.id,
            exclude_skill_id=skill_id,
        )
        if conflict is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"个人技能库已存在同名技能「{restored_name or skill_id}」"
                    f"（ID: {conflict.skill_id}），请先重命名或删除冲突项后再回滚"
                ),
            )

    existing_revs = await revisions.list_revisions(user.id, skill_id)
    if _current_user_revision_id(existing_revs, current_version, current_digest) is None:
        await record_user_skill_revision(
            storage_root,
            revisions,
            owner_user_id=user.id,
            skill_id=skill_id,
            source="rollback",
            note="回滚前自动快照",
        )

    try:
        restored = await run_heavy_skill_io(rollback_user_skill_revision_sync, storage_root, found)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="revision archive not found") from exc
    except (SkillInstallError, SkillPackageWriteError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await sync_disk_skill_to_catalog(
        storage_root,
        catalog,
        layer="user",
        skill_id=restored.skill_id,
        owner_user_id=user.id,
        status="active",
    )
    await _create_skill_binding(resources, user.id, restored)
    new_rev = await record_user_skill_revision(
        storage_root,
        revisions,
        owner_user_id=user.id,
        skill_id=restored.skill_id,
        source="rollback",
        note=f"回滚至 v{found.version}",
    )
    return {
        "skill": {
            "skill_id": restored.skill_id,
            "name": restored.name,
            "version": restored.version,
            "description": restored.description,
        },
        "revision_id": new_rev.revision_id if new_rev is not None else None,
        "restored_from_revision_id": found.revision_id,
        "restored_from_version": found.version,
    }


@router.get("/skills/{skill_id}/fork_status")
async def skill_fork_status(
    request: Request,
    skill_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    """Report whether the user fork lags the platform upstream, with a diff."""
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        status = await run_skill_io(fork_status, _storage_root(request), user.id, skill_id)
    except SkillVersionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "skill_id": status.skill_id,
        "forked_from_version": status.forked_from_version,
        "upstream_version": status.upstream_version,
        "behind": status.behind,
        "diff": status.diff,
    }


class SkillChangeRequestCreate(BaseModel):
    reason: str = Field(default="", max_length=2000)


@router.get("/skills/change-requests")
async def list_my_skill_change_requests(
    request: Request,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth_ctx=Depends(require_user),
) -> dict:
    """当前用户提交的平台技能变更请求。"""
    _, user = auth_ctx
    repo = request.app.state.container.skill_change_requests
    items = await repo.list(user_id=user.id, limit=limit, offset=offset)
    total = await repo.count(user_id=user.id)
    return {
        "items": [item.to_public_dict() for item in items],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/skills/change-requests/{request_id}")
async def get_my_skill_change_request(
    request: Request,
    request_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    """查看自己提交的变更请求详情（含 proposed_content 和平台原始内容）。"""
    from core.skills.versioning import _platform_skill

    _, user = auth_ctx
    repo = request.app.state.container.skill_change_requests
    cr = await repo.find(request_id)
    if cr is None or cr.user_id != user.id:
        raise HTTPException(status_code=404, detail="change request not found")

    storage_root = _storage_root(request)

    def _read_base() -> str:
        platform_skill = _platform_skill(storage_root, cr.skill_id)
        if platform_skill is not None:
            return platform_skill.path.read_text(encoding="utf-8")
        return ""

    base_content = await run_skill_io(_read_base)
    return {
        "request": cr.to_public_dict(include_content=True),
        "base_content": base_content,
    }


@router.post("/skills/{skill_id}/change-requests")
async def submit_skill_change_request(
    request: Request,
    skill_id: str,
    body: SkillChangeRequestCreate,
    auth_ctx=Depends(require_user),
) -> dict:
    """把个人 fork 与平台版本的 diff + 理由提交为变更请求（PR 式回馈）。"""
    from core.skills.change_requests import build_change_request_payload, platform_id_for_user_fork

    _, user = auth_ctx
    storage_root = _storage_root(request)
    try:
        assert_valid_skill_id(skill_id)
        base_version, proposed, diff, target_platform_id = await run_skill_io(
            lambda: (
                *build_change_request_payload(storage_root, user.id, skill_id),
                platform_id_for_user_fork(storage_root, user.id, skill_id),
            )
        )
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SkillVersionError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not diff.strip():
        raise HTTPException(status_code=400, detail="fork has no changes against platform")

    repo = request.app.state.container.skill_change_requests
    created = await repo.create(
        skill_id=target_platform_id,
        user_id=user.id,
        base_version=base_version,
        proposed_content=proposed,
        diff=diff,
        reason=body.reason.strip(),
    )
    return {"request": created.to_public_dict()}


_MAX_COMPANION_PREVIEW_BYTES = MAX_COMPANION_PREVIEW_BYTES


def _skill_candidates(
    root: str,
    user_id: str,
    layer: str | None,
    *,
    include_disabled: bool = False,
) -> list[SkillSummary]:
    if layer == "platform":
        skills = list(load_skills(root, include_disabled=include_disabled))
    else:
        skills = list(load_skills(root, user_id=user_id, include_disabled=include_disabled))
    return [
        skill for skill in skills if not is_plugin_pack_skill_path(skill.path, storage_root=root)
    ]


async def _describe_skill_requirements(
    request: Request, skill: SkillDocument, *, user_id: str
) -> list[dict[str, Any]]:
    """Static view of ``requires.resources[]`` for the detail page (no mounting)."""
    if not skill.requires:
        return []
    resolver = request.app.state.container.resource_resolver
    out: list[dict[str, Any]] = []
    for req in skill.requires:
        binding = await resolver.find_accessible_by_slug(req.slug, user_id=user_id, kind=req.kind)
        available = binding is not None and binding.kind == req.kind and binding.enabled
        item: dict[str, Any] = {
            "kind": req.kind,
            "slug": req.slug,
            "optional": req.optional,
            "available": available,
        }
        if req.reason:
            item["reason"] = req.reason
        if available and binding is not None:
            item["resource_id"] = binding.id
            item["resource_name"] = binding.name
        out.append(item)
    return out


def _resolve_skill_document(
    root: str,
    user_id: str,
    skill_id: str,
    layer: str | None,
    *,
    include_disabled: bool = False,
) -> SkillDocument:
    for skill in _skill_candidates(
        root,
        user_id,
        layer,
        include_disabled=include_disabled,
    ):
        if skill.skill_id == skill_id:
            return load_skill_file(skill.path)
    raise HTTPException(status_code=404, detail="skill not found")


def _read_companion_text(skill_dir: Path, rel_path: str) -> str:
    """Read a listed companion as UTF-8 text; reject traversal / binary / oversized."""
    normalized = rel_path.strip().replace("\\", "/")
    if not normalized or normalized.startswith("/") or ".." in Path(normalized).parts:
        raise HTTPException(status_code=400, detail="invalid companion path")
    allowed = {item["path"] for item in list_skill_companions(skill_dir)}
    if normalized not in allowed:
        raise HTTPException(status_code=404, detail="companion not found")
    skill_root = skill_dir.resolve()
    target = (skill_dir / normalized).resolve()
    if not target.is_relative_to(skill_root) or not target.is_file():
        raise HTTPException(status_code=404, detail="companion not found")
    if target.stat().st_size > _MAX_COMPANION_PREVIEW_BYTES:
        raise HTTPException(status_code=413, detail="companion too large to preview")
    data = target.read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=415, detail="companion is not text") from exc


@router.get("/skills/{skill_id}/companions/content")
async def get_skill_companion_content(
    request: Request,
    skill_id: str,
    path: str = Query(..., min_length=1, description="Relative path under the skill package"),
    layer: str | None = None,
    auth_ctx=Depends(require_user),
) -> dict:
    """Return UTF-8 text content of a skill companion file for UI preview."""
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    storage_root = _storage_root(request)
    is_admin = _is_skill_admin(user)
    if layer == "community":
        comm_repo = getattr(request.app.state.container, "community_skills", None)
        if (
            comm_repo is None
            or await comm_repo.get(skill_id, include_all_statuses=is_admin) is None
        ):
            raise HTTPException(status_code=404, detail="skill not found")

    def _read_sync() -> tuple[str, str, str]:
        if layer == "community":
            try:
                skill = load_community_skill(storage_root, skill_id, include_quarantine=is_admin)
            except CommunitySkillError as exc:
                raise HTTPException(status_code=404, detail="skill not found") from exc
            resolved_layer = "community"
        else:
            skill = _resolve_skill_document(
                storage_root,
                user.id,
                skill_id,
                layer,
                include_disabled=is_admin,
            )
            skill_root = user_skill_dir(storage_root, user.id, skill.skill_id)
            resolved_layer = "user" if skill_root in skill.path.parents else "platform"
        return skill.skill_id, resolved_layer, _read_companion_text(skill.path.parent, path)

    resolved_id, resolved_layer, content = await run_skill_io(_read_sync)
    if resolved_layer == "platform":
        await _reject_unpublished_platform_skill(request, user, resolved_id)
    return {
        "skill_id": resolved_id,
        "path": path.strip().replace("\\", "/"),
        "content": content,
    }


@router.get("/skills/{skill_id}")
async def get_skill_detail(
    request: Request,
    skill_id: str,
    layer: str | None = None,
    auth_ctx=Depends(require_user),
) -> dict:
    """Get full SKILL.md content and metadata for a specific skill.

    ``layer`` query param controls which layer to read:
    - ``platform``: read from platform roots only (config/public/plugins)
    - ``user`` or omitted: use the standard dedup merge (user overrides platform)

    NOTE: This catch-all route MUST be registered after all fixed-path
    ``/skills/<literal>`` routes (proposals, change-requests, etc.) so that
    FastAPI does not shadow them with the ``{skill_id}`` parameter.
    """
    _, user = auth_ctx
    root = _storage_root(request)
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    is_admin = _is_skill_admin(user)

    def _load_detail_sync():
        if layer == "community":
            try:
                skill = load_community_skill(root, skill_id, include_quarantine=is_admin)
            except CommunitySkillError as exc:
                raise HTTPException(status_code=404, detail="skill not found") from exc
            resolved_layer = "community"
        else:
            skill = _resolve_skill_document(
                root,
                user.id,
                skill_id,
                layer,
                include_disabled=is_admin,
            )
            skill_root = user_skill_dir(root, user.id, skill.skill_id)
            resolved_layer = "user" if skill_root in skill.path.parents else "platform"
        companions = list_skill_companions(skill.path.parent)
        try:
            skill_md_size = skill.path.stat().st_size
        except OSError:
            skill_md_size = 0
        updated_at = package_updated_at(skill.path.parent)
        fork_id = (
            find_user_fork_id(root, user.id, "public", skill.skill_id)
            if resolved_layer == "platform"
            else None
        )
        versions = (
            list_user_skill_versions(root, user.id, skill.skill_id)
            if resolved_layer == "user"
            else []
        )
        fstatus = (
            fork_status(root, user.id, skill.skill_id)
            if resolved_layer == "user" and skill.forked_from
            else None
        )
        return (
            skill,
            resolved_layer,
            companions,
            skill_md_size,
            updated_at,
            fork_id,
            versions,
            fstatus,
        )

    if layer == "community":
        comm_repo = getattr(request.app.state.container, "community_skills", None)
        if (
            comm_repo is None
            or await comm_repo.get(skill_id, include_all_statuses=is_admin) is None
        ):
            raise HTTPException(status_code=404, detail="skill not found")
    (
        skill,
        resolved_layer,
        companions,
        skill_md_size,
        updated_at,
        fork_id,
        versions,
        fstatus,
    ) = await run_skill_io(_load_detail_sync)
    if resolved_layer == "platform":
        await _reject_unpublished_platform_skill(request, user, skill.skill_id)
    prefs_repo = _user_skill_prefs(request)
    pref = (
        await prefs_repo.get(user.id, skill.skill_id, layer=resolved_layer)
        if prefs_repo is not None and resolved_layer in {"platform", "user", "community"}
        else None
    )
    result: dict[str, Any] = {
        "skill_id": skill.skill_id,
        "name": skill.name,
        "description": skill.description,
        "body": skill.body,
        "version": skill.version,
        "priority": skill.priority,
        "forked_from": skill.forked_from,
        "layer": resolved_layer,
        "tags": skill.tags,
        "triggers": skill.triggers,
        "visibility": skill.visibility,
        "path": f"/skills/{resolved_layer}/{skill.skill_id}/SKILL.md",
        "skill_md_size": skill_md_size,
        # L3 progressive disclosure: non-SKILL.md files under the skill package.
        "companions": companions,
        "updated_at": updated_at,
        # Skill × MCP (5.7f): declared resource dependencies + whether this
        # deployment has a matching enabled resource the viewer can reach.
        "requires": await _describe_skill_requirements(request, skill, user_id=user.id),
    }
    if resolved_layer == "platform":
        catalog = _skill_catalog(request)
        cat_row = (
            await catalog.get(catalog_entry_key("platform", skill.skill_id))
            if catalog is not None
            else None
        )
        global_enabled = (
            cat_row.status == "active"
            if cat_row is not None
            else not skill.path.resolve().is_relative_to(
                platform_disabled_skills_root(root).resolve()
            )
        )
        user_enabled = bool(pref.enabled) if pref is not None else True
        result["global_enabled"] = global_enabled
        result["user_enabled"] = user_enabled
        result["enabled"] = global_enabled and user_enabled
        result["is_system_template"] = is_system_template(skill.skill_id)
        result["forked"] = fork_id is not None
        if fork_id:
            result["user_fork_id"] = fork_id
        if skill.visibility == "public":
            engagement = platform_engagement_repo(request)
            await engagement.ensure_forks_synced(root)
            result["copy_count"] = await engagement.copy_count(skill.skill_id)
            result["star_count"] = await engagement.star_count(skill.skill_id)
            result["starred"] = await engagement.has_star(skill.skill_id, user.id)
    elif resolved_layer == "community":
        result["enabled"] = bool(pref.enabled) if pref is not None else False
        result["user_enabled"] = result["enabled"]
        result["global_enabled"] = True
    if resolved_layer == "user":
        user_enabled = bool(pref.enabled) if pref is not None else True
        rev_repo = _user_skill_revisions(request)
        revision_count = (
            await rev_repo.count_for_skill(user.id, skill.skill_id) if rev_repo is not None else 0
        )
        result["enabled"] = user_enabled
        result["versions"] = versions
        result["revision_count"] = revision_count
        if fstatus is not None:
            result["upstream_version"] = fstatus.upstream_version
            result["behind_upstream"] = fstatus.behind
    return result


@router.post("/oauth/{resource_id}/authorize")
async def oauth_authorize(
    request: Request,
    response: Response,
    resource_id: str,
    resources: ResourceRepository = Depends(get_resources),
    secrets: ResourceSecretStore = Depends(get_secrets),
    auth_ctx=Depends(require_user),
) -> dict:
    """Build the provider authorize URL and stash CSRF/lookup state."""
    import time

    from apps.web_api.url_safety import UnsafeUrlError, assert_public_http_url

    _, user = auth_ctx
    agents = await request.app.state.container.agent_catalog.list_visible(user.id)
    binding = await _get_binding_or_404(
        resources,
        resource_id,
        agents=agents,
        official_catalog=get_resource_catalog(request),
    )
    if binding.kind == "agent_profile":
        raise HTTPException(
            status_code=400,
            detail="agent_profile is read-only in resource center; update via /api/agents",
        )
    await _check_resource_access(binding, user, write=True, request=request)
    authorize_url = str(binding.config.get("authorize_url") or "")
    token_url = str(binding.config.get("token_url") or "")
    client_id = str(binding.config.get("client_id") or "")
    if not authorize_url or not client_id:
        raise HTTPException(status_code=400, detail="resource is not configured for OAuth")
    try:
        assert_public_http_url(authorize_url, resolve_dns=False)
        if token_url:
            assert_public_http_url(token_url, resolve_dns=False)
    except UnsafeUrlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state = _secrets.token_urlsafe(32)
    redirect_uri = _oauth_redirect_uri(request)
    now = datetime.now(UTC)
    with contextlib.suppress(Exception):
        await secrets.delete_expired_by_prefix(
            _OAUTH_STATE_PREFIX,
            older_than_iso=(now - timedelta(seconds=_OAUTH_STATE_TTL_SECONDS * 2)).isoformat(),
        )
    await secrets.put(
        {
            "resource_id": resource_id,
            "user_id": user.id,
            "redirect_uri": redirect_uri,
            "created_at": now.isoformat(),
            "expires_at": str(int(time.time()) + _OAUTH_STATE_TTL_SECONDS),
        },
        owner_user_id=user.id,
        ref=f"{_OAUTH_STATE_PREFIX}{state}",
    )
    scopes = binding.config.get("scopes") or []
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
    }
    if isinstance(scopes, list) and scopes:
        params["scope"] = " ".join(str(s) for s in scopes)
    url = f"{authorize_url}?{urlencode(params)}"
    set_oauth_flow_cookie(request, response, state=state, user_id=user.id)
    return {"authorize_url": url, "state": state}


@router.get("/oauth/callback")
async def oauth_callback(
    request: Request,
    code: str = Query(...),
    state: str = Query(...),
    resources: ResourceRepository = Depends(get_resources),
    secrets: ResourceSecretStore = Depends(get_secrets),
) -> HTMLResponse:
    """Exchange the auth code for tokens and attach them to the resource."""
    import time

    from core.session.ids import AuthSessionId

    from apps.web_api.auth_cookie import session_credential

    caller_token = session_credential(request)
    caller = (
        await request.app.state.container.auth.resolve_user(AuthSessionId(caller_token))
        if caller_token and caller_token.startswith("session_")
        else None
    )
    if caller is None:
        raise HTTPException(status_code=401, detail="authentication required")

    state_ref = f"{_OAUTH_STATE_PREFIX}{state}"
    pop = getattr(secrets, "pop", None)
    if callable(pop):
        stored = await pop(state_ref)
    else:
        stored = await secrets.get(state_ref)
        await secrets.delete(state_ref)
    if not stored:
        raise HTTPException(status_code=400, detail="invalid or expired oauth state")
    expires_raw = stored.get("expires_at")
    if expires_raw is not None:
        try:
            if int(expires_raw) <= int(time.time()):
                raise HTTPException(status_code=400, detail="invalid or expired oauth state")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid or expired oauth state") from exc
    created_raw = str(stored.get("created_at") or "").strip()
    if created_raw:
        try:
            created_at = datetime.fromisoformat(created_raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid oauth state") from exc
        if (datetime.now(UTC) - created_at).total_seconds() > _OAUTH_STATE_TTL_SECONDS:
            raise HTTPException(status_code=400, detail="oauth state expired")
    state_user_id = str(stored.get("user_id") or "")
    if not state_user_id or caller.id != state_user_id:
        raise HTTPException(status_code=403, detail="oauth state does not match current user")
    if not verify_oauth_flow_cookie(request, state=state, user_id=state_user_id):
        raise HTTPException(status_code=403, detail="oauth callback browser binding mismatch")
    resource_id = str(stored.get("resource_id") or "")
    binding = await _get_binding_or_404(
        resources,
        resource_id,
        official_catalog=get_resource_catalog(request),
    )
    await _check_resource_access(binding, caller, write=True, request=request)
    token_url = str(binding.config.get("token_url") or "")
    client_id = str(binding.config.get("client_id") or "")
    if not token_url or not client_id:
        raise HTTPException(status_code=400, detail="resource is not configured for OAuth")
    existing = await secrets.get(binding.credentials_ref) if binding.credentials_ref else None
    client_secret = str((existing or {}).get("client_secret") or "")
    tokens = await _exchange_oauth_code(
        token_url=token_url,
        code=code,
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=str(stored.get("redirect_uri") or _oauth_redirect_uri(request)),
    )
    credentials_ref = await secrets.merge(
        binding.credentials_ref,
        {k: str(v) for k, v in tokens.items() if v is not None},
        owner_user_id=binding.scope.user_id,
    )
    if binding.credentials_ref != credentials_ref:
        await resources.update(resource_id, credentials_ref=credentials_ref)
    await resources.set_health(
        resource_id,
        status=ResourceHealthStatus.OK,
        message="OAuth authorized",
    )
    resp = _oauth_done_response(
        request_locale(request), target_origin=_oauth_postmessage_origin(request)
    )
    clear_oauth_flow_cookie(request, resp)
    return resp


@router.get("/runtime-packages")
async def list_runtime_packages_catalog(auth_ctx=Depends(require_user)) -> dict:
    """门户「软件工具」：返回沙箱预装科学包目录，不进入 ResourceBinding。"""
    del auth_ctx
    catalog = load_runtime_package_catalog()
    return {
        "groups": [{"id": group_id, "title": title} for group_id, title in catalog.groups.items()],
        "categories": [
            {"id": category_id, "title": title} for category_id, title in catalog.categories.items()
        ],
        "items": [
            {
                "name": package.name,
                "display_name": package.display_name,
                "group": package.group,
                "category": package.category,
                "summary": package.summary,
                "doc_url": package.doc_url,
            }
            for package in catalog.packages
        ],
    }


@router.get("/{resource_id}")
async def get_resource(
    request: Request,
    resource_id: str,
    resources: ResourceRepository = Depends(get_resources),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    agents = await request.app.state.container.agent_catalog.list_visible(user.id)
    binding = await _get_binding_or_404(
        resources,
        resource_id,
        storage_root=_storage_root(request),
        user_id=user.id,
        agents=agents,
        skill_catalog=_skill_catalog(request),
        user_skill_prefs=_user_skill_prefs(request),
        community_skills=getattr(request.app.state.container, "community_skills", None),
        official_catalog=get_resource_catalog(request),
    )
    await _check_resource_access(binding, user, request=request)
    return {"resource": _public_payload(binding)}


@router.patch("/{resource_id}")
async def update_resource(
    request: Request,
    resource_id: str,
    body: ResourcePatchRequest,
    resources: ResourceRepository = Depends(get_resources),
    secrets: ResourceSecretStore = Depends(get_secrets),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    agents = await request.app.state.container.agent_catalog.list_visible(user.id)
    binding = await _get_binding_or_404(
        resources,
        resource_id,
        agents=agents,
        official_catalog=get_resource_catalog(request),
    )
    if binding.kind == "agent_profile":
        raise HTTPException(
            status_code=400,
            detail="agent_profile is read-only in resource center; update via /api/agents",
        )
    if is_pack_owned_binding(binding):
        raise HTTPException(
            status_code=400,
            detail="plugin-pack managed resources must be updated via /api/resources/plugin-packs",
        )
    await _check_resource_access(binding, user, write=True, request=request)
    fields: dict[str, Any] = {}
    if body.name is not None:
        fields["name"] = body.name
    if body.enabled is not None:
        fields["enabled"] = int(body.enabled)
    if body.config is not None:
        merged_config = dict(body.config)
        fields["config"] = json.dumps(merged_config)
        fields["health_status"] = ResourceHealthStatus.UNKNOWN.value
        fields["health_message"] = None
        if resolve_mcp_binding(binding) is not None:
            # Discovered catalog belongs to the old config; drop it and the pooled session.
            await _mcp_discovery(request).invalidate(binding.id)
            await _release_mcp_session(request, binding.slug)
    else:
        merged_config = dict(binding.config or {})
    payload = _clean_credentials(body.credentials)
    if binding.kind == "compute_host":
        await _sync_compute_host_secrets(request, binding, merged_config, payload, secrets, fields)
        if "config" in fields:
            fields["config"] = json.dumps(merged_config)
    elif payload:
        ref = await secrets.merge(
            binding.credentials_ref,
            payload,
            owner_user_id=binding.scope.user_id,
        )
        if ref != binding.credentials_ref:
            fields["credentials_ref"] = ref
    if not fields:
        return {"resource": _public_payload(binding)}
    fields["updated_at"] = datetime.now(UTC).isoformat()
    updated = await resources.update(resource_id, **fields)
    if binding.kind == "compute_host":
        await _close_compute_host(request, binding.id)
    return {"resource": _public_payload(updated)}


@router.delete("/{resource_id}")
async def delete_resource(
    request: Request,
    resource_id: str,
    resources: ResourceRepository = Depends(get_resources),
    secrets: ResourceSecretStore = Depends(get_secrets),
    auth_ctx=Depends(require_user),
) -> dict[str, str]:
    _, user = auth_ctx
    agents = await request.app.state.container.agent_catalog.list_visible(user.id)
    binding = await _get_binding_or_404(
        resources,
        resource_id,
        agents=agents,
        official_catalog=get_resource_catalog(request),
    )
    if binding.kind == "agent_profile":
        raise HTTPException(
            status_code=400,
            detail="agent_profile is read-only in resource center; update via /api/agents",
        )
    if is_pack_owned_binding(binding):
        raise HTTPException(
            status_code=400,
            detail="plugin-pack managed resources cannot be deleted directly",
        )
    await _check_resource_access(binding, user, write=True, request=request)
    if binding.credentials_ref:
        await secrets.delete(binding.credentials_ref)
    await resources.delete(resource_id)
    if resolve_mcp_binding(binding) is not None:
        await _mcp_discovery(request).invalidate(binding.id)
        await _release_mcp_session(request, binding.slug)
    elif binding.kind == "compute_host":
        await _close_compute_host(request, binding.id)
    return {"status": "ok"}


async def _close_compute_host(request: Request, resource_id: str) -> None:
    provider = getattr(request.app.state.container, "remote_compute", None)
    if provider is not None:
        with contextlib.suppress(Exception):
            await provider.close_host(resource_id)


def _mcp_discovery(request: Request) -> McpDiscoveryService:
    return request.app.state.container.mcp_discovery


async def _release_mcp_session(request: Request, slug: str) -> None:
    client = request.app.state.container.mcp_client
    if client is not None:
        with contextlib.suppress(Exception):
            await client.release(slug)


@router.get("/{resource_id}/mcp-tools")
async def list_mcp_tools(
    request: Request,
    resource_id: str,
    refresh: bool = False,
    resources: ResourceRepository = Depends(get_resources),
    auth_ctx=Depends(require_user),
) -> dict:
    """Discovered tool catalog for an ``mcp_server`` resource (cache unless ``refresh``)."""
    _, user = auth_ctx
    binding = await _get_binding_or_404(
        resources,
        resource_id,
        official_catalog=get_resource_catalog(request),
    )
    await _check_resource_access(binding, user, request=request)
    mcp_binding = resolve_mcp_binding(binding)
    if mcp_binding is None:
        raise HTTPException(status_code=400, detail="resource is not an mcp_server")
    if refresh and binding.scope.type == ResourceScopeType.PUBLIC and not is_admin_role(user.role):
        refresh = False
    discovery = _mcp_discovery(request)
    tool_bindings, snapshot = await discovery.tool_bindings(mcp_binding, force=refresh)
    visible = {tb.metadata.get("remote_tool"): tb for tb in tool_bindings}
    return {
        "resource_id": binding.id,
        "slug": binding.slug,
        "source": snapshot.source,
        "error": snapshot.error,
        "server_name": snapshot.server_name,
        "discovered_at": snapshot.discovered_at.isoformat() if snapshot.discovered_at else None,
        "client_available": discovery.available,
        "tools": [
            {
                "remote_name": descriptor.remote_name,
                "registry_name": visible[descriptor.remote_name].name
                if descriptor.remote_name in visible
                else None,
                "title": descriptor.title,
                "description": descriptor.description,
                "input_schema": descriptor.input_schema,
                "read_only": descriptor.read_only,
                "destructive": descriptor.destructive,
                "enabled": descriptor.remote_name in visible,
            }
            for descriptor in snapshot.tools
        ],
    }


# 完成页文案随请求 locale；未知 locale 回落 zh-CN。
_OAUTH_DONE_TEXT = {
    "zh-CN": "授权完成，可关闭本窗口。",
    "en-US": "Authorization complete. You can close this window.",
}


def _oauth_done_response(locale: str, *, target_origin: str = "") -> HTMLResponse:
    lang = "en-US" if locale.lower().startswith("en") else "zh-CN"
    text = _OAUTH_DONE_TEXT.get(lang, _OAUTH_DONE_TEXT["zh-CN"])
    return oauth_callback_response(
        lang=lang,
        text=text,
        payload={"type": "atlas-oauth-complete"},
        target_origin=target_origin,
        close_window=True,
    )


def _oauth_target_origin(request: Request) -> str:
    base = str(request.app.state.container.settings.mcp.oauth_public_base_url or "").strip()
    return public_origin(request, configured_base_url=base)


def _oauth_postmessage_origin(request: Request) -> str:
    base = str(request.app.state.container.settings.mcp.oauth_public_base_url or "").strip()
    return public_origin(request, configured_base_url=base) if base else ""


def _oauth_redirect_uri(request: Request) -> str:
    return f"{_oauth_target_origin(request)}/api/resources/oauth/callback"


_MAX_OAUTH_TOKEN_BYTES = 256 * 1024


async def _exchange_oauth_code(
    *,
    token_url: str,
    code: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
) -> dict[str, Any]:
    import httpx

    from apps.web_api.url_safety import UnsafeUrlError, pinned_public_http_client

    data = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
    }
    if client_secret:
        data["client_secret"] = client_secret
    chunks: list[bytes] = []
    total = 0
    try:
        async with (
            pinned_public_http_client(timeout=15.0) as client,
            client.stream("POST", token_url, data=data) as resp,
        ):
            if resp.status_code < 200 or resp.status_code >= 300:
                raise HTTPException(status_code=502, detail="oauth token exchange failed")
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > _MAX_OAUTH_TOKEN_BYTES:
                    raise HTTPException(status_code=502, detail="oauth token response too large")
                chunks.append(chunk)
    except UnsafeUrlError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="oauth token exchange failed") from exc
    try:
        parsed = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="invalid oauth token response") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=502, detail="invalid oauth token response")
    return parsed


_MAX_REMOTE_TEXT_BYTES = 10 * 1024 * 1024


async def _fetch_text(url: str, *, max_bytes: int = _MAX_REMOTE_TEXT_BYTES) -> str:
    from apps.web_api.url_safety import UnsafeUrlError, fetch_public_text

    try:
        return await fetch_public_text(url, max_bytes=max_bytes)
    except UnsafeUrlError as exc:
        detail = str(exc)
        status = 502 if detail.startswith("failed to fetch") else 400
        raise HTTPException(status_code=status, detail=detail) from exc


@router.post("/{resource_id}/health")
async def check_resource_health(
    request: Request,
    resource_id: str,
    resources: ResourceRepository = Depends(get_resources),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    binding = await _get_binding_or_404(
        resources,
        resource_id,
        official_catalog=get_resource_catalog(request),
    )
    await _check_resource_access(binding, user, write=True, request=request)
    container = request.app.state.container
    checker = ResourceHealthChecker(
        storage_root=container.filesystem.storage_root,
        mcp_client=container.mcp_client,
        mcp_config=container.settings.mcp,
        secret_lookup=env_secret_lookup,
        secret_store=container.resource_secrets,
        remote_compute=getattr(container, "remote_compute", None),
    )
    result = await checker.check_async(binding)
    updated = await resources.set_health(
        binding.id,
        status=result.status,
        message=result.message,
    )
    return {
        "health_status": updated.health_status.value,
        "health_message": updated.health_message,
    }


@composer_router.get("/slash-commands")
async def list_slash_commands(
    request: Request,
    auth_ctx=Depends(require_user),
) -> dict:
    """List available slash commands for the current user."""
    registry = request.app.state.container.slash_commands
    commands = registry.list_visible()
    return {
        "items": [
            {
                "name": cmd.name,
                "description": cmd.description,
                "args_schema": cmd.args_schema,
                "scope": cmd.scope,
            }
            for cmd in commands
        ],
        "total": len(commands),
    }


def _fit_mention_page(items: list[dict], limit: int) -> list[dict]:
    """Keep opened plugin packs and disk files when the page is trimmed.

    Resources fill whatever room is left. A long catalog must not push the
    workspace or cloud disk off the end of ``@``.
    """
    plugins = [item for item in items if item.get("resource_kind") == "plugin"]
    files = [item for item in items if item.get("kind") == "workspace_path"]
    if len(items) <= limit and not plugins:
        return items[:limit]
    rest = [
        item
        for item in items
        if item.get("resource_kind") != "plugin" and item.get("kind") != "workspace_path"
    ]
    plugin_room = min(len(plugins), limit)
    file_room = min(len(files), limit - plugin_room)
    rest_room = limit - plugin_room - file_room
    return [*rest[:rest_room], *files[:file_room], *plugins[:plugin_room]]


def _resource_mention_item(binding: ResourceBinding, *, locale: str | None = None) -> dict:
    mention_kind = "agent_profile" if binding.kind == "agent_profile" else "resource"
    # For agent_profile projections, emit the real callable agent_id (slug) instead of
    # a synthetic res_<12hex> binding id so Composer @ passes a directly delegatable id.
    item_id = binding.slug if binding.kind == "agent_profile" else binding.id
    item = {
        "kind": mention_kind,
        "id": item_id,
        "label": binding.name,
        "slug": binding.slug,
        "description": _resource_description(binding),
        "resource_kind": binding.kind,
        "scope_type": binding.scope.type.value,
        "origin": binding.origin,
        "tags": binding.tags,
        "capabilities": binding.capabilities,
        "health_status": binding.health_status.value,
    }
    if is_mcp_skill_pack(binding):
        pack_id = binding.pack_ref or binding.slug
        version = binding.version or ""
        item["icon_url"] = f"/api/resources/plugin-packs/{pack_id}/icon?v={version}"
        cfg = binding.config or {}
        zh = (locale or "").lower().startswith("zh")
        if zh and cfg.get("name_zh"):
            item["label"] = str(cfg["name_zh"])
        desc = (
            cfg.get("description_zh")
            if zh and cfg.get("description_zh")
            else cfg.get("description")
        )
        if desc:
            item["description"] = str(desc)
    return item


def _agent_mention_item(agent: AgentConfig) -> dict:
    """Project a callable worker from agent_configs into Composer @."""
    scope_type = "public" if agent.scope == "public" else "user"
    origin = "system" if agent.scope == "public" and not agent.created_by else "local"
    return {
        "kind": "agent_profile",
        "id": agent.agent_id,
        "label": agent.name,
        "slug": agent.agent_id,
        "description": agent.description or "",
        "resource_kind": "agent_profile",
        "scope_type": scope_type,
        "origin": origin,
        "tags": [],
        "capabilities": [],
    }


def _resource_description(binding: ResourceBinding) -> str:
    if binding.kind == "skill":
        return str(binding.config.get("description") or "Skill")
    labels = {
        "mcp_server": "MCP connector",
        "database": "Database connector",
        "http_api": "HTTP API connector",
        "workspace_path": "Workspace path",
        "plugin": "Plugin",
        "agent_profile": "Agent profile",
        "team_profile": "Team profile",
        "cloud_service": "Cloud service",
        "software_package": "Software package",
        "compute_host": "SSH compute host",
    }
    return labels.get(binding.kind, str(binding.kind))


def _matches_query(item: dict, needle: str) -> bool:
    if not needle:
        return True
    haystack = " ".join(
        str(item.get(field, ""))
        for field in ("label", "slug", "description", "scope_type", "origin")
    ).lower()
    haystack = " ".join(
        [
            haystack,
            " ".join(str(tag) for tag in item.get("tags", [])),
            " ".join(str(capability) for capability in item.get("capabilities", [])),
        ]
    ).lower()
    return needle in haystack


def _workspace_mention_item(
    *,
    path: str,
    label: str,
    is_dir: bool,
    dir_text: str,
    file_text: str,
) -> dict:
    return {
        "kind": "workspace_path",
        "id": path,
        "label": label,
        "slug": path,
        "description": dir_text if is_dir else file_text,
        "is_dir": is_dir,
    }


def _list_workspace_mentions(fs, scope, parent: str, dir_text: str, file_text: str) -> list[dict]:
    return [
        _workspace_mention_item(
            path=entry.path,
            label=entry.name,
            is_dir=entry.is_dir,
            dir_text=dir_text,
            file_text=file_text,
        )
        for entry in fs.list_dir(scope, parent)
    ]


def _mention_browse_dir(path: str | None) -> str | None:
    """Only the workspace and the cloud disk can be opened from @."""
    normalized = str(path or "").replace("\\", "/").strip().rstrip("/")
    for root in ("/workspace", "/data"):
        if normalized == root or normalized.startswith(f"{root}/"):
            return normalized
    return None


def _append_disk_mentions(
    items: list[dict],
    fs,
    scope,
    root: str,
    dir_text: str,
    file_text: str,
    seen: set[str],
) -> None:
    """Top level of a disk, plus one level into each folder."""
    try:
        entries = fs.list_dir(scope, root)
    except (FileNotFoundError, ValueError, PathEscapeError):
        return
    for entry in entries:
        if entry.path in seen:
            continue
        seen.add(entry.path)
        items.append(
            _workspace_mention_item(
                path=entry.path,
                label=entry.name,
                is_dir=entry.is_dir,
                dir_text=dir_text,
                file_text=file_text,
            )
        )
        if not entry.is_dir:
            continue
        try:
            children = fs.list_dir(scope, entry.path)
        except (FileNotFoundError, ValueError, PathEscapeError):
            continue
        for child in children:
            if child.path in seen:
                continue
            seen.add(child.path)
            items.append(
                _workspace_mention_item(
                    path=child.path,
                    label=f"{entry.name}/{child.name}",
                    is_dir=child.is_dir,
                    dir_text=dir_text,
                    file_text=file_text,
                )
            )


async def _mention_workspace_scope(
    user_id: str,
    *,
    project_id: str | None,
    session_id: str | None,
    projects: ProjectRepository,
    sessions: SessionRepository,
) -> WorkspaceScope | None:
    """Workspace the ``@`` picker browses; project context resolves to the member disk."""
    if project_id:
        member = await projects.get_member(project_id, user_id)
        if member is not None and ProjectAccessPolicy.can_read(member):
            return member.workspace_scope()
        return None
    if not session_id:
        # No project or session context → fall back to user-scope workspace
        # so files uploaded without a chat session are also discoverable via @.
        return user_scope(user_id)
    try:
        chat_id = as_chat_session_id(session_id)
    except (TypeError, ValueError):
        return None
    session = await sessions.find_by_id(str(chat_id))
    if session is None or session.user_id != user_id:
        return None
    if session.project_id is None:
        return session_scope(user_id, str(chat_id))
    member = await projects.get_member(session.project_id, user_id)
    if member is not None and ProjectAccessPolicy.can_read(member):
        return member.workspace_scope()
    return None


@composer_router.get("/mentions/suggest")
async def suggest_mentions(
    request: Request,
    q: str = Query("", max_length=100),
    kinds: str | None = Query(None),
    resource_kinds: str | None = Query(None),
    project_id: str | None = Query(None),
    session_id: str | None = Query(None),
    workspace_dir: str | None = Query(None, max_length=400),
    limit: int = Query(100, ge=1, le=200),
    resources: ResourceRepository = Depends(get_resources),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    items: list[dict] = []
    locale = request_locale(request)
    opted_pack_ids = await _opted_plugin_pack_ids(request, user.id)
    pack_skill_ids = official_pack_skill_ids()

    # User-visible resources: own + public.
    user_bindings = await resources.list_for_scope(
        ResourceScope(type=ResourceScopeType.USER, user_id=user.id),
        enabled_only=True,
    )
    public_bindings = await resources.list_for_scope(
        ResourceScope(type=ResourceScopeType.PUBLIC),
        enabled_only=True,
    )
    system_public_bindings = _official_public_bindings(request=request)
    storage_root = _storage_root(request)
    workspace_scope = await _mention_workspace_scope(
        user.id, project_id=project_id, session_id=session_id, projects=projects, sessions=sessions
    )
    exclude_public_skill_ids = {
        str(b.config.get("skill_id") or b.slug)
        for b in (*system_public_bindings, *public_bindings)
        if b.kind == "skill"
    }

    def _discover_mention_skills_sync():
        p_ids = {skill.skill_id for skill in load_skills(storage_root)}
        u_bindings = list_user_layer_skill_bindings(
            storage_root,
            user.id,
        )
        s_bindings = list_loadable_skill_bindings(
            storage_root,
            user_id=None,
            exclude_skill_ids=exclude_public_skill_ids,
        )
        return p_ids, u_bindings, s_bindings

    catalog = _skill_catalog(request)
    if catalog is not None:
        visible_skills = await resolve_user_visible_skills(
            storage_root,
            catalog_repo=catalog,
            prefs_repo=_user_skill_prefs(request),
            community_repo=getattr(request.app.state.container, "community_skills", None),
            user_id=user.id,
            scope=workspace_scope,
        )
        all_skill_bindings = bindings_from_skill_summaries(
            visible_skills,
            user_id=user.id,
        )
        user_skill_bindings = [b for b in all_skill_bindings if b.config.get("layer") == "user"]
        community_skill_bindings = [
            b for b in all_skill_bindings if b.config.get("layer") == "community"
        ]
        skill_bindings = [
            b
            for b in all_skill_bindings
            if b.config.get("layer") not in {"user", "community"}
            and skill_id_of_binding(b) not in exclude_public_skill_ids
        ]
        platform_ids = {s.skill_id for s in visible_skills if s.layer in {"platform", "community"}}
    else:
        (
            platform_ids,
            user_skill_bindings,
            skill_bindings,
        ) = await run_skill_io(_discover_mention_skills_sync)
        community_skill_bindings = []
    seen_resource_ids: set[str] = set()
    loadable_by_scope = {
        ResourceScopeType.USER: {skill_id_of_binding(b) for b in user_skill_bindings},
    }
    for binding in [
        *user_skill_bindings,
        *skill_bindings,
        *community_skill_bindings,
        *[b for b in system_public_bindings if b.kind == "skill"],
        *[b for b in public_bindings if b.kind == "skill"],
        *[b for b in user_bindings if b.kind not in {"skill", "agent_profile"}],
        *[b for b in system_public_bindings if b.kind not in {"skill", "agent_profile"}],
        *[b for b in public_bindings if b.kind not in {"skill", "agent_profile"}],
    ]:
        if binding.id in seen_resource_ids:
            continue
        loadable_ids = loadable_by_scope.get(binding.scope.type, platform_ids)
        if should_hide_skill_binding(binding, None, user_id=user.id, loadable_ids=loadable_ids):
            continue
        if binding.kind == "plugin" and not is_mcp_skill_pack(binding):
            continue
        if binding.kind == "skill" and skill_id_of_binding(binding) in pack_skill_ids:
            continue
        pack_id = plugin_pack_id(binding)
        if pack_id is not None and pack_id not in opted_pack_ids:
            continue
        seen_resource_ids.add(binding.id)
        items.append(_resource_mention_item(binding, locale=locale))

    agent_items = [
        _agent_mention_item(agent)
        for agent in await request.app.state.container.agent_catalog.list_visible(
            user.id, delegatable_only=True
        )
    ]
    seen_agent_ids = {item["id"] for item in items if item.get("kind") == "agent_profile"}
    agent_items = [item for item in agent_items if item["id"] not in seen_agent_ids]
    skill_count = sum(1 for item in items if item.get("resource_kind") == "skill")
    items[skill_count:skill_count] = agent_items

    if workspace_scope is not None:
        dir_text = api_text("fs.directory", locale)
        file_text = api_text("fs.file", locale)
        fs = request.app.state.container.filesystem

        # Shallow listing: top-level + one level into subdirectories so that
        # files uploaded to sub-folders are discoverable via @.
        def _collect_disk_mentions_sync() -> list[dict]:
            seen_paths: set[str] = set()
            try:
                browse = _mention_browse_dir(workspace_dir) if workspace_dir else None
                if workspace_dir and browse is None:
                    return []
                if browse:
                    return _list_workspace_mentions(
                        fs, workspace_scope, browse, dir_text, file_text
                    )
                disk_items = list(items)
                _append_disk_mentions(
                    disk_items, fs, workspace_scope, "/workspace", dir_text, file_text, seen_paths
                )
                _append_disk_mentions(
                    disk_items, fs, workspace_scope, "/data", dir_text, file_text, seen_paths
                )
                return disk_items
            except (FileNotFoundError, ValueError, PathEscapeError):
                return [] if workspace_dir else items

        items = await run_skill_io(_collect_disk_mentions_sync)

    needle = q.strip().lower()
    filtered = [item for item in items if _matches_query(item, needle)]

    if kinds:
        wanted = {part.strip() for part in kinds.split(",") if part.strip()}
        if wanted:
            filtered = [item for item in filtered if item["kind"] in wanted]
    if resource_kinds:
        wanted_rk = {part.strip() for part in resource_kinds.split(",") if part.strip()}
        if wanted_rk:
            filtered = [
                item for item in filtered if str(item.get("resource_kind") or "") in wanted_rk
            ]

    return {"items": _fit_mention_page(filtered, limit), "total": len(filtered)}
