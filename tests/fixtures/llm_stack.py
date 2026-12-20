"""失败降级测试用的最小 LLM 栈（catalog / router / pool 替身）。

刻意做成多个 provider + 目录顺序组合，覆盖"同 provider 优先"、
"目录声明顺序"以及"跨 provider 兜底"排序规则。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from core.config.models import LlmCircuitConfig, LlmFallbackConfig
from core.llm.catalog import LlmModel, LlmProvider, LlmProviderKind, ModelCatalog
from core.llm.circuit import ModelCircuitBreaker
from core.llm.credentials import PLATFORM_SCOPE
from core.llm.router import ModelRouter


def build_catalog() -> ModelCatalog:
    providers = {
        "deepseek": LlmProvider(
            id="deepseek", display_name="DeepSeek", kind=LlmProviderKind.OPENAI_COMPAT
        ),
        "kimi": LlmProvider(id="kimi", display_name="Kimi", kind=LlmProviderKind.OPENAI_COMPAT),
        "anthropic": LlmProvider(
            id="anthropic", display_name="Anthropic", kind=LlmProviderKind.ANTHROPIC
        ),
    }
    models = {
        m.id: m
        for m in (
            _model("deepseek-v4-flash", "deepseek"),
            _model("deepseek-v4-pro", "deepseek"),
            _model("kimi-k2", "kimi"),
            _model("claude-sonnet", "anthropic", mode="anthropic"),
            _model("deepseek-tiny", "deepseek", context_window=8_000),
            _model("deepseek-off", "deepseek", enabled=False),
        )
    }
    return ModelCatalog(providers=providers, models=models)


def _model(
    model_id: str,
    provider_id: str,
    *,
    mode: str = "openai",
    context_window: int = 256_000,
    enabled: bool = True,
) -> LlmModel:
    return LlmModel(
        id=model_id,
        provider_id=provider_id,
        display_name=model_id,
        context_window=context_window,
        max_output_tokens=8_192,
        tool_calling_mode=mode,  # type: ignore[arg-type]
        enabled=enabled,
    )


def build_router(
    *,
    catalog: ModelCatalog | None = None,
    circuit: ModelCircuitBreaker | None = None,
    fallback_config: LlmFallbackConfig | None = None,
    scopes: dict[str, str] | None = None,
) -> ModelRouter:
    """``scopes`` 给出 provider → 凭证作用域；未列出的 provider 算平台 key。"""
    cat = catalog or build_catalog()
    lookup = dict(scopes or {})
    return ModelRouter(
        cat,
        default_model="deepseek-v4-flash",
        circuit=circuit or ModelCircuitBreaker(LlmCircuitConfig()),
        fallback_config=fallback_config,
        scope_of=lambda provider_id: lookup.get(provider_id, PLATFORM_SCOPE),
    )


class FakePool:
    """按 provider 返回预置客户端；``scopes`` 用于验证凭证来源一致性。"""

    personal = None

    def __init__(
        self,
        clients: dict[str, Any] | Any,
        *,
        credentialed: frozenset[str] | None = None,
        scopes: dict[str, str] | None = None,
    ) -> None:
        self._clients = clients if isinstance(clients, dict) else None
        self._single = None if isinstance(clients, dict) else clients
        self._credentialed = (
            credentialed
            if credentialed is not None
            else frozenset(self._clients or {"deepseek", "kimi", "anthropic"})
        )
        self._scopes = dict(scopes or {})

    def get(self, provider_id: str) -> Any:
        if self._single is not None:
            return self._single
        return self._clients[provider_id]

    def for_model(self, resolved) -> Any:
        return self.get(resolved.provider_id)

    def credentialed_providers(self) -> frozenset[str]:
        return self._credentialed

    def credential_scope(self, provider_id: str) -> str:
        return self._scopes.get(provider_id, PLATFORM_SCOPE)


class ScriptedStreamClient:
    """按顺序消费 ``script``：异常则抛出，字符串则作为一段完整回答流出。"""

    def __init__(self, script: list[Any]) -> None:
        self._script = list(script)
        self.calls = 0

    async def stream(self, **_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        self.calls += 1
        step = self._script.pop(0) if self._script else "ok"
        if isinstance(step, BaseException):
            raise step
        yield {"delta_content": str(step)}
        yield {"delta_content": "", "finish_reason": "stop"}

    async def complete(self, **_kwargs: Any) -> dict[str, Any]:  # pragma: no cover
        raise NotImplementedError


class AlwaysFailClient:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc
        self.calls = 0

    async def stream(self, **_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        self.calls += 1
        raise self._exc
        yield {}  # pragma: no cover  — 让函数保持 async generator

    async def complete(self, **_kwargs: Any) -> dict[str, Any]:  # pragma: no cover
        raise NotImplementedError
