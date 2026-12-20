"""Log-only email provider — records messages for development/tests."""

from __future__ import annotations

import logging

from core.providers.email import EmailMessage

logger = logging.getLogger(__name__)


class LogEmailProvider:
    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    async def is_configured(self) -> bool:
        return True

    async def send(self, message: EmailMessage) -> None:
        self.sent.append(message)
        logger.info("email.send to=%s subject=%s", message.to, message.subject)
