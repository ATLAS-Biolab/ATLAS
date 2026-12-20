"""Community publish requests — submit → review report → admin approve/reject."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from core.providers.storage import DatabaseAdapter

PUBLISH_REQUEST_STATUSES = ("submitted", "approved", "rejected")
_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "submitted": {"approved", "rejected"},
}


@dataclass(frozen=True)
class CommunityPublishRequest:
    request_id: str
    skill_id: str
    user_id: str
    username: str
    skill_name: str
    skill_version: str
    skill_content: str
    package_digest: str
    snapshot_relpath: str
    manifest_json: str
    status: str
    verdict: str
    report_md: str
    review_model: str | None
    admin_comment: str | None
    reviewed_by: str | None
    security_report_json: str
    scanner_versions_json: str
    policy_digest: str
    reviewed_at: str | None
    created_at: str
    updated_at: str
    source_skill_id: str | None = None

    @property
    def review_in_progress(self) -> bool:
        return self.status == "submitted" and self.reviewed_at is None

    def to_public_dict(
        self,
        *,
        include_content: bool = False,
        include_snapshot: bool = False,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "request_id": self.request_id,
            "skill_id": self.skill_id,
            "source_skill_id": self.source_skill_id,
            "user_id": self.user_id,
            "username": self.username,
            "skill_name": self.skill_name,
            "skill_version": self.skill_version,
            "package_digest": self.package_digest,
            "status": self.status,
            "verdict": self.verdict,
            "review_in_progress": self.review_in_progress,
            "report_md": self.report_md,
            "review_model": self.review_model,
            "admin_comment": self.admin_comment,
            "reviewed_by": self.reviewed_by,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "reviewed_at": self.reviewed_at,
        }
        if include_content:
            payload["skill_content"] = self.skill_content
        if include_snapshot:
            payload["manifest"] = _json_value(self.manifest_json, [])
            payload["security_report"] = _security_report_payload(self.security_report_json)
            payload["scanner_versions"] = _json_value(self.scanner_versions_json, {})
            payload["policy_digest"] = self.policy_digest
        return payload


def _now() -> str:
    return datetime.now(UTC).isoformat()


def new_publish_request_id() -> str:
    return uuid4().hex


def _json_value(raw: str, fallback: Any) -> Any:
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _security_report_payload(raw: str) -> dict[str, Any] | None:
    """Pending scans persist `'{}'`; empty objects are not a usable report."""
    value = _json_value(raw, {})
    if not isinstance(value, dict) or not value:
        return None
    if not isinstance(value.get("summary"), dict) and not value.get("policy_verdict"):
        return None
    return value


def _from_row(row: dict[str, Any]) -> CommunityPublishRequest:
    return CommunityPublishRequest(
        request_id=str(row["request_id"]),
        skill_id=str(row["skill_id"]),
        user_id=str(row["user_id"]),
        username=str(row.get("username") or ""),
        skill_name=str(row.get("skill_name") or ""),
        skill_version=str(row.get("skill_version") or ""),
        skill_content=str(row.get("skill_content") or ""),
        package_digest=str(row.get("package_digest") or ""),
        snapshot_relpath=str(row.get("snapshot_relpath") or ""),
        manifest_json=str(row.get("manifest_json") or "[]"),
        status=str(row["status"]),
        verdict=str(row.get("verdict") or "unavailable"),
        report_md=str(row.get("report_md") or ""),
        review_model=str(row["review_model"]) if row.get("review_model") else None,
        admin_comment=str(row["admin_comment"]) if row.get("admin_comment") else None,
        reviewed_by=str(row["reviewed_by"]) if row.get("reviewed_by") else None,
        security_report_json=str(row.get("security_report_json") or "{}"),
        scanner_versions_json=str(row.get("scanner_versions_json") or "{}"),
        policy_digest=str(row.get("policy_digest") or ""),
        reviewed_at=str(row["reviewed_at"]) if row.get("reviewed_at") else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        source_skill_id=str(row["source_skill_id"]) if row.get("source_skill_id") else None,
    )


class CommunityPublishRequestRepository:
    def __init__(self, adapter: DatabaseAdapter) -> None:
        self._db = adapter

    async def find(self, request_id: str) -> CommunityPublishRequest | None:
        row = await self._db.fetch_one(
            "SELECT * FROM community_publish_requests WHERE request_id = ?",
            {"request_id": request_id},
        )
        return _from_row(row) if row else None

    async def find_submitted(self, skill_id: str) -> CommunityPublishRequest | None:
        row = await self._db.fetch_one(
            """
            SELECT * FROM community_publish_requests
            WHERE skill_id = ? AND status = 'submitted'
            ORDER BY created_at DESC
            LIMIT 1
            """,
            {"skill_id": skill_id},
        )
        return _from_row(row) if row else None

    async def find_submitted_by_source(
        self, user_id: str, source_skill_id: str
    ) -> CommunityPublishRequest | None:
        row = await self._db.fetch_one(
            """
            SELECT * FROM community_publish_requests
            WHERE user_id = ?
              AND status = 'submitted'
              AND (source_skill_id = ? OR skill_id = ?)
            ORDER BY created_at DESC
            LIMIT 1
            """,
            {
                "user_id": user_id,
                "source_skill_id": source_skill_id,
                "skill_id": source_skill_id,
            },
        )
        return _from_row(row) if row else None

    async def list(
        self,
        *,
        status: str | None = None,
        user_id: str | None = None,
        include_blobs: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[CommunityPublishRequest]:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if status:
            clauses.append("status = ?")
            params["status"] = status
        if user_id:
            clauses.append("user_id = ?")
            params["user_id"] = user_id
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        if include_blobs:
            select_cols = "*"
        else:
            select_cols = (
                "request_id, skill_id, source_skill_id, user_id, username, skill_name, "
                "skill_version, '' AS skill_content, package_digest, snapshot_relpath, "
                "'[]' AS manifest_json, status, verdict, '' AS report_md, review_model, "
                "admin_comment, reviewed_by, '{}' AS security_report_json, "
                "'{}' AS scanner_versions_json, policy_digest, reviewed_at, created_at, updated_at"
            )
        limit_clause = ""
        if limit is not None:
            limit_clause = "LIMIT ? OFFSET ?"
            params["limit"] = max(1, int(limit))
            params["offset"] = max(0, int(offset))
        rows = await self._db.fetch_all(
            f"""
            SELECT {select_cols} FROM community_publish_requests
            {where}
            ORDER BY created_at DESC
            {limit_clause}
            """,
            params or None,
        )
        return [_from_row(row) for row in rows]

    async def count(
        self,
        *,
        status: str | None = None,
        user_id: str | None = None,
    ) -> int:
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if status:
            clauses.append("status = ?")
            params["status"] = status
        if user_id:
            clauses.append("user_id = ?")
            params["user_id"] = user_id
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        row = await self._db.fetch_one(
            f"SELECT COUNT(*) AS n FROM community_publish_requests {where}",
            params or None,
        )
        return int((row or {}).get("n") or 0)

    async def upsert_submitted(
        self,
        *,
        request_id: str,
        skill_id: str,
        user_id: str,
        username: str,
        skill_name: str,
        skill_version: str,
        skill_content: str,
        package_digest: str,
        snapshot_relpath: str,
        manifest_json: str,
        verdict: str,
        report_md: str,
        review_model: str | None,
        source_skill_id: str | None = None,
    ) -> CommunityPublishRequest:
        existing = await self.find_submitted(skill_id)
        now = _now()
        if existing is not None and existing.user_id != user_id:
            raise ValueError("pending_by_other")
        if existing is not None:
            if existing.request_id != request_id:
                raise ValueError("submitted request id mismatch")
            await self._db.execute(
                """
                UPDATE community_publish_requests SET
                    username = ?, skill_name = ?, skill_version = ?,
                    skill_content = ?, package_digest = ?, snapshot_relpath = ?,
                    manifest_json = ?, verdict = ?, report_md = ?,
                    review_model = ?, admin_comment = NULL, reviewed_by = NULL,
                    security_report_json = '{}', scanner_versions_json = '{}',
                    policy_digest = '', reviewed_at = NULL,
                    source_skill_id = COALESCE(?, source_skill_id),
                    updated_at = ?
                WHERE request_id = ?
                """,
                {
                    "username": username,
                    "skill_name": skill_name,
                    "skill_version": skill_version,
                    "skill_content": skill_content,
                    "package_digest": package_digest,
                    "snapshot_relpath": snapshot_relpath,
                    "manifest_json": manifest_json,
                    "verdict": verdict,
                    "report_md": report_md,
                    "review_model": review_model,
                    "source_skill_id": source_skill_id,
                    "updated_at": now,
                    "request_id": existing.request_id,
                },
            )
            found = await self.find(existing.request_id)
            assert found is not None
            return found
        request = CommunityPublishRequest(
            request_id=request_id,
            skill_id=skill_id,
            source_skill_id=source_skill_id,
            user_id=user_id,
            username=username,
            skill_name=skill_name,
            skill_version=skill_version,
            skill_content=skill_content,
            package_digest=package_digest,
            snapshot_relpath=snapshot_relpath,
            manifest_json=manifest_json,
            status="submitted",
            verdict=verdict,
            report_md=report_md,
            review_model=review_model,
            admin_comment=None,
            reviewed_by=None,
            security_report_json="{}",
            scanner_versions_json="{}",
            policy_digest="",
            reviewed_at=None,
            created_at=now,
            updated_at=now,
        )
        await self._db.execute(
            """
            INSERT INTO community_publish_requests (
                request_id, skill_id, source_skill_id, user_id, username, skill_name, skill_version,
                skill_content, package_digest, snapshot_relpath, manifest_json,
                status, verdict, report_md, review_model,
                admin_comment, reviewed_by, security_report_json,
                scanner_versions_json, policy_digest, reviewed_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            {
                "request_id": request.request_id,
                "skill_id": request.skill_id,
                "source_skill_id": request.source_skill_id,
                "user_id": request.user_id,
                "username": request.username,
                "skill_name": request.skill_name,
                "skill_version": request.skill_version,
                "skill_content": request.skill_content,
                "package_digest": request.package_digest,
                "snapshot_relpath": request.snapshot_relpath,
                "manifest_json": request.manifest_json,
                "status": request.status,
                "verdict": request.verdict,
                "report_md": request.report_md,
                "review_model": request.review_model,
                "admin_comment": request.admin_comment,
                "reviewed_by": request.reviewed_by,
                "security_report_json": request.security_report_json,
                "scanner_versions_json": request.scanner_versions_json,
                "policy_digest": request.policy_digest,
                "reviewed_at": request.reviewed_at,
                "created_at": request.created_at,
                "updated_at": request.updated_at,
            },
        )
        return request

    async def mark_review_pending(
        self,
        request_id: str,
        *,
        package_digest: str,
        report_md: str,
    ) -> CommunityPublishRequest | None:
        """Reset review output for a submitted request so community-reviewer can re-run."""
        now = _now()
        affected = await self._db.execute(
            """
            UPDATE community_publish_requests SET
                verdict = 'unavailable',
                report_md = ?,
                review_model = NULL,
                security_report_json = '{}',
                scanner_versions_json = '{}',
                policy_digest = '',
                reviewed_at = NULL,
                updated_at = ?
            WHERE request_id = ? AND package_digest = ? AND status = 'submitted'
            """,
            {
                "report_md": report_md,
                "updated_at": now,
                "request_id": request_id,
                "package_digest": package_digest,
            },
        )
        if int(affected or 0) != 1:
            return None
        return await self.find(request_id)

    async def apply_review_report(
        self,
        request_id: str,
        *,
        package_digest: str,
        verdict: str,
        report_md: str,
        review_model: str | None,
        security_report_json: str,
        scanner_versions_json: str,
        policy_digest: str,
    ) -> None:
        """Write the reviewer output only if this snapshot is still the pending one."""
        now = _now()
        await self._db.execute(
            """
            UPDATE community_publish_requests SET
                verdict = ?, report_md = ?, review_model = ?,
                security_report_json = ?, scanner_versions_json = ?,
                policy_digest = ?,
                reviewed_at = ?, updated_at = ?
            WHERE request_id = ? AND package_digest = ? AND status = 'submitted'
            """,
            {
                "verdict": verdict,
                "report_md": report_md,
                "review_model": review_model,
                "security_report_json": security_report_json,
                "scanner_versions_json": scanner_versions_json,
                "policy_digest": policy_digest,
                "reviewed_at": now,
                "updated_at": now,
                "request_id": request_id,
                "package_digest": package_digest,
            },
        )

    async def transition(
        self,
        request_id: str,
        status: str,
        *,
        review_comment: str | None = None,
        reviewed_by: str | None = None,
        expected_package_digest: str | None = None,
    ) -> CommunityPublishRequest:
        found = await self.find(request_id)
        if found is None:
            raise KeyError(request_id)
        allowed = _ALLOWED_TRANSITIONS.get(found.status, set())
        if status not in allowed:
            raise ValueError(f"cannot transition {found.status} → {status}")
        if expected_package_digest is not None and found.package_digest != expected_package_digest:
            raise ValueError("publish request package changed before transition")
        now = _now()
        digest_clause = " AND package_digest = ?" if expected_package_digest is not None else ""
        affected = await self._db.execute(
            f"""
            UPDATE community_publish_requests SET
                status = ?, admin_comment = ?, reviewed_by = ?, updated_at = ?
            WHERE request_id = ? AND status = ?{digest_clause}
            """,
            {
                "status": status,
                "admin_comment": review_comment,
                "reviewed_by": reviewed_by,
                "updated_at": now,
                "request_id": request_id,
                "current_status": found.status,
                **(
                    {"package_digest": expected_package_digest}
                    if expected_package_digest is not None
                    else {}
                ),
            },
        )
        if int(affected or 0) != 1:
            raise ValueError("publish request changed during transition")
        updated = await self.find(request_id)
        assert updated is not None
        return updated

    async def rollback_approval(
        self,
        request_id: str,
        *,
        expected_package_digest: str,
    ) -> None:
        """Revert an approval claim if snapshot publication fails on disk."""
        await self._db.execute(
            """
            UPDATE community_publish_requests SET
                status = 'submitted',
                admin_comment = NULL,
                reviewed_by = NULL,
                updated_at = ?
            WHERE request_id = ? AND status = 'approved' AND package_digest = ?
            """,
            {
                "updated_at": _now(),
                "request_id": request_id,
                "package_digest": expected_package_digest,
            },
        )

    async def fail_stale_in_progress_reviews(
        self,
        *,
        older_than_seconds: int = 120,
    ) -> int:
        """Recover submitted requests whose in-process review died across a restart."""
        rows = await self._db.fetch_all(
            """
            SELECT request_id, updated_at
            FROM community_publish_requests
            WHERE status = 'submitted' AND reviewed_at IS NULL
            """
        )
        if not rows:
            return 0
        now_dt = datetime.now(UTC)
        cutoff = now_dt - timedelta(seconds=max(0, int(older_than_seconds)))
        now_iso = now_dt.isoformat()
        recovered = 0
        for row in rows:
            updated_raw = str(row.get("updated_at") or "").strip()
            is_stale = True
            if updated_raw:
                try:
                    parsed = datetime.fromisoformat(updated_raw)
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=UTC)
                    is_stale = parsed <= cutoff
                except ValueError:
                    is_stale = True
            if not is_stale:
                continue
            affected = await self._db.execute(
                """
                UPDATE community_publish_requests SET
                    verdict = 'unavailable',
                    report_md = ?,
                    reviewed_at = ?,
                    updated_at = ?
                WHERE request_id = ? AND status = 'submitted' AND reviewed_at IS NULL
                """,
                {
                    "report_md": "自动审阅因服务重启中断。管理员可点击重新审阅，或直接人工审核。",
                    "reviewed_at": now_iso,
                    "updated_at": now_iso,
                    "request_id": str(row["request_id"]),
                },
            )
            recovered += int(affected or 0)
        return recovered
