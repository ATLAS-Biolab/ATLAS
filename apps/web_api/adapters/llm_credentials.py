"""Environment-based LLM credentials for composition root."""

from __future__ import annotations

import os

from core.llm.catalog import ModelCatalog
from core.llm.credentials import PLATFORM_SCOPE, CredentialStore, ProviderCredentials


class EnvCredentialStore(CredentialStore):
    def __init__(self, catalog: ModelCatalog) -> None:
        self._catalog = catalog

    def set_catalog(self, catalog: ModelCatalog) -> None:
        self._catalog = catalog

    def get_provider_credentials(self, provider_id: str) -> ProviderCredentials | None:
        env_prefix = f"ATLAS_LLM_{provider_id.upper().replace('-', '_')}"
        api_key = os.getenv(f"{env_prefix}_API_KEY")
        provider = self._catalog.get_provider(provider_id)
        if provider and provider.google_cloud:
            project = os.getenv(f"{env_prefix}_PROJECT_ID") or os.getenv(
                "ATLAS_LLM_GOOGLE_CLOUD_PROJECT_ID"
            )
            endpoint = provider.personal_endpoint(project)
            token = api_key or os.getenv("ATLAS_LLM_GOOGLE_CLOUD_ACCESS_TOKEN")
            return ProviderCredentials(token, endpoint) if token and endpoint else None
        if not api_key and provider_id == "openai":
            api_key = os.getenv("ATLAS_LLM_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY")
        if not api_key and provider_id == "deepseek":
            api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key and provider_id == "google-ai-studio":
            api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            return None
        base_url = os.getenv(f"{env_prefix}_BASE_URL")
        if base_url is None and provider is not None:
            base_url = provider.base_url
        return ProviderCredentials(api_key=api_key, base_url=base_url)

    def credentialed_provider_ids(self) -> frozenset[str]:
        ids: set[str] = set()
        for provider in self._catalog.list_providers():
            if self.get_provider_credentials(provider.id) is not None:
                ids.add(provider.id)
        return frozenset(ids)

    def credential_scope(self, provider_id: str) -> str:
        """环境变量凭证全部属于平台，没有用户自带 key。"""
        del provider_id
        return PLATFORM_SCOPE
