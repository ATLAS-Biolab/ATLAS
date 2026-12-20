"""Credential access port for LLM providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class ProviderCredentials:
    api_key: str = field(repr=False)
    base_url: str | None = None
    personal: bool = False


# 平台自有 key 的作用域。所有人共用同一个上游账号，因此配额、限流与故障也是共享的。
PLATFORM_SCOPE = "platform"


@runtime_checkable
class CredentialStore(Protocol):
    def get_provider_credentials(self, provider_id: str) -> ProviderCredentials | None: ...

    def credentialed_provider_ids(self) -> frozenset[str]: ...

    def credential_scope(self, provider_id: str) -> str:
        """该 provider 当前用的是"谁的 key"——凭证隔离的唯一标识。

        平台 key 返回 ``PLATFORM_SCOPE``；用户自带 key（BYOK）返回该用户独有的
        标识。这个值同时决定三件事：

        1. **客户端缓存键**——否则 A 的 key 建出的客户端会被复用给 B（花错人的钱）
        2. **熔断键**——A 自己把配额跑满，不能让 B 和平台跟着熔断
        3. **换模候选**——BYOK 与平台 key 之间绝不互换
        """
        ...
