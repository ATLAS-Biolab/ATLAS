"""Pure ASGI HTTP middleware stack.

Avoids Starlette's ``BaseHTTPMiddleware`` so long-lived SSE streams and file
downloads do not incur per-layer anyio task groups, memory streams, or cancel
scope boundary overhead.
"""

from __future__ import annotations

import asyncio
import uuid
from time import monotonic
from typing import Any

from core.auth.csrf import verify_csrf_token
from core.auth.file_access import FileAccessError, verify_file_access_token
from core.monitoring.context import clear_trace_id, get_trace_id, set_trace_id
from core.monitoring.metrics import record_http_request
from core.session.ids import AuthSessionId, as_auth_session_id
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from apps.web_api.auth_cookie import (
    bearer_credential,
    cookie_credential,
    is_allowed_cors_origin,
    is_trusted_origin,
    session_credential,
)
from apps.web_api.auth_deps import resolve_request_auth

_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_CSRF_EXEMPT_PREFIXES = (
    "/health",
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/forgot-password",
    "/api/auth/bootstrap",
    "/internal/",
)


def _scope_container(scope: Scope) -> Any | None:
    app = scope.get("app")
    state = getattr(app, "state", None)
    return getattr(state, "container", None)


class CSRFMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method", "GET") not in _UNSAFE_METHODS:
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        path = request.url.path
        container = _scope_container(scope)
        allowed_origins = container.settings.cors_allow_origins if container is not None else ()
        if path.startswith("/api/"):
            origin_ok = is_trusted_origin(request, allowed_origins, required=False)
            cross_site = request.headers.get(
                "sec-fetch-site"
            ) == "cross-site" and not is_allowed_cors_origin(request, allowed_origins)
            if not origin_ok or cross_site:
                response = JSONResponse(
                    {"detail": "cross-origin request rejected"}, status_code=403
                )
                await response(scope, receive, send)
                return

        # Explicit Authorization: Bearer credentials are not ambient browser credentials
        # and are immune to cross-site cookie CSRF; enforce CSRF strictly on cookies.
        if bearer_credential(request):
            await self.app(scope, receive, send)
            return
        if any(path.startswith(prefix) for prefix in _CSRF_EXEMPT_PREFIXES):
            await self.app(scope, receive, send)
            return
        token = cookie_credential(request)
        if not token:
            await self.app(scope, receive, send)
            return
        if path.startswith("/api/auth/email-code/") and container is not None:
            user, _ = await resolve_request_auth(request, container.auth, AuthSessionId(token))
            if user is None:
                await self.app(scope, receive, send)
                return
        csrf_header = request.headers.get("x-csrf-token", "")
        if not csrf_header:
            response = JSONResponse({"detail": "missing csrf token"}, status_code=403)
            await response(scope, receive, send)
            return
        try:
            session_id = str(as_auth_session_id(token))
        except TypeError:
            response = JSONResponse({"detail": "invalid session"}, status_code=401)
            await response(scope, receive, send)
            return
        secret = "atlas-dev-csrf-secret"
        if container is not None:
            secret = container.settings.auth.csrf_secret
        if not verify_csrf_token(session_id, csrf_header, secret=secret):
            response = JSONResponse({"detail": "invalid csrf token"}, status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class TraceIdMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        trace_id = Headers(scope=scope).get("x-trace-id") or uuid.uuid4().hex
        scope.setdefault("state", {})["trace_id"] = trace_id
        prev_trace_id = get_trace_id()
        set_trace_id(trace_id)

        async def send_with_trace(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                MutableHeaders(scope=message)["x-trace-id"] = trace_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace)
        finally:
            if prev_trace_id is not None:
                set_trace_id(prev_trace_id)
            else:
                clear_trace_id()


class MetricsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        container = _scope_container(scope)
        enabled = container is not None and container.settings.monitoring.metrics_enabled
        if not enabled:
            await self.app(scope, receive, send)
            return

        started = monotonic()
        method = str(scope.get("method", "GET"))
        status_code: int | None = None
        recorded = False

        def _emit(code: int) -> None:
            nonlocal recorded
            if recorded:
                return
            recorded = True
            route = scope.get("route")
            route_path = getattr(route, "path", None)
            label_path = (
                route_path if isinstance(route_path, str) and route_path else "__unmatched__"
            )
            record_http_request(
                method=method,
                path=label_path,
                status=code,
                duration=monotonic() - started,
                is_template=True,
            )

        async def send_with_metrics(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                message.setdefault("headers", [])
                content_type = Headers(scope=message).get("content-type", "").lower()
                # Record SSE streams at handshake (TTFB) rather than stream close so
                # multi-hour connections never distort HTTP latency histograms.
                if content_type.startswith("text/event-stream"):
                    _emit(status_code)
            await send(message)

        try:
            await self.app(scope, receive, send_with_metrics)
        except asyncio.CancelledError:
            if status_code is not None:
                _emit(status_code)
            raise
        except Exception:
            _emit(status_code if status_code is not None else 500)
            raise
        else:
            if status_code is not None:
                _emit(status_code)


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        no_store_auth = path.startswith("/api/auth/") and not path.startswith("/api/auth/avatars/")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "same-origin")
                if no_store_auth:
                    headers["Cache-Control"] = "no-store"
                    headers["Pragma"] = "no-cache"
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RateLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        if (
            path.startswith("/health")
            or path.startswith("/api/health")
            or path.startswith("/internal/")
        ):
            await self.app(scope, receive, send)
            return

        container = _scope_container(scope)
        if container is None:
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        # Prefer verified auth session bucket; never trust unverified query params as bucket keys.
        key = request.client.host if request.client else "unknown"
        token = session_credential(request)
        if token:
            user, _ = await resolve_request_auth(request, container.auth, AuthSessionId(token))
            if user is not None:
                key = f"user:{user.id}"
        elif path in {"/api/filesystem/raw", "/api/filesystem/zip"}:
            access_token = request.query_params.get("access_token")
            file_path = request.query_params.get("path")
            if access_token and file_path:
                try:
                    claims = verify_file_access_token(
                        access_token,
                        secret=container.settings.auth.csrf_secret,
                        path=file_path,
                        project_id=request.query_params.get("project_id"),
                        session_id=request.query_params.get("session_id"),
                    )
                except FileAccessError:
                    pass
                else:
                    key = f"fileauth:{claims.auth_session_id}"
        if not await container.rate_limiter.allow(key):
            response = Response("Too Many Requests", status_code=429)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
