"""Canonical LLM token usage normalization, date-bound parsing, and accounting types."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Literal

UsageSource = Literal["provider", "partial", "estimated", "missing", "legacy_unknown"]
GroupBy = Literal["day", "week", "month"]

VALID_USAGE_SOURCES: frozenset[str] = frozenset(
    {"provider", "partial", "estimated", "missing", "legacy_unknown"}
)
VALID_GROUP_BY: frozenset[str] = frozenset({"day", "week", "month"})
MIN_TZ_OFFSET_MINUTES = -840
MAX_TZ_OFFSET_MINUTES = 840

# System attribution for background platform LLM calls with no end-user owner.
SYSTEM_REVIEW_USERNAME = "system:skill_review"


@dataclass(frozen=True)
class NormalizedUsage:
    """Normalized token counts for a single actual LLM request."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_tokens: int
    usage_source: UsageSource


def opt_nonneg_int(
    raw: Mapping[str, Any], *keys: str, allow_numeric_str: bool = False
) -> int | None:
    """Return first non-negative int for ``keys``, rejecting bools, floats, and negatives."""
    for key in keys:
        if key not in raw:
            continue
        val = raw[key]
        if isinstance(val, bool) or val is None:
            continue
        if isinstance(val, int) and val >= 0:
            return val
        if allow_numeric_str and isinstance(val, str):
            text = val.strip()
            if text.isascii() and text.isdigit():
                return int(text)
    return None


_opt_nonneg_int = opt_nonneg_int


def _opt_cached_int(raw: Mapping[str, Any]) -> int | None:
    details = raw.get("prompt_tokens_details") or raw.get("input_tokens_details")
    nested = opt_nonneg_int(details, "cached_tokens") if isinstance(details, Mapping) else None
    if nested is not None and nested > 0:
        return nested
    top = opt_nonneg_int(raw, "cached_tokens", "prompt_cache_hit_tokens", "cache_read_input_tokens")
    if top is not None and top > 0:
        return top
    return nested if nested is not None else top


def normalize_usage_counts(raw: Mapping[str, Any] | None) -> NormalizedUsage:
    """Normalize a provider usage dict into canonical token counts and provenance.

    Rules:
    - Cached and reasoning tokens are already subsets of normalized prompt/completion
      and are never added on top.
    - When both prompt and completion are present: if a positive total_tokens is given,
      preserve it (even if it differs from prompt + completion); otherwise sum them.
    - When only a subset of fields is present, do not fabricate missing splits; mark
      ``usage_source="partial"``.
    - When no valid counts are present (or all reported counts are zero placeholders),
      mark ``usage_source="missing"`` so the caller still records ``calls=1`` without
      treating unknown usage as a verified zero.
    """
    if not isinstance(raw, Mapping) or not raw:
        return NormalizedUsage(0, 0, 0, 0, "missing")

    prompt = _opt_nonneg_int(raw, "prompt_tokens", "input_tokens")
    completion = _opt_nonneg_int(raw, "completion_tokens", "output_tokens")
    total = _opt_nonneg_int(raw, "total_tokens")
    cached = _opt_cached_int(raw)

    if prompt is None and completion is None and total is None and cached is None:
        return NormalizedUsage(0, 0, 0, 0, "missing")

    if (prompt or 0) == 0 and (completion or 0) == 0 and (total or 0) == 0:
        return NormalizedUsage(0, 0, 0, 0, "missing")

    if prompt is not None and completion is not None:
        resolved_total = total if (total is not None and total > 0) else (prompt + completion)
        resolved_cached = min(cached, prompt) if cached is not None else 0
        return NormalizedUsage(prompt, completion, resolved_total, resolved_cached, "provider")

    if total is not None and total > 0:
        resolved_prompt = prompt or 0
        resolved_completion = completion or 0
        resolved_cached = (
            min(cached, resolved_prompt)
            if (cached is not None and prompt is not None)
            else min(cached, total)
            if cached is not None
            else 0
        )
        return NormalizedUsage(
            resolved_prompt, resolved_completion, total, resolved_cached, "partial"
        )

    resolved_prompt = prompt or 0
    resolved_completion = completion or 0
    resolved_cached = (
        min(cached, resolved_prompt) if (cached is not None and prompt is not None) else 0
    )
    resolved_total = resolved_prompt + resolved_completion
    return NormalizedUsage(
        resolved_prompt, resolved_completion, resolved_total, resolved_cached, "partial"
    )


