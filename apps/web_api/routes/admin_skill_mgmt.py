"""Admin platform skill upload, pack, delete, reconcile, and system-template reset."""

from __future__ import annotations

from datetime import UTC, datetime

from core.skills.catalog_repo import catalog_entry_key
from core.skills.catalog_sync import (
    reconcile_skill_catalog,
    resolve_skill_install_target,
    sync_disk_skill_to_catalog,
)
from core.skills.ids import InvalidSkillIdError, assert_valid_skill_id
from core.skills.install import (
    MAX_ZIP_BYTES,
    SkillInstallError,
    SkillNameConflictError,
    extract_skill_zip_payload,
    install_platform_skill_package,
    platform_skill_revisions_root,
)
from core.skills.loader import load_skill_summary
from core.skills.package_write import SkillPackageWriteError, load_revision_skill_document
from core.skills.paths import locate_platform_skill_dir, system_templates_root
from core.skills.platform_revisions import (
    compute_platform_revision_diff,
    prune_platform_skill_revisions,
    resolve_revision_archive_path,
    rollback_platform_skill_revision,
)
from core.skills.settings import platform_setting_key
from core.skills.sync import (
    SkillPackageNotFoundError,
    SkillSyncError,
    is_system_template,
    pack_platform_skill_zip,
    remove_storage_platform_package,
    reset_system_template_skill,
    set_platform_skill_physical_enabled,
)
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from apps.web_api.auth_deps import require_admin
from apps.web_api.skill_io import (
    UploadTooLargeError,
    read_upload_bounded,
    reconcile_lock,
    run_heavy_skill_io,
    run_skill_io,
)

# Keep change-request routes in admin_skills.py; this module owns /api/admin/skills.
router = APIRouter(prefix="/api/admin/skills", tags=["admin-skills"])

_MAX_ZIP_SIZE = MAX_ZIP_BYTES


class SkillEnableBody(BaseModel):
    enabled: bool


class SkillDeleteBody(BaseModel):
    confirm_id: str = Field(min_length=1)


def _storage_root(request: Request) -> str:
    return request.app.state.container.filesystem.storage_root


def _catalog_repo(request: Request):
    return getattr(request.app.state.container, "skill_catalog", None)


def _skill_payload(storage_root: str, skill) -> dict:
    del storage_root
    return {
        "skill_id": skill.skill_id,
        "name": skill.name,
        "description": skill.description,
        "version": skill.version,
        "layer": "platform",
        "path": str(skill.path.parent),
    }


def _extract_platform_zip_payload(data: bytes) -> tuple[str, list[tuple[str, bytes]]]:
    return extract_skill_zip_payload(data, max_zip_bytes=_MAX_ZIP_SIZE)


async def _finalize_platform_upload(request: Request, storage_root: str, installed, admin) -> dict:
    if getattr(installed, "unchanged", False):
        return {
            "skill": _skill_payload(storage_root, installed.skill),
            "unchanged": True,
            "revision_id": None,
        }
    revisions = getattr(request.app.state.container, "platform_skill_revisions", None)
    skill = installed.skill
    revision_path = installed.write_result.revision_path
    if revisions is not None and installed.revision_id is not None and revision_path is not None:
        previous = await run_skill_io(load_revision_skill_document, revision_path)
        previous_manifest = installed.write_result.previous_manifest
        assert previous_manifest is not None
        archive_path = revision_path.relative_to(
            platform_skill_revisions_root(storage_root)
        ).as_posix()
        await revisions.create_revision(
            revision_id=installed.revision_id,
            skill_id=skill.skill_id,
            version=previous.version,
            package_digest=previous_manifest.package_digest,
            archive_path=archive_path,
            source="admin_upload",
            actor_user_id=getattr(admin, "id", None),
        )
        await prune_platform_skill_revisions(storage_root, revisions, skill.skill_id)
    catalog = _catalog_repo(request)
    existing_cat = (
        await catalog.get(catalog_entry_key("platform", skill.skill_id))
        if catalog is not None
        else None
    )
    target_status = (
        "disabled" if existing_cat is not None and existing_cat.status == "disabled" else "active"
    )
    try:
        await sync_disk_skill_to_catalog(
            storage_root,
            catalog,
            layer="platform",
            skill_id=skill.skill_id,
            status=target_status,
        )
    except SkillNameConflictError as exc:
        if installed.revision_id is None:
            await run_heavy_skill_io(remove_storage_platform_package, storage_root, skill.skill_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "skill": _skill_payload(storage_root, skill),
        "unchanged": False,
        "revision_id": installed.revision_id,
    }


