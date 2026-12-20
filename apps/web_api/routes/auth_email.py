"""Email challenge HTTP adapter; registration policy lives in core."""

from __future__ import annotations

from typing import Literal

from core.auth.errors import AuthError
from core.auth.models import User
from core.session.ids import AuthSessionId
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from apps.web_api.auth_cookie import session_credential
from apps.web_api.auth_deps import require_admin, require_user
from apps.web_api.routes.auth import complete_login

router = APIRouter(prefix="/api/auth", tags=["auth-email"])


class CodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    purpose: Literal["signup", "login", "verify_email"]
    invite_code: str | None = Field(default=None, max_length=128)


class CodeVerify(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge_id: str = Field(min_length=1, max_length=128)
    code: str = Field(pattern=r"^\d{6}$")


class InviteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=100)
    max_uses: int = Field(default=1, ge=1, le=10000)
    ttl_days: int = Field(default=7, ge=1, le=90)


def _error(exc: AuthError) -> HTTPException:
    status = {
        "too_many_requests": 429,
        "email_send_failed": 502,
        "email_unavailable": 503,
        "registration_disabled": 403,
        "invalid_invitation": 403,
    }.get(exc.code, 400)
    return HTTPException(status_code=status, detail=exc.to_detail())


async def _optional_user(request: Request) -> tuple[str | None, User | None]:
    sid = session_credential(request)
    if sid is None:
        return None, None
    return sid, await request.app.state.container.auth.resolve_user(AuthSessionId(sid))


@router.post("/email-code/request")
async def request_code(body: CodeRequest, request: Request) -> dict:
    sid, user = await _optional_user(request)
    if body.purpose == "verify_email" and user is None:
        raise HTTPException(status_code=401, detail="authentication required")
    try:
        return await request.app.state.container.enrollment.request_code(
            email=body.email,
            purpose=body.purpose,
            ip=request.client.host if request.client else "unknown",
            invite_code=body.invite_code,
            user=user,
            session_id=sid,
        )
    except AuthError as exc:
        raise _error(exc) from exc


@router.post("/email-code/verify")
async def verify_code(body: CodeVerify, request: Request, response: Response) -> dict:
    sid, user = await _optional_user(request)
    try:
        purpose, result = await request.app.state.container.enrollment.verify_code(
            body.challenge_id,
            body.code,
            ip=request.client.host if request.client else "unknown",
            user=user,
            session_id=sid,
        )
        if purpose == "signup":
            return {"signup_ticket": result}
        if purpose == "login":
            return (await complete_login(request, response, result)).model_dump()
        return {"status": "ok"}
    except AuthError as exc:
        raise _error(exc) from exc


@router.get("/security-events")
async def my_security_events(request: Request, auth_ctx=Depends(require_user)) -> dict:
    return {
        "items": await request.app.state.container.security_events.list_for_user(auth_ctx[1].id)
    }


@router.post("/admin/registration-invites")
async def create_invite(body: InviteCreate, request: Request, admin=Depends(require_admin)) -> dict:
    try:
        return await request.app.state.container.registration_admission.create(
            actor_id=admin.id, **body.model_dump()
        )
    except AuthError as exc:
        raise _error(exc) from exc


@router.get("/admin/registration-invites")
async def list_invites(request: Request, _admin=Depends(require_admin)) -> dict:
    return {"items": await request.app.state.container.registration_admission.list()}


@router.delete("/admin/registration-invites/{invite_id}")
async def revoke_invite(invite_id: str, request: Request, admin=Depends(require_admin)) -> dict:
    await request.app.state.container.registration_admission.revoke(invite_id, actor_id=admin.id)
    return {"status": "ok"}


@router.get("/admin/registration-invites/{invite_id}/redemptions")
async def invite_redemptions(
    invite_id: str, request: Request, _admin=Depends(require_admin)
) -> dict:
    return {
        "items": await request.app.state.container.registration_admission.redemptions(invite_id)
    }
