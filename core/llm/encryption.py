"""Symmetric encryption for stored user credentials (BYOK, plugins, MCP, OAuth, SSH)."""

from __future__ import annotations

import base64
import hashlib
import os


class EncryptionError(Exception):
    pass


DEV_FALLBACK_KEY = "atlas-dev-key"


def _resolve_secret(secret: str | None) -> str:
    effective = (secret or "").strip() or (os.getenv("ATLAS_ENCRYPTION_KEY") or "").strip()
    return effective or DEV_FALLBACK_KEY


def is_dev_encryption_key(*, secret: str | None = None) -> bool:
    """True when encryption would fall back to the built-in development key."""
    return _resolve_secret(secret) == DEV_FALLBACK_KEY


def assert_strong_encryption_key(
    *,
    secret: str | None = None,
    allow_dev_key: bool = False,
) -> None:
    """Fail closed before storing high-privilege credentials (e.g. SSH keys/passwords)."""
    if allow_dev_key:
        return
    effective = _resolve_secret(secret)
    if effective == DEV_FALLBACK_KEY or len(effective) < 16:
        raise EncryptionError(
            "ATLAS_ENCRYPTION_KEY (>= 16 chars) is required before storing remote SSH credentials"
        )


def _derive_key(secret: str) -> bytes:
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_secret(plaintext: str, *, secret: str | None = None) -> str:
    key = _derive_key(_resolve_secret(secret))
    from cryptography.fernet import Fernet

    token = Fernet(key).encrypt(plaintext.encode("utf-8"))
    return token.decode("utf-8")


def decrypt_secret(ciphertext: str, *, secret: str | None = None) -> str:
    key = _derive_key(_resolve_secret(secret))
    from cryptography.fernet import Fernet

    try:
        return Fernet(key).decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except Exception as exc:  # noqa: BLE001
        raise EncryptionError("failed to decrypt credential") from exc
