"""Admin platform config and user management."""

from __future__ import annotations

import hashlib
import inspect
import itertools
import json
from datetime import UTC, datetime
from typing import Any, Literal

from core.auth.administration import managed_user
from core.auth.service import AuthError, AuthService
from core.config.models import MAX_QUOTA_BYTES
from core.config.platform_config import SECRET_MASK, PlatformConfigService
from core.config.platform_keys import (
    EMAIL_INTEGRATION_KEYS,
    PLATFORM_KEYS_BY_NAME,
    STORAGE_INTEGRATION_KEYS,
    redact_secrets,
    schema_payload,
)
from core.filesystem.quota import StorageQuotaService
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from apps.web_api.auth_deps import push_auth_revoked, require_admin, require_admin_session
from apps.web_api.routes.storage_quota import get_storage_quota

router = APIRouter(prefix="/api/auth/admin", tags=["admin-config"])
_PROBE_SEQ = itertools.count(1)


def _project_effective_default(request: Request, effective: dict[str, Any]) -> dict[str, Any]:
    """Ensure externally disabled/removed llm.default_selection projects uniformly as ``auto``."""
    projected = dict(effective)
    resolver = getattr(request.app.state.container, "effective_default_selection", None)
    if callable(resolver) and "llm.default_selection" in projected:
        projected["llm.default_selection"] = resolver(projected.get("llm.default_selection"))
    return projected


def _invalidate_integration_checks(request: Request, keys: Any) -> None:
    checks = getattr(request.app.state.container, "integration_checks", None)
    if not isinstance(checks, dict):
        return
    touched = set(keys)
    if touched & set(EMAIL_INTEGRATION_KEYS):
        checks.pop("email", None)
    if touched & set(STORAGE_INTEGRATION_KEYS):
        checks.pop("storage", None)


def _masked_config_value(key: str, value: Any) -> Any:
    """secret 平台键的非空值对外一律掩码；空串（=未配置）原样回空串。"""
    spec = PLATFORM_KEYS_BY_NAME.get(key)
    if spec is not None and spec.secret and isinstance(value, str) and value:
        return SECRET_MASK
    return value


class AppConfigPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Any


class AppConfigBatchPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: dict[str, Any] = Field(min_length=1)
    group: Literal["email", "storage", "agent_policy"] | None = None


class AppConfigReset(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keys: list[str] = Field(min_length=1)

    @field_validator("keys")
    @classmethod
    def _validate_keys(cls, value: list[str]) -> list[str]:
        if any(not isinstance(item, str) or not item.strip() for item in value):
            raise ValueError("keys must contain non-empty strings")
        if len(set(value)) != len(value):
            raise ValueError("keys must be unique")
        return value


class UserRetirement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=500)


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: str = Field(min_length=1, max_length=64)
    role: Literal["user", "admin"] | None = None
    reason: str = Field(min_length=1, max_length=500)
    is_active: bool | None = None
    is_banned: bool | None = None


class StorageQuotaPut(BaseModel):
    """直配三态（inherit / custom / unlimited）。"""

    model_config = ConfigDict(extra="forbid")
    mode: Literal["inherit", "custom", "unlimited"]
    quota_bytes: StrictInt | None = Field(default=None, ge=0, le=MAX_QUOTA_BYTES)

    @model_validator(mode="after")
    def _validate_mode(self) -> StorageQuotaPut:
        if self.mode == "custom" and self.quota_bytes is None:
            raise ValueError("quota_bytes is required when mode is 'custom'")
        if self.mode != "custom" and self.quota_bytes is not None:
            raise ValueError(f"quota_bytes must be null when mode is '{self.mode}'")
        return self


def get_platform_config(request: Request) -> PlatformConfigService:
    return request.app.state.container.platform_config


def get_auth(request: Request) -> AuthService:
    return request.app.state.container.auth


@router.get("/config/schema")
async def get_config_schema(_admin=Depends(require_admin)) -> dict:
    del _admin
    return {"items": schema_payload()}