@router.post("/upload")
async def upload_platform_skill(
    request: Request,
    file: UploadFile = File(...),
    overwrite: bool = Query(False),
    admin=Depends(require_admin),
) -> dict:
    """Upload a platform skill zip into storage ``skills/platform``."""
    storage_root = _storage_root(request)
    revisions = getattr(request.app.state.container, "platform_skill_revisions", None)
    if revisions is None:
        raise HTTPException(status_code=503, detail="platform skill revisions unavailable")
    filename = (file.filename or "").lower()
    try:
        if not filename.endswith(".zip"):
            raise HTTPException(status_code=400, detail="unsupported file type: use .zip")
        data = await read_upload_bounded(file, _MAX_ZIP_SIZE)
        content, companions = await run_heavy_skill_io(_extract_platform_zip_payload, data)
        target_skill_id, auto_generate_id = await resolve_skill_install_target(
            _catalog_repo(request),
            content,
            layer="platform",
            overwrite=overwrite,
        )
        installed = await run_heavy_skill_io(
            install_platform_skill_package,
            storage_root,
            content,
            companions=companions,
            overwrite=overwrite,
            target_skill_id=target_skill_id,
            auto_generate_id=auto_generate_id,
            skip_if_unchanged=overwrite,
        )
    except UploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except SkillNameConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SkillInstallError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await file.close()
    return await _finalize_platform_upload(request, storage_root, installed, admin)


@router.post("/{skill_id}/upload")
async def overwrite_platform_skill_package(
    request: Request,
    skill_id: str,
    file: UploadFile = File(...),
    admin=Depends(require_admin),
) -> dict:
    """Explicitly overwrite an existing platform skill package while keeping ``skill_id`` immutable."""
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    storage_root = _storage_root(request)
    revisions = getattr(request.app.state.container, "platform_skill_revisions", None)
    if revisions is None:
        raise HTTPException(status_code=503, detail="platform skill revisions unavailable")
    catalog = _catalog_repo(request)
    existing_catalog = (
        await catalog.get(catalog_entry_key("platform", skill_id)) if catalog is not None else None
    )
    has_disk = await run_skill_io(
        lambda: locate_platform_skill_dir(storage_root, skill_id, include_disabled=True) is not None
    )
    if not has_disk and (existing_catalog is None or existing_catalog.status == "deleted"):
        raise HTTPException(status_code=404, detail="skill not found")
    filename = (file.filename or "").lower()
    try:
        if not filename.endswith(".zip"):
            raise HTTPException(status_code=400, detail="unsupported file type: use .zip")
        data = await read_upload_bounded(file, _MAX_ZIP_SIZE)
        content, companions = await run_heavy_skill_io(_extract_platform_zip_payload, data)
        target_skill_id, _ = await resolve_skill_install_target(
            catalog,
            content,
            layer="platform",
            overwrite=True,
            explicit_skill_id=skill_id,
        )
        installed = await run_heavy_skill_io(
            install_platform_skill_package,
            storage_root,
            content,
            companions=companions,
            overwrite=True,
            target_skill_id=target_skill_id,
            skip_if_unchanged=True,
        )
    except UploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except SkillNameConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SkillInstallError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await file.close()
    return await _finalize_platform_upload(request, storage_root, installed, admin)


