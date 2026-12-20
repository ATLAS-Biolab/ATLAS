"""SMTP email provider — 每次 send 现读平台配置（热更新，不缓存）。

发信条件：``email.smtp`` 与 ``email.from`` 均非空；否则降级写日志并记录到
``self.sent``（与 LogEmailProvider 行为一致），不抛异常。
已配置时 SMTP 层异常原样抛出，由调用方记录 failed。
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
from collections.abc import Mapping
from email.header import Header
from email.message import EmailMessage as MimeMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import Any

from core.config.platform_config import PlatformConfigService
from core.config.platform_keys import EMAIL_INTEGRATION_KEYS, redact_secrets
from core.providers.email import EmailMessage

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_SECONDS = 15
SENDER_DISPLAY_NAME = "ATLAS"
_MAX_FALLBACK_BUFFER = 200


class SmtpEmailProvider:
    def __init__(self, platform_config: PlatformConfigService) -> None:
        self._config = platform_config
        # 降级（未配置）路径落此列表，供测试断言 / 排查
        self.sent: list[EmailMessage] = []

    async def is_configured(self) -> bool:
        """返回 SMTP 必填项（host 与 from）是否均已配置。"""
        cfg = await self._config.get_group_current(EMAIL_INTEGRATION_KEYS)
        host = str(cfg.get("email.smtp") or "").strip()
        sender = str(cfg.get("email.from") or "").strip()
        return bool(host and sender)

    async def send(self, message: EmailMessage) -> None:
        cfg = await self._config.get_group_current(EMAIL_INTEGRATION_KEYS)
        host = str(cfg.get("email.smtp") or "").strip()
        port = int(cfg.get("email.port") if cfg.get("email.port") is not None else 587)
        password = str(cfg.get("email.password") or "")
        sender = str(cfg.get("email.from") or "").strip()
        if not host or not sender:
            self.sent.append(message)
            if len(self.sent) > _MAX_FALLBACK_BUFFER:
                del self.sent[:-_MAX_FALLBACK_BUFFER]
            logger.warning(
                "email not configured (email.smtp/email.from empty); log only: to=%s subject=%s",
                message.to,
                message.subject,
            )
            return
        try:
            await asyncio.to_thread(self._send_sync, host, port, password, sender, message)
        except Exception as exc:
            if password:
                raw_msg = str(exc)
                redacted = redact_secrets(raw_msg, (password,))
                if redacted != redact_secrets(raw_msg, ()):
                    raise RuntimeError(f"{type(exc).__name__}: {redacted}") from None
            raise

    @staticmethod
    def _send_sync(host: str, port: int, password: str, sender: str, message: EmailMessage) -> None:
        mail = MimeMessage()
        # EmailMessage(EmailPolicy) 不接受 Header 实例；str(Header(...)) 保留原文，
        # flatten 时自动做 RFC 2047 编码，中文 Subject 安全
        mail["Subject"] = str(Header(message.subject, "utf-8"))
        mail["To"] = message.to
        mail["From"] = formataddr((str(Header(SENDER_DISPLAY_NAME, "utf-8")), sender))
        # 缺 Date / Message-ID 时，QQ 和 Gmail 会直接丢信。SMTP 没协商 8BITMIME 时，
        # 8bit 中文正文也会在对方服务器被丢掉，所以正文固定用 quoted-printable。
        mail["Date"] = formatdate(localtime=False)
        domain = sender.split("@", 1)[1] if "@" in sender else None
        mail["Message-ID"] = make_msgid(domain=domain)
        mail.set_content(message.body, cte="quoted-printable")
        if message.html:
            mail.add_alternative(message.html, subtype="html", cte="quoted-printable")
            if message.inline_images:
                html_part = mail.get_payload()[-1]
                for image in message.inline_images:
                    html_part.add_related(
                        image.data,
                        maintype="image",
                        subtype=image.subtype,
                        cid=f"<{image.cid}>",
                    )

        client_cls = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
        with client_cls(host, port, timeout=SMTP_TIMEOUT_SECONDS) as client:
            if port != 465:
                client.starttls()
            if password:
                client.login(sender, password)
            client.send_message(mail)

    async def test_connection(
        self, cfg_snapshot: Mapping[str, Any] | None = None
    ) -> tuple[bool, str]:
        """Connect, negotiate TLS, optionally authenticate, and issue NOOP without sending mail."""
        cfg = (
            cfg_snapshot
            if cfg_snapshot is not None
            else await self._config.get_group_current(EMAIL_INTEGRATION_KEYS)
        )
        host = str(cfg.get("email.smtp") or "").strip()
        port = int(cfg.get("email.port") if cfg.get("email.port") is not None else 587)
        password = str(cfg.get("email.password") or "")
        sender = str(cfg.get("email.from") or "").strip()
        if not host or not sender:
            return False, "email_not_configured"
        try:
            await asyncio.to_thread(self._probe_sync, host, port, password, sender)
        except Exception as exc:  # noqa: BLE001 — return sanitized connectivity error
            detail = redact_secrets(
                f"{type(exc).__name__}: {exc}", (password,) if password else (), max_len=240
            )
            return False, detail
        return True, ""

    @staticmethod
    def _probe_sync(host: str, port: int, password: str, sender: str) -> None:
        client_cls = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
        with client_cls(host, port, timeout=SMTP_TIMEOUT_SECONDS) as client:
            if port != 465:
                client.starttls()
            if password:
                client.login(sender, password)
            client.noop()
