"""Registration / profile field validation."""

from __future__ import annotations

import re

from core.auth.errors import AuthError

_USERNAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{2,10}$")
_EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}$")
_PASSWORD_LETTER = re.compile(r"[A-Za-z]")
_PASSWORD_DIGIT = re.compile(r"\d")
_NICKNAME_MAX = 32
_PASSWORD_MIN = 8
_PASSWORD_MAX = 128


def normalize_organization(organization: str | None) -> str | None:
    value = (organization or "").strip()
    if len(value) > 200:
        raise AuthError("organization_too_long", {"max": 200})
    return value or None


def normalize_username(username: str) -> str:
    value = username.strip()
    if not _USERNAME_RE.fullmatch(value):
        raise AuthError("username_invalid")
    return value


def normalize_nickname(nickname: str) -> str:
    value = nickname.strip()
    if not value:
        raise AuthError("nickname_required")
    if len(value) > _NICKNAME_MAX:
        raise AuthError("nickname_too_long", {"max": _NICKNAME_MAX})
    return value


def normalize_email(email: str) -> str:
    value = email.strip().lower()
    if not value or not _EMAIL_RE.fullmatch(value) or len(value) > 254:
        raise AuthError("email_invalid")
    return value


def validate_password(password: str) -> None:
    if len(password) < _PASSWORD_MIN:
        raise AuthError("password_too_short", {"min": _PASSWORD_MIN})
    if len(password) > _PASSWORD_MAX:
        raise AuthError("password_too_long", {"max": _PASSWORD_MAX})
    if not _PASSWORD_LETTER.search(password) or not _PASSWORD_DIGIT.search(password):
        raise AuthError("password_needs_letter_and_digit")


def validate_password_confirm(password: str, password_confirm: str) -> None:
    if password != password_confirm:
        raise AuthError("password_confirm_mismatch")