@router.post("/reconcile")
async def reconcile_platform_skill_catalog(
    request: Request,
    admin=Depends(require_admin),
) -> dict:
    """Manually rescan disk skill directories into ``skill_catalog`` (admin ops)."""
    del admin
    catalog = _catalog_repo(request)
    if catalog is None:
        raise HTTPException(status_code=503, detail="skill catalog unavailable")
    lock = reconcile_lock()
    if lock.locked():
        raise HTTPException(status_code=409, detail="skill catalog reconcile is already running")
    async with lock:
        report = await reconcile_skill_catalog(
            _storage_root(request),
            catalog,
            community_repo=getattr(request.app.state.container, "community_skills", None),
            scan_runner=run_heavy_skill_io,
        )
    return {"reconciled": report.to_dict()}


@router.post("/{skill_id}/reset-template")
async def reset_platform_system_template(
    request: Request,
    skill_id: str,
    admin=Depends(require_admin),
) -> dict:
    """Reset one built-in system template back to its factory default package."""
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not is_system_template(skill_id):
        raise HTTPException(status_code=404, detail="system template not found")
    revisions = getattr(request.app.state.container, "platform_skill_revisions", None)
    if revisions is None:
        raise HTTPException(status_code=503, detail="platform skill revisions unavailable")
    catalog = _catalog_repo(request)
    if catalog is not None:
        template_summary = await run_skill_io(
            load_skill_summary, system_templates_root() / skill_id / "SKILL.md"
        )
        conflict = await catalog.find_by_name(
            template_summary.name or skill_id,
            layer="platform",
            exclude_skill_id=skill_id,
        )
        if conflict is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"平台技能库已存在同名技能「{template_summary.name or skill_id}」"
                    f"（ID: {conflict.skill_id}），请先重命名或删除冲突项后再重置模板"
                ),
            )
    storage_root = _storage_root(request)
    try:
        result = await run_heavy_skill_io(reset_system_template_skill, storage_root, skill_id)
    except SkillPackageNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if (
        result.revision_id
        and result.revision_version
        and result.revision_digest
        and result.revision_archive_path
    ):
        await revisions.create_revision(
            revision_id=result.revision_id,
            skill_id=result.skill_id,
            version=result.revision_version,
            package_digest=result.revision_digest,
            archive_path=result.revision_archive_path,
            source="system_reset",
            actor_user_id=getattr(admin, "id", None),
        )
        await prune_platform_skill_revisions(storage_root, revisions, result.skill_id)

    if catalog is not None:
        try:
            await sync_disk_skill_to_catalog(
                storage_root,
                catalog,
                layer="platform",
                skill_id=skill_id,
                status="active",
            )
        except SkillNameConflictError as exc:
            if result.revision_id is None:
                await run_heavy_skill_io(remove_storage_platform_package, storage_root, skill_id)
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "skill": _skill_payload(storage_root, result),
        "reset": True,
        "revision_id": result.revision_id,
    }


def _revision_item(rev) -> dict:
    return {
        "revision_id": rev.revision_id,
        "skill_id": rev.skill_id,
        "version": rev.version,
        "package_digest": rev.package_digest,
        "source": rev.source,
        "actor_user_id": rev.actor_user_id,
        "created_at": rev.created_at,
    }


@router.get("/{skill_id}/revisions")
async def list_platform_skill_revisions(
    request: Request,
    skill_id: str,
    admin=Depends(require_admin),
) -> dict:
    """List archived package revisions for one platform skill (newest first)."""
    del admin
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    revisions = getattr(request.app.state.container, "platform_skill_revisions", None)
    if revisions is None:
        raise HTTPException(status_code=503, detail="platform skill revisions unavailable")
    items = await revisions.list_revisions(skill_id)
    catalog = _catalog_repo(request)
    current_row = (
        await catalog.get(catalog_entry_key("platform", skill_id)) if catalog is not None else None
    )
    return {
        "skill_id": skill_id,
        "current_version": (
            current_row.version
            if current_row is not None and current_row.status != "deleted"
            else None
        ),
        "current_digest": (
            current_row.package_digest
            if current_row is not None and current_row.status != "deleted"
            else None
        ),
        "items": [_revision_item(rev) for rev in items],
        "total": len(items),
    }


