"""REST endpoints for personal assistant Dream insights and preference."""

from __future__ import annotations

from core.auth.service import AuthService
from core.dream.repository import DreamRepository
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from apps.web_api.auth_deps import require_user
from apps.web_api.auth_dto import public_user

router = APIRouter(prefix="/api/assistant", tags=["assistant-dream"])


class DreamPreferenceRequest(BaseModel):
    enabled: bool


def _get_dream_repo(request: Request) -> DreamRepository:
    repo = getattr(request.app.state.container, "dream_repo", None)
    if repo is None:
        raise HTTPException(status_code=503, detail="dream unavailable")
    return repo


def _get_auth(request: Request) -> AuthService:
    return request.app.state.container.auth


@router.get("/insight")
async def get_pending_insight(
    repo: DreamRepository = Depends(_get_dream_repo),
    auth_ctx=Depends(require_user),
) -> dict:
    """Return the caller's latest pending on-return insight, or null."""
    _, user = auth_ctx
    insight = await repo.get_latest_pending_insight(user.id)
    return {"insight": insight.to_api_dict() if insight is not None else None}


@router.post("/insight/{insight_id}/dismiss")
async def dismiss_insight(
    insight_id: str,
    repo: DreamRepository = Depends(_get_dream_repo),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    resolved = await repo.resolve_insight(user.id, insight_id, action="dismissed")
    if resolved is None:
        raise HTTPException(status_code=404, detail="insight not found")
    return {"ok": True, "insight": resolved.to_api_dict()}


@router.post("/insight/{insight_id}/open")
async def open_insight(
    insight_id: str,
    repo: DreamRepository = Depends(_get_dream_repo),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    resolved = await repo.resolve_insight(user.id, insight_id, action="opened")
    if resolved is None:
        raise HTTPException(status_code=404, detail="insight not found")
    return {"insight": resolved.to_api_dict()}


@router.put("/dream-preference")
async def update_dream_preference(
    body: DreamPreferenceRequest,
    auth: AuthService = Depends(_get_auth),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    updated = await auth.merge_user_preferences(user.id, {"dream_enabled": body.enabled})
    return {"enabled": body.enabled, "user": public_user(updated)}
