"""Community skill catalog REST (publish / list / fork / copy count)."""

from __future__ import annotations

from typing import Any, Literal

from core.auth.models import is_admin_role
from core.container.tasks import spawn_detached
from core.resources import ResourceRepository
from core.skills.catalog_repo import SkillCatalogRecord, catalog_entry_key
from core.skills.catalog_sync import sync_disk_skill_to_catalog
from core.skills.community import (
    CommunityListing,
    CommunitySkillError,
    CommunitySkillsRepository,
    fork_community_skill_to_user,
    load_community_skill,
    load_valid_user_skill,
    unpublish_community_skill,
)
from core.skills.community_engagement import (
    CommunityEngagementError,
    CommunityEngagementRepository,
)
from core.skills.community_requests import new_publish_request_id
from core.skills.community_review import REVIEWING_REPORT_MD
from core.skills.community_snapshots import (
    CommunityReviewSnapshotConflictError,
    CommunityReviewSnapshotError,
    create_community_review_snapshot,
    snapshot_manifest_json,
)
from core.skills.ids import InvalidSkillIdError, assert_valid_skill_id, generate_skill_id
from core.skills.models import SkillMeta
from core.skills.package_digest import package_updated_at
from core.skills.user_revisions import record_user_skill_revision
from core.tools.builtin.skill_tools import list_skill_companions
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from apps.web_api.community_review import complete_community_review
from apps.web_api.routes.resources import (
    _create_skill_binding,
    _read_companion_text,
    _storage_root,
    get_resources,
)
from apps.web_api.routes.sessions import require_user
from apps.web_api.skill_io import run_heavy_skill_io, run_skill_io

router = APIRouter(prefix="/api/resources/community", tags=["community-skills"])

_HTTP = {
    "invalid_skill_id": 400,
    "invalid_skill": 400,
    "user_skill_not_found": 404,
    "not_found": 404,
    "published_by_other": 409,
    "forbidden": 403,
    "cannot_fork_own": 400,
    "fork_failed": 400,
    "pending_by_other": 409,
    "cannot_star_own": 400,
}


class CommunitySkillEnabledBody(BaseModel):
    enabled: bool


async def _public_nicknames(request: Request, user_ids: set[str]) -> dict[str, str]:
    """Current nicknames for public surfaces. Login usernames stay off the page."""
    users = request.app.state.container.users
    names: dict[str, str] = {}
    for user_id in user_ids:
        if not user_id:
            continue
        user = await users.find_by_id(user_id)
        if user is None or getattr(user, "account_state", "active") != "active":
            names[user_id] = ""
        else:
            names[user_id] = (user.nickname or "").strip()
    return names


def _catalog_repo(request: Request):
    return getattr(request.app.state.container, "skill_catalog", None)


def _prefs_repo(request: Request):
    return getattr(request.app.state.container, "user_skill_prefs", None)


def _community_repo(request: Request) -> CommunitySkillsRepository:
    repo = getattr(request.app.state.container, "community_skills", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="community catalog unavailable")
    return repo


def _engagement_repo(request: Request) -> CommunityEngagementRepository:
    repo = getattr(request.app.state.container, "community_engagement", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="community engagement unavailable")
    return repo


def _raise(exc: CommunitySkillError) -> None:
    raise HTTPException(status_code=_HTTP.get(exc.code, 400), detail=str(exc)) from exc


def _raise_engagement(exc: CommunityEngagementError) -> None:
    raise HTTPException(status_code=_HTTP.get(exc.code, 400), detail=str(exc)) from exc


def _require_ugc_writer(user: Any) -> None:
    if not bool(user.is_active) or bool(user.is_banned):
        raise HTTPException(
            status_code=403, detail="account is not allowed to write community content"
        )


