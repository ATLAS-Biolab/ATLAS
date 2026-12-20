"""Opaque login secrets and non-authenticating storage/presence keys."""

from __future__ import annotations

import hashlib
import secrets


def new_session_secret() -> str:
    return f"session_{secrets.token_hex(32)}"


def password_reset_code_key(email: str) -> str:
    return f"password-reset:{email}"


def session_storage_key(value: str) -> str:
    if value.startswith("auth_"):
        return value
    return "auth_" + hashlib.sha256(value.encode()).hexdigest()
