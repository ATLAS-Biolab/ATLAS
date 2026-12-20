"""Admin-only management routes for private agent skills under ``{storage}/skills/agents/``.

Private agent skills are runtime-storage-only packages bound exclusively to
Admin-managed platform subagents. They never enter the public skill catalog,
community marketplace, user preferences, or main-agent L1 catalog.
"""

from __future__ import annotations

from typing import Any

from core.skills.agent_skills import (
    install_agent_skill_package,
    list_agent_skill_companions,
    list_agent_skills,
    pack_agent_skill_zip,
    remove_agent_skill_package,
)
from core.skills.ids import InvalidSkillIdError, assert_valid_skill_id
from core.skills.install import (
    MAX_ZIP_BYTES,
    SkillInstallError,
    SkillNameConflictError,
    extract_skill_zip_payload,
)
from core.skills.models import SkillRef
from core.skills.paths import locate_agent_skill_dir
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response

from apps.web_api.auth_deps import require_admin
from apps.web_api.skill_io import (
    UploadTooLargeError,
    read_upload_bounded,
    run_heavy_skill_io,
    run_skill_io,
)

router = APIRouter(prefix="/api/admin/agent-skills", tags=["admin-agent-skills"])


def _storage_root(request: Request) -> str:
    return str(request.app.state.container.filesystem.storage_root)


def _extract_zip(data: bytes) -> tuple[str, list[tuple[str, bytes]]]:
    return extract_skill_zip_payload(data, max_zip_bytes=MAX_ZIP_BYTES)


async def _bound_agents_index(request: Request) -> dict[str, list[dict[str, str]]]:
    """Map ``skill_id -> [{"agent_id", "name"}, ...]`` across active public agents."""
    repo = getattr(request.app.state.container, "agent_repo", None)
    if repo is None:
        return {}
    agents = await repo.list_all_public(include_inactive=False)
    index: dict[str, list[dict[str, str]]] = {}
    for agent in agents:
        raw_ids = (
            agent.skill_binding.ids if agent.skill_binding is not None else tuple(agent.skills)
        )
        seen: set[str] = set()
        for raw in raw_ids:
            sid = SkillRef.parse(str(raw)).resource_id
            if not sid or sid in seen:
                continue
            seen.add(sid)
            index.setdefault(sid, []).append({"agent_id": agent.agent_id, "name": agent.name})
    return index


def _item_payload(
    storage_root: str,
    skill: Any,
    bound_agents: list[dict[str, str]],
) -> dict[str, Any]:
    companions = list_agent_skill_companions(storage_root, skill.skill_id)
    return {
        "skill_id": skill.skill_id,
        "name": skill.name,
        "description": skill.description,
        "version": skill.version,
        "tags": list(skill.tags),
        "layer": "agent",
        "companions": companions,
        "companion_count": len(companions),
        "bound_agents": bound_agents,
    }


async def _handle_agent_skill_upload(
    request: Request,
    file: UploadFile,
    *,
    explicit_skill_id: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Shared zip extraction, install, error mapping, and payload shaping for uploads."""
    storage_root = _storage_root(request)
    filename = (file.filename or "").lower()
    try:
        if not filename.endswith(".zip"):
            raise HTTPException(status_code=400, detail="unsupported file type: use .zip")
        data = await read_upload_bounded(file, MAX_ZIP_BYTES)
        content, companions = await run_heavy_skill_io(_extract_zip, data)
        installed = await run_heavy_skill_io(
            install_agent_skill_package,
            storage_root,
            content,
            companions=companions,
            explicit_skill_id=explicit_skill_id,
            overwrite=overwrite,
        )
    except UploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except SkillNameConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SkillInstallError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await file.close()
    bound_index = await _bound_agents_index(request)
    payload = await run_skill_io(
        _item_payload,
        storage_root,
        installed.skill,
        bound_index.get(installed.skill.skill_id, []),
    )
    return {"skill": payload, "created": installed.created}


@router.get("")
async def list_admin_agent_skills(
    request: Request,
    admin=Depends(require_admin),
) -> dict[str, Any]:
    """List all private agent skills on runtime storage with their bound specialist agents."""
    del admin
    storage_root = _storage_root(request)
    bound_index = await _bound_agents_index(request)

    def _collect() -> list[dict[str, Any]]:
        skills = list_agent_skills(storage_root)
        return [
            _item_payload(storage_root, skill, bound_index.get(skill.skill_id, []))
            for skill in skills
        ]

    items = await run_skill_io(_collect)
    return {"items": items, "total": len(items)}


@router.post("/upload")
async def upload_agent_skill(
    request: Request,
    file: UploadFile = File(...),
    overwrite: bool = Query(False),
    admin=Depends(require_admin),
) -> dict[str, Any]:
    """Upload a private agent skill zip into ``{storage}/skills/agents/``."""
    del admin
    return await _handle_agent_skill_upload(request, file, overwrite=overwrite)


@router.post("/{skill_id}/upload")
async def overwrite_agent_skill(
    request: Request,
    skill_id: str,
    file: UploadFile = File(...),
    admin=Depends(require_admin),
) -> dict[str, Any]:
    """Overwrite an existing private agent skill package in place, keeping ``skill_id`` immutable."""
    del admin
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    storage_root = _storage_root(request)
    exists = await run_skill_io(lambda: locate_agent_skill_dir(storage_root, skill_id) is not None)
    if not exists:
        raise HTTPException(status_code=404, detail="agent skill not found")
    return await _handle_agent_skill_upload(
        request, file, explicit_skill_id=skill_id, overwrite=True
    )


@router.get("/{skill_id}/package")
async def download_agent_skill_package(
    request: Request,
    skill_id: str,
    admin=Depends(require_admin),
) -> Response:
    """Download one private agent skill directory as a portable versioned zip archive."""
    del admin
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    storage_root = _storage_root(request)
    try:
        archive, filename, _version = await run_heavy_skill_io(
            pack_agent_skill_zip, storage_root, skill_id
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="agent skill not found") from exc
    return Response(
        content=archive,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.delete("/{skill_id}")
async def delete_agent_skill(
    request: Request,
    skill_id: str,
    force: bool = Query(False),
    admin=Depends(require_admin),
) -> dict[str, Any]:
    """Delete one private agent skill (refuses with 409 while bound to active agents)."""
    del admin
    try:
        assert_valid_skill_id(skill_id)
    except InvalidSkillIdError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    storage_root = _storage_root(request)
    bound_index = await _bound_agents_index(request)
    bound = bound_index.get(skill_id, [])
    if bound and not force:
        names = ", ".join(item["name"] or item["agent_id"] for item in bound)
        raise HTTPException(
            status_code=409,
            detail=f"该专属技能仍被以下智能体绑定：{names}（请先解绑，或传 force=true 强制删除）",
        )
    removed = await run_heavy_skill_io(remove_agent_skill_package, storage_root, skill_id)
    if not removed:
        raise HTTPException(status_code=404, detail="agent skill not found")
    return {"deleted": True, "skill_id": skill_id}