async def _check_engagement_rate(request: Request, user_id: str, kind: str) -> None:
    limiter = getattr(
        request.app.state.container,
        f"community_{kind}_rate_limiter",
        None,
    )
    if limiter is None:
        raise HTTPException(status_code=503, detail="community rate limiter unavailable")
    if not await limiter.allow(f"community:{kind}:user:{user_id}"):
        raise HTTPException(status_code=429, detail="community write rate limit exceeded")


def _item(
    listing: CommunityListing,
    skill: SkillMeta | SkillCatalogRecord | None,
    *,
    viewer_id: str,
    forked: bool,
    publisher_nickname: str = "",
    starred: bool = False,
    enabled: bool = False,
    updated_at: str | None = None,
) -> dict[str, Any]:
    if updated_at is not None:
        resolved_updated_at = updated_at
    elif isinstance(skill, SkillCatalogRecord):
        resolved_updated_at = skill.updated_at or listing.updated_at
    elif skill is not None and hasattr(skill, "path"):
        resolved_updated_at = package_updated_at(skill.path.parent) or listing.updated_at
    else:
        resolved_updated_at = listing.updated_at
    name = skill.name if skill is not None else listing.name
    description = skill.description if skill is not None else listing.description
    version = skill.version if skill is not None else listing.version
    priority = skill.priority if skill is not None else 0
    forked_from = skill.forked_from if skill is not None else None
    tags = list(skill.tags) if skill is not None else []
    return {
        "skill_id": listing.skill_id,
        "name": name,
        "description": description,
        "version": version,
        "priority": priority,
        "forked_from": forked_from,
        "layer": "community",
        "tags": tags,
        "status": listing.status,
        "source_skill_id": listing.source_skill_id,
        "copy_count": listing.copy_count,
        "star_count": listing.star_count,
        "enabled_user_count": listing.enabled_user_count,
        "publisher_user_id": listing.publisher_user_id,
        "publisher_username": listing.publisher_username,
        "publisher_nickname": publisher_nickname,
        "published_at": listing.published_at,
        "updated_at": resolved_updated_at,
        "is_publisher": listing.publisher_user_id == viewer_id,
        "forked": forked,
        "starred": starred,
        "enabled": enabled,
    }


def _is_admin(user: Any) -> bool:
    return is_admin_role(user.role)


def _publish_requests(request: Request):
    repo = getattr(request.app.state.container, "community_publish_requests", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="community review unavailable")
    return repo


def _load_community_listing_docs(
    root: str, listings: list[CommunityListing]
) -> list[tuple[CommunityListing, SkillMeta, str]]:
    loaded: list[tuple[CommunityListing, SkillMeta, str]] = []
    for listing in listings:
        try:
            skill = load_community_skill(root, listing.skill_id)
        except CommunitySkillError:
            continue
        updated_at = package_updated_at(skill.path.parent) or listing.updated_at
        loaded.append((listing, skill, updated_at))
    return loaded


def _load_community_detail_sync(root: str, skill_id: str):
    skill = load_community_skill(root, skill_id)
    companions = list_skill_companions(skill.path.parent)
    try:
        skill_md_size = skill.path.stat().st_size
    except OSError:
        skill_md_size = 0
    updated_at = package_updated_at(skill.path.parent)
    return skill, companions, skill_md_size, updated_at


