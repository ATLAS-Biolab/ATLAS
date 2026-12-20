"""BFF 层 API 文案表（类别 C）。

只服务「REST 响应里必须带自然语言」的少量场景（分组标签、无标题占位、
文件类型描述）。UI 自有文案一律走前端字典；此处按请求的 `Accept-Language`
选择，未知 locale 回落 `zh-CN`。
"""

from __future__ import annotations

from core.resources.kind_forms_i18n import DEFAULT_LOCALE, normalize_locale
from fastapi import Request

_TEXTS: dict[str, dict[str, str]] = {
    "zh-CN": {
        "scope.personal": "个人区",
        "session.untitled": "未命名会话",
        "session.dailyChat": "日常对话",
        "artifacts.assistantGroup": "助手",
        "artifacts.projectDefault": "项目产物",
        "fs.directory": "目录",
        "fs.file": "文件",
        "share.inviteTitle": "项目邀请",
        "share.inviteBody": (
            "{inviter}邀请你加入{project}项目，加入后可以阅读该项目的全部会话并评论。"
        ),
    },
    "en-US": {
        "scope.personal": "Personal",
        "session.untitled": "Untitled session",
        "session.dailyChat": "Daily chat",
        "artifacts.assistantGroup": "Assistant",
        "artifacts.projectDefault": "Project artifacts",
        "fs.directory": "Directory",
        "fs.file": "File",
        "share.inviteTitle": "Project invite",
        "share.inviteBody": (
            "{inviter} invited you to join {project} project. "
            "After joining, you can read every session in this project and comment."
        ),
    },
}


def request_locale(request: Request) -> str:
    """请求 locale：`Accept-Language` 归一，未知回落默认。"""
    return normalize_locale(request.headers.get("accept-language"))


def api_text(key: str, locale: str | None = None) -> str:
    """按 locale 取 API 文案；缺 key 时返回 key 本身以便定位遗漏。"""
    table = _TEXTS.get(
        normalize_locale(locale) if locale else DEFAULT_LOCALE, _TEXTS[DEFAULT_LOCALE]
    )
    return table.get(key, _TEXTS[DEFAULT_LOCALE].get(key, key))
