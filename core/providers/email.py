"""Email provider port — 邮件通知（验证码 / 找回密码）发送契约。

约定：已配置时发送失败抛异常（调用方负责记录 failed）；
未配置（email.smtp / email.from 为空）不抛异常，实现降级为写日志。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class InlineImage:
    """HTML 内嵌图片：正文中以 ``<img src="cid:{cid}">`` 引用。"""

    cid: str
    data: bytes
    subtype: str = "png"  # image/<subtype>


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    body: str  # 纯文本正文（始终必填，作为 HTML 的降级兜底）
    html: str | None = None  # 可选 HTML 正文；实现端须以 multipart/alternative 发送
    inline_images: tuple[InlineImage, ...] = ()  # 可选 CID 内嵌图片，挂在 HTML part 的 related 下


@runtime_checkable
class EmailProvider(Protocol):
    """Send email; implementations live under ``email_clients``."""

    async def is_configured(self) -> bool: ...

    async def send(self, message: EmailMessage) -> None: ...
