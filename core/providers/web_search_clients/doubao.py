"""豆包搜索 Global 版（火山引擎 FeedCoop）HTTP 适配。

API: POST https://open.feedcoopapi.com/search_api/global_search
Auth: Authorization: Bearer <API_KEY>
Docs: https://www.volcengine.com/docs/87772/

返回 provider 原生长摘要的 Markdown（与 AnySearch 同路径），避免 SearchHit
短 snippet 二次截断导致 Agent 信息不足。
"""

from __future__ import annotations

from core.providers.web_search import WebSearchResult
from core.providers.web_search_clients._common import (
    is_empty_search_result_error,
    parse_json_response,
    raise_for_search_status,
    sanitize_search_error,
)

_ENDPOINT = "https://open.feedcoopapi.com/search_api/global_search"
# API hard limit: Query 1–100 chars.
_MAX_QUERY_CHARS = 100
# API hard limit: DocCount ≤ 20; cap at 10 to keep search discovery compact.
_MAX_DOC_COUNT = 10
# Snippet token request sent to Doubao (~300 tokens/doc keeps search lean & prefix-cache friendly).
_MAX_SNIPPET_TOKENS = 300
# Hard per-doc snippet cap (aligned with DeepSeek dsh 800-char target + citation headroom).
_MAX_SNIPPET_CHARS = 1_000
# Overall search char ceiling (~3k tokens worst-case; cut on doc boundary, never mid-URL).
_MAX_RAW_CHARS = 12_000


class DoubaoSearchClient:
    """Call Doubao Global Search; yield full-text Markdown for the agent."""

    def __init__(self, *, api_key: str = "") -> None:
        self._api_key = api_key.strip()

    async def search(self, query: str, *, max_results: int = 5) -> WebSearchResult:
        if not self._api_key:
            raise RuntimeError(
                "Doubao Search API key is not configured. "
                "Set ATLAS_SEARCH_DOUBAO_API_KEY or DOUBAO_SEARCH_API_KEY."
            )
        import httpx

        q = (query or "").strip()[:_MAX_QUERY_CHARS]
        if not q:
            raise RuntimeError("Doubao Search query is empty.")
        doc_count = min(max(int(max_results), 1), _MAX_DOC_COUNT)

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                _ENDPOINT,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self._api_key}",
                },
                json={
                    "Query": q,
                    "DocCount": doc_count,
                    "MaxSnippetLength": _MAX_SNIPPET_TOKENS,
                    "MaxImageCountPerDoc": 0,
                },
            )
            raise_for_search_status(response, provider="Doubao Search")
            data = parse_json_response(response, provider="Doubao Search")

        return _parse_response(data, max_results=doc_count)


def _parse_response(data: object, *, max_results: int) -> WebSearchResult:
    if not isinstance(data, dict):
        raise RuntimeError(f"Doubao Search unexpected response: {data!r}")

    meta = data.get("ResponseMetadata")
    if isinstance(meta, dict):
        err = meta.get("Error")
        if isinstance(err, dict):
            code = err.get("Code") or err.get("CodeN") or ""
            message = sanitize_search_error(str(err.get("Message") or err))
            raise RuntimeError(f"Doubao Search API error ({code}): {message}")

    result = data.get("Result")
    if result is None:
        raise RuntimeError("Doubao Search returned empty Result.")
    if not isinstance(result, dict):
        raise RuntimeError(f"Doubao Search unexpected Result: {result!r}")

    error_code = result.get("ErrorCode", 0)
    if error_code not in (0, None, ""):
        msg = str(result.get("ErrorMsg") or f"ErrorCode={error_code}")
        is_zero_hit_500 = (
            str(error_code) == "500"
            and result.get("TotalDocCount") == 0
            and not result.get("Documents")
        )
        if is_empty_search_result_error(msg) or is_zero_hit_500:
            return WebSearchResult()
        raise RuntimeError(f"Doubao Search error ({error_code}): {sanitize_search_error(msg)}")

    documents = [d for d in (result.get("Documents") or []) if isinstance(d, dict)]
    documents = documents[:max_results]
    if not documents:
        return WebSearchResult()

    text = _format_markdown(documents, total=result.get("TotalDocCount"))
    return WebSearchResult.from_raw(text)


def _clip_snippet(text: str, *, limit: int = _MAX_SNIPPET_CHARS) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    head = cleaned[: max(64, limit - 1)]
    nl = head.rfind("\n")
    if nl >= limit // 2:
        head = head[:nl]
    return head.rstrip() + "…"


def _format_markdown(documents: list[dict], *, total: object) -> str:
    total_label = total if isinstance(total, int) else len(documents)
    header = f"## Search Results ({len(documents)} of ~{total_label})\n\n"
    blocks: list[str] = []
    used = len(header)
    omitted = 0
    for idx, item in enumerate(documents, start=1):
        title = str(item.get("Title") or f"Result {idx}").strip() or f"Result {idx}"
        url = str(item.get("Url") or "").strip()
        host = ""
        host_info = item.get("HostInfo")
        if isinstance(host_info, dict):
            host = str(host_info.get("Hostname") or "").strip()
        snippet = _clip_snippet(_join_text_snippets(item.get("Snippet")))
        entry_lines = [f"### {idx}. {title}"]
        if url:
            entry_lines.append(f"- **URL**: {url}")
        if host:
            entry_lines.append(f"- **Source**: {host}")
        if snippet:
            entry_lines.append(f"- {snippet}")
        else:
            entry_lines.append("- (no snippet)")
        block = "\n".join(entry_lines) + "\n\n"
        if blocks and used + len(block) > _MAX_RAW_CHARS:
            omitted = len(documents) - len(blocks)
            break
        blocks.append(block)
        used += len(block)
    out = (header + "".join(blocks)).rstrip()
    if omitted > 0:
        out += (
            f"\n\n[{omitted} more result(s) omitted for brevity; "
            "use `url_fetch` to read a specific URL in full.]"
        )
    elif len(out) > _MAX_RAW_CHARS:
        out = out[: _MAX_RAW_CHARS - 1].rstrip() + "…"
    return out + "\n"


def _join_text_snippets(snippets: object) -> str:
    if not isinstance(snippets, list):
        return ""
    parts: list[str] = []
    for snip in snippets:
        if not isinstance(snip, dict):
            continue
        if str(snip.get("Type") or "").lower() != "text":
            continue
        text = str(snip.get("Text") or "").strip()
        if text:
            parts.append(text)
    return "\n".join(parts)
