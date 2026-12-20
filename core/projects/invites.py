"""Project invite links and join requests.

邀请链接不落库：``<project_id>.<签发毫秒 base36>.<HMAC>``，密钥存在项目邀请设置里。
链接自签发起 ``ttl`` 内有效，不限人数；每次复制签发新链接，旧链接在过期前仍可用。
加入方式由项目设置决定：``direct`` 兑换即成为成员，``approval`` 只提交申请，
由所有者同意后才成为成员。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from core.projects.models import (
    JoinMode,
    JoinRequestStatus,
    Project,
    ProjectInviteSettings,
    ProjectJoinRequest,
    ProjectMember,
    ProjectRole,
    ProjectState,
)
from core.projects.repository import ProjectInviteRepository, ProjectRepository

# 允许的签发时刻超前量，容忍多实例间的时钟偏差。
_CLOCK_SKEW = timedelta(minutes=5)


class InviteUnavailableError(Exception):
    """``invalid``：链接无法验证（伪造或项目不可用）；``expired``：超过有效期。"""

    def __init__(self, status: str) -> None:
        super().__init__(f"invite {status}")
        self.status = status


@dataclass(frozen=True)
class IssuedLink:
    token: str
    expires_at: datetime


@dataclass(frozen=True)
class InvitePreview:
    project: Project
    status: str
    expires_at: datetime
    join_mode: JoinMode
    member: ProjectMember | None
    request: ProjectJoinRequest | None


@dataclass(frozen=True)
class AcceptOutcome:
    """``member`` 有值即已是成员；否则 ``request`` 为待审批申请。"""

    member: ProjectMember | None
    joined: bool
    request: ProjectJoinRequest | None
    created_request: bool = False
    project: Project | None = None


def _sign(secret: str, payload: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:16]).decode("ascii").rstrip("=")


def _to_base36(value: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while True:
        value, rem = divmod(value, 36)
        out = digits[rem] + out
        if value == 0:
            return out


class ProjectInviteService:
    def __init__(
        self,
        invites: ProjectInviteRepository,
        projects: ProjectRepository,
        *,
        ttl_days: Callable[[], int],
    ) -> None:
        self._invites = invites
        self._projects = projects
        self._ttl_days = ttl_days

    @property
    def ttl(self) -> timedelta:
        return timedelta(days=max(1, self._ttl_days()))

    async def settings(self, project_id: str) -> ProjectInviteSettings:
        existing = await self._invites.get_settings(project_id)
        if existing is not None:
            return existing
        return await self._invites.ensure_settings(project_id, secrets.token_urlsafe(32))

    async def set_join_mode(self, project_id: str, mode: JoinMode) -> ProjectInviteSettings:
        async with self._projects.guard_project(project_id, for_update=True) as project:
            if project is None:
                raise InviteUnavailableError("invalid")
            await self.settings(project_id)
            await self._invites.update_join_mode(project_id, mode)
            updated = await self._invites.get_settings(project_id)
            if updated is None:
                raise InviteUnavailableError("invalid")
            return updated

    async def reset_link(self, project_id: str) -> ProjectInviteSettings:
        """轮换项目邀请签名密钥，立即作废此前签发的全部邀请链接。"""
        async with self._projects.guard_project(project_id, for_update=True) as project:
            if project is None:
                raise InviteUnavailableError("invalid")
            await self.settings(project_id)
            await self._invites.update_secret(project_id, secrets.token_urlsafe(32))
            updated = await self._invites.get_settings(project_id)
            if updated is None:
                raise InviteUnavailableError("invalid")
            return updated

    async def issue_link(self, project_id: str) -> IssuedLink:
        settings = await self.settings(project_id)
        now = datetime.now(UTC)
        payload = f"{project_id}.{_to_base36(int(now.timestamp() * 1000))}"
        return IssuedLink(
            token=f"{payload}.{_sign(settings.link_secret, payload)}",
            expires_at=now + self.ttl,
        )

    @staticmethod
    def _parse_token(token: str) -> tuple[str, str, str, datetime]:
        parts = token.split(".")
        if len(parts) != 3:
            raise InviteUnavailableError("invalid")
        project_id, issued, signature = parts
        try:
            issued_at = datetime.fromtimestamp(int(issued, 36) / 1000, UTC)
        except (ValueError, OverflowError, OSError) as exc:
            raise InviteUnavailableError("invalid") from exc
        if issued_at > datetime.now(UTC) + _CLOCK_SKEW:
            raise InviteUnavailableError("invalid")
        return project_id, issued, signature, issued_at

    async def _verify(self, token: str) -> tuple[Project, ProjectInviteSettings, datetime]:
        """返回 (项目, 设置, 过期时刻)；签名不对或项目不可用一律 ``invalid``。"""
        project_id, issued, signature, issued_at = self._parse_token(token)
        settings = await self._invites.get_settings(project_id)
        if settings is None or not hmac.compare_digest(
            signature, _sign(settings.link_secret, f"{project_id}.{issued}")
        ):
            raise InviteUnavailableError("invalid")
        project = await self._projects.find_by_id(project_id)
        if project is None or project.state != ProjectState.ACTIVE:
            raise InviteUnavailableError("invalid")
        return project, settings, issued_at + self.ttl

    async def preview(self, token: str, *, user_id: str) -> InvitePreview:
        project, settings, expires_at = await self._verify(token)
        return InvitePreview(
            project=project,
            status="active" if expires_at > datetime.now(UTC) else "expired",
            expires_at=expires_at,
            join_mode=settings.join_mode,
            member=await self._projects.get_member(project.id, user_id),
            request=await self._invites.get_request(project.id, user_id),
        )

    async def accept(self, token: str, *, user_id: str) -> AcceptOutcome:
        """直接加入模式兑换为成员；申请模式只提交申请。已是成员则原样返回（不改角色）。"""
        project_id, issued, signature, issued_at = self._parse_token(token)
        # 先取 auth_operation_guard（与 add_member / retirement 锁序一致），再锁项目行防 TOCTOU。
        async with self._projects.guard_join(project_id, user_id) as project:
            if project is None:
                raise InviteUnavailableError("invalid")
            settings = await self._invites.get_settings(project_id)
            if settings is None or not hmac.compare_digest(
                signature, _sign(settings.link_secret, f"{project_id}.{issued}")
            ):
                raise InviteUnavailableError("invalid")
            existing = await self._projects.get_member(project_id, user_id)
            if existing is not None:
                return AcceptOutcome(member=existing, joined=False, request=None, project=project)
            if issued_at + self.ttl <= datetime.now(UTC):
                raise InviteUnavailableError("expired")
            if settings.join_mode == JoinMode.APPROVAL:
                request, created = await self._invites.submit_request_checked(project_id, user_id)
                return AcceptOutcome(
                    member=None,
                    joined=False,
                    request=request,
                    created_request=created,
                    project=project,
                )
            member, joined = await self._projects.add_member_if_absent(
                project_id, user_id, ProjectRole.EDITOR
            )
            return AcceptOutcome(member=member, joined=joined, request=None, project=project)

    async def find_request(self, request_id: str) -> ProjectJoinRequest | None:
        return await self._invites.find_request(request_id)

    async def find_requests(self, request_ids: set[str]) -> dict[str, ProjectJoinRequest]:
        return await self._invites.find_requests(request_ids)

    async def pending_requests(self, project_id: str) -> list[ProjectJoinRequest]:
        return await self._invites.list_pending(project_id)

    async def decide(
        self, *, project_id: str, request_id: str, approve: bool, decided_by: str
    ) -> tuple[ProjectJoinRequest, ProjectMember | None] | None:
        """处理待审批申请；返回 (申请, 同意后新增的成员)。申请不存在或已处理返回 None。"""
        initial = await self._invites.find_request(request_id)
        if initial is None or initial.project_id != project_id:
            return None
        guard = (
            self._projects.guard_join(project_id, initial.user_id)
            if approve
            else self._projects.guard_project(project_id)
        )
        async with guard as project:
            if project is None:
                return None
            request = await self._invites.find_request(request_id)
            if request is None or request.project_id != project_id:
                return None
            status = JoinRequestStatus.APPROVED if approve else JoinRequestStatus.REJECTED
            if not await self._invites.decide(request_id, status, decided_by):
                return None
            member: ProjectMember | None = None
            if approve:
                added, inserted = await self._projects.add_member_if_absent(
                    project_id, request.user_id, ProjectRole.EDITOR
                )
                if inserted:
                    member = added
            decided = await self._invites.find_request(request_id)
            return (decided or request), member
