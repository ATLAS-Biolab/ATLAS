"""Browser credential transport, shared by HTTP and WebSocket authentication."""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import re
import secrets as _secrets
from typing import Any
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection
from starlette.responses import HTMLResponse, Response

COOKIE_NAME = "atlas_auth"
LOCAL_DEV_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$")
OAUTH_FLOW_COOKIE = "atlas_oauth_flow"
_VALID_HOST_RE = re.compile(r"^(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+)(?::\d{1,5})?$")


def _request_scheme(connection: HTTPConnection) -> str:
    return "https" if connection.url.scheme in {"https", "wss"} else "http"


def _forwarded_value(connection: HTTPConnection, name: str) -> str:
    return connection.headers.get(name, "").split(",", 1)[0].strip()


def _external_scheme(connection: HTTPConnection) -> str:
    proto = _forwarded_value(connection, "x-forwarded-proto").lower()
    if proto in {"http", "https"}:
        return proto
    return _request_scheme(connection)


def _host_key(netloc: str) -> str:
    """Ignore default ports so ``https://203.0.113.10`` matches ``Host: 203.0.113.10:443``."""
    parsed = urlsplit(f"//{netloc.strip()}")
    host = (parsed.hostname or "").lower()
    if parsed.port in {None, 80, 443}:
        return host
    return f"{host}:{parsed.port}"


def same_origin(connection: HTTPConnection, *, required: bool = False) -> bool:
    origin = connection.headers.get("origin")
    if not origin:
        return not required
    try:
        parsed = urlsplit(origin)
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            return False
        origin_scheme = parsed.scheme.lower()
        if origin_scheme not in {"http", "https"}:
            return False
        external = _external_scheme(connection)
        # 公网 443 在宿主机 nginx 终结。容器里的连接是 http，浏览器 Origin 仍是 https。
        scheme_ok = origin_scheme == external or (
            origin_scheme == "https"
            and _request_scheme(connection) == "http"
            and external == "http"
        )
        seen_host = _forwarded_value(connection, "x-forwarded-host") or connection.headers.get(
            "host", ""
        )
        return scheme_ok and _host_key(parsed.netloc) == _host_key(seen_host)
    except ValueError:
        return False


def is_allowed_cors_origin(connection: HTTPConnection, allowed_origins: tuple[str, ...]) -> bool:
    """True when ``Origin`` matches the active credentialed CORS policy (never wildcard ``*``)."""
    origin = (connection.headers.get("origin") or "").strip().rstrip("/")
    if not origin:
        return False
    normalized = [
        cleaned for candidate in allowed_origins if (cleaned := candidate.strip().rstrip("/"))
    ]
    if not normalized:
        return bool(LOCAL_DEV_ORIGIN_RE.fullmatch(origin))
    if "*" in normalized:
        return False
    return origin in normalized


def is_trusted_origin(
    connection: HTTPConnection,
    allowed_origins: tuple[str, ...],
    *,
    required: bool = False,
) -> bool:
    """True when ``Origin`` is absent (unless required), same-origin, or allowed credentialed CORS."""
    origin = (connection.headers.get("origin") or "").strip()
    if not origin:
        return not required
    return same_origin(connection, required=required) or is_allowed_cors_origin(
        connection, allowed_origins
    )


def bearer_credential(connection: HTTPConnection) -> str | None:
    """Return an explicit ``Authorization: Bearer <token>`` credential (excluding sentinel ``cookie``)."""
    header = connection.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        value = header.split(" ", 1)[1].strip()
        if value and value != "cookie":
            return value
    return None


def cookie_credential(connection: HTTPConnection) -> str | None:
    """Return the browser ``atlas_auth`` cookie credential when present."""
    value = connection.cookies.get(COOKIE_NAME)
    return value or None


def session_credential(connection: HTTPConnection) -> str | None:
    return bearer_credential(connection) or cookie_credential(connection)


def set_auth_cookie(request: HTTPConnection, response: Response, credential: str) -> None:
    settings = request.app.state.container.settings.auth
    if settings.cookie_secure and len(settings.csrf_secret) < 32:
        raise RuntimeError("Secure authentication requires a configured 32+ character CSRF secret")
    response.set_cookie(
        COOKIE_NAME,
        credential,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
        max_age=settings.session_ttl_hours * 3600,
    )


def _valid_netloc(raw: str) -> str:
    candidate = raw.strip()
    if (
        not candidate
        or "@" in candidate
        or "/" in candidate
        or "?" in candidate
        or "#" in candidate
    ):
        return ""
    if not _VALID_HOST_RE.match(candidate):
        return ""
    return candidate


