"""Explicit account response allowlists."""

from __future__ import annotations

from core.auth.models import User


def public_user(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "nickname": user.nickname,
        "email": user.email,
        "email_verified": user.email_verified,
        "organization": user.organization,
        "avatar_url": user.avatar_url,
        "role": user.role.value,
        "has_password": bool(user.password_hash),
        "created_at": user.created_at.isoformat(),
        "preferences": {
            key: value
            for key, value in user.preferences.items()
            if key in {"tool_permission_level", "locale", "timezone", "dream_enabled"}
        },
    }
