"""Conversation snapshot models."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel


class SnapshotAudience(StrEnum):
    """``users``：仅创建者与指定账号；``authenticated``：持链接且已登录账号；``link``：任何持链接者（免登录）。"""

    USERS = "users"
    LINK = "link"
    AUTHENTICATED = "authenticated"


class SnapshotResourceKind(StrEnum):
    FILE = "file"
    ATTACHMENT = "attachment"


class ConversationSnapshot(BaseModel):
    id: str
    created_by: str
    source_session_id: str
    source_project_id: str | None = None
    title: str = ""
    audience: SnapshotAudience
    token_hash: str | None = None
    token_encrypted: str | None = None
    message_count: int = 0
    created_at: datetime
    revoked_at: datetime | None = None

    model_config = {"extra": "forbid"}

    @property
    def revoked(self) -> bool:
        return self.revoked_at is not None


class SnapshotResource(BaseModel):
    """快照内资源；文件与附件均以快照内生成的标识拷贝存放在 files/ 下。"""

    id: str
    snapshot_id: str
    kind: SnapshotResourceKind
    name: str
    mime_type: str
    size_bytes: int = 0
    sha256: str

    model_config = {"extra": "forbid"}
