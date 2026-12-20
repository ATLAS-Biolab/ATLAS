"""Account security DTOs; all credential rules live in core/auth."""

from __future__ import annotations

from core.auth.errors import AuthError
from core.auth.reauthentication import SecurityPurpose
from core.auth.validation import validate_password_confirm
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from apps.web_api.auth_cookie import COOKIE_NAME
from apps.web_api.auth_deps import push_auth_revoked, require_user
from apps.web_api.routes.auth_email import _error

router = APIRouter(prefix="/api/auth", tags=["auth-security"])


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PurposeBody(StrictBody):
    purpose: SecurityPurpose
    target: str = Field(default="", max_length=355)


class ReauthBody(PurposeBody):
    password: str | None = Field(default=None, max_length=128)
    challenge_id: str | None = Field(default=None, max_length=128)
    code: str | None = Field(default=None, pattern=r"^\d{6}$")


class TokenBody(StrictBody):
    reauth_token: str = Field(min_length=1, max_length=128)


class PasswordBody(TokenBody):
    new_password: str = Field(min_length=1, max_length=128)
    password_confirm: str = Field(min_length=1, max_length=128)


class EmailBody(TokenBody):
    email: str = Field(max_length=254)


class EmailConfirm(EmailBody):
    challenge_id: str = Field(min_length=1, max_length=128)
    code: str = Field(pattern=r"^\d{6}$")


def _ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def _changed(request: Request, response: Response, revoked: list[str], **extra) -> dict:
    response.delete_cookie(COOKIE_NAME, path="/")
    await push_auth_revoked(request, revoked, "password_changed")
    return {"status": "ok", "reauth_required": True, **extra}


@router.get("/security/status")
async def status(request: Request, ctx=Depends(require_user)) -> dict:
    user = ctx[1]
    return {
        "has_password": bool(user.password_hash),
        "email_verified": user.email_verified,
        "email": user.email,
    }


@router.post("/security/reauth-code")
async def reauth_code(body: PurposeBody, request: Request, ctx=Depends(require_user)) -> dict:
    try:
        return await request.app.state.container.account_security.proofs.request_reauth_code(
            ctx[1].id, str(ctx[0]), **body.model_dump(), ip=_ip(request)
        )
    except AuthError as exc:
        raise _error(exc) from exc


@router.post("/security/reauthenticate")
async def reauthenticate(body: ReauthBody, request: Request, ctx=Depends(require_user)) -> dict:
    try:
        return await request.app.state.container.account_security.proofs.reauthenticate(
            ctx[1].id, str(ctx[0]), **body.model_dump(), ip=_ip(request)
        )
    except AuthError as exc:
        raise _error(exc) from exc


@router.post("/security/password")
async def password(
    body: PasswordBody, request: Request, response: Response, ctx=Depends(require_user)
) -> dict:
    try:
        validate_password_confirm(body.new_password, body.password_confirm)
        revoked = await request.app.state.container.account_security.set_password(
            ctx[1].id,
            str(ctx[0]),
            token=body.reauth_token,
            new_password=body.new_password,
            ip=_ip(request),
        )
        return await _changed(request, response, revoked)
    except AuthError as exc:
        raise _error(exc) from exc


@router.post("/security/email-code")
async def email_code(body: EmailBody, request: Request, ctx=Depends(require_user)) -> dict:
    try:
        return await request.app.state.container.account_security.request_email_change(
            ctx[1].id, str(ctx[0]), token=body.reauth_token, email=body.email, ip=_ip(request)
        )
    except AuthError as exc:
        raise _error(exc) from exc


@router.post("/security/email")
async def email(
    body: EmailConfirm, request: Request, response: Response, ctx=Depends(require_user)
) -> dict:
    try:
        revoked = await request.app.state.container.account_security.change_email(
            ctx[1].id,
            str(ctx[0]),
            token=body.reauth_token,
            email=body.email,
            challenge_id=body.challenge_id,
            code=body.code,
            ip=_ip(request),
        )
        return await _changed(request, response, revoked)
    except AuthError as exc:
        raise _error(exc) from exc
