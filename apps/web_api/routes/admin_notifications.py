"""Admin platform announcement management (immediate publish, no drafts/scheduling)."""

from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import datetime
from typing import Any, Literal

from core.notifications import (
    Announcement,
    AnnouncementStatus,
    Category,
    EmailDelivery,
    EmailDeliveryStatus,
    EmailStats,
    NotificationService,
    normalize_utc_iso,
)
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from apps.web_api.adapters.avatar import AvatarError, process_notification_image
from apps.web_api.auth_deps import require_admin
from apps.web_api.routes.avatar import read_image_bounded
from apps.web_api.routes.notifications import NOTIFICATION_IMAGE_PREFIX

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth/admin/notifications", tags=["admin-notifications"])

_IMAGE_ERROR_MESSAGES = {
    "too_large": "图片文件不能超过 5MB",
    "invalid_image": "无法识别的图片文件",
}


class AnnouncementCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=10000)
    category: Category = Category.ANNOUNCEMENT
    cover_image_url: str | None = Field(default=None, max_length=500)
    expire_at: datetime | None = None
    send_email: bool = False


class AnnouncementPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=120)
    content: str | None = Field(default=None, min_length=1, max_length=10000)
    category: Category | None = None
    cover_image_url: str | None = Field(default=None, max_length=500)
    expire_at: datetime | None = None


class AnnouncementBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["archive", "delete"]
    ids: list[str] = Field(min_length=1, max_length=100)


def get_notifications(request: Request) -> NotificationService:
    return request.app.state.container.notifications


def _spawn_email_dispatch(
    request: Request, notifications: NotificationService, announcement_id: str
) -> None:
    tasks: set[asyncio.Task[Any]] = request.app.state.container.email_send_tasks
    task = asyncio.create_task(notifications.send_email_deliveries(announcement_id))
    tasks.add(task)

    def _discard(done: asyncio.Task[Any]) -> None:
        tasks.discard(done)
        if done.cancelled():
            return
        exc = done.exception()
        if exc is not None:
            logger.warning("notification email delivery task failed", exc_info=exc)

    task.add_done_callback(_discard)


async def _audit(
    request: Request,
    action: str,
    *,
    actor_id: str,
    target_id: str | None = None,
    reason: str = "",
) -> None:
    events = getattr(request.app.state.container, "security_events", None)
    if events is None:
        return
    try:
        await events.record(action, actor_id=actor_id, target_id=target_id, reason=reason)
    except Exception:  # noqa: BLE001 — 审计失败不阻断管理操作
        logger.warning("notification audit record failed action=%s", action, exc_info=True)


async def _author_names(request: Request, ids: set[str]) -> dict[str, str]:
    lookup = {uid for uid in ids if uid and uid != "system"}
    if not lookup:
        return {}
    users = getattr(request.app.state.container, "users", None)
    if users is None or not hasattr(users, "find_names_by_ids"):
        return {}
    found = await users.find_names_by_ids(lookup)
    return {uid: (nickname or username or uid) for uid, (username, nickname) in found.items()}


def _announcement_dict(
    ann: Announcement,
    *,
    read_count: int = 0,
    email_stats: EmailStats | None = None,
    author_name: str | None = None,
) -> dict[str, Any]:
    stats = email_stats or EmailStats()
    return {
        "id": ann.id,
        "title": ann.title,
        "content": ann.content,
        "cover_image_url": ann.cover_image_url,
        "category": ann.category,
        "status": ann.status,
        "expire_at": ann.expire_at,
        "audience_snapshot_count": ann.audience_snapshot_count,
        "read_count": read_count,
        "send_email": stats.total > 0,
        "email_stats": stats.to_dict(),
        "created_by": ann.created_by,
        "created_by_name": author_name or ann.created_by,
        "created_at": ann.created_at,
        "updated_at": ann.updated_at,
    }


def _email_delivery_dict(item: EmailDelivery) -> dict[str, Any]:
    return {
        "id": item.id,
        "user_id": item.user_id,
        "address": item.address,
        "status": item.status,
        "error": item.error,
        "retry_count": item.retry_count,
        "next_retry_at": item.next_retry_at,
        "sent_at": item.sent_at,
        "created_at": item.created_at,
    }


@router.post("/images", status_code=201)
async def upload_notification_image(
    request: Request,
    file: UploadFile = File(...),
    admin=Depends(require_admin),
) -> dict:
    """上传公告配图（png/jpeg/webp/gif，≤5MB，去 EXIF，长边 ≤1600px 转 WebP）。"""
    try:
        data = await read_image_bounded(file)
        webp = await asyncio.to_thread(process_notification_image, data)
    except AvatarError as exc:
        raise HTTPException(
            status_code=400, detail=_IMAGE_ERROR_MESSAGES.get(exc.code, exc.code)
        ) from exc
    key = f"{NOTIFICATION_IMAGE_PREFIX}/{secrets.token_hex(8)}.webp"
    url = await request.app.state.container.object_store.put(
        key=key, data=webp, content_type="image/webp"
    )
    await _audit(request, "notification.image_uploaded", actor_id=admin.id, target_id=key)
    return {"image_url": url}


