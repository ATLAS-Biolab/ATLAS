"""Image-canvas internal region document persistence.

Stores vendor-neutral ``*.regions.<hash8>.json`` files under
``/workspace/.atlas/image-regions/`` so they stay hidden from the user-facing
file tree, folder usage counts, ZIP exports, snapshots, and shared folders,
while remaining readable by ``generate_image`` and sandbox tools.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.filesystem.sandbox_owner import chown_sandbox, mkdir_sandbox
from core.filesystem.service import FilesystemService
from core.image_gen.regions import RegionFileError, serialize_region_document
from core.projects.repository import ProjectRepository
from core.session.repository import SessionRepository
from core.tools.paths import PathEscapeError, resolve_workspace_path
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from apps.web_api.routes.filesystem import (
    _scope_for_request,
    get_fs,
    get_projects,
    get_sessions,
)
from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/image-canvas", tags=["image-canvas"])


class SaveImageRegionsRequest(BaseModel):
    document: dict[str, Any]
    project_id: str | None = None
    session_id: str | None = None


def _write_region_bytes(target: Path, data: bytes) -> None:
    mkdir_sandbox(target.parent)
    target.write_bytes(data)
    chown_sandbox(target)


@router.post("/regions")
async def save_image_regions(
    body: SaveImageRegionsRequest,
    fs: FilesystemService = Depends(get_fs),
    projects: ProjectRepository = Depends(get_projects),
    sessions: SessionRepository = Depends(get_sessions),
    auth_ctx=Depends(require_user),
) -> dict[str, Any]:
    _, user = auth_ctx
    scope = await _scope_for_request(
        user=user,
        projects=projects,
        sessions=sessions,
        project_id=body.project_id,
        session_id=body.session_id,
        write=True,
    )
    try:
        document, encoded, virtual_path = serialize_region_document(body.document)
    except RegionFileError as exc:
        status = 413 if "256 KB" in str(exc) else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    try:
        # Validate that source does not escape allowed roots; /public, /shared, /data are permitted.
        resolve_workspace_path(fs.storage_root, scope, document.source, user_id=user.id)
        target = resolve_workspace_path(fs.storage_root, scope, virtual_path, user_id=user.id)
    except PathEscapeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await run_in_threadpool(_write_region_bytes, target, encoded)
    return {"path": virtual_path, "size": len(encoded)}
