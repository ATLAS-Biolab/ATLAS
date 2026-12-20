"""Admin review of skill change requests.

状态机 `submitted → approved / rejected`；approve 后平台技能文件被写回并
bump minor 版本（提交者 fork 经 `fork_status` 提示可 rebase）。
"""

from __future__ import annotations

from core.skills.catalog_sync import sync_disk_skill_to_catalog
from core.skills.change_requests import apply_approved_content_package
from core.skills.install import platform_skill_revisions_root
from core.skills.package_write import load_revision_skill_document
from core.skills.platform_revisions import prune_platform_skill_revisions
from core.skills.versioning import SkillVersionError
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from apps.web_api.auth_deps import require_admin
from apps.web_api.skill_io import run_heavy_skill_io, run_skill_io

router = APIRouter(prefix="/api/admin/skill-change-requests", tags=["admin-skills"])


class ReviewBody(BaseModel):
    comment: str = Field(default="", max_length=2000)


def _repo(request: Request):
    return request.app.state.container.skill_change_requests


def _storage_root(request: Request) -> str:
    return request.app.state.container.filesystem.storage_root


async def _attach_user_names(request: Request, payloads: list[dict]) -> None:
    users = getattr(request.app.state.container, "users", None)
    if users is None or not payloads:
        for payload in payloads:
            payload.setdefault("username", "")
            payload.setdefault("nickname", "")
        return
    names = await users.find_names_by_ids(str(p.get("user_id") or "") for p in payloads)
    for payload in payloads:
        username, nickname = names.get(str(payload.get("user_id") or ""), ("", ""))
        payload["username"] = username
        payload["nickname"] = nickname


@router.get("")
async def list_change_requests(
    request: Request,
    status: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _admin=Depends(require_admin),
) -> dict:
    repo = _repo(request)
    items = await repo.list(status=status, limit=limit, offset=offset)
    total = await repo.count(status=status)
    payloads = [item.to_public_dict() for item in items]
    await _attach_user_names(request, payloads)
    return {
        "items": payloads,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/{request_id}")
async def get_change_request(
    request: Request,
    request_id: str,
    _admin=Depends(require_admin),
) -> dict:
    found = await _repo(request).find(request_id)
    if found is None:
        raise HTTPException(status_code=404, detail="change request not found")
    payload = found.to_public_dict(include_content=True)
    await _attach_user_names(request, [payload])
    return {"request": payload}


@router.post("/{request_id}/approve")
async def approve_change_request(
    request: Request,
    request_id: str,
    body: ReviewBody,
    admin=Depends(require_admin),
) -> dict:
    repo = _repo(request)
    found = await repo.find(request_id)
    if found is None:
        raise HTTPException(status_code=404, detail="change request not found")
    if found.status != "submitted":
        raise HTTPException(status_code=409, detail=f"request is {found.status}")
    revisions = getattr(request.app.state.container, "platform_skill_revisions", None)
    if revisions is None:
        raise HTTPException(status_code=503, detail="platform skill revisions unavailable")
    storage_root = _storage_root(request)
    catalog = getattr(request.app.state.container, "skill_catalog", None)
    if catalog is not None:
        from core.skills.install import (
            SkillInstallError,
            SkillNameConflictError,
            extract_skill_frontmatter_identity,
        )

        try:
            _, proposed_name = extract_skill_frontmatter_identity(found.proposed_content)
        except SkillInstallError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        conflict = await catalog.find_by_name(
            proposed_name,
            layer="platform",
            exclude_skill_id=found.skill_id,
        )
        if conflict is not None:
            raise HTTPException(
                status_code=409,
                detail=f"平台技能库已存在同名技能「{proposed_name}」（ID: {conflict.skill_id}）",
            )
    try:
        new_version, installed = await run_heavy_skill_io(
            apply_approved_content_package,
            storage_root,
            found.skill_id,
            found.proposed_content,
            user_id=found.user_id,
        )
        revision_path = installed.write_result.revision_path
        previous_manifest = installed.write_result.previous_manifest
        assert installed.revision_id is not None
        assert revision_path is not None
        assert previous_manifest is not None
        previous = await run_skill_io(load_revision_skill_document, revision_path)
        archive_path = revision_path.relative_to(
            platform_skill_revisions_root(storage_root)
        ).as_posix()
        await revisions.create_revision(
            revision_id=installed.revision_id,
            skill_id=found.skill_id,
            version=previous.version,
            package_digest=previous_manifest.package_digest,
            archive_path=archive_path,
            source="change_request",
            actor_user_id=getattr(admin, "id", None),
        )
        await prune_platform_skill_revisions(storage_root, revisions, found.skill_id)
        await sync_disk_skill_to_catalog(
            storage_root,
            catalog,
            layer="platform",
            skill_id=found.skill_id,
        )
        if catalog is not None and found.user_id:
            from core.skills.versioning import find_user_fork_id

            submitter_fork_id = await run_skill_io(
                find_user_fork_id, storage_root, found.user_id, "public", found.skill_id
            )
            if submitter_fork_id:
                await sync_disk_skill_to_catalog(
                    storage_root,
                    catalog,
                    layer="user",
                    skill_id=submitter_fork_id,
                    owner_user_id=found.user_id,
                )
        updated = await repo.transition(
            request_id,
            "approved",
            review_comment=body.comment.strip() or None,
            applied_version=new_version,
        )
    except SkillVersionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        from core.skills.install import SkillNameConflictError

        if isinstance(exc, SkillNameConflictError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise
    payload = updated.to_public_dict()
    await _attach_user_names(request, [payload])
    return {"request": payload}


@router.post("/{request_id}/reject")
async def reject_change_request(
    request: Request,
    request_id: str,
    body: ReviewBody,
    _admin=Depends(require_admin),
) -> dict:
    try:
        updated = await _repo(request).transition(
            request_id, "rejected", review_comment=body.comment.strip() or None
        )
    except SkillVersionError as exc:
        detail = str(exc)
        status_code = 404 if "not found" in detail else 409
        raise HTTPException(status_code=status_code, detail=detail) from exc
    payload = updated.to_public_dict()
    await _attach_user_names(request, [payload])
    return {"request": payload}