def _opt_reasoning_int(raw: Mapping[str, Any]) -> int | None:
    details = raw.get("completion_tokens_details") or raw.get("output_tokens_details")
    nested = opt_nonneg_int(details, "reasoning_tokens") if isinstance(details, Mapping) else None
    if nested is not None and nested > 0:
        return nested
    top = opt_nonneg_int(raw, "reasoning_tokens")
    if top is not None and top > 0:
        return top
    return None


def _extract_canonical_usage(raw: Mapping[str, Any]) -> dict[str, int]:
    """Extract canonical optional counts without filling omitted fields or deriving totals."""
    out: dict[str, int] = {}
    prompt = opt_nonneg_int(raw, "prompt_tokens", "input_tokens")
    completion = opt_nonneg_int(raw, "completion_tokens", "output_tokens")
    total = opt_nonneg_int(raw, "total_tokens")
    cached = _opt_cached_int(raw)
    reasoning = _opt_reasoning_int(raw)
    if prompt is not None:
        out["prompt_tokens"] = prompt
    if completion is not None:
        out["completion_tokens"] = completion
    if total is not None:
        out["total_tokens"] = total
    if cached is not None:
        out["cached_tokens"] = cached
    if reasoning is not None:
        out["reasoning_tokens"] = reasoning
    return out


def merge_usage_dicts(existing: dict[str, Any] | None, incoming: Any) -> dict[str, Any] | None:
    """Merge a streaming usage frame into ``existing`` without losing confirmed counts.

    - Ignores empty dicts and all-zero placeholder frames.
    - Retains cached-only frames (e.g. ``{"cached_tokens": 35}``) so they merge with split frames.
    - Never lets a missing field or ``0`` placeholder overwrite a confirmed positive count.
    - Drops a stale ``total_tokens`` when splits change without an authoritative combined total.
    """
    if not isinstance(incoming, Mapping):
        return existing
    inc = _extract_canonical_usage(incoming)
    if not inc or all(val == 0 for val in inc.values()):
        return existing
    if existing is None:
        return inc
    prev = _extract_canonical_usage(existing)
    if not prev:
        return inc

    merged = dict(prev)
    for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "reasoning_tokens"):
        val = inc.get(key)
        if val is None:
            continue
        prev_val = prev.get(key)
        if val == 0 and prev_val is not None and prev_val > 0:
            continue
        merged[key] = val

    prev_p, prev_c = prev.get("prompt_tokens"), prev.get("completion_tokens")
    new_p, new_c = merged.get("prompt_tokens"), merged.get("completion_tokens")
    inc_p, inc_c, inc_t = (
        inc.get("prompt_tokens"),
        inc.get("completion_tokens"),
        inc.get("total_tokens"),
    )
    splits_changed = (new_p != prev_p) or (new_c != prev_c)
    combined = (new_p or 0) + (new_c or 0)

    if inc_t is not None and inc_t > 0:
        covers_splits = (not prev_p or bool(inc_p)) and (not prev_c or bool(inc_c))
        if covers_splits or (inc_t >= combined and inc_t > (inc_p or 0) + (inc_c or 0)):
            merged["total_tokens"] = inc_t
        elif splits_changed:
            merged.pop("total_tokens", None)
    elif splits_changed and "total_tokens" in merged:
        had_splits = prev_p is not None or prev_c is not None
        if had_splits or merged["total_tokens"] < combined:
            merged.pop("total_tokens", None)
    return merged


