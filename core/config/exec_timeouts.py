"""Sandbox exec timeout policy (R6: single source for default / hard cap)."""

from __future__ import annotations

import re
from typing import Any

# Default foreground / background job TTL and policy hard cap. Minutes are the
# bash tool units; seconds are what ContainerRuntime / runner consume.
DEFAULT_TIMEOUT_MINUTES = 15
MAX_TIMEOUT_MINUTES = 60
DEFAULT_TIMEOUT_SECONDS = float(DEFAULT_TIMEOUT_MINUTES * 60)
MAX_TIMEOUT_SECONDS = float(MAX_TIMEOUT_MINUTES * 60)

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def clamp_timeout_minutes(raw: Any) -> float:
    """Return timeout in seconds. Missing → default 15 min; clamp to 1..60 min."""
    if raw is None or raw == "":
        return DEFAULT_TIMEOUT_SECONDS
    try:
        minutes = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS
    minutes = max(1, min(minutes, MAX_TIMEOUT_MINUTES))
    return float(minutes * 60)


def clamp_timeout_seconds(raw: Any, *, default: float, maximum: float) -> float:
    if raw is None:
        requested = default
    else:
        try:
            requested = float(raw)
        except (TypeError, ValueError):
            requested = default
    return min(max(requested, 1.0), max(maximum, 1.0))


def sanitize_job_id(raw: str | None) -> str:
    """Return a filesystem-safe job id; empty if the caller should auto-assign."""
    value = str(raw or "").strip()
    if not value or _JOB_ID_RE.match(value) is None:
        return ""
    return value
