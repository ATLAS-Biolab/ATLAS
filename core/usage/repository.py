"""SQL-backed token usage repository (reads/writes ``traffic_usage``; no pricing/billing)."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import uuid4

from core.providers.storage import DatabaseAdapter
from core.usage.normalization import (
    VALID_USAGE_SOURCES,
    UsageSource,
    canonical_utc_iso,
    utc_now_iso,
    validate_group_by,
    validate_tz_offset,
    validate_usage_window,
)

# Real token totals exclude gateway protocol-only estimates; legacy_unknown is preserved.
_REAL_SUM_COLS = """
    COALESCE(SUM(CASE WHEN usage_source = 'estimated'
        THEN 0 ELSE prompt_tokens END), 0) AS prompt_tokens,
    COALESCE(SUM(CASE WHEN usage_source = 'estimated'
        THEN 0 ELSE completion_tokens END), 0) AS completion_tokens,
    COALESCE(SUM(CASE WHEN usage_source = 'estimated'
        THEN 0 ELSE total_tokens END), 0) AS total_tokens,
    COALESCE(SUM(CASE WHEN usage_source = 'estimated'
        THEN 0 ELSE COALESCE(cached_tokens, 0) END), 0) AS cached_tokens,
    COALESCE(SUM(CASE WHEN usage_source = 'estimated'
        THEN total_tokens ELSE 0 END), 0) AS estimated_tokens,
    COALESCE(SUM(CASE WHEN usage_source = 'estimated' THEN 1 ELSE 0 END), 0) AS estimated_calls,
    COALESCE(SUM(CASE WHEN usage_source = 'missing' THEN 1 ELSE 0 END), 0) AS missing_calls,
    COUNT(*) AS calls
