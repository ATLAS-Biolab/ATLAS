"""Internal sandbox job completion callback."""

from __future__ import annotations

import secrets
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/internal/sandbox-jobs", tags=["internal"])


class SandboxJobWorkspacePayload(BaseModel):
    kind: str = Field(default="", max_length=64)
    id: str = Field(default="", max_length=256)
    user_id: str | None = Field(default=None, max_length=128)


class SandboxJobCompletedRequest(BaseModel):
    job_id: str = Field(min_length=1, max_length=128)
    state: Literal["completed", "failed", "timeout", "cancelled"]
    exit_code: int | None = None
    log_path: str = Field(default="", max_length=1024)
    message: str = Field(default="", max_length=4096)
    session_id: str = Field(default="", max_length=128)
    user_id: str = Field(default="", max_length=128)
    output_dir: str = Field(default="", max_length=1024)
    workdir: str = Field(default="", max_length=1024)
    command: str = Field(default="", max_length=4096)
    error: str = Field(default="", max_length=4096)
    started_at: str | None = Field(default=None, max_length=64)
    finished_at: str | None = Field(default=None, max_length=64)
    workspace: SandboxJobWorkspacePayload | None = None


@router.post("/completed")
async def sandbox_job_completed(
    request: Request,
    payload: SandboxJobCompletedRequest,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    token = str(request.app.state.container.settings.container.sandbox_token or "")
    supplied = authorization or ""
    if not token or not secrets.compare_digest(supplied, f"Bearer {token}"):
        raise HTTPException(status_code=401, detail="invalid sandbox token")
    wake = request.app.state.container.job_wake
    body = payload.model_dump(exclude_none=True)
    result = await wake.handle_completed(body, require_known_record=True)
    if result.get("unknown_job"):
        raise HTTPException(status_code=404, detail="job not found")
    return result
