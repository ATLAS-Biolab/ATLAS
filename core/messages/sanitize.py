"""Sanitize message payloads for storage backends that reject NUL bytes.

PostgreSQL ``text`` / ``json`` / ``jsonb`` columns reject U+0000
(``invalid byte sequence for encoding "UTF8": 0x00``). Tool output and
binary-tainted parameters can leak NULs into content, tool_params, or
metadata — strip them before persistence.
"""

from __future__ import annotations

from typing import Any


def strip_null_bytes(value: Any) -> Any:
    """Recursively remove ``\\x00`` from strings inside nested JSON-like values."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {
            (strip_null_bytes(key) if isinstance(key, str) else key): strip_null_bytes(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [strip_null_bytes(item) for item in value]
    if isinstance(value, tuple):
        return tuple(strip_null_bytes(item) for item in value)
    return value
