"""Storage quota REST."""

from __future__ import annotations

from core.filesystem.quota import StorageQuotaExceededError, StorageQuotaService
from core.tools.paths import WorkspaceScope
from fastapi import APIRouter, Depends, HTTPException, Request

from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/filesystem", tags=["filesystem"])


def get_storage_quota(request: Request) -> StorageQuotaService:
    return request.app.state.container.storage_quota


def quota_http_error(exc: StorageQuotaExceededError) -> HTTPException:
    return HTTPException(status_code=507, detail=exc.to_detail())


async def reserve_or_507(
    quota: StorageQuotaService, scope: WorkspaceScope, incoming_bytes: int
) -> None:
    try:
        await quota.reserve(scope, incoming_bytes)
    except StorageQuotaExceededError as exc:
        raise quota_http_error(exc) from exc


@router.get("/quota")
async def get_quota(
    quota: StorageQuotaService = Depends(get_storage_quota),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    status = await quota.status(user.id)
    payload = status.to_payload()
    # 管理员设置的原始值只给管理端看。
    payload.pop("quota_mode")
    payload.pop("custom_quota_bytes")
    return payload
