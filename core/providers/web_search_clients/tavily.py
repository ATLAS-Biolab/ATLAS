"""Tavily Search API client (https://docs.tavily.com)."""

from __future__ import annotations

from core.providers.web_search import SearchHit, WebSearchResult
from core.providers.web_search_clients._common import (
    parse_json_response,
    raise_for_search_status,
)


class TavilySearchClient:
    """HTTP adapter mirroring the MCP ``tavily_search`` shape (max_results=5)."""

    def __init__(self, *, api_key: str = "") -> None:
        self._api_key = api_key.strip()

    async def search(self, query: str, *, max_results: int = 5) -> WebSearchResult:
        if not self._api_key:
            raise RuntimeError(
                "Tavily API key is not configured. "
                "Set ATLAS_SEARCH_TAVILY_API_KEY or TAVILY_API_KEY."
            )
        q = (query or "").strip()
        if not q:
            raise RuntimeError("Tavily query is empty.")
        limit = min(max(int(max_results), 1), 10)
        import httpx

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                "https://api.tavily.com/search",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self._api_key}",
                },
                json={
                    "api_key": self._api_key,
                    "query": q,
                    "max_results": limit,
                    "include_answer": True,
                    "topic": "general",
                },
            )
            raise_for_search_status(response, provider="Tavily")
            data = parse_json_response(response, provider="Tavily")

        if not isinstance(data, dict):
            raise RuntimeError(f"Tavily unexpected response: {data!r}")

        hits: list[SearchHit] = []
        answer = data.get("answer")
        if isinstance(answer, str) and answer.strip():
            hits.append(
                SearchHit(
                    title="Tavily answer",
                    url="",
                    snippet=answer.strip()[:500],
                )
            )
        for item in data.get("results") or []:
            if not isinstance(item, dict):
                continue
            hits.append(
                SearchHit(
                    title=str(item.get("title") or q)[:200],
                    url=str(item.get("url") or ""),
                    snippet=str(item.get("content") or item.get("snippet") or "")[:500],
                )
            )
            if len(hits) >= limit:
                break
        return WebSearchResult.from_hits(hits[:limit])
