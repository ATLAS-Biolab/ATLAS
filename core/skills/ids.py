"""Skill id generation, normalization, and validation."""

from __future__ import annotations

import re
import secrets
import string

_ID_PATTERN = re.compile(r"^[a-z0-9_-]+$")
_GENERATED_ID_PATTERN = re.compile(r"^sk_[a-z0-9]{12}$")
_SKILL_ID_MAX = 64
SKILL_ID_PREFIX = "sk_"
_SKILL_ID_ALPHABET = string.ascii_lowercase + string.digits
_SKILL_ID_TOKEN_LEN = 12
COPY_ID_SUFFIX = "-copy"


class InvalidSkillIdError(ValueError):
    """Raised when a skill_id is rejected by the whitelist."""


def generate_skill_id() -> str:
    """Mint a globally unique immutable skill_id (``sk_<12 lowercase alnum>``)."""
    token = "".join(secrets.choice(_SKILL_ID_ALPHABET) for _ in range(_SKILL_ID_TOKEN_LEN))
    return f"{SKILL_ID_PREFIX}{token}"


def is_generated_skill_id(skill_id: str) -> bool:
    """Return True if *skill_id* uses the system-issued ``sk_<12>`` format."""
    return bool(_GENERATED_ID_PATTERN.match(str(skill_id or "").strip()))


def normalize_skill_id(value: str) -> str:
    """Sanitize a raw id/name into a legacy slug skill_id.

    Non-matching characters become hyphens; result must still pass
    :func:`is_valid_skill_id` or be empty.
    """
    cleaned = "".join(
        ch if ch.isalnum() or ch in {"_", "-"} else "-" for ch in value.strip().lower()
    ).strip("-")
    return cleaned


def is_valid_skill_id(skill_id: str) -> bool:
    """Return True if *skill_id* matches the whitelist (no path segments)."""
    text = str(skill_id or "").strip()
    if not text or len(text) > _SKILL_ID_MAX:
        return False
    if "/" in text or "\\" in text or ".." in text:
        return False
    return bool(_ID_PATTERN.match(text))


def assert_valid_skill_id(skill_id: str) -> str:
    """Return *skill_id* or raise :class:`InvalidSkillIdError`."""
    text = str(skill_id or "").strip()
    if not is_valid_skill_id(text):
        raise InvalidSkillIdError(f"invalid skill_id: {skill_id!r}")
    return text


def with_copy_name_suffix(name: str, *, n: int = 1) -> str:
    """Append a readable disambiguation suffix when a user already owns a same-name skill."""
    text = str(name or "").strip() or "skill"
    if n <= 1:
        return f"{text}{COPY_ID_SUFFIX}"
    return f"{text}{COPY_ID_SUFFIX}-{n}"