""".strip()


def _empty_counts() -> dict[str, int]:
    return {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
        "estimated_tokens": 0,
        "estimated_calls": 0,
        "missing_calls": 0,
        "calls": 0,
    }


empty_usage_counts = _empty_counts


def _row_counts(row: dict[str, Any]) -> dict[str, int]:
    return {
        "prompt_tokens": int(row.get("prompt_tokens") or 0),
        "completion_tokens": int(row.get("completion_tokens") or 0),
        "total_tokens": int(row.get("total_tokens") or 0),
        "cached_tokens": int(row.get("cached_tokens") or 0),
        "estimated_tokens": int(row.get("estimated_tokens") or 0),
        "estimated_calls": int(row.get("estimated_calls") or 0),
        "missing_calls": int(row.get("missing_calls") or 0),
        "calls": int(row.get("calls") or 0),
    }


def _add_counts(target: dict[str, int], delta: dict[str, int]) -> None:
    for key in target:
        target[key] += delta[key]


def _iso_week_bucket(day_str: str) -> str:
    try:
        d = date.fromisoformat(day_str[:10])
    except ValueError:
        return day_str
    iso_year, iso_week, _ = d.isocalendar()
    return f"{iso_year:04d}-W{iso_week:02d}"


class UsageRepository:
    table = "traffic_usage"

    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    def _time_bucket_expr(
        self, group_by: str, *, tz_offset_minutes: int = 0
    ) -> tuple[str, dict[str, Any]]:
        """Return a dialect-safe SQL bucket expression.

        For ``week`` we bucket by local day in SQL and roll up to ISO-8601 week in Python
        so SQLite and PostgreSQL produce identical ``IYYY-WIW`` keys around Jan 1.
        """
        offset = validate_tz_offset(tz_offset_minutes)
        dialect = self._db.dialect().name
        if dialect == "postgres":
            ts = (
                "CASE WHEN created_at ~ '(Z|[+-][0-9]{2}:[0-9]{2})$' "
                "THEN CAST(created_at AS timestamptz) AT TIME ZONE 'UTC' "
                "ELSE CAST(created_at AS timestamp) END"
            )
            if offset:
                ts = f"({ts} + make_interval(mins => {offset}))"
            fmt = "YYYY-MM" if group_by == "month" else "YYYY-MM-DD"
            return f"to_char({ts}, ?)", {"fmt": fmt}
        sqlite_fmt = "%Y-%m" if group_by == "month" else "%Y-%m-%d"
        if offset:
            sign = "+" if offset > 0 else ""
            return "strftime(?, created_at, ?)", {
                "fmt": sqlite_fmt,
                "tz": f"{sign}{offset} minutes",
            }
        return "strftime(?, created_at)", {"fmt": sqlite_fmt}

    async def record(
        self,
        *,
        username: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cached_tokens: int = 0,
        session_id: str = "",
        project_id: str = "",
        credential_source: str | None = None,
        usage_source: UsageSource = "provider",
        created_at: str | None = None,
    ) -> str:
        source = usage_source if usage_source in VALID_USAGE_SOURCES else "missing"
        entry_id = f"traf_{uuid4().hex[:12]}"
        ts = canonical_utc_iso(created_at) if created_at else utc_now_iso()
        await self._db.execute(
            f"""
            INSERT INTO {self.table} (
                id, username, model, prompt_tokens, completion_tokens, total_tokens,
                session_id, project_id, cached_tokens, credential_source, usage_source, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            {
                "id": entry_id,
                "username": username,
                "model": model,
                "prompt_tokens": max(0, int(prompt_tokens)),
                "completion_tokens": max(0, int(completion_tokens)),
                "total_tokens": max(0, int(total_tokens)),
                "session_id": session_id or "",
                "project_id": project_id or "",
                "cached_tokens": max(0, int(cached_tokens)),
                "credential_source": credential_source,
                "usage_source": source,
                "created_at": ts,
            },
        )
        return entry_id

    async def _model_breakdown(
        self, where: str, params: dict[str, Any]
    ) -> tuple[dict[str, int], list[dict[str, Any]]]:
        rows = await self._db.fetch_all(
            f"""
            SELECT model, {_REAL_SUM_COLS}
            FROM {self.table}
            WHERE {where}
            GROUP BY model
            ORDER BY total_tokens DESC, calls DESC, model ASC
            """,
            params,
        )
        totals = _empty_counts()
        models: list[dict[str, Any]] = []
        for row in rows:
            counts = _row_counts(row)
            _add_counts(totals, counts)
            models.append({"model": str(row["model"]), **counts})
        return totals, models

    async def summary_for_user(
        self,
        username: str,
        *,
        start: str | None = None,
        end: str | None = None,
        tz_offset_minutes: int = 0,
    ) -> dict[str, Any]:
        p_start, p_end = validate_usage_window(start, end, tz_offset_minutes=tz_offset_minutes)
        conds = ["username = ?"]
        params: dict[str, Any] = {"username": username}
        if p_start is not None:
            conds.append("created_at >= ?")
            params["start"] = p_start
        if p_end is not None:
            conds.append("created_at <= ?")
            params["end"] = p_end
        totals, models = await self._model_breakdown(" AND ".join(conds), params)
        return {"username": username, **totals, "models": models}

    async def summary_by_model(
        self,
        username: str,
        *,
        start: str | None = None,
        end: str | None = None,
        tz_offset_minutes: int = 0,
    ) -> list[dict[str, Any]]:
        result = await self.summary_for_user(
            username, start=start, end=end, tz_offset_minutes=tz_offset_minutes
        )
        return list(result["models"])

    async def summary_by_session(self, session_id: str) -> dict[str, Any]:
        totals, models = await self._model_breakdown("session_id = ?", {"session_id": session_id})
        return {"session_id": session_id, **totals, "models": models}

    async def summary_by_project(self, project_id: str) -> dict[str, Any]:
        totals, models = await self._model_breakdown("project_id = ?", {"project_id": project_id})
        return {"project_id": project_id, **totals, "models": models}

    async def summaries_by_sessions(self, session_ids: list[str]) -> dict[str, dict[str, int]]:
        """Batch verified token totals per session (same contract as ``usage.counts``)."""
        unique = list(dict.fromkeys(str(sid) for sid in session_ids if sid))
        if not unique:
            return {}
        out: dict[str, dict[str, int]] = {}
        chunk_size = 200
        for start in range(0, len(unique), chunk_size):
            batch = unique[start : start + chunk_size]
            placeholders = ", ".join("?" for _ in batch)
            params: dict[str, Any] = {f"s{i}": sid for i, sid in enumerate(batch)}
            rows = await self._db.fetch_all(
                f"""
                SELECT session_id, {_REAL_SUM_COLS}
                FROM {self.table}
                WHERE session_id IN ({placeholders})
                GROUP BY session_id
                """,
                params,
            )
            for row in rows:
                sid = str(row.get("session_id") or "")
                if sid:
                    out[sid] = _row_counts(row)
        return out

    async def _bucketed_summary(
        self,
        *,
        where_clauses: list[str],
        where_params: dict[str, Any],
        start: str | None,
        end: str | None,
        group_by: str,
        tz_offset_minutes: int,
    ) -> tuple[dict[str, int], list[dict[str, Any]], str | None, str | None]:
        gb = validate_group_by(group_by)
        p_start, p_end = validate_usage_window(start, end, tz_offset_minutes=tz_offset_minutes)
        conds = list(where_clauses)
        params = dict(where_params)
        if p_start is not None:
            conds.append("created_at >= ?")
            params["start"] = p_start
        if p_end is not None:
            conds.append("created_at <= ?")
            params["end"] = p_end
        where = f"WHERE {' AND '.join(conds)}" if conds else ""
        bucket_expr, bucket_params = self._time_bucket_expr(gb, tz_offset_minutes=tz_offset_minutes)
        rows = await self._db.fetch_all(
            f"""
            SELECT {bucket_expr} AS bucket, model, {_REAL_SUM_COLS}
            FROM {self.table}
            {where}
            GROUP BY bucket, model
            ORDER BY bucket ASC, model ASC
            """,
            {**bucket_params, **params},
        )
        buckets: dict[str, dict[str, Any]] = {}
        totals = _empty_counts()
        for row in rows:
            raw_bucket = str(row.get("bucket") or "unknown")
            bucket = _iso_week_bucket(raw_bucket) if gb == "week" else raw_bucket
            entry = buckets.setdefault(bucket, {"bucket": bucket, **_empty_counts(), "models": {}})
            counts = _row_counts(row)
            model = str(row.get("model") or "")
            for key, val in counts.items():
                entry[key] += val
                totals[key] += val
            m_entry = entry["models"].setdefault(model, _empty_counts())
            _add_counts(m_entry, counts)
        ordered = [buckets[k] for k in sorted(buckets)]
        return totals, ordered, p_start, p_end

    async def summary_by_time_range(
        self,
        username: str,
        *,
        start: str | None = None,
        end: str | None = None,
        group_by: str = "day",
        tz_offset_minutes: int = 0,
    ) -> dict[str, Any]:
        totals, buckets, p_start, p_end = await self._bucketed_summary(
            where_clauses=["username = ?"],
            where_params={"username": username},
            start=start,
            end=end,
            group_by=group_by,
            tz_offset_minutes=tz_offset_minutes,
        )
        return {
            "username": username,
            "start": p_start,
            "end": p_end,
            "group_by": group_by,
            "tz_offset": tz_offset_minutes,
            **totals,
            "buckets": buckets,
        }

    async def _lookup_user_names(self, identifiers: list[str]) -> dict[str, tuple[str, str]]:
        """批量按 username 或历史误落的 user_id 解析 (username, nickname)。"""
        keys = [k for k in dict.fromkeys(identifiers) if k]
        if not keys:
            return {}
        mapping: dict[str, tuple[str, str]] = {}
        chunk_size = 200
        for offset in range(0, len(keys), chunk_size):
            batch = keys[offset : offset + chunk_size]
            placeholders = ", ".join("?" for _ in batch)
            params: dict[str, Any] = {f"u{i}": k for i, k in enumerate(batch)}
            params.update({f"i{i}": k for i, k in enumerate(batch)})
            rows = await self._db.fetch_all(
                f"SELECT id, username, nickname FROM users "
                f"WHERE username IN ({placeholders}) OR id IN ({placeholders})",
                params,
            )
            for row in rows:
                uname = str(row.get("username") or "")
                nick = str(row.get("nickname") or "")
                if uname:
                    mapping[uname] = (uname, nick)
                uid = str(row.get("id") or "")
                if uid:
                    mapping[uid] = (uname, nick)
        return mapping

    @staticmethod
    def _resolved_nickname(raw: str, names: dict[str, tuple[str, str]]) -> str:
        resolved = names.get(raw)
        if resolved is None:
            return ""
        uname, nick = resolved
        if nick.strip():
            return nick.strip()
        return uname if uname and uname != raw else ""

    async def summary_all(self) -> list[dict[str, Any]]:
        return (await self.summary_global())["users"]

    async def summary_global(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        usernames: list[str] | None = None,
        tz_offset_minutes: int = 0,
    ) -> dict[str, Any]:
        """Single-query global usage summary so totals, users, and models always reconcile."""
        p_start, p_end = validate_usage_window(start, end, tz_offset_minutes=tz_offset_minutes)
        conds: list[str] = []
        params: dict[str, Any] = {}
        if p_start is not None:
            conds.append("created_at >= ?")
            params["start"] = p_start
        if p_end is not None:
            conds.append("created_at <= ?")
            params["end"] = p_end
        cleaned_users = [u.strip() for u in (usernames or []) if u and u.strip()]
        if cleaned_users:
            placeholders = ", ".join("?" for _ in cleaned_users)
            conds.append(f"username IN ({placeholders})")
            for i, uname in enumerate(cleaned_users):
                params[f"u{i}"] = uname
        where = f"WHERE {' AND '.join(conds)}" if conds else ""
        rows = await self._db.fetch_all(
            f"""
            SELECT username, model, {_REAL_SUM_COLS}
            FROM {self.table}
            {where}
            GROUP BY username, model
            ORDER BY username ASC, total_tokens DESC, calls DESC, model ASC
            """,
            params,
        )
        totals = _empty_counts()
        user_totals: dict[str, dict[str, int]] = {}
        user_models: dict[str, list[dict[str, Any]]] = {}
        model_totals: dict[str, dict[str, int]] = {}
        for row in rows:
            uname = str(row["username"])
            model = str(row["model"])
            counts = _row_counts(row)
            _add_counts(totals, counts)
            _add_counts(user_totals.setdefault(uname, _empty_counts()), counts)
            _add_counts(model_totals.setdefault(model, _empty_counts()), counts)
            user_models.setdefault(uname, []).append({"model": model, **counts})

        names = await self._lookup_user_names(list(user_totals))
        users = [
            {
                "username": uname,
                "nickname": self._resolved_nickname(uname, names),
                **counts,
                "models": user_models.get(uname, []),
            }
            for uname, counts in sorted(
                user_totals.items(),
                key=lambda item: (-item[1]["total_tokens"], -item[1]["calls"], item[0]),
            )
        ]
        models = [
            {"model": model, **counts}
            for model, counts in sorted(
                model_totals.items(),
                key=lambda item: (-item[1]["total_tokens"], -item[1]["calls"], item[0]),
            )
        ]
        return {
            "start": p_start,
            "end": p_end,
            "tz_offset": tz_offset_minutes,
            "scope": "filtered" if cleaned_users else "all",
            **totals,
            "users": users,
            "models": models,
        }

    async def summary_global_by_time_range(
        self,
        *,
        start: str,
        end: str,
        group_by: str = "day",
        usernames: list[str] | None = None,
        tz_offset_minutes: int = 0,
    ) -> dict[str, Any]:
        conds: list[str] = []
        params: dict[str, Any] = {}
        cleaned_users = [u.strip() for u in (usernames or []) if u and u.strip()]
        if cleaned_users:
            placeholders = ", ".join("?" for _ in cleaned_users)
            conds.append(f"username IN ({placeholders})")
            for i, uname in enumerate(cleaned_users):
                params[f"u{i}"] = uname
        totals, buckets, p_start, p_end = await self._bucketed_summary(
            where_clauses=conds,
            where_params=params,
            start=start,
            end=end,
            group_by=group_by,
            tz_offset_minutes=tz_offset_minutes,
        )
        return {
            "start": p_start,
            "end": p_end,
            "group_by": group_by,
            "tz_offset": tz_offset_minutes,
            "scope": "filtered" if cleaned_users else "all",
            **totals,
            "buckets": buckets,
        }
