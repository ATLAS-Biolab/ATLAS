"""Log-only SMS provider — prints verification codes for development."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


class LogSmsProvider:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, *, phone: str, message: str) -> None:
        self.sent.append((phone, message))
        logger.info("sms.send phone=%s message=%s", phone, message)
