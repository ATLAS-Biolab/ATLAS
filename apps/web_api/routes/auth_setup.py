"""One-time instance administrator setup."""

from __future__ import annotations

from core.auth.admission import token_digest
from core.auth.errors import AuthError
from core.auth.validation import validate_password_confirm
from fastapi import APIRouter, Request, Response
from pydantic import Field

from apps.web_api.auth_cookie import COOKIE_NAME
from apps.web_api.routes.auth_email import _error
from apps.web_api.routes.auth_security import StrictBody

router = APIRouter(prefix="/api/auth", tags=["auth-setup"])


class OperatorBody(StrictBody):
    operator_token: str = Field(min_length=1, max_length=512, repr=False)


class BootstrapMail(OperatorBody):
    email: str = Field(max_length=254)


class BootstrapBody(BootstrapMail):
    username: str = Field(max_length=11)
    nickname: str = Field(default="", max_length=32)
    password: str = Field(min_length=1, max_length=128, repr=False)
    password_confirm: str = Field(min_length=1, max_length=128, repr=False)
    challenge_id: str = Field(default="", max_length=128)
    code: str = Field(default="", max_length=6, repr=False)


async def _limit(request: Request, token: str) -> None:
    c = request.app.state.container
    limit = c.settings.auth.password_attempts_per_hour
    await c.enrollment.throttle(
        f"access-ip:{request.client.host if request.client else 'unknown'}",
        limit=limit * 10,
        window=3600,
    )
    await c.enrollment.throttle("access-token:" + token_digest(token), limit=limit, window=3600)


async def _failed(request: Request, exc: AuthError):
    await request.app.state.container.security_events.record(
        "account.access_failed", outcome="failure", reason=exc.code
    )
    return _error(exc)


@router.post("/bootstrap/email-code")
async def bootstrap_email(body: BootstrapMail, request: Request) -> dict:
    try:
        await _limit(request, body.operator_token)
        return await request.app.state.container.administrator_bootstrap.request_code(
            body.operator_token, body.email, ip=request.client.host if request.client else "unknown"
        )
    except AuthError as exc:
        raise await _failed(request, exc) from exc


@router.post("/bootstrap")
async def bootstrap(body: BootstrapBody, request: Request, response: Response) -> dict:
    try:
        await _limit(request, body.operator_token)
        validate_password_confirm(body.password, body.password_confirm)
        await request.app.state.container.administrator_bootstrap.complete(
            **body.model_dump(exclude={"password_confirm"})
        )
        response.delete_cookie(COOKIE_NAME, path="/")
        return {"status": "ok"}
    except AuthError as exc:
        raise await _failed(request, exc) from exc
