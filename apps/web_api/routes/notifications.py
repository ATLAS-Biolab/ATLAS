"""User-facing notification routes (pure HTTP pull + inbox operations)."""

from __future__ import annotations

from typing import Literal

from core.notifications import (
    Announcement,
    HistoryEntry,
    InboxItem,
    NotificationService,
    normalize_utc_iso,
)
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse

from apps.web_api.notification_actions import HANDLERS, ActionView, action_view, action_views
from apps.web_api.routes.avatar import serve_local_image
from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/notifications", tags=["notifications"])

NOTIFICATION_IMAGE_PREFIX = "notifications"


def get_notifications(request: Request) -> NotificationService:
    return request.app.state.container.notifications


def _user_created_iso(user) -> str | None:
    return normalize_utc_iso(getattr(user, "created_at", None))


def _announcement_dict(ann: Announcement) -> dict:
    return {
        "id": ann.id,
        "kind": "announcement",
        "event_type": "announcement",
        "title": ann.title,
        "content": ann.content,
        "cover_image_url": ann.cover_image_url,
        "category": ann.category,
        "expire_at": ann.expire_at,
        "created_at": ann.created_at,
        "actions": [],
        "state": None,
    }


def _inbox_dict(item: InboxItem, view: ActionView) -> dict:
    return {
        "id": item.id,
        "kind": "inbox",
        "event_type": item.event_type,
        "data": item.data,
        "created_at": item.created_at,
        **view.payload(),
    }


def _entry_dict(entry: HistoryEntry, views: dict[str, ActionView]) -> dict:
    if entry.kind == "announcement" and entry.announcement is not None:
        base = _announcement_dict(entry.announcement)
    elif entry.inbox is not None:
        base = _inbox_dict(entry.inbox, views.get(entry.inbox.id, ActionView()))
    else:
        return {}
    return {**base, "read": entry.read, "read_at": entry.read_at}


@router.get("/summary")
async def get_summary(
    auth_ctx=Depends(require_user),
    notifications: NotificationService = Depends(get_notifications),
) -> dict:
    """门户轻量摘要：未读总数 + 最新 1 条待自动弹出公告（若已读或过期则为 null）+ 最新未读业务通知。"""
    _, user = auth_ctx
    since = _user_created_iso(user)
    summary = await notifications.summary_for_user(user.id, user_created_at=since)
    return {
        "unread_count": summary.unread_count,
        "pending_modal": (
            _announcement_dict(summary.pending_modal) if summary.pending_modal is not None else None
        ),
        "latest_inbox": (
            _inbox_dict(summary.latest_inbox, ActionView())
            if summary.latest_inbox is not None
            else None
        ),
    }


@router.get("/history")
async def list_history(
    request: Request,
    tab: Literal["all", "unread", "actionable"] = Query(default="all"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=50),
    auth_ctx=Depends(require_user),
    notifications: NotificationService = Depends(get_notifications),
) -> dict:
    _, user = auth_ctx
    since = _user_created_iso(user)
    entries, total = await notifications.list_history_for_user(
        user.id, user_created_at=since, tab=tab, page=page, page_size=page_size
    )
    inbox_items = [entry.inbox for entry in entries if entry.inbox is not None]
    views = await action_views(request, inbox_items, user.id) if inbox_items else {}
    return {
        "items": [_entry_dict(entry, views) for entry in entries],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.post("/read-all")
async def mark_all_read(
    auth_ctx=Depends(require_user),
    notifications: NotificationService = Depends(get_notifications),
) -> dict:
    _, user = auth_ctx
    await notifications.mark_all_read(user.id, user_created_at=_user_created_iso(user))
    return {"ok": True}


@router.post("/{notification_id}/read")
async def mark_read(
    notification_id: str,
    auth_ctx=Depends(require_user),
    notifications: NotificationService = Depends(get_notifications),
) -> dict:
    _, user = auth_ctx
    ok = await notifications.mark_read(
        user.id, notification_id, user_created_at=_user_created_iso(user)
    )
    if not ok:
        raise HTTPException(status_code=404, detail="notification not found")
    return {"id": notification_id, "read": True}


@router.post("/{notification_id}/actions/{action_id}")
async def perform_action(
    notification_id: str,
    action_id: str,
    request: Request,
    auth_ctx=Depends(require_user),
    notifications: NotificationService = Depends(get_notifications),
) -> dict:
    """执行通知内操作；成功与 409（已在别处处理）均同步置已读。"""
    _, user = auth_ctx
    item = await notifications.get_inbox_item_for_user(user.id, notification_id)
    if item is None:
        raise HTTPException(status_code=404, detail="notification not found")
    view = await action_view(request, item, user.id)
    if action_id not in {act.id for act in view.actions}:
        if view.state is not None:
            await notifications.mark_read(user.id, notification_id)
        raise HTTPException(
            status_code=409,
            detail={
                "code": "action_unavailable",
                "state": view.state,
                "read": view.state is not None,
            },
        )
    try:
        await HANDLERS[item.event_type].perform(request, item, user.id, action_id)
    except HTTPException as exc:
        if exc.status_code != 404:
            raise
        latest = await action_view(request, item, user.id)
        if latest.state is not None:
            await notifications.mark_read(user.id, notification_id)
        raise HTTPException(
            status_code=409,
            detail={
                "code": "action_unavailable",
                "state": latest.state,
                "read": latest.state is not None,
            },
        ) from None
    await notifications.mark_read(user.id, notification_id)
    latest = await action_view(request, item, user.id)
    return {"id": notification_id, **latest.payload(), "read": True}


@router.get("/images/{object_key:path}")
async def get_notification_image(object_key: str, request: Request) -> FileResponse:
    """本地回源：公告配图（仅限 notifications/ 前缀）。"""
    return serve_local_image(
        request.app.state.container.object_store,
        prefix=NOTIFICATION_IMAGE_PREFIX,
        object_key=object_key,
        not_found_detail="notification image not found",
    )