@router.get("/{skill_id}/revisions/{revision_id}/diff")
async def get_platform_skill_revision_diff(
    request: Request,
    skill_id: str,
    revision_id: str,
    admin=Depends(require_admin),
) -> dict:
    """Compare one archived platform skill revision against the active package."""
    del admin
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    revisions = getattr(request.app.state.container, "platform_skill_revisions", None)
    if revisions is None:
        raise HTTPException(status_code=503, detail="platform skill revisions unavailable")
    found = await revisions.get_revision(skill_id, revision_id)
    if found is None:
        raise HTTPException(status_code=404, detail="revision not found")
    try:
        diff = await run_heavy_skill_io(
            compute_platform_revision_diff, _storage_root(request), found
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="revision archive not found") from exc
    except SkillPackageWriteError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "revision": _revision_item(found),
        **diff.to_dict(),
    }


@router.post("/{skill_id}/revisions/{revision_id}/rollback")
async def rollback_platform_skill_to_revision(
    request: Request,
    skill_id: str,
    revision_id: str,
    admin=Depends(require_admin),
) -> dict:
    """Restore an archived platform skill revision (archiving current with source='rollback')."""
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    revisions = getattr(request.app.state.container, "platform_skill_revisions", None)
    if revisions is None:
        raise HTTPException(status_code=503, detail="platform skill revisions unavailable")
    found = await revisions.get_revision(skill_id, revision_id)
    if found is None:
        raise HTTPException(status_code=404, detail="revision not found")
    storage_root = _storage_root(request)
    catalog = _catalog_repo(request)
    try:
        archive_path = await run_skill_io(resolve_revision_archive_path, storage_root, found)
        restored_doc = await run_skill_io(load_revision_skill_document, archive_path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="revision archive not found") from exc
    except SkillPackageWriteError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if catalog is not None:
        conflict = await catalog.find_by_name(
            restored_doc.name or skill_id,
            layer="platform",
            exclude_skill_id=skill_id,
        )
        if conflict is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"平台技能库已存在同名技能「{restored_doc.name or skill_id}」"
                    f"（ID: {conflict.skill_id}），请先重命名或删除冲突项后再回滚"
                ),
            )
    try:
        result = await run_heavy_skill_io(rollback_platform_skill_revision, storage_root, found)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="revision archive not found") from exc
    except SkillPackageWriteError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if (
        result.new_revision_id
        and result.new_revision_version
        and result.new_revision_digest
        and result.new_revision_archive_path
    ):
        await revisions.create_revision(
            revision_id=result.new_revision_id,
            skill_id=skill_id,
            version=result.new_revision_version,
            package_digest=result.new_revision_digest,
            archive_path=result.new_revision_archive_path,
            source="rollback",
            actor_user_id=getattr(admin, "id", None),
        )
        await prune_platform_skill_revisions(storage_root, revisions, skill_id)

    if catalog is not None:
        existing_cat = await catalog.get(catalog_entry_key("platform", skill_id))
        target_status = (
            "disabled"
            if existing_cat is not None and existing_cat.status == "disabled"
            else "active"
        )
        try:
            await sync_disk_skill_to_catalog(
                storage_root,
                catalog,
                layer="platform",
                skill_id=skill_id,
                status=target_status,
            )
        except SkillNameConflictError as exc:
            if result.new_revision_id is None:
                await run_heavy_skill_io(remove_storage_platform_package, storage_root, skill_id)
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "skill": _skill_payload(storage_root, result.skill),
        "rolled_back_from": revision_id,
        "revision_id": result.new_revision_id,
    }


