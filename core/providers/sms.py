"""SMS / verification provider port protocols."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class SmsProvider(Protocol):
    """Send SMS; default implementation logs only."""

    async def send(self, *, phone: str, message: str) -> None: ...


@runtime_checkable
class VerificationCodeStore(Protocol):
    """Store and verify one-time codes."""

    async def put(self, *, key: str, code: str, ttl_seconds: int) -> None: ...

    async def verify(self, *, key: str, code: str) -> bool: ...
