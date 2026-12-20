"""Builtin web research tools (web_search, url_fetch)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

from core.providers.web_search import WebSearchClient
from core.providers.web_search_clients._common import sanitize_search_error
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.output_budget import write_spill_bytes, write_spill_text
from core.tools.remark import REMARK_PROPERTY, apply_remark
from core.tools.url_safety import (
    PublicFetchTransport,
    UnsafeFetchUrlError,
    detect_binary_ext,
    validate_url_syntax,
)


class WebSearchTool:
    name = "web_search"
    description = "Search the public web and return titles, URLs, and snippets."
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=60.0,
    )
    _DEFAULT_MAX_RESULTS = 5
    _MAX_RESULTS_CAP = 10

    def __init__(self, client: WebSearchClient | None = None) -> None:
        # Lazy default keeps unit/manifest loads free of provider wiring.
        self._client = client

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": self._MAX_RESULTS_CAP,
                    "default": self._DEFAULT_MAX_RESULTS,
                },
                **REMARK_PROPERTY,
            },
            "required": ["query", "remark"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    def _resolve_client(self, ctx: ToolExecutionContext | None = None) -> WebSearchClient:
        if self._client is not None:
            return self._client
        if ctx is not None and ctx.tool_services.web_search_client is not None:
            return ctx.tool_services.web_search_client
        from core.providers.web_search_clients.duckduckgo import DuckDuckGoSearchClient

        return DuckDuckGoSearchClient()

    @classmethod
    def _parse_max_results(cls, raw: object) -> int:
        try:
            value = int(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return cls._DEFAULT_MAX_RESULTS
        return max(1, min(value, cls._MAX_RESULTS_CAP))

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        query = str(parameters.get("query", "")).strip()
        if not query:
            yield apply_remark(
                ToolOutput(
                    summary="web_search failed",
                    details="query must be non-empty",
                    details_format="text",
                    is_error=True,
                ),
                parameters,
            )
            return
        max_results = self._parse_max_results(
            parameters.get("max_results", self._DEFAULT_MAX_RESULTS)
        )
        try:
            outcome = await self._resolve_client(ctx).search(query, max_results=max_results)
        except Exception as exc:  # noqa: BLE001 — tool boundary
            yield apply_remark(
                ToolOutput(
                    summary="web_search failed",
                    details=sanitize_search_error(str(exc)),
                    details_format="text",
                    is_error=True,
                ),
                parameters,
            )
            return

        raw = (outcome.raw or "").strip()
        if raw:
            yield apply_remark(
                ToolOutput(
                    summary=f"web_search for {query[:40]}",
                    details=raw,
                    details_format="markdown",
                ),
                parameters,
            )
            return

        results = [
            {"title": hit.title, "url": hit.url, "snippet": hit.snippet} for hit in outcome.hits
        ]
        if not results:
            results = [
                {
                    "title": f"No instant results for: {query}",
                    "url": "",
                    "snippet": "Try rephrasing the query or use url_fetch on a known URL.",
                }
            ]
        payload = json.dumps({"query": query, "results": results}, ensure_ascii=False, indent=2)
        yield apply_remark(
            ToolOutput(
                summary=f"{len(results)} result(s) for {query[:40]}",
                details=payload,
                details_format="json",
            ),
            parameters,
        )


_URL_FETCH_MIN_CHARS = 1_000
_URL_FETCH_MAX_CHARS = 40_000
_URL_FETCH_MAX_REDIRECTS = 5
_URL_FETCH_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_URL_FETCH_MAX_PDF_BYTES = 16 * 1024 * 1024
_URL_FETCH_TOTAL_TIMEOUT_SECONDS = 30.0
_URL_FETCH_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_HTML_SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "iframe", "nav", "head"})
_HTML_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "br",
        "li",
        "tr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "section",
        "article",
        "header",
        "footer",
        "pre",
        "blockquote",
        "table",
    }
)


def _clean_html_to_text(raw_html: str) -> str:
    """Strip scripts/styles/nav boilerplate from HTML while preserving readable text."""

    class _Extractor(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self._skip_depth = 0
            self.parts: list[str] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            del attrs
            t = tag.lower()
            if t in _HTML_SKIP_TAGS:
                self._skip_depth += 1
            elif self._skip_depth == 0 and t in _HTML_BLOCK_TAGS:
                self.parts.append("\n")

        def handle_endtag(self, tag: str) -> None:
            t = tag.lower()
            if t in _HTML_SKIP_TAGS:
                self._skip_depth = max(0, self._skip_depth - 1)
            elif self._skip_depth == 0 and t in _HTML_BLOCK_TAGS:
                self.parts.append("\n")

        def handle_data(self, data: str) -> None:
            if self._skip_depth == 0 and data:
                self.parts.append(data)

    parser = _Extractor()
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:  # noqa: BLE001 — malformed HTML falls back to raw text
        return raw_html
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    cleaned_lines: list[str] = []
    blank_run = 0
    for line in lines:
        if not line:
            blank_run += 1
            if blank_run <= 1 and cleaned_lines:
                cleaned_lines.append("")
        else:
            blank_run = 0
            cleaned_lines.append(line)
    return "\n".join(cleaned_lines).strip()


def _truncate_fetch_head_tail(
    text: str,
    *,
    max_chars: int,
    spill_path: str | None = None,
) -> str:
    """75% head / 25% tail line-aligned truncation with optional spill pointer."""
    if len(text) <= max_chars:
        return text
    head_budget = max(400, int(max_chars * 0.75))
    tail_budget = max(200, max_chars - head_budget)
    head = text[:head_budget]
    nl_head = head.rfind("\n")
    if nl_head >= head_budget // 2:
        head = head[:nl_head]
    tail = text[-tail_budget:]
    nl_tail = tail.find("\n")
    if 0 < nl_tail <= tail_budget // 2:
        tail = tail[nl_tail + 1 :]
    omitted = max(0, len(text) - len(head) - len(tail))
    hint = (
        f" Full cleaned text saved at `{spill_path}` — use `file_read(path, offset, limit)` to inspect omitted sections."
        if spill_path
        else ""
    )
    return f"{head.rstrip()}\n\n... [{omitted} chars omitted] ...\n\n{tail.lstrip()}\n\n[Truncated: {len(text)} chars > {max_chars} char limit.{hint}]"


_FILE_READ_BINARY_EXTS = frozenset({"pdf", "docx", "xlsx", "pptx", "png", "jpg", "gif", "webp"})


def _can_write_spill(ctx: ToolExecutionContext | None) -> bool:
    if ctx is None or not getattr(ctx, "storage_root", None):
        return False
    if ctx.turn_identity.review_readonly:
        return False
    caps = ctx.turn_capabilities
    if caps.has_spill_readers_flag and not caps.spill_readers:
        return False
    return getattr(ctx, "workspace_scope", None) is not None


def _spill_url_fetch_text(url: str, cleaned: str, ctx: ToolExecutionContext | None) -> str | None:
    if not _can_write_spill(ctx):
        return None
    assert ctx is not None
    digest = hashlib.sha256(url.encode("utf-8", errors="ignore")).hexdigest()[:12]
    return write_spill_text(
        ctx.storage_root,
        ctx.workspace_scope,
        tool_name="url_fetch",
        ref_id=digest,
        content=cleaned,
        workspace_resolver=ctx.tool_services.workspace_resolver,
    )


async def _read_bounded_bytes(response: Any, *, ctype: str = "") -> tuple[bytes, str]:
    limit = (
        _URL_FETCH_MAX_PDF_BYTES if "application/pdf" in ctype else _URL_FETCH_MAX_RESPONSE_BYTES
    )
    content_length = response.headers.get("content-length")
    if content_length is not None:
        stripped = str(content_length).strip()
        if stripped.isdigit() and int(stripped) > limit:
            raise ValueError(f"response exceeds {limit // (1024 * 1024)} MiB limit")
    buf = bytearray()
    checked_magic = False
    async for chunk in response.aiter_bytes(chunk_size=65_536):
        buf.extend(chunk)
        if not checked_magic and len(buf) >= 5:
            checked_magic = True
            if b"%PDF-" in buf[:1_024]:
                limit = _URL_FETCH_MAX_PDF_BYTES
        if len(buf) > limit:
            raise ValueError(f"response exceeds {limit // (1024 * 1024)} MiB limit")
    encoding = getattr(response, "encoding", None) or "utf-8"
    return bytes(buf), encoding


class UrlFetchTool:
    name = "url_fetch"
    description = (
        "Fetch a public URL (≤4 MiB text/JSON/HTML, ≤16 MiB PDF, 30 s timeout). "
        "Strips HTML boilerplate and preserves JSON/XML/plain; binary files (e.g. PDF) "
        "are saved directly to /workspace/.jobs/tool-outputs/ instead of decoded as text. "
        "Oversized text/JSON responses are automatically saved to workspace with a preview."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=60.0,
    )

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Public http(s) URL"},
                **REMARK_PROPERTY,
            },
            "required": ["url", "remark"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        url = str(parameters.get("url", ""))
        raw_max_chars = parameters.get("max_chars")
        explicit_max_chars: int | None = None
        if raw_max_chars is not None:
            try:
                explicit_max_chars = max(
                    _URL_FETCH_MIN_CHARS, min(int(raw_max_chars), _URL_FETCH_MAX_CHARS)
                )
            except (TypeError, ValueError):
                explicit_max_chars = None
        try:
            import httpx

            current_url, _host, _port = validate_url_syntax(url)
            status_code = 0
            ctype = ""
            raw_bytes = b""
            encoding = "utf-8"
            async with (
                asyncio.timeout(_URL_FETCH_TOTAL_TIMEOUT_SECONDS),
                httpx.AsyncClient(
                    transport=PublicFetchTransport(),
                    timeout=20.0,
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
            ):
                for _hop in range(_URL_FETCH_MAX_REDIRECTS + 1):
                    async with client.stream("GET", current_url) as response:
                        status_code = int(response.status_code)
                        location = response.headers.get("location")
                        if status_code in _URL_FETCH_REDIRECT_STATUSES and location:
                            if _hop >= _URL_FETCH_MAX_REDIRECTS:
                                raise UnsafeFetchUrlError("too many redirects")
                            next_url = urljoin(current_url, str(location).strip())
                            prev_scheme = urlsplit(current_url).scheme.lower()
                            next_checked, _nh, _np = validate_url_syntax(next_url)
                            next_scheme = urlsplit(next_checked).scheme.lower()
                            if prev_scheme == "https" and next_scheme == "http":
                                raise UnsafeFetchUrlError(
                                    "HTTPS-to-HTTP redirect downgrade is blocked"
                                )
                            current_url = next_checked
                            continue
                        ctype = str(response.headers.get("content-type") or "").lower()
                        raw_bytes, encoding = await _read_bounded_bytes(response, ctype=ctype)
                        break

            binary_ext = detect_binary_ext(ctype, raw_bytes, current_url)
            if binary_ext is not None:
                yield apply_remark(
                    self._handle_binary_response(
                        current_url,
                        status_code=status_code,
                        ctype=ctype,
                        ext=binary_ext,
                        data=raw_bytes,
                        ctx=ctx,
                    ),
                    parameters,
                )
                return

            raw_text = raw_bytes.decode(encoding, errors="replace")
            cleaned = (
                _clean_html_to_text(raw_text)
                if (
                    "html" in ctype
                    or raw_text.lstrip()[:64].lower().startswith(("<!doctype html", "<html"))
                )
                else raw_text
            )
            extra_data: dict[str, Any] = {}
            if explicit_max_chars is not None and len(cleaned) > explicit_max_chars:
                spill_path = _spill_url_fetch_text(current_url, cleaned, ctx)
                text = _truncate_fetch_head_tail(
                    cleaned, max_chars=explicit_max_chars, spill_path=spill_path
                )
                if spill_path:
                    extra_data["_exec_spills"] = [
                        {
                            "stream": "url_fetch",
                            "path": spill_path,
                            "total_bytes": len(cleaned.encode("utf-8", errors="replace")),
                            "capped": False,
                        }
                    ]
            else:
                text = cleaned
            summary = f"Fetched {status_code} ({len(text)} chars)"
            yield apply_remark(
                ToolOutput(
                    summary=summary,
                    details=text,
                    details_format="text",
                    extra_data=extra_data,
                ),
                parameters,
            )
        except UnsafeFetchUrlError as exc:
            yield apply_remark(
                ToolOutput(summary="fetch blocked", details=str(exc), is_error=True),
                parameters,
            )
        except Exception as exc:  # noqa: BLE001 — tool boundary
            yield apply_remark(
                ToolOutput(summary="fetch failed", details=str(exc), is_error=True),
                parameters,
            )

    @staticmethod
    def _handle_binary_response(
        url: str,
        *,
        status_code: int,
        ctype: str,
        ext: str,
        data: bytes,
        ctx: ToolExecutionContext | None,
    ) -> ToolOutput:
        mime = ctype.split(";", 1)[0].strip() or f"binary/{ext}"
        if not _can_write_spill(ctx):
            return ToolOutput(
                summary=f"binary {ext.upper()} not readable as text",
                details=(
                    f"URL returned binary {mime} ({len(data):,} bytes, HTTP {status_code}), "
                    "which cannot be decoded as UTF-8 text and cannot be saved in a read-only "
                    "workspace."
                ),
                details_format="text",
                is_error=True,
            )
        assert ctx is not None
        saved = write_spill_bytes(
            ctx.storage_root,
            ctx.workspace_scope,
            tool_name="url_fetch",
            ref_id=hashlib.sha256(url.encode("utf-8", errors="ignore")).hexdigest()[:12],
            data=data,
            ext=ext,
            workspace_resolver=ctx.tool_services.workspace_resolver,
        )
        if not saved:
            return ToolOutput(
                summary=f"binary {ext.upper()} save failed",
                details=(
                    f"URL returned binary {mime} ({len(data):,} bytes, HTTP {status_code}), "
                    "which cannot be decoded as text and failed to save to workspace."
                ),
                details_format="text",
                is_error=True,
            )
        inspect_hint = (
            f"Use `file_read(path='{saved}')` (PDF text extraction) or `python` to inspect it."
            if ext == "pdf"
            else f"Use `file_read(path='{saved}')` or `python` to inspect it."
            if ext in _FILE_READ_BINARY_EXTS
            else f"Use `python` or `bash` to inspect `{saved}` (binary archive/data)."
        )
        return ToolOutput(
            summary=f"Saved binary {ext.upper()} ({len(data):,} bytes)",
            details=(
                f"[url_fetch binary response: HTTP {status_code}, {mime}, {len(data):,} bytes — "
                f"saved raw file at `{saved}` instead of decoding binary as text. {inspect_hint}]"
            ),
            details_format="text",
        )