@router.get("/{skill_id}/package")
async def download_platform_skill_package(
    request: Request,
    skill_id: str,
    admin=Depends(require_admin),
) -> Response:
    del admin
    try:
        assert_valid_skill_id(skill_id)
        catalog = _catalog_repo(request)
        if catalog is not None:
            existing = await catalog.get(catalog_entry_key("platform", skill_id))
            if existing is not None and existing.status == "deleted":
                raise HTTPException(status_code=404, detail="skill not found")
        data, filename, _version = await run_heavy_skill_io(
            pack_platform_skill_zip,
            _storage_root(request),
            skill_id,
        )
    except (InvalidSkillIdError, SkillInstallError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SkillPackageNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.delete("/{skill_id}")
async def delete_platform_skill(
    request: Request,
    skill_id: str,
    body: SkillDeleteBody,
    admin=Depends(require_admin),
) -> dict:
    del admin
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if body.confirm_id != skill_id:
        raise HTTPException(status_code=400, detail="确认 id 不一致")
    storage_root = _storage_root(request)
    catalog = _catalog_repo(request)
    existing_cat = (
        await catalog.get(catalog_entry_key("platform", skill_id)) if catalog is not None else None
    )
    has_storage = await run_skill_io(
        lambda: locate_platform_skill_dir(storage_root, skill_id, include_disabled=True) is not None
    )
    if not has_storage and (existing_cat is None or existing_cat.status == "deleted"):
        raise HTTPException(status_code=404, detail="skill not found")
    cr_repo = getattr(request.app.state.container, "skill_change_requests", None)
    if cr_repo is not None:
        pending = await cr_repo.list(status="submitted", skill_id=skill_id)
        if pending:
            raise HTTPException(status_code=409, detail="请先处理该技能的变更请求")
    await run_heavy_skill_io(remove_storage_platform_package, storage_root, skill_id)
    if catalog is not None:
        await catalog.set_status(catalog_entry_key("platform", skill_id), "deleted")
    return {
        "ok": True,
        "skill_id": skill_id,
        "deleted": True,
        "is_system_template": is_system_template(skill_id),
    }


@router.patch("/{skill_id}")
async def set_platform_skill_enabled(
    request: Request,
    skill_id: str,
    body: SkillEnableBody,
    admin=Depends(require_admin),
) -> dict:
    """Enable or disable a platform skill with physical quarantine before DB commit."""
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    catalog = _catalog_repo(request)
    if catalog is None:
        raise HTTPException(status_code=503, detail="skill catalog unavailable")
    existing_cat = await catalog.get(catalog_entry_key("platform", skill_id))
    if existing_cat is not None and existing_cat.status == "deleted":
        raise HTTPException(status_code=409, detail="平台技能已删除")
    # 物理隔离/恢复必须通过独立线程池异步执行并等待完成，确认磁盘状态切换成功后再落库返回。
    storage_root = _storage_root(request)
    try:
        await run_heavy_skill_io(
            set_platform_skill_physical_enabled,
            storage_root,
            skill_id,
            enabled=body.enabled,
        )
    except SkillSyncError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"技能物理隔离迁移失败：{exc}") from exc

    target_status = "active" if body.enabled else "disabled"
    updated_cat = await catalog.set_status(catalog_entry_key("platform", skill_id), target_status)
    if updated_cat is None:
        updated_cat = await sync_disk_skill_to_catalog(
            storage_root,
            catalog,
            layer="platform",
            skill_id=skill_id,
            status=target_status,
        )
    updated_at = (
        updated_cat.updated_at if updated_cat is not None else datetime.now(UTC).isoformat()
    )
    return {
        "setting": {
            "setting_key": platform_setting_key(skill_id),
            "skill_id": skill_id,
            "layer": "platform",
            "enabled": body.enabled,
            "updated_at": updated_at,
            "updated_by": getattr(admin, "id", None),
        }
    }
