"""``McpClientPort`` implementation on the official ``mcp`` Python SDK (≥ 2.0).

Only this module imports the SDK; ``core`` sees the Protocol alone (R3). SDK
exceptions are mapped to ``McpClientError`` codes so tools and health probes can
show a precise, secret-free message.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlparse

import anyio
import httpx
from apps.web_api.adapters.mcp.session_manager import (
    CONNECT_TIMEOUT_SECONDS,
    Connection,
    McpSessionManager,
    unwrap_error,
)
from apps.web_api.url_safety import (
    UnsafeUrlError,
    assert_public_http_url,
    resolve_pinned_target,
)
from core.config.models import McpConfig
from core.providers.mcp import (
    McpCallResult,
    McpClientError,
    McpContentBlock,
    McpDiscoveryResult,
    McpServerSpec,
    McpToolDescriptor,
    redact_mcp_url,
)

from mcp import types as mcp_types
from mcp.client.session import ClientSession
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

# SDK 2.x runs on its own HTTP stack (`httpx2`); the Timeout we hand to
# `create_mcp_http_client` must come from that stack or httpcore2 raises
# ``TypeError: float + Timeout`` at connect time. Older SDKs use plain httpx.
try:  # pragma: no cover - depends on installed SDK generation
    import httpx2 as sdk_httpx
except ImportError:  # pragma: no cover
    sdk_httpx = httpx  # type: ignore[assignment]

log = logging.getLogger(__name__)

_CLIENT_INFO = mcp_types.Implementation(name="atlas", version="1.0")
# Child stderr is discarded: server logs must not reach API logs unfiltered
# (they may echo env). Process-level diagnostics surface via McpClientError.
_STDIO_ERRLOG = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115 - process lifetime


# --- transport / session factories -------------------------------------------


def assert_remote_url_allowed(
    spec: McpServerSpec, *, allow_private: bool, resolve_dns: bool = True
) -> None:
    """SSRF gate for http/sse servers; stdio has no URL.

    ``resolve_dns=False`` only checks scheme / blocked names / literal IPs and is
    safe to call synchronously; the DNS-resolving variant runs in ``preconnect``.
    """
    if spec.transport == "stdio" or not spec.url:
        return
    if allow_private:
        parsed = urlparse(spec.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise McpClientError("invalid_spec", "MCP url must be http(s)", slug=spec.slug)
        return
    try:
        assert_public_http_url(spec.url, resolve_dns=resolve_dns)
    except UnsafeUrlError as exc:
        raise McpClientError(
            "invalid_spec",
            f"MCP url rejected by SSRF policy ({exc}); set mcp.allow_private_urls for internal hosts",
            slug=spec.slug,
        ) from exc


class _PublicMcpHttpTransport(sdk_httpx.AsyncHTTPTransport):
    """IP-pinned HTTP transport for the MCP SDK (prevents DNS rebinding & proxy bypass)."""

    def __init__(self, *, slug: str = "") -> None:
        self._slug = slug
        super().__init__(
            trust_env=False,
            http2=False,
            limits=sdk_httpx.Limits(max_keepalive_connections=0),
        )

    async def handle_async_request(self, request: Any) -> Any:
        try:
            cleaned, pinned, sni_host = await resolve_pinned_target(str(request.url))
            original_url = sdk_httpx.URL(cleaned)
        except (UnsafeUrlError, sdk_httpx.InvalidURL) as exc:
            raise McpClientError(
                "invalid_spec",
                f"MCP url rejected by SSRF policy ({exc}); set mcp.allow_private_urls for internal hosts",
                slug=self._slug,
            ) from exc
        request.url = original_url.copy_with(host=pinned)
        request.headers["Host"] = original_url.netloc.decode("ascii")
        request.extensions["sni_hostname"] = sni_host
        return await super().handle_async_request(request)


def _make_mcp_http_client(
    *,
    headers: dict[str, str] | None = None,
    timeout: Any = None,
    auth: Any = None,
    allow_private_urls: bool = False,
    slug: str = "",
) -> Any:
    transport = (
        sdk_httpx.AsyncHTTPTransport(trust_env=False)
        if allow_private_urls
        else _PublicMcpHttpTransport(slug=slug)
    )
    kwargs: dict[str, Any] = {
        "follow_redirects": False,
        "trust_env": False,
        "transport": transport,
    }
    if headers is not None:
        kwargs["headers"] = headers
    if timeout is not None:
        kwargs["timeout"] = timeout
    if auth is not None:
        kwargs["auth"] = auth
    return sdk_httpx.AsyncClient(**kwargs)


def build_transport(spec: McpServerSpec, *, allow_private_urls: bool = False) -> Any:
    """Return the SDK async context manager for ``spec.transport``."""
    assert_remote_url_allowed(spec, allow_private=allow_private_urls, resolve_dns=False)
    timeout_s = max(1.0, spec.timeout_ms / 1000.0)
    if spec.transport == "stdio":
        if not spec.command:
            raise McpClientError("invalid_spec", "stdio command missing", slug=spec.slug)
        env = {**get_default_environment(), **spec.env}
        params = StdioServerParameters(
            command=spec.command[0],
            args=list(spec.command[1:]),
            env=env,
        )
        return stdio_client(params, errlog=_STDIO_ERRLOG)
    if not spec.url:
        raise McpClientError("invalid_spec", "remote MCP url missing", slug=spec.slug)
    if spec.transport == "sse":
        connect_s = min(timeout_s, CONNECT_TIMEOUT_SECONDS)

        def _sse_client_factory(
            headers: dict[str, str] | None = None,
            timeout: Any = None,
            auth: Any = None,
        ) -> Any:
            return _make_mcp_http_client(
                headers=headers,
                timeout=timeout,
                auth=auth,
                allow_private_urls=allow_private_urls,
                slug=spec.slug,
            )

        return sse_client(
            spec.url,
            headers=dict(spec.headers) or None,
            timeout=connect_s,
            sse_read_timeout=max(timeout_s, 300.0),
            httpx_client_factory=_sse_client_factory,
        )
    return streamable_http_client(
        spec.url,
        http_client=build_http_client(spec, allow_private_urls=allow_private_urls),
    )


def build_http_client(spec: McpServerSpec, *, allow_private_urls: bool = False) -> Any:
    """httpx client for streamable-http, built on the SDK's own HTTP stack.

    Keep connect/write/pool bounded by ``CONNECT_TIMEOUT_SECONDS`` (20s) even for
    long-running connectors (e.g. 600s ``timeout_ms``) so a dead/unreachable host
    on a reused session fails fast instead of waiting 10 minutes.
    """
    timeout_s = max(1.0, spec.timeout_ms / 1000.0)
    connect_s = min(timeout_s, CONNECT_TIMEOUT_SECONDS)
    return _make_mcp_http_client(
        headers=dict(spec.headers) or None,
        timeout=sdk_httpx.Timeout(
            connect=connect_s,
            read=max(timeout_s, 300.0),
            write=connect_s,
            pool=connect_s,
        ),
        allow_private_urls=allow_private_urls,
        slug=spec.slug,
    )


def build_session(read_stream: Any, write_stream: Any, spec: McpServerSpec) -> ClientSession:
    return ClientSession(
        read_stream,
        write_stream,
        read_timeout_seconds=max(1.0, spec.timeout_ms / 1000.0),
        client_info=_CLIENT_INFO,
    )


# --- result mapping -----------------------------------------------------------


def _descriptor(tool: mcp_types.Tool) -> McpToolDescriptor:
    ann = tool.annotations
    return McpToolDescriptor(
        remote_name=tool.name,
        description=tool.description or "",
        input_schema=dict(tool.input_schema or {"type": "object"}),
        read_only=ann.read_only_hint if ann is not None else None,
        destructive=ann.destructive_hint if ann is not None else None,
        title=tool.title,
    )


def _content_blocks(items: Iterable[Any]) -> tuple[McpContentBlock, ...]:
    blocks: list[McpContentBlock] = []
    for item in items:
        kind = getattr(item, "type", None)
        if kind == "text":
            blocks.append(McpContentBlock(type="text", text=item.text))
        elif kind in {"image", "audio"}:
            blocks.append(McpContentBlock(type=kind, mime_type=item.mime_type, data=item.data))
        elif kind == "resource":
            res = item.resource
            blocks.append(
                McpContentBlock(
                    type="resource",
                    uri=str(getattr(res, "uri", "") or "") or None,
                    mime_type=getattr(res, "mime_type", None),
                    text=getattr(res, "text", None),
                )
            )
        elif kind == "resource_link":
            blocks.append(
                McpContentBlock(
                    type="resource",
                    uri=str(item.uri),
                    mime_type=item.mime_type,
                    text=item.description or item.title or item.name,
                )
            )
    return tuple(blocks)


def _call_result(result: Any) -> McpCallResult:
    if not isinstance(result, mcp_types.CallToolResult):
        # InputRequiredResult / bare Result: server wants elicitation we do not support.
        return McpCallResult(
            content=(
                McpContentBlock(
                    type="text",
                    text="MCP server requested interactive input; not supported by Atlas.",
                ),
            ),
            is_error=True,
        )
    structured = result.structured_content
    return McpCallResult(
        content=_content_blocks(result.content or ()),
        is_error=bool(result.is_error),
        structured=dict(structured) if isinstance(structured, dict) else None,
    )


def _scrub_url(text: str, secret_url: str | None) -> str:
    if not secret_url or secret_url not in text:
        return text
    return text.replace(secret_url, redact_mcp_url(secret_url) or "[redacted-url]")


def _map_error(
    exc: BaseException,
    *,
    slug: str,
    remote_name: str | None = None,
    secret_url: str | None = None,
) -> McpClientError:
    exc = unwrap_error(exc)
    if isinstance(exc, McpClientError):
        return exc
    if isinstance(exc, MCPError):
        code = exc.code
        message = _scrub_url(exc.message, secret_url)
        lowered = message.lower()
        if code == mcp_types.REQUEST_TIMEOUT:
            return McpClientError("timeout", message, slug=slug)
        if code == mcp_types.CONNECTION_CLOSED:
            return McpClientError("connect_failed", message, slug=slug)
        if code == mcp_types.METHOD_NOT_FOUND or (
            remote_name and code == mcp_types.INVALID_PARAMS and "tool" in lowered
        ):
            return McpClientError("tool_not_found", message, slug=slug)
        return McpClientError("protocol_error", f"{code}: {message}", slug=slug)
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return McpClientError("timeout", "MCP request timed out", slug=slug)
    if isinstance(exc, (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream)):
        return McpClientError("connect_failed", "MCP connection closed", slug=slug)
    if isinstance(exc, (httpx.HTTPError, sdk_httpx.HTTPError, OSError)):
        detail = _scrub_url(f"{type(exc).__name__}: {exc}", secret_url)
        return McpClientError("connect_failed", detail, slug=slug)
    detail = _scrub_url(f"{type(exc).__name__}: {exc}", secret_url)
    return McpClientError("protocol_error", detail, slug=slug)


_RECONNECT_CODES = {"connect_failed", "timeout"}


# --- port implementation -------------------------------------------------------


class McpSdkClient:
    """Adapter satisfying ``McpClientPort``."""

    def __init__(self, config: McpConfig, *, manager: McpSessionManager | None = None) -> None:
        self._config = config
        allow_private = config.allow_private_urls

        async def _preconnect(spec: McpServerSpec) -> None:
            # DNS resolution may block: run off-loop, once per new pooled connection.
            await asyncio.to_thread(
                assert_remote_url_allowed, spec, allow_private=allow_private, resolve_dns=True
            )

        self._manager = manager or McpSessionManager(
            transport_factory=lambda spec: build_transport(spec, allow_private_urls=allow_private),
            session_factory=build_session,
            idle_ttl_seconds=config.idle_ttl_seconds,
            preconnect=_preconnect,
        )

    @property
    def manager(self) -> McpSessionManager:
        return self._manager

    async def discover(
        self, spec: McpServerSpec, *, session_id: str | None = None
    ) -> McpDiscoveryResult:
        conn = await self._manager.acquire(spec, owner=session_id)
        in_rpc = False
        try:
            tools: list[McpToolDescriptor] = []
            cursor: str | None = None
            async with conn.rpc_lock:
                in_rpc = True
                while True:
                    params = (
                        mcp_types.PaginatedRequestParams(cursor=cursor)
                        if cursor is not None
                        else None
                    )
                    page = await conn.session.list_tools(params=params)
                    tools.extend(_descriptor(tool) for tool in page.tools)
                    cursor = page.next_cursor
                    if not cursor or len(tools) > 1_000:
                        break
                in_rpc = False
            conn.touch()
            info = conn.server_info
            server = getattr(info, "server_info", None)
            return McpDiscoveryResult(
                tools=tuple(tools),
                server_name=getattr(server, "name", None),
                server_version=getattr(server, "version", None),
                protocol_version=str(getattr(info, "protocol_version", "") or "") or None,
            )
        except asyncio.CancelledError:
            # Never swallow cancellation into McpClientError, and only evict the
            # transport if cancellation interrupted an active in-flight RPC (not
            # while queued waiting to acquire rpc_lock behind a healthy caller).
            if in_rpc:
                conn.broken = True
                with contextlib.suppress(BaseException):
                    await asyncio.shield(self._manager.discard(conn))
            raise
        except BaseException as exc:  # noqa: BLE001 - mapped below
            raise await self._fail(conn, exc) from exc
        finally:
            if session_id is None:
                await self._manager.discard(conn)

    async def call_tool(
        self,
        spec: McpServerSpec,
        remote_name: str,
        arguments: dict[str, Any],
        *,
        timeout_ms: int | None = None,
        session_id: str | None = None,
    ) -> McpCallResult:
        conn = await self._manager.acquire(spec, owner=session_id)
        timeout_s = max(1.0, (timeout_ms or spec.timeout_ms) / 1000.0)
        in_rpc = False
        try:
            async with conn.rpc_lock:
                in_rpc = True
                result = await conn.session.call_tool(
                    remote_name,
                    arguments or {},
                    read_timeout_seconds=timeout_s,
                )
                in_rpc = False
            conn.touch()
            return _call_result(result)
        except asyncio.CancelledError:
            if in_rpc:
                conn.broken = True
                with contextlib.suppress(BaseException):
                    await asyncio.shield(self._manager.discard(conn))
            raise
        except BaseException as exc:  # noqa: BLE001 - mapped below
            raise await self._fail(conn, exc, remote_name=remote_name) from exc
        finally:
            if session_id is None:
                await self._manager.discard(conn)

    async def release(self, slug: str) -> None:
        await self._manager.release(slug)

    async def release_session(self, session_id: str) -> None:
        await self._manager.release_owner(session_id)

    async def close_all(self) -> None:
        await self._manager.close_all()

    async def _fail(
        self, conn: Connection, exc: BaseException, *, remote_name: str | None = None
    ) -> McpClientError:
        error = _map_error(
            exc, slug=conn.spec.slug, remote_name=remote_name, secret_url=conn.spec.url
        )
        if error.code in _RECONNECT_CODES:
            await self._manager.discard(conn)
        log.info("mcp %s failed: %s", conn.spec.slug, error)
        return error