@router.post("", status_code=201)
async def create_notification(
    body: AnnouncementCreate,
    request: Request,
    notifications: NotificationService = Depends(get_notifications),
    admin=Depends(require_admin),
) -> dict:
    try:
        ann, email_stats = await notifications.publish_announcement(
            title=body.title,
            content=body.content,
            created_by=admin.id,
            category=body.category.value,
            cover_image_url=body.cover_image_url,
            expire_at=normalize_utc_iso(body.expire_at),
            send_email=body.send_email,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if email_stats.pending > 0:
        _spawn_email_dispatch(request, notifications, ann.id)
    await _audit(
        request,
        "notification.created",
        actor_id=admin.id,
        target_id=ann.id,
        reason=f"category={ann.category} send_email={body.send_email}",
    )
    return _announcement_dict(
        ann,
        read_count=0,
        email_stats=email_stats,
        author_name=admin.nickname or admin.username,
    )


@router.get("")
async def list_notifications(
    request: Request,
    status: AnnouncementStatus | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    notifications: NotificationService = Depends(get_notifications),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    rows, total = await notifications.list_admin(
        status=status.value if status is not None else None,
        page=page,
        page_size=page_size,
    )
    names = await _author_names(request, {ann.created_by for ann, _, _ in rows})
    return {
        "items": [
            _announcement_dict(
                ann,
                read_count=read_count,
                email_stats=email_stats,
                author_name=names.get(ann.created_by),
            )
            for ann, read_count, email_stats in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.post("/batch")
async def batch_notifications(
    body: AnnouncementBatch,
    request: Request,
    notifications: NotificationService = Depends(get_notifications),
    admin=Depends(require_admin),
) -> dict:
    if body.action == "archive":
        affected = await notifications.archive_many(body.ids)
        audit_action = "notification.batch_archived"
    else:
        affected = await notifications.delete_many(body.ids)
        audit_action = "notification.batch_deleted"
    await _audit(
        request,
        audit_action,
        actor_id=admin.id,
        reason=f"affected={affected} ids={','.join(body.ids)}",
    )
    return {"action": body.action, "affected": affected}


@router.patch("/{notification_id}")
async def patch_notification(
    notification_id: str,
    body: AnnouncementPatch,
    request: Request,
    notifications: NotificationService = Depends(get_notifications),
    admin=Depends(require_admin),
) -> dict:
    raw = body.model_dump(exclude_unset=True)
    if not raw:
        raise HTTPException(status_code=400, detail="no fields to patch")
    fields: dict[str, Any] = {}
    for key, value in raw.items():
        if isinstance(value, datetime):
            fields[key] = normalize_utc_iso(value)
        elif isinstance(value, Category):
            fields[key] = value.value
        else:
            fields[key] = value
    try:
        updated = await notifications.update_announcement(notification_id, fields)
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="notification not found")
    read_count, email_stats = await notifications.announcement_stats(updated.id)
    names = await _author_names(request, {updated.created_by})
    await _audit(request, "notification.updated", actor_id=admin.id, target_id=updated.id)
    return _announcement_dict(
        updated,
        read_count=read_count,
        email_stats=email_stats,
        author_name=names.get(updated.created_by),
    )


@router.post("/{notification_id}/archive")
async def archive_notification(
    notification_id: str,
    request: Request,
    notifications: NotificationService = Depends(get_notifications),
    admin=Depends(require_admin),
) -> dict:
    archived = await notifications.archive_announcement(notification_id)
    if archived is None:
        raise HTTPException(status_code=404, detail="notification not found")
    await _audit(request, "notification.archived", actor_id=admin.id, target_id=archived.id)
    return {"id": archived.id, "status": archived.status}


@router.delete("/{notification_id}", status_code=204)
async def delete_notification(
    notification_id: str,
    request: Request,
    notifications: NotificationService = Depends(get_notifications),
    admin=Depends(require_admin),
) -> None:
    if not await notifications.delete_announcement(notification_id):
        raise HTTPException(status_code=404, detail="notification not found")
    await _audit(request, "notification.deleted", actor_id=admin.id, target_id=notification_id)


@router.get("/{notification_id}/emails")
async def list_email_deliveries(
    notification_id: str,
    status: EmailDeliveryStatus | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    notifications: NotificationService = Depends(get_notifications),
    _admin=Depends(require_admin),
) -> dict:
    del _admin
    if await notifications.get_announcement(notification_id) is None:
        raise HTTPException(status_code=404, detail="notification not found")
    items, total, stats = await notifications.list_email_deliveries(
        notification_id,
        status=status.value if status is not None else None,
        page=page,
        page_size=page_size,
    )
    return {
        "items": [_email_delivery_dict(item) for item in items],
        "total": total,
        "page": page,
        "page_size": page_size,
        "stats": stats.to_dict(),
    }


@router.post("/{notification_id}/emails/retry")
async def retry_failed_emails(
    notification_id: str,
    request: Request,
    notifications: NotificationService = Depends(get_notifications),
    admin=Depends(require_admin),
) -> dict:
    try:
        retried = await notifications.retry_failed_for_announcement(notification_id)
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if retried is None:
        raise HTTPException(status_code=404, detail="notification not found")
    if retried > 0:
        _spawn_email_dispatch(request, notifications, notification_id)
    await _audit(
        request,
        "notification.emails_retried",
        actor_id=admin.id,
        target_id=notification_id,
        reason=f"retried={retried}",
    )
    return {"id": notification_id, "retried": retried}
