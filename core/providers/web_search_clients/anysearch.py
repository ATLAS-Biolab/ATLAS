"""AnySearch JSON-RPC client (https://www.anysearch.com/docs)."""

from __future__ import annotations

import json

from core.providers.web_search import WebSearchResult
from core.providers.web_search_clients._common import (
    is_empty_search_result_error,
    parse_json_response,
    raise_for_search_status,
    sanitize_search_error,
)

_ENDPOINT = "https://api.anysearch.com/mcp"
_CLIENT_HEADER = "atlas/1.0.0"
# Keep search discovery compact (~3k tokens ceiling).
_MAX_RAW_CHARS = 12_000


class AnySearchClient:
    """Call AnySearch ``tools/call`` → ``search`` via JSON-RPC 2.0.

    Returns the provider Markdown body as-is (no title/url/snippet re-mapping).
    """

    def __init__(self, *, api_key: str = "") -> None:
        self._api_key = api_key.strip()

    async def search(self, query: str, *, max_results: int = 5) -> WebSearchResult:
        import httpx

        q = (query or "").strip()
        if not q:
            raise RuntimeError("AnySearch query is empty.")
        headers = {
            "Content-Type": "application/json",
            "X-Anysearch-Client": _CLIENT_HEADER,
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "search",
                "arguments": {
                    "query": q,
                    "max_results": min(max(int(max_results), 1), 10),
                },
            },
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(_ENDPOINT, json=payload, headers=headers)
            raise_for_search_status(response, provider="AnySearch")
            data = parse_json_response(response, provider="AnySearch")

        if isinstance(data, dict) and data.get("error"):
            err = data["error"]
            message = str(err.get("message", err)) if isinstance(err, dict) else str(err)
            if is_empty_search_result_error(message):
                return WebSearchResult()
            raise RuntimeError(f"AnySearch API error: {sanitize_search_error(message)}")

        result = data.get("result") if isinstance(data, dict) else None
        text = _extract_text(data)
        if isinstance(result, dict) and result.get("isError") is True:
            if is_empty_search_result_error(text):
                return WebSearchResult()
            raise RuntimeError(
                f"AnySearch tool error: {sanitize_search_error(text or 'unknown error')}"
            )

        if not text.strip():
            return WebSearchResult()
        if len(text) > _MAX_RAW_CHARS:
            head = text[: _MAX_RAW_CHARS - 120]
            nl = head.rfind("\n")
            if nl >= len(head) // 2:
                head = head[:nl]
            text = (
                f"{head.rstrip()}\n\n"
                "[Search output truncated for brevity; use `url_fetch` "
                "to read a specific URL in full.]"
            )
        return WebSearchResult.from_raw(text)


def _extract_text(data: object) -> str:
    if not isinstance(data, dict):
        return str(data) if data is not None else ""
    result = data.get("result", data)
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if not isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False)
    content = result.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text = str(item.get("text") or "")
                if text:
                    parts.append(text)
        return "\n".join(parts)
    if "text" in result:
        return str(result.get("text") or "")
    if not result:
        return ""
    return json.dumps(result, ensure_ascii=False)