async def _integration_fingerprint(
    platform: PlatformConfigService, keys: tuple[str, ...]
) -> tuple[bool, str, dict[str, Any]]:
    raw = await platform.get_group_current(tuple(sorted(keys)))
    digest = hashlib.sha256(
        json.dumps(raw, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    ).hexdigest()
    if keys == EMAIL_INTEGRATION_KEYS:
        configured = bool(str(raw.get("email.smtp") or "").strip()) and bool(
            str(raw.get("email.from") or "").strip()
        )
    else:
        configured = all(bool(str(raw.get(k) or "").strip()) for k in STORAGE_INTEGRATION_KEYS)
    return configured, digest, raw


def _integration_entry(
    *,
    configured: bool,
    fingerprint: str,
    cached: dict[str, Any] | None,
) -> dict[str, Any]:
    if not configured:
        return {"status": "unconfigured", "last_tested_at": None, "last_error": ""}
    if cached and cached.get("fingerprint") == fingerprint:
        return {
            "status": "verified" if cached.get("ok") else "failed",
            "last_tested_at": cached.get("tested_at"),
            "last_error": str(cached.get("error") or ""),
        }
    return {"status": "configured", "last_tested_at": None, "last_error": ""}


@router.get("/config")
async def get_platform_config_snapshot(
    request: Request,
    platform=Depends(get_platform_config),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    await platform.refresh()
    snap = platform.snapshot()
    snap["effective"] = _project_effective_default(request, snap["effective"])
    return snap


@router.patch("/config")
async def patch_platform_config_batch(
    body: AppConfigBatchPatch,
    request: Request,
    platform=Depends(get_platform_config),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    try:
        updated = await platform.set_many(body.values, group=body.group)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _invalidate_integration_checks(request, updated)
    return {
        "updated": updated,
        "effective": _project_effective_default(request, platform.effective_map()),
        "overrides": platform.overrides_map(),
    }


@router.post("/config/reset")
async def reset_platform_config_keys(
    body: AppConfigReset,
    request: Request,
    platform=Depends(get_platform_config),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    try:
        reset = await platform.reset_keys(body.keys)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _invalidate_integration_checks(request, reset)
    return {
        "reset": reset,
        "effective": _project_effective_default(request, platform.effective_map()),
        "overrides": platform.overrides_map(),
    }


@router.patch("/config/{key:path}")
async def patch_platform_config(
    key: str,
    body: AppConfigPatch,
    request: Request,
    platform=Depends(get_platform_config),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    if not key.strip():
        raise HTTPException(status_code=400, detail="key required")
    try:
        value = await platform.set_value(key, body.value)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _invalidate_integration_checks(request, (key,))
    return {
        "key": key,
        "value": _masked_config_value(key, value),
        "effective": _project_effective_default(request, platform.effective_map()),
        "overrides": platform.overrides_map(),
    }


@router.get("/integrations/status")
async def get_integrations_status(
    request: Request,
    platform=Depends(get_platform_config),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    container = request.app.state.container
    await platform.refresh()
    email_cfg, email_fp, _ = await _integration_fingerprint(platform, EMAIL_INTEGRATION_KEYS)
    storage_cfg, storage_fp, _ = await _integration_fingerprint(platform, STORAGE_INTEGRATION_KEYS)
    checks = getattr(container, "integration_checks", {}) or {}
    search_cfg = container.settings.search
    return {
        "email": _integration_entry(
            configured=email_cfg, fingerprint=email_fp, cached=checks.get("email")
        ),
        "storage": _integration_entry(
            configured=storage_cfg, fingerprint=storage_fp, cached=checks.get("storage")
        ),
        "search": {
            "effective_provider": str(platform.get("search.provider") or search_cfg.provider),
            "overridden_by_extension": bool(platform.web_search_overridden_by_extension),
            "providers": [
                {"id": "tavily", "configured": bool(search_cfg.tavily_api_key)},
                {"id": "anysearch", "configured": bool(search_cfg.anysearch_api_key)},
                {"id": "doubao", "configured": bool(search_cfg.doubao_api_key)},
                {"id": "duckduckgo", "configured": True},
            ],
        },
    }


async def _run_integration_test(
    request: Request,
    platform: PlatformConfigService,
    *,
    name: Literal["email", "storage"],
    keys: tuple[str, ...],
    provider: Any,
) -> dict:
    await platform.refresh()
    configured, fingerprint, snapshot = await _integration_fingerprint(platform, keys)
    tested_at = datetime.now(UTC).isoformat()
    if not configured:
        return {
            "ok": False,
            "status": "unconfigured",
            "tested_at": tested_at,
            "error": f"{name}_not_configured",
        }
    probe = getattr(provider, "test_connection", None)
    if not callable(probe):
        return {
            "ok": False,
            "status": "failed",
            "tested_at": tested_at,
            "error": "probe_unsupported",
        }
    seq = next(_PROBE_SEQ)
    try:
        params = inspect.signature(probe).parameters
        if "cfg_snapshot" in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        ):
            ok, err = await probe(cfg_snapshot=snapshot)
        else:
            ok, err = await probe()
    except Exception as exc:  # noqa: BLE001 — sanitize unexpected provider exceptions
        ok = False
        err = f"{type(exc).__name__}: {exc}"
    secret_values = [
        str(snapshot.get(key) or "")
        for key in keys
        if (spec := PLATFORM_KEYS_BY_NAME.get(key)) is not None and spec.secret
    ]
    sanitized_err = redact_secrets(str(err or ""), secret_values, max_len=240) if err else ""
    status = "verified" if ok else "failed"
    checks = getattr(request.app.state.container, "integration_checks", None)
    if isinstance(checks, dict):
        # 仅在探测期间配置指纹未变更且序号更新时回填缓存，避免旧探测覆盖新结果。
        _, latest_fp, _ = await _integration_fingerprint(platform, keys)
        prev_seq = int((checks.get(name) or {}).get("seq") or 0)
        if latest_fp == fingerprint and seq > prev_seq:
            checks[name] = {
                "seq": seq,
                "fingerprint": fingerprint,
                "ok": bool(ok),
                "tested_at": tested_at,
                "error": sanitized_err,
            }
    return {"ok": bool(ok), "status": status, "tested_at": tested_at, "error": sanitized_err}


@router.post("/integrations/email/test")
async def test_email_integration(
    request: Request,
    platform=Depends(get_platform_config),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    return await _run_integration_test(
        request,
        platform,
        name="email",
        keys=EMAIL_INTEGRATION_KEYS,
        provider=request.app.state.container.email,
    )


@router.post("/integrations/storage/test")
async def test_storage_integration(
    request: Request,
    platform=Depends(get_platform_config),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    return await _run_integration_test(
        request,
        platform,
        name="storage",
        keys=STORAGE_INTEGRATION_KEYS,
        provider=request.app.state.container.object_store,
    )


def _parse_usernames_filter(usernames: list[str] | None) -> list[str] | None:
    if usernames is None:
        return None
    cleaned = [u.strip() for u in usernames if u and u.strip()]
    if not cleaned:
        raise ValueError("usernames filter must not be empty")
    return cleaned


@router.get("/usage")
async def admin_usage_summary(
    request: Request,
    start: str | None = Query(None),
    end: str | None = Query(None),
    usernames: list[str] | None = Query(None),
    tz_offset: int = Query(0),
    _admin=Depends(require_admin),
) -> dict:
    """平台级用量汇总（支持时间范围、多用户筛选与时区偏移）。"""
    del _admin
    container = request.app.state.container
    try:
        return await container.usage_meter.summary_global(
            start=start,
            end=end,
            usernames=_parse_usernames_filter(usernames),
            tz_offset_minutes=tz_offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/usage/trend")
async def admin_usage_trend(
    request: Request,
    start: str = Query(..., description="Start time (ISO format)"),
    end: str = Query(..., description="End time (ISO format)"),
    group_by: str = Query("day", description="Grouping: day | week | month"),
    usernames: list[str] | None = Query(None),
    tz_offset: int = Query(0),
    _admin=Depends(require_admin),
) -> dict:
    """平台级用量趋势（时间分桶，支持多用户筛选与时区偏移）。"""
    del _admin
    container = request.app.state.container
    try:
        if not start.strip() or not end.strip():
            raise ValueError("start and end must not be empty")
        return await container.usage_meter.summary_global_by_time_range(
            start=start,
            end=end,
            group_by=group_by,
            usernames=_parse_usernames_filter(usernames),
            tz_offset_minutes=tz_offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/users")
async def list_users(
    request: Request,
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(20, ge=1, le=100),
    q: str = Query("", max_length=200),
    role: Literal["user", "admin"] | None = None,
    status: Literal["normal", "disabled", "banned", "retired"] | None = None,
    email_verified: bool | None = None,
    quota: StorageQuotaService = Depends(get_storage_quota),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    payload = await request.app.state.container.user_administration.directory(
        page=page,
        page_size=page_size,
        q=q,
        role=role,
        status=status,
        email_verified=email_verified,
    )
    storage = await quota.statuses([item["id"] for item in payload["items"]])
    for item in payload["items"]:
        item["storage"] = storage[item["id"]].to_payload()
    return payload


@router.get("/users/{user_id}")
async def user_detail(user_id: str, request: Request, _admin=Depends(require_admin)) -> dict:
    try:
        return await request.app.state.container.user_administration.detail(user_id)
    except AuthError as exc:
        raise HTTPException(status_code=404, detail=exc.to_detail()) from exc


@router.get("/users/{user_id}/events")
async def user_events(
    user_id: str,
    request: Request,
    page: int = Query(1, ge=1, le=1_000_000),
    page_size: int = Query(20, ge=1, le=100),
    action: str | None = Query(None, max_length=100, pattern=r"^[a-zA-Z0-9_.-]+$"),
    outcome: Literal["success", "failure"] | None = None,
    _admin=Depends(require_admin),
) -> dict:
    c = request.app.state.container
    if await c.auth.get_user(user_id) is None:
        raise HTTPException(status_code=404, detail=AuthError("user_not_found").to_detail())
    return await c.security_events.page_for_user(
        user_id, page=page, page_size=page_size, action=action, outcome=outcome
    )


@router.put("/users/{user_id}/storage-quota")
async def put_user_storage_quota(
    user_id: str,
    body: StorageQuotaPut,
    auth: AuthService = Depends(get_auth),
    quota: StorageQuotaService = Depends(get_storage_quota),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    if await auth.get_user(user_id) is None:
        raise HTTPException(status_code=404, detail="user not found")
    try:
        status = await quota.set_assignment(user_id, mode=body.mode, quota_bytes=body.quota_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"storage": status.to_payload()}


@router.post("/users/{user_id}/storage-quota/rescan")
async def rescan_user_storage_quota(
    user_id: str,
    auth: AuthService = Depends(get_auth),
    quota: StorageQuotaService = Depends(get_storage_quota),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    if await auth.get_user(user_id) is None:
        raise HTTPException(status_code=404, detail="user not found")
    return {"storage": (await quota.request_rescan(user_id)).to_payload()}


@router.patch("/users/{user_id}")
async def patch_user(
    user_id: str,
    body: UserPatch,
    request: Request,
    admin_ctx=Depends(require_admin_session),
) -> dict:
    session_id, admin = admin_ctx
    container = request.app.state.container
    try:
        user, revoked = await container.user_administration.update(
            admin.id,
            str(session_id),
            user_id,
            changes=body.model_dump(include={"role", "is_active", "is_banned"}, exclude_none=True),
            expected_updated_at=body.expected_updated_at,
            reason=body.reason,
        )
    except AuthError as exc:
        status = 404 if exc.code == "user_not_found" else 409 if exc.code == "user_changed" else 400
        raise HTTPException(status_code=status, detail=exc.to_detail()) from exc
    disabled_or_banned = body.is_banned is True or body.is_active is False
    if disabled_or_banned:
        # 账号封禁/停用后立即取消该用户仍在执行的回合（含不调工具的纯生成回合）。
        container.active_queries.cancel_for_user(user_id, force=True)
    if revoked:
        reason = "account_disabled" if disabled_or_banned else "session_revoked"
        await push_auth_revoked(request, revoked, reason)
    return {"user": managed_user(user)}


@router.post("/users/{user_id}/retirement")
async def retire_user(
    user_id: str,
    body: UserRetirement,
    request: Request,
    tasks: BackgroundTasks,
    admin_ctx=Depends(require_admin_session),
) -> dict:
    session_id, admin = admin_ctx
    service = request.app.state.container.account_retirement
    try:
        revoked = await service.retire_for_admin(
            admin.id,
            str(session_id),
            user_id,
            expected_updated_at=body.expected_updated_at,
            reason=body.reason,
        )
    except AuthError as exc:
        status = 404 if exc.code == "user_not_found" else 409 if exc.code == "user_changed" else 400
        raise HTTPException(status_code=status, detail=exc.to_detail()) from exc
    if revoked:
        await push_auth_revoked(request, revoked, "account_disabled")
    tasks.add_task(service.run, user_id)
    user = await request.app.state.container.auth.get_user(user_id)
    return {"user": managed_user(user)}
