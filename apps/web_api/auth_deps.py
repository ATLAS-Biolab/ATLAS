"""Shared bearer-session resolution for BFF routes."""

from __future__ import annotations

from core.auth.errors import AuthError
from core.auth.models import User, is_admin_role
from core.auth.service import AuthService
from core.session.ids import AuthSessionId, as_auth_session_id
from fastapi import Depends, HTTPException, Request

from apps.web_api.auth_cookie import session_credential
from apps.web_api.stream.events import StreamEventBuilder


def session_unauthorized(reason: str = "invalid_session") -> HTTPException:
    return HTTPException(status_code=401, detail=AuthError(reason).to_detail())


def parse_bearer_session_id(request: Request) -> AuthSessionId:
    token = session_credential(request)
    if not token:
        raise HTTPException(status_code=401, detail="missing bearer token")
    try:
        return as_auth_session_id(token)
    except TypeError as exc:
        raise session_unauthorized("invalid_session") from exc


async def resolve_request_auth(
    request: Request,
    auth: AuthService,
    session_id: AuthSessionId,
) -> tuple[User | None, str | None]:
    """Resolve *session_id* at most once per HTTP request across middleware and route deps."""
    cached = getattr(request.state, "_auth_resolution", None)
    if cached is not None and cached[0] == str(session_id):
        return cached[1], cached[2]
    user, reason = await auth.resolve_user_with_reason(session_id)
    request.state._auth_resolution = (str(session_id), user, reason)
    return user, reason


async def resolve_or_401(auth: AuthService, session_id: AuthSessionId) -> User:
    user, reason = await auth.resolve_user_with_reason(session_id)
    if user is None:
        raise session_unauthorized(reason or "invalid_session")
    return user


async def require_user(request: Request) -> tuple[AuthSessionId, User]:
    service: AuthService = request.app.state.container.auth
    session_id = parse_bearer_session_id(request)
    user, reason = await resolve_request_auth(request, service, session_id)
    if user is None:
        raise session_unauthorized(reason or "invalid_session")
    return session_id, user


async def resolve_optional_user_id(request: Request) -> str | None:
    """Resolve authenticated user_id from cookie/bearer if present, else None (never raises)."""
    token = session_credential(request)
    if not token:
        return None
    try:
        session_id = as_auth_session_id(token)
    except TypeError:
        return None
    user, _reason = await request.app.state.container.auth.resolve_user_with_reason(session_id)
    return user.id if user is not None else None


def require_admin(auth_ctx=Depends(require_user)) -> User:
    _, user = auth_ctx
    if not is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="admin role required")
    return user


def require_admin_session(auth_ctx=Depends(require_user)) -> tuple[AuthSessionId, User]:
    session_id, user = auth_ctx
    if not is_admin_role(user.role):
        raise HTTPException(status_code=403, detail="admin role required")
    return session_id, user


async def push_auth_revoked(request: Request, session_ids: list[str], reason: str) -> None:
    if not session_ids:
        return
    presence = request.app.state.container.auth_presence
    await presence.notify_auth_sessions(
        session_ids,
        StreamEventBuilder().auth_revoked(reason=reason).model_dump(mode="json"),
    )
