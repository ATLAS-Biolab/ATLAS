"""Authentication routes."""

from __future__ import annotations

from typing import Literal

from core.auth.csrf import generate_csrf_token
from core.auth.service import AuthError, AuthService
from core.auth.tool_allowlist import SCOPE_GLOBAL
from core.auth.validation import validate_password_confirm
from core.session.ids import AuthSessionId
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from apps.web_api.auth_cookie import COOKIE_NAME, set_auth_cookie
from apps.web_api.auth_deps import parse_bearer_session_id, push_auth_revoked, require_user
from apps.web_api.auth_dto import public_user
from apps.web_api.ws.permission_allowlist import BffToolAllowlist

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # 格式/强度校验走 AuthService（中文错误）；此处只保证字段存在
    username: str | None = Field(default=None, min_length=1)
    email: str | None = Field(default=None, min_length=1)
    password: str = ""
    password_confirm: str = ""
    nickname: str | None = Field(default=None, min_length=1)
    organization: str | None = Field(default=None, max_length=200)
    signup_ticket: str | None = None
    invite_code: str | None = None


class LoginRequest(BaseModel):
    username: str | None = Field(default=None, max_length=254)
    identifier: str | None = Field(default=None, max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_identifier(self):
        if bool(self.username) == bool(self.identifier):
            raise ValueError("provide exactly one of identifier or username")
        return self


class ProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nickname: str = Field(default="", min_length=1, max_length=32)
    organization: str | None = Field(default=None, max_length=200)


class AuthResponse(BaseModel):
    auth_session_id: str
    user: dict
    csrf_token: str
    storage_paths: dict[str, str]


class ToolPermissionLevelRequest(BaseModel):
    level: Literal["auto", "confirm"]


class LogoutAllRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    include_current: bool = False


def get_auth(request: Request) -> AuthService:
    return request.app.state.container.auth


def get_permission_allowlist(request: Request) -> BffToolAllowlist:
    return request.app.state.container.permission_allowlist


def get_bearer_user(request: Request) -> AuthSessionId:
    return parse_bearer_session_id(request)


def _csrf_token(request: Request, session_id: str) -> str:
    secret = request.app.state.container.settings.auth.csrf_secret
    return generate_csrf_token(session_id, secret=secret)


def _public_user(user) -> dict:
    return public_user(user)


@router.post("/register")
async def register(body: RegisterRequest, request: Request, response: Response) -> dict:
    try:
        validate_password_confirm(body.password, body.password_confirm)
        account = await request.app.state.container.enrollment.register(
            signup_ticket=body.signup_ticket,
            nickname=body.nickname,
            organization=body.organization,
            password=body.password,
            username=body.username,
            email=body.email,
            invite_code=body.invite_code,
        )
        if body.signup_ticket:
            return (await complete_login(request, response, account)).model_dump()
        return {"user": _public_user(account)}
    except AuthError as exc:
        status = 403 if exc.code in {"registration_disabled", "invalid_invitation"} else 400
        raise HTTPException(status_code=status, detail=exc.to_detail()) from exc


async def complete_login(request: Request, response: Response, account) -> AuthResponse:
    session_id, user, revoked = await request.app.state.container.auth.issue_session(account)
    return await login_response(request, response, session_id, user, revoked)


async def login_response(
    request: Request, response: Response, session_id, user, revoked
) -> AuthResponse:
    sid = str(session_id)
    if revoked:
        await push_auth_revoked(request, revoked, "logged_in_elsewhere")
    browser = request.headers.get("x-atlas-web") == "1"
    if browser:
        set_auth_cookie(request, response, sid)
    await request.app.state.container.security_events.record(
        "login.succeeded",
        actor_id=user.id,
        target_id=user.id,
        reason="",
    )
    return AuthResponse(
        auth_session_id="cookie" if browser else sid,
        user=_public_user(user),
        csrf_token=_csrf_token(request, sid),
        storage_paths={},
    )


@router.post("/login")
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    auth: AuthService = Depends(get_auth),
) -> AuthResponse:
    c = request.app.state.container
    limit = c.settings.auth.password_attempts_per_hour
    identifier = (body.identifier or body.username or "").strip()
    try:
        await c.enrollment.throttle(f"password:{identifier.lower()}", limit=limit, window=3600)
        await c.enrollment.throttle(
            f"password-ip:{request.client.host if request.client else 'unknown'}",
            limit=limit * 10,
            window=3600,
        )
    except AuthError as exc:
        raise HTTPException(status_code=429, detail=exc.to_detail()) from exc
    try:
        user = await auth.authenticate_password(
            username=body.identifier or body.username or "", password=body.password
        )
        return await complete_login(request, response, user)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=exc.to_detail()) from exc


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    auth: AuthService = Depends(get_auth),
    session_id: AuthSessionId = Depends(get_bearer_user),
) -> dict[str, str]:
    response.delete_cookie(COOKIE_NAME, path="/")
    await auth.logout(session_id)
    await push_auth_revoked(request, [str(session_id)], "session_revoked")
    return {"status": "ok"}


