"""DuckDuckGo Instant Answer search (no API key)."""

from __future__ import annotations

from core.providers.web_search import SearchHit, WebSearchResult
from core.providers.web_search_clients._common import (
    parse_json_response,
    raise_for_search_status,
)

_USER_AGENT = "atlas/1.0.0"


class DuckDuckGoSearchClient:
    async def search(self, query: str, *, max_results: int = 5) -> WebSearchResult:
        q = (query or "").strip()
        if not q:
            raise RuntimeError("DuckDuckGo query is empty.")
        limit = min(max(int(max_results), 1), 10)
        import httpx

        results: list[SearchHit] = []
        async with httpx.AsyncClient(
            timeout=15.0,
            headers={"User-Agent": _USER_AGENT},
        ) as client:
            response = await client.get(
                "https://api.duckduckgo.com/",
                params={"q": q, "format": "json", "no_html": 1, "skip_disambig": 1},
            )
            # DDG Instant Answer frequently returns HTTP 202 with an empty body
            # when no instant answer is available or when throttling.
            if getattr(response, "status_code", None) == 202:
                return WebSearchResult()
            raise_for_search_status(response, provider="DuckDuckGo")
            data = parse_json_response(response, provider="DuckDuckGo", allow_empty=True)
        if not isinstance(data, dict):
            return WebSearchResult()
        if data.get("AbstractText"):
            results.append(
                SearchHit(
                    title=str(data.get("Heading") or q),
                    url=str(data.get("AbstractURL") or ""),
                    snippet=str(data.get("AbstractText") or "")[:500],
                )
            )
        for item in _iter_topics(data.get("RelatedTopics")):
            results.append(
                SearchHit(
                    title=str(item.get("Text", ""))[:120],
                    url=str(item.get("FirstURL") or ""),
                    snippet=str(item.get("Text", ""))[:200],
                )
            )
            if len(results) >= limit:
                break
        return WebSearchResult.from_hits(results[:limit])


def _iter_topics(raw: object) -> list[dict]:
    items: list[dict] = []
    if not isinstance(raw, list):
        return items
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        if "Text" in entry:
            items.append(entry)
        elif isinstance(entry.get("Topics"), list):
            for sub in entry["Topics"]:
                if isinstance(sub, dict) and "Text" in sub:
                    items.append(sub)
    return items