@router.get("/skills")
async def list_community_skills(
    request: Request,
    q: str = Query(default="", max_length=100),
    sort: Literal["copy_count", "star_count", "updated_at", "enabled_user_count"] = Query(
        default="copy_count"
    ),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    auth_ctx=Depends(require_user),
) -> dict:
    """Search and page published community skills with server-side ordering (DB hot-path)."""
    _, user = auth_ctx
    repo = _community_repo(request)
    engagement = _engagement_repo(request)
    catalog = _catalog_repo(request)
    prefs_repo = _prefs_repo(request)
    user_prefs = (
        await prefs_repo.list_for_user(user.id, layer="community") if prefs_repo is not None else {}
    )
    items: list[dict[str, Any]] = []
    listings, total = await repo.list_page(q=q, sort=sort, limit=limit, offset=offset)
    page_ids = [listing.skill_id for listing in listings]
    nicknames = await _public_nicknames(
        request, {listing.publisher_user_id for listing in listings}
    )
    forked_ids = await repo.list_forked_ids(user.id, page_ids)
    starred_ids = await engagement.list_starred_ids(user.id, page_ids)
    if catalog is not None:
        catalog_by_id = await catalog.list_by_ids("community", page_ids, include_deleted=False)
        for listing in listings:
            cat_row = catalog_by_id.get(listing.skill_id)
            items.append(
                _item(
                    listing,
                    cat_row,
                    viewer_id=user.id,
                    forked=listing.skill_id in forked_ids,
                    publisher_nickname=nicknames.get(listing.publisher_user_id, ""),
                    starred=listing.skill_id in starred_ids,
                    enabled=bool(user_prefs.get(listing.skill_id, False)),
                    updated_at=(
                        cat_row.updated_at if cat_row and cat_row.updated_at else listing.updated_at
                    ),
                )
            )
    else:
        root = _storage_root(request)
        loaded = await run_skill_io(_load_community_listing_docs, root, listings)
        for listing, skill, updated_at in loaded:
            items.append(
                _item(
                    listing,
                    skill,
                    viewer_id=user.id,
                    forked=listing.skill_id in forked_ids,
                    publisher_nickname=nicknames.get(listing.publisher_user_id, ""),
                    starred=listing.skill_id in starred_ids,
                    enabled=bool(user_prefs.get(listing.skill_id, False)),
                    updated_at=updated_at,
                )
            )
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "sort": sort,
    }


