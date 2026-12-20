"""通知内操作：按 ``event_type`` 注册处理器。

处理器每次按业务当前状态给出可点的操作与结果状态，不落库；在别处（如成员弹窗）
处理过的事项，通知里随之显示结果而不再给按钮。``action_views`` 按 ``request_id``
批量查询申请记录，并按去重后的 ``project_id`` 批量查询当前用户管理权限。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Protocol

from core.notifications.models import EVENT_PROJECT_JOIN_REQUESTED, InboxItem
from core.projects.models import JoinRequestStatus, ProjectAccessPolicy, ProjectJoinRequest
from fastapi import Request

from apps.web_api.routes.project_members import (
    decide_join_request_as,
    get_invites,
)
from apps.web_api.routes.projects import get_projects


@dataclass(frozen=True)
class NotificationAction:
    id: str
    tone: str = "default"


@dataclass(frozen=True)
class ActionView:
    actions: list[NotificationAction] = field(default_factory=list)
    state: str | None = None

    def payload(self) -> dict:
        return {
            "actions": [{"id": item.id, "tone": item.tone} for item in self.actions],
            "state": self.state,
        }


class NotificationActionHandler(Protocol):
    async def view(self, request: Request, item: InboxItem, user_id: str) -> ActionView: ...

    async def views_batch(
        self, request: Request, items: Sequence[InboxItem], user_id: str
    ) -> dict[str, ActionView]: ...

    async def perform(
        self, request: Request, item: InboxItem, user_id: str, action_id: str
    ) -> None: ...


class JoinRequestActions:
    """加入申请：待处理时给「同意 / 拒绝」，处理后显示结果。"""

    _STATES = {
        JoinRequestStatus.APPROVED: "approved",
        JoinRequestStatus.REJECTED: "rejected",
    }

    @classmethod
    def _resolve(
        cls,
        join_req: ProjectJoinRequest | None,
        *,
        project_id: str,
        can_manage: bool,
    ) -> ActionView:
        if join_req is None or join_req.project_id != project_id:
            return ActionView(state="expired")
        if join_req.status != JoinRequestStatus.PENDING:
            return ActionView(state=cls._STATES[join_req.status])
        if not can_manage:
            return ActionView(state="expired")
        return ActionView(
            actions=[NotificationAction("approve", "primary"), NotificationAction("reject")]
        )

    async def view(self, request: Request, item: InboxItem, user_id: str) -> ActionView:
        return (await self.views_batch(request, [item], user_id)).get(item.id, ActionView())

    async def views_batch(
        self, request: Request, items: Sequence[InboxItem], user_id: str
    ) -> dict[str, ActionView]:
        request_ids: set[str] = set()
        project_ids: set[str] = set()
        for item in items:
            pid = str(item.data.get("project_id") or "")
            rid = str(item.data.get("request_id") or "")
            if pid and rid:
                project_ids.add(pid)
                request_ids.add(rid)
        if not request_ids:
            return {item.id: ActionView() for item in items}

        found = await get_invites(request).find_requests(request_ids)
        members = await get_projects(request).get_members_for_user(sorted(project_ids), user_id)
        manage_cache = {
            pid: ProjectAccessPolicy.can_manage(members.get(pid)) for pid in project_ids
        }

        result: dict[str, ActionView] = {}
        for item in items:
            pid = str(item.data.get("project_id") or "")
            rid = str(item.data.get("request_id") or "")
            if not pid or not rid:
                result[item.id] = ActionView()
                continue
            result[item.id] = self._resolve(
                found.get(rid), project_id=pid, can_manage=manage_cache.get(pid, False)
            )
        return result

    async def perform(
        self, request: Request, item: InboxItem, user_id: str, action_id: str
    ) -> None:
        await decide_join_request_as(
            request,
            get_projects(request),
            get_invites(request),
            user_id=user_id,
            project_id=str(item.data["project_id"]),
            request_id=str(item.data["request_id"]),
            approve=action_id == "approve",
        )


HANDLERS: dict[str, NotificationActionHandler] = {
    EVENT_PROJECT_JOIN_REQUESTED: JoinRequestActions(),
}


async def action_view(request: Request, item: InboxItem, user_id: str) -> ActionView:
    handler = HANDLERS.get(item.event_type)
    if handler is None:
        return ActionView()
    return await handler.view(request, item, user_id)


async def action_views(
    request: Request, items: Sequence[InboxItem], user_id: str
) -> dict[str, ActionView]:
    grouped: dict[str, list[InboxItem]] = {}
    for item in items:
        if item.event_type in HANDLERS:
            grouped.setdefault(item.event_type, []).append(item)
    result: dict[str, ActionView] = {}
    for event_type, group in grouped.items():
        result.update(await HANDLERS[event_type].views_batch(request, group, user_id))
    return result
