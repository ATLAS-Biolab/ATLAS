"""Bootstrap LLM routing stack for QuerySession."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from core.config.models import LlmCircuitConfig, LlmFallbackConfig
from core.llm.catalog import ModelCatalog
from core.llm.catalog_overrides import prepare_catalog
from core.llm.circuit import ModelCircuitBreaker
from core.llm.credentials import PLATFORM_SCOPE, CredentialStore
from core.llm.router import ModelRouter
from core.paths import project_root
from core.providers.llm import LlmClient
from core.providers.llm_clients.pool import LlmClientPool


class EmptyCredentialStore:
    def get_provider_credentials(self, provider_id: str) -> None:
        del provider_id
        return None

    def credentialed_provider_ids(self) -> frozenset[str]:
        return frozenset()

    def credential_scope(self, provider_id: str) -> str:
        del provider_id
        return PLATFORM_SCOPE


def load_catalog(path: str | None = None) -> ModelCatalog:
    if path is not None:
        return prepare_catalog(path)
    default_path = Path(project_root()) / "config" / "llm.catalog.yaml"
    if not default_path.is_file():
        # 独立 wheel 安装无 monorepo config/ 时回落到空目录，走调用方注入的 fallback LlmClient。
        return ModelCatalog(providers={}, models={})
    return prepare_catalog(str(default_path))


def build_llm_stack(
    *,
    fallback: LlmClient,
    default_model: str = "",
    default_model_provider: Callable[[], str] | None = None,
    catalog: ModelCatalog | None = None,
    credentials: CredentialStore | None = None,
    catalog_path: str | None = None,
    circuit_config: LlmCircuitConfig | None = None,
    fallback_config: LlmFallbackConfig | None = None,
    egress_proxy: str = "",
) -> tuple[LlmClientPool, ModelRouter, ModelCatalog]:
    cat = catalog or load_catalog(catalog_path)
    creds = credentials or EmptyCredentialStore()
    pool = LlmClientPool(
        catalog=cat,
        credentials=creds,
        fallback=fallback,
        egress_proxy=egress_proxy,
    )
    # 熔断状态必须随 router 活到进程级：每次请求新建会永远学不到故障模式。
    router = ModelRouter(
        cat,
        default_model=default_model,
        default_model_provider=default_model_provider,
        circuit=ModelCircuitBreaker(circuit_config or LlmCircuitConfig()),
        fallback_config=fallback_config,
        scope_of=pool.credential_scope,
    )
    return pool, router, cat
