"""Password reset (email-code) & public auth config routes."""

from __future__ import annotations

from core.auth.service import AuthError
from core.auth.validation import validate_password_confirm
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from apps.web_api.auth_deps import push_auth_revoked

router = APIRouter(prefix="/api/auth", tags=["auth-password"])


class ForgotPasswordRequest(BaseModel):
    email: str = Field(min_length=1)


class ForgotPasswordConfirmRequest(BaseModel):
    email: str = Field(min_length=1)
    code: str = Field(min_length=1)
    new_password: str = Field(min_length=1)
    password_confirm: str = Field(min_length=1)


@router.post("/forgot-password")
async def forgot_password(
    body: ForgotPasswordRequest,
    request: Request,
) -> dict[str, str]:
    container = request.app.state.container
    client_key = request.client.host if request.client else "unknown"
    if not await container.password_reset_rate_limiter.allow(client_key):
        raise HTTPException(status_code=429, detail="too many requests")
    if not await container.enrollment.email_available():
        return {"status": "ok"}
    try:
        interval = container.settings.notifications.min_send_interval_seconds
        await container.enrollment.throttle(
            f"email:{body.email.strip().lower()}",
            limit=container.settings.auth.email_requests_per_hour,
            window=3600,
        )
        await container.enrollment.claim_send(f"reset:{body.email.strip().lower()}", interval)
        await container.password_reset.request_reset(body.email)
    except AuthError as exc:
        if exc.code == "too_many_requests":
            return {"status": "ok"}
        if exc.code == "email_send_failed":
            await container.security_events.record(
                "password_reset.delivery_failed", outcome="failure"
            )
            return {"status": "ok"}
        # 防枚举：邮箱不存在/重发间隔内都静默 200；只有真实 SMTP 故障（
        # email_send_failed，运维事件）才暴露给调用方。
        status = 502 if exc.code == "email_send_failed" else 400
        raise HTTPException(status_code=status, detail=exc.to_detail()) from exc
    return {"status": "ok"}


@router.post("/forgot-password/confirm")
async def forgot_password_confirm(
    body: ForgotPasswordConfirmRequest,
    request: Request,
) -> dict[str, str]:
    container = request.app.state.container
    try:
        validate_password_confirm(body.new_password, body.password_confirm)
        pw_limit = container.settings.auth.password_attempts_per_hour
        await container.enrollment.throttle(
            f"reset-confirm:{body.email.strip().lower()}",
            limit=pw_limit,
            window=3600,
        )
        await container.enrollment.throttle(
            f"reset-confirm-ip:{request.client.host if request.client else 'unknown'}",
            limit=pw_limit * 10,
            window=3600,
        )
        revoked = await container.password_reset.confirm_reset(
            body.email, body.code, body.new_password
        )
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=exc.to_detail()) from exc
    await push_auth_revoked(request, revoked, "password_changed")
    return {"status": "ok"}


@router.get("/public-config")
async def public_config(request: Request) -> dict:
    container = request.app.state.container
    mode = await container.registration_admission.mode()
    email_available = await container.enrollment.email_available()
    return {
        "registration_mode": mode,
        "email_configured": email_available,
        "login_methods": ["password", "email_code"] if email_available else ["password"],
        "google_enabled": False,
        "bootstrap_available": await container.operator_authority.available("bootstrap"),
    }
