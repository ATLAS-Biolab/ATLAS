"""Admin governance and publish-review routes for community skills."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal

from core.container.tasks import spawn_detached
from core.skills.catalog_repo import catalog_entry_key
from core.skills.catalog_sync import sync_disk_skill_to_catalog
from core.skills.community import (
    CommunityListing,
    CommunitySkillError,
    promote_community_skill_to_platform,
    quarantine_community_skill,
    restore_quarantined_community_skill,
    unpublish_community_skill,
)
from core.skills.community_review import REVIEWING_REPORT_MD
from core.skills.community_snapshots import (
    CommunityReviewSnapshot,
    CommunityReviewSnapshotError,
    delete_community_review_snapshot,
    load_community_review_snapshot,
    publish_community_review_snapshot,
    snapshot_manifest_json,
)
from core.skills.ids import InvalidSkillIdError, assert_valid_skill_id
from core.skills.install import SkillNameConflictError
from core.skills.loader import parse_skill_document
from core.skills.package_digest import build_package_manifest, package_updated_at
from core.skills.paths import locate_community_skill_dir
from core.skills.platform_revisions import diff_skill_packages
from core.skills.sync import remove_storage_platform_package
from core.tools.builtin.skill_tools import list_skill_companions
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from apps.web_api.auth_deps import require_admin
from apps.web_api.community_review import complete_community_review
from apps.web_api.routes.community_skills import (
    _community_repo,
    _item,
    _storage_root,
)
from apps.web_api.routes.resources import _read_companion_text
from apps.web_api.skill_io import run_heavy_skill_io, run_skill_io

router = APIRouter(prefix="/api/admin/community-skills", tags=["admin-community-skills"])
logger = logging.getLogger(__name__)


class ReviewBody(BaseModel):
    comment: str = Field(default="", max_length=2000)


class CommunityTakedownBody(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)
    purge_files: bool = False


class CommunityPromoteBody(BaseModel):
    name: str | None = Field(default=None, max_length=120)


def _requests(request: Request):
    repo = getattr(request.app.state.container, "community_publish_requests", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="community review unavailable")
    return repo


def _catalog_repo(request: Request):
    return getattr(request.app.state.container, "skill_catalog", None)


def _load_snapshot(storage_root: str, found) -> CommunityReviewSnapshot:
    if not found.snapshot_relpath or not found.package_digest:
        raise HTTPException(
            status_code=409,
            detail="publish request has no immutable snapshot; submit it again",
        )
    try:
        snapshot = load_community_review_snapshot(
            storage_root,
            found.snapshot_relpath,
            expected_digest=found.package_digest,
            expected_skill_id=found.skill_id,
        )
        if snapshot_manifest_json(snapshot.manifest) != found.manifest_json:
            raise CommunityReviewSnapshotError("community review DB manifest differs from snapshot")
        return snapshot
    except CommunityReviewSnapshotError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _companion_items(skill_dir: Path) -> list[dict[str, object]]:
    if not skill_dir.is_dir():
        return []
    return [
        {"path": str(item["path"]), "size": int(item.get("size") or 0)}
        for item in list_skill_companions(skill_dir)
    ]


def _listing_admin_dict(listing: CommunityListing, *, files_present: bool) -> dict[str, Any]:
    return {
        "skill_id": listing.skill_id,
        "name": listing.name,
        "description": listing.description,
        "version": listing.version,
        "publisher_user_id": listing.publisher_user_id,
        "publisher_username": listing.publisher_username,
        "source_skill_id": listing.source_skill_id,
        "status": listing.status,
        "status_reason": listing.status_reason,
        "taken_down_by": listing.taken_down_by,
        "taken_down_at": listing.taken_down_at,
        "enabled_user_count": listing.enabled_user_count,
        "copy_count": listing.copy_count,
        "star_count": listing.star_count,
        "published_at": listing.published_at,
        "updated_at": listing.updated_at,
        "files_present": files_present,
    }


async def _attach_user_names(request: Request, payloads: list[dict]) -> None:
    users = getattr(request.app.state.container, "users", None)
    if users is None or not payloads:
        for payload in payloads:
            payload.setdefault("nickname", "")
        return
    names = await users.find_names_by_ids(str(p.get("user_id") or "") for p in payloads)
    for payload in payloads:
        username, nickname = names.get(str(payload.get("user_id") or ""), ("", ""))
        payload["nickname"] = nickname
        if not payload.get("username") and username:
            payload["username"] = username


@router.get("/listings")
async def list_admin_community_listings(
    request: Request,
    status: Literal["all", "published", "unpublished", "taken_down"] = Query("all"),
    q: str = Query("", max_length=200),
    sort: Literal["updated_at", "enabled_user_count", "copy_count", "star_count"] = Query(
        "updated_at"
    ),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    _admin=Depends(require_admin),
) -> dict:
    """Admin overview of all community skill listings across all governance statuses."""
    listing_repo = _community_repo(request)
    filter_status = None if status == "all" else status
    listings, total = await listing_repo.list_page(
        q=q,
        sort=sort,
        limit=limit,
        offset=offset,
        status=filter_status,
    )
    root = _storage_root(request)
    # Only stat NFS for non-published listings (e.g. taken_down restore eligibility);
    # published listings are assumed present to avoid N serial NFS stats per page load.
    need_stat = [item.skill_id for item in listings if item.status != "published"]
    files_map: dict[str, bool] = {}
    if need_stat:
        files_map = await run_skill_io(
            lambda: {
                sid: locate_community_skill_dir(root, sid, include_quarantine=True) is not None
                for sid in need_stat
            }
        )
    return {
        "items": [
            _listing_admin_dict(
                item,
                files_present=(
                    True if item.status == "published" else files_map.get(item.skill_id, False)
                ),
            )
            for item in listings
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/{skill_id}/takedown")
async def takedown_community_skill(
    request: Request,
    skill_id: str,
    body: CommunityTakedownBody,
    admin=Depends(require_admin),
) -> dict:
    """Soft-takedown a community skill with mandatory reason and optional file purge."""
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(status_code=400, detail="下架原因不能为空")
    listing_repo = _community_repo(request)
    existing = await listing_repo.get(skill_id, include_all_statuses=True)
    if existing is None:
        raise HTTPException(status_code=404, detail="community skill not found")
    # 先异步完成磁盘物理隔离/清除，再提交数据库下架状态；保证前端拿到 200 时隔离已生效。
    root = _storage_root(request)
    try:
        if body.purge_files:
            await run_heavy_skill_io(unpublish_community_skill, root, skill_id)
        else:
            await run_heavy_skill_io(quarantine_community_skill, root, skill_id)
    except CommunitySkillError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"社区技能物理隔离失败：{exc}") from exc

    updated = await listing_repo.set_status(
        skill_id,
        "taken_down",
        reason=reason,
        actor_user_id=getattr(admin, "id", None),
    )
    assert updated is not None
    catalog = _catalog_repo(request)
    if catalog is not None:
        await catalog.set_status(
            catalog_entry_key("community", skill_id),
            "taken_down",
            status_reason=reason,
        )
    files_present = await run_skill_io(
        lambda: locate_community_skill_dir(root, skill_id, include_quarantine=True) is not None
    )
    return {"listing": _listing_admin_dict(updated, files_present=files_present)}


@router.post("/{skill_id}/restore")
async def restore_community_skill(
    request: Request,
    skill_id: str,
    _admin=Depends(require_admin),
) -> dict:
    """Restore a soft-taken-down community skill whose package files remain on disk."""
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    listing_repo = _community_repo(request)
    existing = await listing_repo.get(skill_id, include_all_statuses=True)
    if existing is None:
        raise HTTPException(status_code=404, detail="community skill not found")
    if existing.status != "taken_down":
        raise HTTPException(status_code=409, detail=f"skill status is {existing.status}")
    root = _storage_root(request)
    files_present = await run_skill_io(
        lambda: locate_community_skill_dir(root, skill_id, include_quarantine=True) is not None
    )
    if not files_present:
        raise HTTPException(
            status_code=409,
            detail="该社区技能运行文件已物理清除，无法直接恢复，请通知作者重新提交发布",
        )
    # 先异步将隔离区包迁回 skills/community/，完成后再恢复 DB 发布状态。
    try:
        await run_heavy_skill_io(restore_quarantined_community_skill, root, skill_id)
    except CommunitySkillError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"社区技能恢复迁移失败：{exc}") from exc

    updated = await listing_repo.set_status(skill_id, "published", reason=None)
    assert updated is not None
    await sync_disk_skill_to_catalog(
        root,
        _catalog_repo(request),
        layer="community",
        skill_id=skill_id,
        owner_user_id=updated.publisher_user_id,
        status="published",
        status_reason=None,
        source_skill_id=updated.source_skill_id,
    )
    return {"listing": _listing_admin_dict(updated, files_present=True)}


@router.post("/{skill_id}/promote")
async def promote_community_skill(
    request: Request,
    skill_id: str,
    body: CommunityPromoteBody | None = None,
    _admin=Depends(require_admin),
) -> dict:
    """Promote a published community skill into a new platform skill (fresh immutable ID)."""
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    listing_repo = _community_repo(request)
    listing = await listing_repo.get(skill_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="published community skill not found")

    name_override = body.name.strip() if body is not None and body.name else None
    target_name = name_override or listing.name or skill_id
    catalog = _catalog_repo(request)
    if catalog is not None:
        conflict = await catalog.find_by_name(target_name, layer="platform")
        if conflict is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"平台技能库已存在同名技能「{target_name}」（ID: {conflict.skill_id}），"
                    "请传入新的平台名称后再晋升"
                ),
            )
    root = _storage_root(request)
    try:
        promoted_skill, promoted_from = await run_heavy_skill_io(
            promote_community_skill_to_platform,
            root,
            skill_id,
            name_override=name_override,
        )
    except CommunitySkillError as exc:
        status_code = 404 if exc.code == "not_found" else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc

    try:
        await sync_disk_skill_to_catalog(
            root,
            catalog,
            layer="platform",
            skill_id=promoted_skill.skill_id,
            status="active",
            promoted_from=promoted_from,
        )
    except SkillNameConflictError as exc:
        await run_heavy_skill_io(remove_storage_platform_package, root, promoted_skill.skill_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "skill": {
            "skill_id": promoted_skill.skill_id,
            "name": promoted_skill.name,
            "description": promoted_skill.description,
            "version": promoted_skill.version,
            "layer": "platform",
            "promoted_from": promoted_from,
        },
        "promoted_from": promoted_from,
    }


@router.get("/requests")
async def list_publish_requests(
    request: Request,
    status: str | None = Query(default="submitted"),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _admin=Depends(require_admin),
) -> dict:
    filter_status = None if status in (None, "", "all") else status
    repo = _requests(request)
    items = await repo.list(status=filter_status, limit=limit, offset=offset)
    total = await repo.count(status=filter_status)
    payloads = [item.to_public_dict() for item in items]
    await _attach_user_names(request, payloads)
    return {
        "items": payloads,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def _read_request_snapshot_sync(storage_root: str, found):
    snapshot = _load_snapshot(storage_root, found)
    skill_content = (snapshot.package_dir / "SKILL.md").read_text(encoding="utf-8")
    companions = _companion_items(snapshot.package_dir)
    diff_vs_live: dict[str, Any] | None = None
    live_dir = locate_community_skill_dir(storage_root, found.skill_id, include_quarantine=True)
    live_md = (live_dir / "SKILL.md") if live_dir is not None else None
    if live_dir is not None and live_md is not None and live_md.is_file():
        live_text = live_md.read_text(encoding="utf-8", errors="replace")
        live_ver = parse_skill_document(live_text, path=live_md).version
        live_files = {item.path: item.sha256 for item in build_package_manifest(live_dir).files}
        snap_files = {item.path: item.sha256 for item in snapshot.manifest.files}
        diff_vs_live = diff_skill_packages(
            live_text,
            skill_content,
            live_files,
            snap_files,
            from_label=f"{found.skill_id}@v{live_ver} (live)",
            to_label=f"{found.skill_id}@v{found.skill_version} (submitted)",
            from_version=live_ver,
            to_version=found.skill_version,
        ).to_dict()
    return skill_content, companions, diff_vs_live


def _read_request_companion_sync(storage_root: str, found, path: str) -> str:
    snapshot = _load_snapshot(storage_root, found)
    return _read_companion_text(snapshot.package_dir, path)


def _publish_request_snapshot_sync(storage_root: str, found):
    snapshot = _load_snapshot(storage_root, found)
    skill = publish_community_review_snapshot(storage_root, snapshot)
    updated_at = package_updated_at(skill.path.parent)
    return skill, updated_at


@router.get("/requests/{request_id}")
async def get_publish_request(
    request: Request,
    request_id: str,
    _admin=Depends(require_admin),
) -> dict:
    found = await _requests(request).find(request_id)
    if found is None:
        raise HTTPException(status_code=404, detail="publish request not found")
    payload = found.to_public_dict(include_content=True, include_snapshot=True)
    await _attach_user_names(request, [payload])
    try:
        skill_content, companions, diff_vs_live = await run_heavy_skill_io(
            _read_request_snapshot_sync, _storage_root(request), found
        )
        payload["skill_content"] = skill_content
        payload["companions"] = companions
        if diff_vs_live is not None:
            payload["diff_vs_live"] = diff_vs_live
    except HTTPException as exc:
        # Keep the SKILL.md captured at submit so decided history remains readable
        # after an approved or rejected snapshot is deleted from disk.
        payload["companions"] = []
        payload["snapshot_error"] = str(exc.detail)
    return {"request": payload}


@router.post("/requests/{request_id}/rerun-review")
async def rerun_publish_request_review(
    request: Request,
    request_id: str,
    _admin=Depends(require_admin),
) -> dict:
    """Re-run static security scan and community-reviewer AI review on a pending request."""
    repo = _requests(request)
    found = await repo.find(request_id)
    if found is None:
        raise HTTPException(status_code=404, detail="publish request not found")
    if found.status != "submitted":
        raise HTTPException(status_code=409, detail=f"request is {found.status}")
    # Fail fast with 409 if the immutable snapshot is missing or tampered.
    await run_skill_io(_load_snapshot, _storage_root(request), found)
    updated = await repo.mark_review_pending(
        request_id,
        package_digest=found.package_digest,
        report_md=REVIEWING_REPORT_MD,
    )
    if updated is None:
        raise HTTPException(status_code=409, detail="publish request changed before rerun")
    container = request.app.state.container
    tasks = getattr(container, "community_review_tasks", None)
    if tasks is None:
        container.community_review_tasks = set()
        tasks = container.community_review_tasks
    await spawn_detached(
        tasks,
        complete_community_review(
            container,
            request_id=updated.request_id,
            package_digest=updated.package_digest,
        ),
    )
    return {"request": updated.to_public_dict(include_content=True, include_snapshot=True)}


@router.get("/requests/{request_id}/companions/content")
async def get_publish_request_companion(
    request: Request,
    request_id: str,
    path: str = Query(..., min_length=1),
    _admin=Depends(require_admin),
) -> dict:
    found = await _requests(request).find(request_id)
    if found is None:
        raise HTTPException(status_code=404, detail="publish request not found")
    content = await run_skill_io(_read_request_companion_sync, _storage_root(request), found, path)
    return {
        "request_id": found.request_id,
        "skill_id": found.skill_id,
        "path": path.strip().replace("\\", "/"),
        "content": content,
    }


@router.post("/requests/{request_id}/approve")
async def approve_publish_request(
    request: Request,
    request_id: str,
    body: ReviewBody,
    admin=Depends(require_admin),
) -> dict:
    repo = _requests(request)
    found = await repo.find(request_id)
    if found is None:
        raise HTTPException(status_code=404, detail="publish request not found")
    if found.status != "submitted":
        raise HTTPException(status_code=409, detail=f"request is {found.status}")
    review_comment = body.comment.strip()
    if found.verdict in {"blocker", "unavailable"} and not review_comment:
        raise HTTPException(
            status_code=400,
            detail="approving blocker or unavailable review requires an admin comment",
        )
    listing_repo = _community_repo(request)
    existing = await listing_repo.get(found.skill_id, include_all_statuses=True)
    if existing is not None and existing.publisher_user_id != found.user_id:
        raise HTTPException(status_code=409, detail=f"该技能 ID 已被其他用户发布：{found.skill_id}")
    root = _storage_root(request)
    # 1. Validate snapshot integrity before claiming the DB transition.
    try:
        await run_skill_io(_load_snapshot, root, found)
    except CommunityReviewSnapshotError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # 2. Atomically claim approval via CAS on package_digest before mutating live assets.
    try:
        updated = await repo.transition(
            request_id,
            "approved",
            review_comment=review_comment or None,
            reviewed_by=admin.id,
            expected_package_digest=found.package_digest,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    # 3. Publish validated snapshot to live community storage and sync catalog.
    # Compensate DB status back to `submitted` if disk publication fails so the request
    # never gets permanently wedged in `approved` without live files.
    try:
        skill, updated_at = await run_heavy_skill_io(_publish_request_snapshot_sync, root, found)
    except CommunityReviewSnapshotError as exc:
        await repo.rollback_approval(request_id, expected_package_digest=found.package_digest)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        await repo.rollback_approval(request_id, expected_package_digest=found.package_digest)
        raise
    listing = await listing_repo.upsert_listing(
        skill_id=skill.skill_id,
        publisher_user_id=found.user_id,
        publisher_username=found.username,
        name=skill.name,
        description=skill.description,
        version=skill.version,
        source_skill_id=found.source_skill_id,
    )
    await sync_disk_skill_to_catalog(
        root,
        _catalog_repo(request),
        layer="community",
        skill_id=skill.skill_id,
        owner_user_id=found.user_id,
        status="published",
        status_reason=None,
        source_skill_id=found.source_skill_id,
    )
    if found.snapshot_relpath:
        try:
            await run_heavy_skill_io(
                delete_community_review_snapshot,
                root,
                found.snapshot_relpath,
            )
        except CommunityReviewSnapshotError:
            logger.warning(
                "failed to delete approved community snapshot %s",
                request_id,
                exc_info=True,
            )
    payload = updated.to_public_dict()
    await _attach_user_names(request, [payload])
    return {
        "request": payload,
        "skill": _item(
            listing,
            skill,
            viewer_id=found.user_id,
            forked=False,
            updated_at=updated_at or listing.updated_at,
        ),
    }


@router.post("/requests/{request_id}/reject")
async def reject_publish_request(
    request: Request,
    request_id: str,
    body: ReviewBody,
    admin=Depends(require_admin),
) -> dict:
    repo = _requests(request)
    found = await repo.find(request_id)
    if found is None:
        raise HTTPException(status_code=404, detail="publish request not found")
    if found.status != "submitted":
        raise HTTPException(status_code=409, detail=f"request is {found.status}")
    try:
        updated = await repo.transition(
            request_id,
            "rejected",
            review_comment=body.comment.strip() or None,
            reviewed_by=admin.id,
            expected_package_digest=found.package_digest,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if found.snapshot_relpath:
        try:
            await run_heavy_skill_io(
                delete_community_review_snapshot,
                _storage_root(request),
                found.snapshot_relpath,
            )
        except CommunityReviewSnapshotError:
            logger.warning(
                "failed to delete rejected community snapshot %s",
                request_id,
                exc_info=True,
            )
    payload = updated.to_public_dict()
    await _attach_user_names(request, [payload])
    return {"request": payload}