@router.post("/logout-all")
async def logout_all(
    request: Request,
    response: Response,
    body: LogoutAllRequest | None = None,
    auth: AuthService = Depends(get_auth),
    auth_ctx=Depends(require_user),
) -> dict[str, object]:
    session_id, user = auth_ctx
    include_current = bool(body.include_current) if body is not None else False
    if include_current:
        revoked = await auth.logout_all_sessions(user.id)
        response.delete_cookie(COOKIE_NAME, path="/")
        event = "sessions.revoked_all"
    else:
        revoked = await auth.logout_other_sessions(user.id, session_id)
        event = "sessions.revoked_others"
    if revoked:
        await push_auth_revoked(request, revoked, "session_revoked")
    await request.app.state.container.security_events.record(
        event,
        actor_id=user.id,
        target_id=user.id,
        reason=f"count={len(revoked)}",
    )
    return {
        "status": "ok",
        "revoked_count": len(revoked),
        "signed_out": include_current,
    }


@router.get("/sessions/summary")
async def sessions_summary(
    auth: AuthService = Depends(get_auth),
    auth_ctx=Depends(require_user),
) -> dict[str, object]:
    _, user = auth_ctx
    return {
        "active_sessions": await auth.count_active_sessions(user.id),
        "single_session": True,
    }


@router.get("/me")
async def me(
    request: Request,
    auth_ctx=Depends(require_user),
) -> dict:
    session_id, user = auth_ctx
    return {
        "user": _public_user(user),
        "csrf_token": _csrf_token(request, str(session_id)),
    }


@router.patch("/profile")
async def update_profile(
    body: ProfileRequest,
    auth: AuthService = Depends(get_auth),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    try:
        updated = await auth.update_profile(user.id, body.model_dump(exclude_unset=True))
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=exc.to_detail()) from exc
    return {"user": _public_user(updated)}


@router.put("/tool-permission-level")
async def update_tool_permission_level(
    body: ToolPermissionLevelRequest,
    auth: AuthService = Depends(get_auth),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    updated, normalized = await auth.set_tool_permission_level(user.id, body.level)
    return {
        "level": normalized,
        "user": _public_user(updated),
    }


@router.get("/auto-approved-tools")
async def list_auto_approved_tools(
    allowlist: BffToolAllowlist = Depends(get_permission_allowlist),
    auth_ctx=Depends(require_user),
) -> dict:
    _, user = auth_ctx
    tools = await allowlist.list_allowed(scope=SCOPE_GLOBAL, user_id=user.id, session_id=None)
    return {"tools": tools}


@router.delete("/auto-approved-tools")
async def revoke_auto_approved_tool(
    allowlist: BffToolAllowlist = Depends(get_permission_allowlist),
    auth_ctx=Depends(require_user),
    tool_name: str | None = None,
) -> dict:
    _, user = auth_ctx
    if tool_name:
        await allowlist.revoke(
            scope=SCOPE_GLOBAL, user_id=user.id, session_id=None, tool_name=tool_name
        )
    else:
        for name in await allowlist.list_allowed(
            scope=SCOPE_GLOBAL, user_id=user.id, session_id=None
        ):
            await allowlist.revoke(
                scope=SCOPE_GLOBAL, user_id=user.id, session_id=None, tool_name=name
            )
    tools = await allowlist.list_allowed(scope=SCOPE_GLOBAL, user_id=user.id, session_id=None)
    return {"tools": tools}
