"""Tool catalog REST."""

from __future__ import annotations

from core.orchestration.tool_catalog import ToolCatalog
from fastapi import APIRouter, Depends, Request

from apps.web_api.routes.sessions import require_user

router = APIRouter(prefix="/api/tools", tags=["tools"])


@router.get("/catalog")
async def tool_catalog(request: Request, auth_ctx=Depends(require_user)) -> dict:
    del auth_ctx
    registry = request.app.state.container.tool_registry
    entries = ToolCatalog(registry).build()
    return {
        "items": [
            {
                "name": entry.name,
                "description": entry.description,
                "parameters": entry.parameters,
            }
            for entry in entries
        ],
        "total": len(entries),
    }
