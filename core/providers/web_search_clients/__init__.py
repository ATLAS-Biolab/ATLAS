"""Built-in web search adapters (DuckDuckGo / Tavily / AnySearch / Doubao)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from core.config.models import SearchConfig
from core.providers.web_search import WebSearchClient, WebSearchResult
from core.providers.web_search_clients.anysearch import AnySearchClient
from core.providers.web_search_clients.doubao import DoubaoSearchClient
from core.providers.web_search_clients.duckduckgo import DuckDuckGoSearchClient
from core.providers.web_search_clients.tavily import TavilySearchClient

SearchProviderName = str  # duckduckgo | tavily | anysearch | doubao


class RoutingWebSearchClient:
    """Resolve provider at call time so admin/env switches apply without restart."""

    def __init__(
        self,
        *,
        get_provider: Callable[[], str],
        clients: dict[str, WebSearchClient],
        fallback: str = "tavily",
        get_provider_async: Callable[[], Awaitable[str]] | None = None,
    ) -> None:
        self._get_provider = get_provider
        self._get_provider_async = get_provider_async
        self._clients = clients
        self._fallback = fallback

    def _normalize(self, raw: object) -> str:
        name = str(raw or self._fallback).strip().lower()
        return name if name in self._clients else self._fallback

    @property
    def provider(self) -> str:
        return self._normalize(self._get_provider())

    async def search(self, query: str, *, max_results: int = 5) -> WebSearchResult:
        if self._get_provider_async is not None:
            active = self._normalize(await self._get_provider_async())
        else:
            active = self.provider
        client = self._clients.get(active) or self._clients[self._fallback]
        return await client.search(query, max_results=max_results)


def build_web_search_client(
    config: SearchConfig,
    *,
    get_provider: Callable[[], str] | None = None,
    get_provider_async: Callable[[], Awaitable[str]] | None = None,
) -> RoutingWebSearchClient:
    clients: dict[str, WebSearchClient] = {
        "duckduckgo": DuckDuckGoSearchClient(),
        "tavily": TavilySearchClient(api_key=config.tavily_api_key),
        "anysearch": AnySearchClient(api_key=config.anysearch_api_key),
        "doubao": DoubaoSearchClient(api_key=config.doubao_api_key),
    }

    def _provider() -> str:
        if get_provider is not None:
            return get_provider()
        return config.provider

    return RoutingWebSearchClient(
        get_provider=_provider,
        clients=clients,
        get_provider_async=get_provider_async,
    )


__all__ = [
    "AnySearchClient",
    "DoubaoSearchClient",
    "DuckDuckGoSearchClient",
    "RoutingWebSearchClient",
    "TavilySearchClient",
    "build_web_search_client",
]