def validate_tz_offset(tz_offset_minutes: int) -> int:
    if isinstance(tz_offset_minutes, bool) or not isinstance(tz_offset_minutes, int):
        raise ValueError("tz_offset must be an integer number of minutes")
    if not (MIN_TZ_OFFSET_MINUTES <= tz_offset_minutes <= MAX_TZ_OFFSET_MINUTES):
        raise ValueError(
            f"tz_offset must be between {MIN_TZ_OFFSET_MINUTES} and {MAX_TZ_OFFSET_MINUTES}"
        )
    return tz_offset_minutes


def validate_group_by(group_by: str) -> str:
    if group_by not in VALID_GROUP_BY:
        raise ValueError(f"group_by must be one of {sorted(VALID_GROUP_BY)}")
    return group_by


def _format_utc(dt: datetime, *, is_end: bool) -> str:
    utc_dt = dt.astimezone(UTC)
    # In ASCII '+' (43) < '.' (46): emit seconds-only lower bound when microsecond==0 so
    # legacy rows written without fractional seconds still satisfy created_at >= start.
    if not is_end and utc_dt.microsecond == 0:
        return utc_dt.isoformat(timespec="seconds")
    return utc_dt.isoformat(timespec="microseconds")


def parse_usage_bound(raw: str, *, tz_offset_minutes: int = 0, is_end: bool = False) -> str:
    """Parse a date or ISO-8601 datetime into canonical UTC ISO text for range comparisons.

    - Date-only ``YYYY-MM-DD`` uses local midnight (or 23:59:59.999999 for ``is_end``).
    - Naive datetimes (e.g. ``datetime-local``) are interpreted in ``tz_offset_minutes``;
      if seconds are omitted and ``is_end`` is True, seconds are expanded to 59.999999.
    - Aware datetimes (``Z`` or ``±HH:MM``) are converted directly to UTC.
    """
    text = raw.strip()
    if not text:
        raise ValueError("empty timestamp")
    tz = timezone(timedelta(minutes=validate_tz_offset(tz_offset_minutes)))

    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            day = date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"invalid date: {raw!r}") from exc
        dt = datetime(day.year, day.month, day.day, tzinfo=tz)
        if is_end:
            dt = dt.replace(hour=23, minute=59, second=59, microsecond=999_999)
        return _format_utc(dt, is_end=is_end)

    normalized = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"invalid timestamp: {raw!r}") from exc

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
        if is_end and len(text) <= 16 and dt.second == 0 and dt.microsecond == 0:
            dt = dt.replace(second=59, microsecond=999_999)
        elif is_end and "." not in text and dt.microsecond == 0:
            dt = dt.replace(microsecond=999_999)
    return _format_utc(dt, is_end=is_end)


def validate_usage_window(
    start: str | None,
    end: str | None,
    *,
    tz_offset_minutes: int = 0,
) -> tuple[str | None, str | None]:
    tz = validate_tz_offset(tz_offset_minutes)
    parsed_start = parse_usage_bound(start, tz_offset_minutes=tz, is_end=False) if start else None
    parsed_end = parse_usage_bound(end, tz_offset_minutes=tz, is_end=True) if end else None
    if parsed_start is not None and parsed_end is not None and parsed_start > parsed_end:
        raise ValueError("start must be less than or equal to end")
    return parsed_start, parsed_end


def canonical_utc_iso(raw: str) -> str:
    """Canonicalize an ISO-8601 date/datetime (Z, offset, or naive UTC) to ``+00:00`` text."""
    text = raw.strip()
    if not text:
        raise ValueError("empty timestamp")
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        day = date.fromisoformat(text)
        return datetime(day.year, day.month, day.day, tzinfo=UTC).isoformat(timespec="microseconds")
    normalized = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="microseconds")


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")
