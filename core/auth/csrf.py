"""CSRF token helpers."""

from __future__ import annotations

import hashlib
import hmac


def generate_csrf_token(session_id: str, *, secret: str) -> str:
    return hmac.new(secret.encode(), session_id.encode(), hashlib.sha256).hexdigest()


def verify_csrf_token(session_id: str, token: str, *, secret: str) -> bool:
    expected = generate_csrf_token(session_id, secret=secret)
    return hmac.compare_digest(expected, token)
