"""Official composable plugin pack REST."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from core.auth.models import is_admin_role
from core.llm.encryption import EncryptionError
from core.plugins.mcp_pack_runtime import (
    OfficialPackState,
    get_official_pack_state,
    list_official_pack_states,
    pack_detail_payload,
    pack_summary_payload,
)
from core.plugins.oauth_service import PluginPackOAuthService
from core.plugins.registry import PluginPackRegistry
from core.providers.mcp import McpClientError
from core.providers.oauth import OAuthError
from core.resources.mcp_spec import (
    compose_secret_lookup,
    interpolate_secrets,
    placeholder_names,
    validate_allowed_url,
)
from core.resources.plugin_pack_opt_ins import PluginPackOptInStore
from core.resources.repository import ResourceRepository
from core.resources.secrets import ResourceSecretStore
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from apps.web_api.auth_cookie import (
    clear_oauth_flow_cookie,
    oauth_callback_response,
    public_origin,
    set_oauth_flow_cookie,
    verify_oauth_flow_cookie,
)
from apps.web_api.auth_deps import resolve_optional_user_id
from apps.web_api.i18n import request_locale
from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/resources", tags=["plugin-packs"])
log = logging.getLogger(__name__)

_ICON_TYPES = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


class PluginPackPatchRequest(BaseModel):
    enabled: bool | None = None
    credentials: dict[str, str] | None = Field(default=None)


class PluginPackOptInRequest(BaseModel):
    enabled: bool | None = None
    credentials: dict[str, str] | None = Field(default=None)


class PluginPackDevicePollRequest(BaseModel):
    device_session_id: str = Field(min_length=1, max_length=128)


def _resources(request: Request) -> ResourceRepository:
    return request.app.state.container.resources


def _secrets(request: Request) -> ResourceSecretStore:
    return request.app.state.container.resource_secrets


def _registry(request: Request) -> PluginPackRegistry | None:
    return getattr(request.app.state.container, "plugin_pack_registry", None)


def _opt_ins(request: Request) -> PluginPackOptInStore:
    store = request.app.state.container.plugin_pack_opt_ins
    if store is None:
        raise HTTPException(status_code=503, detail="plugin pack opt-in unavailable")
    return store


def _oauth(request: Request) -> PluginPackOAuthService:
    service = getattr(request.app.state.container, "plugin_pack_oauth", None)
    if service is None:
        raise HTTPException(status_code=503, detail="plugin pack oauth unavailable")
    return service


def _pack_icon_url(pack_id: str, version: str) -> str:
    return f"/api/resources/plugin-packs/{pack_id}/icon?v={version}"


def _oauth_target_origin(request: Request) -> str:
    """Resolve exact public origin for redirect URIs (validated against host spoofing)."""
    base = str(request.app.state.container.settings.mcp.oauth_public_base_url or "").strip()
    return public_origin(request, configured_base_url=base)


def _oauth_postmessage_origin(request: Request) -> str:
    """Explicit configured origin for ``postMessage``, or ``''`` to use ``window.location.origin``."""
    base = str(request.app.state.container.settings.mcp.oauth_public_base_url or "").strip()
    return public_origin(request, configured_base_url=base) if base else ""


def _oauth_redirect_uri(request: Request) -> str:
    return f"{_oauth_target_origin(request)}/api/resources/plugin-packs/oauth/callback"


def _pack_redirect_uri(request: Request, state: OfficialPackState) -> str | None:
    if state.manifest.auth_method == "oauth" and state.manifest.oauth_flow == "authorization_code":
        return _oauth_redirect_uri(request)
    return None


_OAUTH_DONE_TEXT = {
    "zh-CN": "授权完成，可关闭本窗口。",
    "en-US": "Authorization complete. You can close this window.",
}
_OAUTH_ERR_TEXT = {
    "zh-CN": "授权未完成，请关闭窗口后重试。",
    "en-US": "Authorization failed. Please close this window and try again.",
}


def _oauth_callback_html_response(
    locale: str,
    *,
    ok: bool,
    target_origin: str = "",
    pack_id: str = "",
    error: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    lang = "en-US" if locale.lower().startswith("en") else "zh-CN"
    text = (_OAUTH_DONE_TEXT if ok else _OAUTH_ERR_TEXT)[lang]
    payload = (
        {"type": "atlas-oauth-complete", "pack_id": pack_id}
        if ok
        else {"type": "atlas-oauth-error", "pack_id": pack_id, "error": error}
    )
    return oauth_callback_response(
        lang=lang,
        text=text,
        payload=payload,
        target_origin=target_origin,
        close_window=ok,
        detail_error=error if not ok else "",
        status_code=status_code,
    )


def _is_admin(user) -> bool:
    return is_admin_role(user.role)


@router.get("/plugin-packs")
async def list_plugin_packs(
    request: Request,
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    locale = request_locale(request)
    states = await list_official_pack_states(
        _resources(request),
        secret_store=_secrets(request),
        registry=_registry(request),
    )
    views = await _user_views(request, user.id, states)
    items = [
        pack_summary_payload(
            state,
            locale=locale,
            icon_url_builder=_pack_icon_url,
            **views.get(state.manifest.pack_id, {}),
        )
        for state in states
    ]
    return {"items": items}


@router.get("/plugin-packs/oauth/callback", name="plugin_pack_oauth_callback")
async def plugin_pack_oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    error_description: str | None = Query(default=None),
) -> HTMLResponse:
    locale = request_locale(request)
    origin = _oauth_postmessage_origin(request)
    if error:
        reason = (error_description or error).strip()
        resp = _oauth_callback_html_response(
            locale, ok=False, target_origin=origin, error=reason, status_code=400
        )
        clear_oauth_flow_cookie(request, resp)
        return resp
    if not code or not state:
        return _oauth_callback_html_response(
            locale,
            ok=False,
            target_origin=origin,
            error="missing code or state",
            status_code=400,
        )
    active_user_id = await resolve_optional_user_id(request)

    def _verify_owner(state_user_id: str) -> bool:
        if active_user_id is not None and active_user_id != state_user_id:
            return False
        return verify_oauth_flow_cookie(request, state=state, user_id=state_user_id)

    oauth_service = _oauth(request)
    try:
        pack_id, user_id = await oauth_service.complete_authorization(
            code=code,
            state=state,
            expected_user_id=active_user_id,
            verify_owner=_verify_owner,
        )
    except OAuthError as exc:
        if exc.code == "session_mismatch" or (
            "binding mismatch" in str(exc) or "authenticated user" in str(exc)
        ):
            status = 403
        elif exc.code in {"network_error", "invalid_response"}:
            status = 502
        else:
            status = 400
        resp = _oauth_callback_html_response(
            locale, ok=False, target_origin=origin, error=str(exc), status_code=status
        )
        clear_oauth_flow_cookie(request, resp)
        return resp
    pack_state = await get_official_pack_state(
        _resources(request),
        pack_id,
        secret_store=_secrets(request),
        registry=_registry(request),
        load_platform_secret=False,
    )
    if pack_state is not None and pack_state.manifest.has_egress_credentials:
        await _revoke_script_credentials(request, user_id, pack_id)
    if pack_state is not None and pack_state.mcp is not None:
        record = await _opt_ins(request).get(user_id, pack_id)
        await request.app.state.container.mcp_discovery.invalidate(
            pack_state.mcp.id,
            credentials_ref=record.credentials_ref if record else None,
        )
    resp = _oauth_callback_html_response(
        locale, ok=True, target_origin=origin, pack_id=pack_id, status_code=200
    )
    clear_oauth_flow_cookie(request, resp)
    return resp


@router.get("/plugin-packs/{pack_id}")
async def get_plugin_pack(
    request: Request,
    pack_id: str,
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    state = await _state_or_404(request, pack_id)
    view = await _user_view(request, user.id, state)
    return pack_detail_payload(
        state,
        locale=request_locale(request),
        oauth_redirect_uri=_pack_redirect_uri(request, state),
        icon_url_builder=_pack_icon_url,
        **view,
    )


@router.patch("/plugin-packs/{pack_id}")
async def patch_plugin_pack(
    request: Request,
    pack_id: str,
    body: PluginPackPatchRequest,
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    if not _is_admin(user):
        raise HTTPException(status_code=403, detail="platform admin required")
    state = await _state_or_404(request, pack_id)
    binding = state.binding
    if binding is None:
        raise HTTPException(status_code=409, detail="plugin pack is not synced")
    repo = _resources(request)
    secrets = _secrets(request)
    now = datetime.now(UTC).isoformat()
    if body.credentials:
        platform_oauth = (
            state.manifest.auth_method == "oauth"
            and state.manifest.oauth_client_scope == "platform"
        )
        if state.manifest.auth_scope != "platform" and not platform_oauth:
            raise HTTPException(status_code=400, detail="this pack uses per-user credentials")
        allowed = {field.key for field in state.manifest.config_fields}
        cleaned = {
            key: value
            for key, value in body.credentials.items()
            if (not allowed or key in allowed) and str(value).strip()
        }
        if cleaned:
            ref = await secrets.merge(binding.credentials_ref, cleaned)
            if ref != binding.credentials_ref:
                binding = await repo.update(binding.id, credentials_ref=ref, updated_at=now)
            if state.manifest.has_mcp:
                await request.app.state.container.mcp_discovery.invalidate(binding.id)
    if body.enabled is not None:
        binding = await repo.update(binding.id, enabled=int(body.enabled), updated_at=now)
    if state.manifest.has_egress_credentials and (body.credentials or body.enabled is False):
        await _revoke_script_credentials(request, "", pack_id)
    refreshed = await get_official_pack_state(
        repo,
        pack_id,
        secret_store=secrets,
        registry=_registry(request),
    )
    if refreshed is None:
        raise HTTPException(status_code=404, detail="plugin pack not found")
    view = await _user_view(request, user.id, refreshed)
    return pack_detail_payload(
        refreshed,
        locale=request_locale(request),
        oauth_redirect_uri=_pack_redirect_uri(request, refreshed),
        icon_url_builder=_pack_icon_url,
        **view,
    )


@router.post("/plugin-packs/{pack_id}/oauth/authorize")
async def start_plugin_pack_oauth(
    request: Request,
    response: Response,
    pack_id: str,
    auth_ctx=Depends(require_user),
) -> dict[str, str]:
    _, user = auth_ctx
    await _state_or_404(request, pack_id)
    oauth_service = _oauth(request)
    try:
        authorize_url, state = await oauth_service.start_authorization(
            pack_id=pack_id,
            user_id=user.id,
            redirect_uri=_oauth_redirect_uri(request),
        )
    except OAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    set_oauth_flow_cookie(request, response, state=state, user_id=user.id)
    return {"authorize_url": authorize_url, "state": state}


@router.post("/plugin-packs/{pack_id}/oauth/device/start")
async def start_plugin_pack_oauth_device(
    request: Request,
    pack_id: str,
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    await _state_or_404(request, pack_id)
    oauth_service = _oauth(request)
    try:
        return await oauth_service.start_device_authorization(pack_id=pack_id, user_id=user.id)
    except OAuthError as exc:
        status = 502 if exc.code in {"network_error", "invalid_response"} else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc


@router.post("/plugin-packs/{pack_id}/oauth/device/poll")
async def poll_plugin_pack_oauth_device(
    request: Request,
    pack_id: str,
    body: PluginPackDevicePollRequest,
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    state = await _state_or_404(request, pack_id)
    oauth_service = _oauth(request)
    try:
        outcome = await oauth_service.poll_device_authorization(
            pack_id=pack_id,
            user_id=user.id,
            device_session_id=body.device_session_id,
        )
    except OAuthError as exc:
        status = 502 if exc.code in {"network_error", "invalid_response"} else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    if outcome.get("status") != "authorized":
        return outcome
    if state.manifest.has_egress_credentials:
        await _revoke_script_credentials(request, user.id, pack_id)
    if state.mcp is not None:
        record = await _opt_ins(request).get(user.id, pack_id)
        await request.app.state.container.mcp_discovery.invalidate(
            state.mcp.id,
            credentials_ref=record.credentials_ref if record else None,
        )
    view = await _user_view(request, user.id, state)
    return {
        "status": "authorized",
        "pack": pack_detail_payload(
            state,
            locale=request_locale(request),
            oauth_redirect_uri=_pack_redirect_uri(request, state),
            icon_url_builder=_pack_icon_url,
            **view,
        ),
    }


@router.delete("/plugin-packs/{pack_id}/oauth")
async def disconnect_plugin_pack_oauth(
    request: Request,
    pack_id: str,
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    state = await _state_or_404(request, pack_id)
    oauth_service = _oauth(request)
    try:
        old_ref = await oauth_service.disconnect(pack_id=pack_id, user_id=user.id)
    except OAuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if state.manifest.has_egress_credentials:
        await _revoke_script_credentials(request, user.id, pack_id)
    if state.mcp is not None and old_ref:
        await request.app.state.container.mcp_discovery.invalidate(
            state.mcp.id, credentials_ref=old_ref
        )
    view = await _user_view(request, user.id, state)
    return pack_detail_payload(
        state,
        locale=request_locale(request),
        oauth_redirect_uri=_pack_redirect_uri(request, state),
        icon_url_builder=_pack_icon_url,
        **view,
    )


@router.patch("/plugin-packs/{pack_id}/opt-in")
async def patch_plugin_pack_opt_in(
    request: Request,
    pack_id: str,
    body: PluginPackOptInRequest,
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    state = await _state_or_404(request, pack_id)
    if body.enabled is None and not body.credentials:
        raise HTTPException(status_code=400, detail="enabled or credentials required")
    store = _opt_ins(request)
    secrets = _secrets(request)
    if body.credentials:
        if state.manifest.auth_scope != "user":
            raise HTTPException(status_code=400, detail="platform packs store secrets via admin")
        if state.manifest.auth_method == "oauth" and state.manifest.oauth_client_scope != "user":
            raise HTTPException(
                status_code=409,
                detail="use the OAuth authorize flow to connect this plugin",
            )
        allowed = {field.key for field in state.manifest.config_fields}
        if state.manifest.auth_method == "oauth":
            unknown = sorted(set(body.credentials) - allowed)
            if unknown:
                raise HTTPException(
                    status_code=409,
                    detail="only OAuth app credentials can be saved manually; tokens are issued by OAuth",
                )
        cleaned = {
            key: str(value).strip()
            for key, value in body.credentials.items()
            if key in allowed and str(value).strip()
        }
        if cleaned:
            _validate_pack_url_credentials(state, cleaned)
            record = await store.get(user.id, pack_id)
            ref = await secrets.merge(
                record.credentials_ref if record else None,
                cleaned,
                owner_user_id=user.id,
            )
            await store.set_credentials_ref(user.id, pack_id, ref)
            if state.mcp is not None:
                await request.app.state.container.mcp_discovery.invalidate(
                    state.mcp.id, credentials_ref=ref
                )
    if body.enabled is not None:
        await store.set_enabled(user.id, pack_id, body.enabled)
    if state.manifest.has_egress_credentials and (body.credentials or body.enabled is False):
        await _revoke_script_credentials(request, user.id, pack_id)
    view = await _user_view(request, user.id, state)
    return pack_detail_payload(
        state,
        locale=request_locale(request),
        oauth_redirect_uri=_pack_redirect_uri(request, state),
        icon_url_builder=_pack_icon_url,
        **view,
    )


@router.get("/plugin-packs/{pack_id}/icon")
async def get_plugin_pack_icon(
    request: Request,
    pack_id: str,
    theme: str = Query("light"),
    auth_ctx=Depends(require_user),
):
    """Serve pack icon straight from memory-cached ``PluginPackRegistry`` (0 DB / 0 decrypt)."""
    del auth_ctx
    if ".." in pack_id or "/" in pack_id or "\\" in pack_id:
        raise HTTPException(status_code=400, detail="invalid pack id")
    reg = _registry(request)
    if reg is not None and reg.is_loaded:
        pack = reg.get(pack_id)
        if pack is None:
            raise HTTPException(status_code=404, detail="plugin pack not found")
        path = pack.icon_path(dark=theme == "dark")
    else:
        state = await _state_or_404(request, pack_id)
        path = state.manifest.icon_path(dark=theme == "dark")
    if path is None:
        raise HTTPException(status_code=404, detail="icon not found")
    media_type = _ICON_TYPES.get(path.suffix.lower())
    if media_type is None:
        raise HTTPException(status_code=404, detail="icon not found")
    headers = {
        "Cache-Control": "private, max-age=3600",
        "Content-Security-Policy": (
            "default-src 'none'; style-src 'unsafe-inline'; sandbox"
            if media_type == "image/svg+xml"
            else "default-src 'none'; sandbox"
        ),
    }
    return FileResponse(path, media_type=media_type, headers=headers)


@router.get("/plugin-packs/{pack_id}/mcp-tools")
async def list_plugin_pack_mcp_tools(
    request: Request,
    pack_id: str,
    refresh: bool = False,
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    state = await _state_or_404(request, pack_id)
    if state.mcp is None:
        raise HTTPException(status_code=409, detail="plugin pack is not synced")
    cred_ref = None
    if state.manifest.auth_scope == "user":
        record = await _opt_ins(request).get(user.id, pack_id)
        cred_ref = record.credentials_ref if record else None
    if (
        refresh
        and (state.manifest.auth_scope != "user" or cred_ref is None)
        and not _is_admin(user)
    ):
        refresh = False
    discovery = request.app.state.container.mcp_discovery
    tool_bindings, snapshot = await discovery.tool_bindings(
        state.mcp, force=refresh, credentials_ref=cred_ref
    )
    visible = {tb.metadata.get("remote_tool"): tb for tb in tool_bindings}
    return {
        "resource_id": state.mcp.id,
        "slug": state.mcp.slug,
        "source": snapshot.source,
        "error": snapshot.error,
        "server_name": snapshot.server_name,
        "discovered_at": snapshot.discovered_at.isoformat() if snapshot.discovered_at else None,
        "client_available": discovery.available,
        "tools": [
            {
                "remote_name": descriptor.remote_name,
                "registry_name": (
                    visible[descriptor.remote_name].name
                    if descriptor.remote_name in visible
                    else None
                ),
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


def _validate_pack_url_credentials(state: OfficialPackState, credentials: dict[str, str]) -> None:
    """Validate user-supplied MCP URL credentials against allowed_url_hosts before saving."""
    mcp_cfg = state.manifest.mcp_config or {}
    allowed_hosts = mcp_cfg.get("allowed_url_hosts") or ()
    url_template = str(mcp_cfg.get("url") or "").strip()
    if not allowed_hosts or not url_template:
        return
    url_keys = placeholder_names(url_template)
    if not url_keys or not (url_keys & set(credentials)):
        return
    try:
        resolved = interpolate_secrets(
            url_template, compose_secret_lookup(credentials, allow_env=False)
        )
        validate_allowed_url(resolved, allowed_hosts, slug=state.manifest.pack_id)
    except McpClientError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _state_or_404(request: Request, pack_id: str) -> OfficialPackState:
    state = await get_official_pack_state(
        _resources(request),
        pack_id,
        secret_store=_secrets(request),
        registry=_registry(request),
    )
    if state is None:
        raise HTTPException(status_code=404, detail="plugin pack not found")
    return state


async def _user_views(request: Request, user_id: str, states) -> dict[str, dict[str, Any]]:
    store = _opt_ins(request)
    secrets = _secrets(request)
    records = {record.pack_id: record for record in await store.list_for_user(user_id)}
    refs = [
        record.credentials_ref
        for state in states
        if (record := records.get(state.manifest.pack_id)) and record.credentials_ref
    ]
    get_many = getattr(secrets, "get_many", None)
    secrets_map: dict[str, dict[str, Any]]
    if callable(get_many):
        secrets_map = await get_many(refs)
    else:
        secrets_map = {}
        for ref in dict.fromkeys(refs):
            try:
                loaded = await secrets.get(ref)
            except EncryptionError:
                log.warning("skipping undecryptable user plugin secret ref=%s", ref)
                continue
            if loaded:
                secrets_map[ref] = loaded
    views: dict[str, dict[str, Any]] = {}
    for state in states:
        record = records.get(state.manifest.pack_id)
        payload = (
            secrets_map.get(record.credentials_ref) if (record and record.credentials_ref) else None
        )
        has_user = bool(payload)
        views[state.manifest.pack_id] = {
            "user_enabled": bool(record and record.enabled),
            "user_credentials": payload if record and record.credentials_ref else None,
            "has_user_credentials": has_user,
        }
    return views


async def _user_view(request: Request, user_id: str, state) -> dict[str, Any]:
    views = await _user_views(request, user_id, [state])
    return views.get(state.manifest.pack_id, {})


async def _revoke_script_credentials(request: Request, user_id: str, pack_id: str) -> None:
    """Drop previously issued sandbox credentials. Save already succeeded."""
    runtime = request.app.state.container.container_runtime
    if runtime is None:
        return
    try:
        await runtime.revoke_plugin_credentials(user_id, pack_id)
    except Exception:
        log.warning(
            "plugin credentials saved but sandbox revocation failed pack=%s",
            pack_id,
            exc_info=True,
        )