@router.get("/skills/{skill_id}")
async def get_community_skill(
    request: Request,
    skill_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    repo = _community_repo(request)
    listing = await repo.get(skill_id)
    if listing is None:
        raise HTTPException(status_code=404, detail=f"社区技能不存在：{skill_id}")
    root = _storage_root(request)
    try:
        skill, companions, skill_md_size, updated_at = await run_skill_io(
            _load_community_detail_sync, root, skill_id
        )
    except CommunitySkillError as exc:
        _raise(exc)
        raise  # pragma: no cover
    forked = await repo.has_fork(skill_id, user.id)
    starred = await _engagement_repo(request).has_star(skill_id, user.id)
    prefs_repo = _prefs_repo(request)
    pref = (
        await prefs_repo.get(user.id, skill_id, layer="community")
        if prefs_repo is not None
        else None
    )
    nicknames = await _public_nicknames(request, {listing.publisher_user_id})
    result = _item(
        listing,
        skill,
        viewer_id=user.id,
        forked=forked,
        publisher_nickname=nicknames.get(listing.publisher_user_id, ""),
        starred=starred,
        enabled=bool(pref.enabled) if pref is not None else False,
        updated_at=updated_at or listing.updated_at,
    )
    result.update(
        {
            "body": skill.body,
            "triggers": skill.triggers,
            "path": f"/skills/community/{skill.skill_id}/SKILL.md",
            "skill_md_size": skill_md_size,
            "companions": companions,
        }
    )
    return result


@router.patch("/skills/{skill_id}/enabled")
async def set_community_skill_enabled(
    request: Request,
    skill_id: str,
    body: CommunitySkillEnabledBody,
    auth_ctx=Depends(require_user),
) -> dict:
    """Directly enable or disable a published community skill without forking."""
    _, user = auth_ctx
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    repo = _community_repo(request)
    listing = await repo.get(skill_id)
    if listing is None:
        raise HTTPException(status_code=404, detail=f"社区技能不存在：{skill_id}")
    prefs_repo = _prefs_repo(request)
    if prefs_repo is None:
        raise HTTPException(status_code=503, detail="user skill preferences unavailable")
    await prefs_repo.set_enabled(user.id, skill_id, layer="community", enabled=body.enabled)
    enabled_count = await prefs_repo.count_enabled_users(skill_id, layer="community")
    await repo.set_enabled_user_count(skill_id, enabled_count)
    return {
        "skill_id": skill_id,
        "layer": "community",
        "enabled": body.enabled,
        "enabled_user_count": enabled_count,
    }


@router.put("/skills/{skill_id}/star")
async def star_community_skill(
    request: Request,
    skill_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    _require_ugc_writer(user)
    await _check_engagement_rate(request, user.id, "star")
    try:
        starred, star_count = await _engagement_repo(request).put_star(skill_id, user.id)
    except CommunityEngagementError as exc:
        _raise_engagement(exc)
        raise  # pragma: no cover
    return {"skill_id": skill_id, "starred": starred, "star_count": star_count}


@router.delete("/skills/{skill_id}/star")
async def unstar_community_skill(
    request: Request,
    skill_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    _require_ugc_writer(user)
    await _check_engagement_rate(request, user.id, "star")
    try:
        starred, star_count = await _engagement_repo(request).delete_star(skill_id, user.id)
    except CommunityEngagementError as exc:
        _raise_engagement(exc)
        raise  # pragma: no cover
    return {"skill_id": skill_id, "starred": starred, "star_count": star_count}


def _read_community_companion_sync(root: str, skill_id: str, path: str) -> tuple[str, str]:
    skill = load_community_skill(root, skill_id)
    content = _read_companion_text(skill.path.parent, path)
    return skill.skill_id, content


@router.get("/skills/{skill_id}/companions/content")
async def get_community_companion_content(
    request: Request,
    skill_id: str,
    path: str = Query(..., min_length=1),
    auth_ctx=Depends(require_user),
) -> dict:
    del auth_ctx
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if await _community_repo(request).get(skill_id) is None:
        raise HTTPException(status_code=404, detail=f"社区技能不存在：{skill_id}")
    try:
        resolved_id, content = await run_skill_io(
            _read_community_companion_sync, _storage_root(request), skill_id, path
        )
    except CommunitySkillError as exc:
        _raise(exc)
        raise  # pragma: no cover
    return {"skill_id": resolved_id, "path": path.strip().replace("\\", "/"), "content": content}


@router.get("/publish-requests")
async def list_my_publish_requests(
    request: Request,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    repo = _publish_requests(request)
    items = await repo.list(user_id=user.id, limit=limit, offset=offset)
    total = await repo.count(user_id=user.id)
    return {
        "items": [item.to_public_dict() for item in items],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def _create_publish_snapshot_sync(
    root: str,
    user_id: str,
    source_skill_id: str,
    request_id: str,
    *,
    target_skill_id: str,
):
    skill = load_valid_user_skill(root, user_id, source_skill_id)
    snapshot = create_community_review_snapshot(
        root,
        request_id,
        skill.path.parent,
        expected_skill_id=skill.skill_id,
        target_skill_id=target_skill_id,
    )
    skill_text = (snapshot.package_dir / "SKILL.md").read_text(encoding="utf-8")
    return snapshot, skill_text


@router.post("/skills/{skill_id}/publish")
async def publish_community_skill(
    request: Request,
    skill_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    """Submit a user-layer skill for community review (not listed until admin approve).

    First publish mints an independent immutable ``sk_<12>`` community ``skill_id``
    linked via ``source_skill_id``; subsequent publishes from the same author+source
    reuse the same community ``skill_id`` so updates happen in place without squatting.
    """
    _, user = auth_ctx
    _require_ugc_writer(user)
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    repo = _community_repo(request)
    requests = _publish_requests(request)
    existing = await repo.find_by_source(user.id, skill_id, include_all_statuses=True)
    pending = await requests.find_submitted_by_source(user.id, skill_id)
    if existing is not None:
        target_skill_id = existing.skill_id
    elif pending is not None:
        target_skill_id = pending.skill_id
    else:
        target_skill_id = generate_skill_id()
    root = _storage_root(request)
    container = request.app.state.container
    request_id = pending.request_id if pending is not None else new_publish_request_id()
    try:
        snapshot, skill_text = await run_heavy_skill_io(
            _create_publish_snapshot_sync,
            root,
            user.id,
            skill_id,
            request_id,
            target_skill_id=target_skill_id,
        )
    except CommunitySkillError as exc:
        _raise(exc)
        raise  # pragma: no cover
    except CommunityReviewSnapshotConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CommunityReviewSnapshotError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    submitted = await requests.upsert_submitted(
        request_id=request_id,
        skill_id=snapshot.skill.skill_id,
        source_skill_id=skill_id,
        user_id=user.id,
        username=user.username,
        skill_name=snapshot.skill.name,
        skill_version=snapshot.skill.version,
        skill_content=skill_text,
        package_digest=snapshot.manifest.package_digest,
        snapshot_relpath=snapshot.snapshot_relpath,
        manifest_json=snapshot_manifest_json(snapshot.manifest),
        verdict="unavailable",
        report_md=REVIEWING_REPORT_MD,
        review_model=None,
    )
    tasks = getattr(container, "community_review_tasks", None)
    if tasks is None:
        container.community_review_tasks = set()
        tasks = container.community_review_tasks
    await spawn_detached(
        tasks,
        complete_community_review(
            container,
            request_id=submitted.request_id,
            package_digest=snapshot.manifest.package_digest,
        ),
    )
    return {"request": submitted.to_public_dict(), "listed": False}


@router.delete("/skills/{skill_id}")
async def unpublish_community_skill_route(
    request: Request,
    skill_id: str,
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    _require_ugc_writer(user)
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    repo = _community_repo(request)
    listing = await repo.get(skill_id)
    if listing is None:
        raise HTTPException(status_code=404, detail=f"社区技能不存在：{skill_id}")
    if listing.publisher_user_id != user.id and not _is_admin(user):
        raise HTTPException(status_code=403, detail="只有发布者可以撤回社区技能")
    await run_heavy_skill_io(unpublish_community_skill, _storage_root(request), skill_id)
    await repo.set_status(skill_id, "unpublished")
    catalog = _catalog_repo(request)
    if catalog is not None:
        await catalog.set_status(catalog_entry_key("community", skill_id), "unpublished")
    return {"ok": True}


@router.post("/skills/{skill_id}/fork")
async def fork_community_skill(
    request: Request,
    skill_id: str,
    resources: ResourceRepository = Depends(get_resources),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    _require_ugc_writer(user)
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    repo = _community_repo(request)
    listing = await repo.get(skill_id)
    if listing is None:
        raise HTTPException(status_code=404, detail=f"社区技能不存在：{skill_id}")
    if listing.publisher_user_id == user.id:
        raise HTTPException(status_code=400, detail="不能复制自己发布的社区技能")
    root = _storage_root(request)
    try:
        skill = await run_heavy_skill_io(fork_community_skill_to_user, root, user.id, skill_id)
    except CommunitySkillError as exc:
        _raise(exc)
        raise  # pragma: no cover
    await repo.record_fork(skill_id, user.id)
    await sync_disk_skill_to_catalog(
        root,
        _catalog_repo(request),
        layer="user",
        skill_id=skill.skill_id,
        owner_user_id=user.id,
        status="active",
    )
    await record_user_skill_revision(
        root,
        getattr(request.app.state.container, "user_skill_revisions", None),
        owner_user_id=user.id,
        skill_id=skill.skill_id,
        source="fork",
        note=f"复制自社区技能 {listing.name or skill_id}",
    )
    await _create_skill_binding(resources, user.id, skill)
    updated = await repo.get(skill_id)
    copy_count = updated.copy_count if updated is not None else listing.copy_count + 1
    return {
        "skill": {
            "skill_id": skill.skill_id,
            "name": skill.name,
            "version": skill.version,
            "forked_from": skill.forked_from,
            "layer": "user",
            "copy_count": copy_count,
        }
    }