def _configured_cors_host_keys(connection: HTTPConnection) -> set[str]:
    """Return normalized ``host[:port]`` keys from explicit CORS origins (never ``*``)."""
    app = connection.scope.get("app")
    state = getattr(app, "state", None)
    container = getattr(state, "container", None)
    settings = getattr(container, "settings", None)
    origins = getattr(settings, "cors_allow_origins", ()) or ()
    keys: set[str] = set()
    for raw in origins:
        origin = str(raw or "").strip()
        if not origin or origin == "*":
            continue
        parsed = urlsplit(origin)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            keys.add(_host_key(parsed.netloc))
    return keys


def public_origin(connection: HTTPConnection, *, configured_base_url: str = "") -> str:
    """Resolve exact public ``scheme://host[:port]`` safely across reverse proxies.

    Honors ``configured_base_url`` first, then resolves ``X-Forwarded-Proto``
    independently of ``X-Forwarded-Host``. To prevent host-header poisoning,
    ``X-Forwarded-Host`` is only accepted when it matches ``Host`` or an explicit
    origin in ``settings.cors_allow_origins``.
    """
    base = configured_base_url.strip()
    if base:
        parsed = urlsplit(base)
        host = _valid_netloc(parsed.netloc)
        if parsed.scheme in {"http", "https"} and host:
            return f"{parsed.scheme}://{host}"
    scheme = _external_scheme(connection)
    header_host = _valid_netloc(connection.headers.get("host", ""))
    forwarded_host = _valid_netloc(_forwarded_value(connection, "x-forwarded-host"))
    if forwarded_host:
        fwd_key = _host_key(forwarded_host)
        host_matches = bool(header_host) and fwd_key == _host_key(header_host)
        if host_matches or fwd_key in _configured_cors_host_keys(connection):
            return f"{scheme}://{forwarded_host}"
    if header_host:
        return f"{scheme}://{header_host}"
    url_host = _valid_netloc(connection.url.netloc)
    return f"{scheme}://{url_host or 'localhost'}"


def safe_inline_json(value: Any) -> str:
    """Serialize JSON safely for embedding inside an HTML ``<script>`` tag."""
    return (
        json.dumps(value, ensure_ascii=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _oauth_flow_mac(request: HTTPConnection, *, state: str, user_id: str) -> str:
    secret = str(request.app.state.container.settings.auth.csrf_secret or "atlas-oauth-flow")
    msg = f"oauth-flow:{state}:{user_id}".encode()
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def set_oauth_flow_cookie(
    request: HTTPConnection,
    response: Response,
    *,
    state: str,
    user_id: str,
    max_age: int = 600,
) -> None:
    """Bind an OAuth authorization flow to the initiating user agent (RFC 9700 §4.7)."""
    settings = request.app.state.container.settings.auth
    response.set_cookie(
        OAUTH_FLOW_COOKIE,
        _oauth_flow_mac(request, state=state, user_id=user_id),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/api/resources",
        max_age=max_age,
    )


def verify_oauth_flow_cookie(request: HTTPConnection, *, state: str, user_id: str) -> bool:
    """Verify the HttpOnly SameSite=Lax flow-binding cookie matches ``(state, user_id)``."""
    raw = str(request.cookies.get(OAUTH_FLOW_COOKIE) or "").strip()
    if not raw or not state or not user_id:
        return False
    expected = _oauth_flow_mac(request, state=state, user_id=user_id)
    return hmac.compare_digest(raw, expected)


def clear_oauth_flow_cookie(request: HTTPConnection, response: Response) -> None:
    settings = request.app.state.container.settings.auth
    response.delete_cookie(
        OAUTH_FLOW_COOKIE,
        path="/api/resources",
        secure=settings.cookie_secure,
        httponly=True,
        samesite="lax",
    )


def oauth_callback_response(
    *,
    lang: str,
    text: str,
    payload: dict[str, Any],
    target_origin: str = "",
    close_window: bool,
    detail_error: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    """Build a hardened OAuth callback HTMLResponse with escaped inline JSON and CSP nonce."""
    nonce = _secrets.token_urlsafe(16)
    detail = f"<p>{html.escape(detail_error)}</p>" if detail_error else ""
    close_js = "window.close();" if close_window else ""
    origin_expr = safe_inline_json(target_origin) if target_origin else "window.location.origin"
    body = (
        f'<!doctype html><html lang="{html.escape(lang, quote=True)}">'
        f"<body><p>{html.escape(text)}</p>{detail}"
        f'<script nonce="{nonce}">if(window.opener){{window.opener.postMessage('
        f"{safe_inline_json(payload)},{origin_expr});}}"
        f"{close_js}</script></body></html>"
    )
    csp = f"default-src 'none'; script-src 'nonce-{nonce}'; base-uri 'none'; frame-ancestors 'none'"
    return HTMLResponse(
        body,
        status_code=status_code,
        headers={
            "Content-Security-Policy": csp,
            "Cache-Control": "no-store",
        },
    )
