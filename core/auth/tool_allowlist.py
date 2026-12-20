"""工具执行「不再提示」允许名单 Port。

用户可在权限气泡勾选「本会话不再提示」或「全局不再提示」，命中后该工具
在对应作用域内自动放行，绕过 ASK。`session` 作用域为 BFF 内存态（随会话/
进程结束失效）；`global` 作用域按用户持久化（user preferences）。

core 仅定义 Port；实现在组合根/BFF 注入（R3）。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

SCOPE_SESSION = "session"
SCOPE_GLOBAL = "global"
_VALID_SCOPES = frozenset({SCOPE_SESSION, SCOPE_GLOBAL})


@runtime_checkable
class ToolAllowlistPort(Protocol):
    async def is_allowed(
        self, *, scope: str, user_id: str, session_id: str | None, tool_name: str
    ) -> bool: ...

    async def allow(
        self, *, scope: str, user_id: str, session_id: str | None, tool_name: str
    ) -> None: ...

    async def revoke(
        self, *, scope: str, user_id: str, session_id: str | None, tool_name: str
    ) -> None: ...

    async def list_allowed(
        self, *, scope: str, user_id: str, session_id: str | None
    ) -> list[str]: ...


def normalize_scope(scope: str) -> str:
    return scope if scope in _VALID_SCOPES else SCOPE_SESSION
