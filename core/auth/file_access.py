"""Short-lived HMAC tokens for media raw access (Range-friendly <video>/<audio>)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass

from core.auth.credentials import session_storage_key

DEFAULT_TTL_SECONDS = 3600
MAX_TTL_SECONDS = 24 * 3600


@dataclass(frozen=True, slots=True)
class FileAccessClaims:
    auth_session_id: str
    path: str
    project_id: str | None
    session_id: str | None
    exp: int


class FileAccessError(ValueError):
    """Invalid or expired file access token."""


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(raw: str) -> bytes:
    padding = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(raw + padding)


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None


def file_access_query_params(
    *,
    token: str,
    project_id: str | None,
    session_id: str | None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Query params for a signed raw URL.

    Every claim baked into the token must reappear on the URL: ``<img>`` cannot
    send a bearer header, so verify compares these query values to the claims.
    Dropping ``session_id`` when ``project_id`` is also present is how project
    chat thumbnails 401 with ``scope mismatch``.
    """
    params: dict[str, str] = dict(extra or {})
    params["access_token"] = token
    if project_id:
        params["project_id"] = project_id
    if session_id:
        params["session_id"] = session_id
    return params


def mint_file_access_token(
    *,
    auth_session_id: str,
    path: str,
    project_id: str | None,
    session_id: str | None,
    secret: str,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    now: int | None = None,
) -> tuple[str, int]:
    """Return (token, exp_unix)."""
    bounded_ttl = min(max(60, int(ttl_seconds)), MAX_TTL_SECONDS)
    exp = int(now if now is not None else time.time()) + bounded_ttl
    payload = {
        "auth_session_id": session_storage_key(auth_session_id),
        "path": path,
        "project_id": project_id,
        "session_id": session_id,
        "exp": exp,
    }
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"{_b64url_encode(body)}.{sig}", exp


def verify_file_access_token(
    token: str,
    *,
    secret: str,
    path: str,
    project_id: str | None,
    session_id: str | None,
    now: int | None = None,
) -> FileAccessClaims:
    try:
        body_b64, sig = token.split(".", 1)
    except ValueError as exc:
        raise FileAccessError("malformed token") from exc
    try:
        body = _b64url_decode(body_b64)
    except Exception as exc:  # noqa: BLE001 — invalid base64
        raise FileAccessError("malformed token") from exc
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        raise FileAccessError("invalid signature")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FileAccessError("malformed token") from exc
    try:
        claims = FileAccessClaims(
            auth_session_id=str(payload["auth_session_id"]),
            path=str(payload["path"]),
            project_id=_optional_str(payload.get("project_id")),
            session_id=_optional_str(payload.get("session_id")),
            exp=int(payload["exp"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise FileAccessError("malformed token") from exc
    ts = int(now if now is not None else time.time())
    if claims.exp < ts:
        raise FileAccessError("token expired")
    if claims.path != path:
        raise FileAccessError("path mismatch")
    if claims.project_id != _optional_str(project_id):
        raise FileAccessError("scope mismatch")
    if claims.session_id != _optional_str(session_id):
        raise FileAccessError("scope mismatch")
    return claims
