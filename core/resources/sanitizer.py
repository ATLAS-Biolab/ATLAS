"""Resource config sanitization before LLM/UI exposure."""

from __future__ import annotations

import re
from typing import Any

SECRET_MARKER = "[redacted]"
# Maps whose *values* are credential-bearing regardless of key name
# (MCP `headers`, `env`). Only `${VAR}` references stay visible.
SECRET_VALUE_MAPS = frozenset({"headers", "env"})
_PLACEHOLDER = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
# What may surround a placeholder and still be displayed: scheme words like
# ``Bearer ${TOKEN}`` or ``token=${X}``. Digits / symbols → treated as a literal secret.
_SAFE_REMAINDER = re.compile(r"^[A-Za-z\s:=\-]*$")


def _placeholder_safe(value: Any) -> bool:
    if not isinstance(value, str) or not _PLACEHOLDER.search(value):
        return False
    return bool(_SAFE_REMAINDER.match(_PLACEHOLDER.sub("", value)))


SECRET_KEY_PARTS = (
    "api_key",
    "apikey",
    "authorization",
    "bearer",
    "client_secret",
    "credential",
    "passphrase",
    "password",
    "private_key",
    "secret",
    "ssh_key",
    "token",
)


def sanitize_config(value: Any) -> Any:
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if _is_secret_key(key_text):
                sanitized[key_text] = SECRET_MARKER
            elif key_text.lower() in SECRET_VALUE_MAPS and isinstance(item, dict):
                sanitized[key_text] = {
                    str(k): v if _placeholder_safe(v) else SECRET_MARKER for k, v in item.items()
                }
            else:
                sanitized[key_text] = sanitize_config(item)
        return sanitized
    if isinstance(value, list):
        return [sanitize_config(item) for item in value]
    return value


def config_summary(config: dict[str, Any]) -> str:
    visible = sanitize_config(config)
    return str(visible)


def _is_secret_key(key: str) -> bool:
    lowered = key.lower().replace("-", "_")
    return any(part in lowered for part in SECRET_KEY_PARTS)
