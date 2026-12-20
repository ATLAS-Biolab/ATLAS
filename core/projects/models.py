"""Project ownership and membership models."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from core.tools.paths import WorkspaceScope, member_scope


class ProjectRole(StrEnum):
    OWNER = "owner"
    EDITOR = "editor"
    VIEWER = "viewer"


class ProjectState(StrEnum):
    ACTIVE = "active"
    # 删除已确认：成员关系已撤销，等待清理作业完成后删行。
    CLOSING = "closing"


class Project(BaseModel):
    id: str
    name: str
    slug: str
    owner_id: str
    settings: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
    state: ProjectState = ProjectState.ACTIVE

    model_config = {"extra": "forbid"}


class UserProjectActivity(BaseModel):
    """当前用户视角下的项目与最近任务进度时间（各成员独立隔离）。"""

    project: Project
    last_activity_at: datetime
    last_task_completed_at: datetime | None = None
    last_session_updated_at: datetime | None = None

    model_config = {"extra": "forbid"}


class ProjectUnreadSummary(BaseModel):
    """当前用户在单个项目内未读主会话聚合摘要。"""

    unread_session_count: int = 0
    unread_tone: Literal["done", "bad"] | None = None

    model_config = {"extra": "forbid"}


class ProjectMember(BaseModel):
    project_id: str
    user_id: str
    role: ProjectRole
    added_at: datetime

    model_config = {"extra": "forbid"}

    def workspace_scope(self) -> WorkspaceScope:
        """This member's project personal disk (``/workspace`` in project sessions)."""
        return member_scope(self.project_id, self.user_id)


class ProjectAccessPolicy:
    @staticmethod
    def can_read(member: ProjectMember | None) -> bool:
        return member is not None

    @staticmethod
    def can_write(member: ProjectMember | None) -> bool:
        return member is not None and member.role in {ProjectRole.OWNER, ProjectRole.EDITOR}

    @staticmethod
    def can_manage(member: ProjectMember | None) -> bool:
        """项目设置、邀请、成员管理与删除仅项目所有者。"""
        return member is not None and member.role == ProjectRole.OWNER


class JoinMode(StrEnum):
    DIRECT = "direct"
    APPROVAL = "approval"


class ProjectInviteSettings(BaseModel):
    """项目邀请设置；``link_secret`` 只用于签名邀请链接，不得出现在任何响应中。"""

    project_id: str
    join_mode: JoinMode = JoinMode.DIRECT
    link_secret: str
    updated_at: datetime

    model_config = {"extra": "forbid"}


class JoinRequestStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ProjectJoinRequest(BaseModel):
    """一个用户对项目的最近一次加入申请；再次申请复用同一行。"""

    id: str
    project_id: str
    user_id: str
    status: JoinRequestStatus = JoinRequestStatus.PENDING
    created_at: datetime
    decided_at: datetime | None = None
    decided_by: str | None = None

    model_config = {"extra": "forbid"}


class ProjectCleanupJob(BaseModel):
    """可重试的物理清理：``kind=member`` 清一名成员，``kind=project`` 清整个项目。"""

    id: str
    project_id: str
    kind: str
    user_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    status: str = "pending"
    attempts: int = 0
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"extra": "forbid"}


class SharedFile(BaseModel):
    """``/shared`` 下一个已发布文件的归属元数据；``path`` 为共享根内相对路径。"""

    id: str
    project_id: str
    path: str
    published_by_user_id: str
    owner_user_id: str
    version: int = 1
    sha256: str
    size_bytes: int = 0
    created_at: datetime
    updated_at: datetime

    model_config = {"extra": "forbid"}
