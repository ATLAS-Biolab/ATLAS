"""Wall-clock resolution for per-query agent time injection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class WallClock:
    current_date: str
    weekday: str
    timezone: str


def resolve_wall_clock(
    timezone_name: str | None = None,
    *,
    now: datetime | None = None,
) -> WallClock:
    """Resolve authoritative wall-clock fields for the agent prompt.

    ``timezone_name`` is an optional IANA id (e.g. ``Asia/Shanghai``). When
    omitted, the process local timezone is used. Invalid names fall back to UTC.
    ``now`` is injectable for tests; production callers leave it unset.
    """
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)

    configured = (timezone_name or "").strip() or None
    if configured is not None:
        try:
            tz = ZoneInfo(configured)
            resolved_tz = configured
        except ZoneInfoNotFoundError:
            tz = ZoneInfo("UTC")
            resolved_tz = "UTC"
        local = moment.astimezone(tz)
    else:
        local = moment.astimezone()
        tzinfo = local.tzinfo
        resolved_tz = getattr(tzinfo, "key", None) or (str(tzinfo) if tzinfo else "UTC")

    return WallClock(
        current_date=local.strftime("%Y-%m-%d"),
        weekday=local.strftime("%A"),
        timezone=resolved_tz,
    )
