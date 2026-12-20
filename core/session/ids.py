"""Session identifier value objects."""

from __future__ import annotations

import re
from typing import NewType

AuthSessionId = NewType("AuthSessionId", str)
ChatSessionId = NewType("ChatSessionId", str)

# Primary UI chat sessions are `web_` + 12 hex chars (new_chat_session_id / shortId).
# Internal transcripts use longer or multi-segment ids: web_sub_*, web_review_*,
# web_coord_*, team workers.
_USER_FACING_CHAT_ID = re.compile(r"^web_[0-9a-f]{12}$")
_REVIEW_CHAT_ID = re.compile(r"^web_review_[0-9a-f]{12}$")
_VALID_CHAT_ID = re.compile(r"^web_[A-Za-z0-9._:-]{1,128}$")


def as_auth_session_id(value: str) -> AuthSessionId:
    if not value.startswith("session_"):
        raise TypeError(f"invalid AuthSessionId prefix: {value!r}")
    return AuthSessionId(value)


def as_chat_session_id(value: str) -> ChatSessionId:
    if not isinstance(value, str) or not _VALID_CHAT_ID.fullmatch(value) or ".." in value:
        raise TypeError(f"invalid ChatSessionId: {value!r}")
    return ChatSessionId(value)


def is_user_facing_chat_session_id(value: str) -> bool:
    """True for primary user chat tabs; false for sub-agent / review / team internal sessions."""
    return bool(_USER_FACING_CHAT_ID.fullmatch(value))


def is_review_session_id(value: str) -> bool:
    """True for research-review companion sessions (``web_review_`` + 12 hex)."""
    return bool(_REVIEW_CHAT_ID.fullmatch(value))


def ensure_distinct(auth_id: AuthSessionId, chat_id: ChatSessionId) -> None:
    if str(auth_id) == str(chat_id):
        raise TypeError("AuthSessionId and ChatSessionId must not be equal")
