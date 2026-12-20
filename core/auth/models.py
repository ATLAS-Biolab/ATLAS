"""Authentication domain models."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Role(StrEnum):
    USER = "user"
    ADMIN = "admin"


def is_admin_role(role: Role | str | None) -> bool:
    """Single source of truth for instance-administrator privilege checks."""
    return role == Role.ADMIN or role == Role.ADMIN.value


class PermissionValue(StrEnum):
    AUTO_APPROVE = "auto_approve"
    ASK = "ask"
    DENY = "deny"


class User(BaseModel):
    id: str
    username: str
    nickname: str = ""
    email: str | None = None
    # 本地密码哈希；空字符串表示无本地密码（邮箱验证码账号及未来 OAuth 账号）
    password_hash: str = ""
    # 头像 URL 预留；本地注册暂不采集，第三方登录可回填
    avatar_url: str | None = None
    role: Role = Role.USER
    is_active: bool = True
    is_banned: bool = False
    organization: str | None = None
    phone: str | None = None
    team_id: str | None = None
    group_id: str | None = None
    email_verified: bool = False
    account_state: str = "active"
    auth_epoch: int = 0
    preferences: dict[str, Any] = Field(default_factory=dict)
    settings: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime

    model_config = {"extra": "forbid"}


class AuthIdentity(BaseModel):
    """第三方登录身份绑定（Google / WeChat 等）。本地密码账号可不写此表。"""

    id: str
    user_id: str
    provider: str  # google | wechat | ...
    subject: str  # 提供方稳定用户 ID（sub / unionid 等）
    profile: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime

    model_config = {"extra": "forbid"}


class AuthSession(BaseModel):
    id: str
    user_id: str
    expires_at: datetime
    created_at: datetime
    is_active: bool = True

    model_config = {"extra": "forbid"}


class PermissionRequest(BaseModel):
    request_id: str
    tool_name: str
    operation: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    # 由 RbacPermissionHook 从 user_context 透传，供 BFF 在用户勾选
    # 「本会话/全局不再提示」时定位 allowlist 作用域（可选）。
    user_id: str | None = None
    session_id: str | None = None
    # 请求级确认超时（秒）；None 时使用确认桥的默认超时。
    timeout_seconds: float | None = None
    # 子代理来源身份（主代理为空），便于并发审批时向用户标明请求来源。
    agent_id: str | None = None
    agent_name: str | None = None
    run_id: str | None = None
    # 是否允许用户在弹窗勾选「本会话/全局不再提示」；声明式 ask 规则与 always_confirm 为 False。
    allow_remember: bool = True

    model_config = {"extra": "forbid"}


class TurnAuthRevokedError(RuntimeError):
    """Raised once paired tool results are persisted after mid-turn account/project revocation."""

    def __init__(
        self,
        reason: str = "account_disabled",
        message: str = "",
        *,
        extra_data: dict[str, Any] | None = None,
    ) -> None:
        self.reason = reason or "account_disabled"
        self.extra_data = dict(extra_data) if extra_data else None
        super().__init__(message or f"turn aborted: {self.reason}")
