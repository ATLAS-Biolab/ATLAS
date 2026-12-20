"""Password hashing — PBKDF2-HMAC-SHA256."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Protocol, runtime_checkable

from core.config.models import DEFAULT_PBKDF2_ITERATIONS


@runtime_checkable
class PasswordHasher(Protocol):
    def hash(self, password: str) -> str: ...

    def verify(self, password: str, stored: str) -> bool: ...

    def needs_rehash(self, stored: str) -> bool: ...


class Pbkdf2PasswordHasher:
    def __init__(self, *, iterations: int = DEFAULT_PBKDF2_ITERATIONS) -> None:
        self._iterations = iterations

    def hash(self, password: str) -> str:
        salt = secrets.token_hex(16)
        digest = self._derive(password, salt)
        return f"pbkdf2_sha256${self._iterations}${salt}${digest}"

    def verify(self, password: str, stored: str) -> bool:
        try:
            algo, raw_iters, salt, expected = stored.split("$", 3)
        except ValueError:
            return False
        if algo != "pbkdf2_sha256":
            return False
        try:
            actual = self._derive(password, salt, iterations=int(raw_iters))
        except (ValueError, OverflowError):
            return False
        return hmac.compare_digest(actual, expected)

    def needs_rehash(self, stored: str) -> bool:
        try:
            _, raw_iters, _, _ = stored.split("$", 3)
        except ValueError:
            return True
        try:
            return int(raw_iters) < self._iterations
        except ValueError:
            return True

    def _derive(self, password: str, salt: str, *, iterations: int | None = None) -> str:
        rounds = iterations if iterations is not None else self._iterations
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt),
            rounds,
        )
        return digest.hex()
