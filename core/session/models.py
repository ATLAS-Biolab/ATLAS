"""Session domain models."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, computed_field

from core.session.ids import ChatSessionId


class ForkOrigin(BaseModel):
    source_session_id: str = Field(pattern=r"^web_[0-9a-f]{12}$", min_length=16, max_length=16)
    source_message_id: str = Field(pattern=r"^msg_[0-9a-f]{12}$", min_length=16, max_length=16)
    source_message_index: int = Field(ge=0, strict=True)
    model_config = {"extra": "forbid"}


SessionKind = Literal["chat", "assistant"]


class ReviewOrigin(BaseModel):
    source_session_id: str = Field(pattern=r"^web_[0-9a-f]{12}$", min_length=16, max_length=16)
    anchor_message_id: str = Field(pattern=r"^msg_[0-9a-f]{12}$", min_length=16, max_length=16)
    anchor_message_index: int = Field(ge=0, strict=True)
    model_config = {"extra": "forbid"}


class ChatSession(BaseModel):
    id: ChatSessionId
    user_id: str
    # "assistant" is the user's one permanent personal-assistant thread.
    kind: SessionKind = "chat"
    project_id: str | None = None
    parent_session_id: str | None = None
    # Run the user has already opened. The list dot compares this to the latest run.
    seen_run_id: str | None = None
    title: str = ""
    is_active: bool = True
    settings: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime

    model_config = {"extra": "forbid"}

    def is_archived_legacy(self) -> bool:
        """True for pre-assistant standalone daily chats (kind='chat', project_id=None).

        These sessions remain readable and deletable for compatibility, but cannot
        accept new turns, edits, forks, or reviews.
        """
        return self.kind == "chat" and self.project_id is None and self.parent_session_id is None

    @computed_field
    @property
    def fork_origin(self) -> ForkOrigin | None:
        raw = self.metadata.get("fork_origin")
        return ForkOrigin.model_validate(raw) if isinstance(raw, dict) else None

    @computed_field
    @property
    def review_origin(self) -> ReviewOrigin | None:
        raw = self.metadata.get("review_origin")
        if not isinstance(raw, dict):
            return None
        try:
            return ReviewOrigin.model_validate(raw)
        except ValidationError:
            # 早期 companion 没有锚点，不再可用；不让它打断会话 DTO 序列化。
            return None
