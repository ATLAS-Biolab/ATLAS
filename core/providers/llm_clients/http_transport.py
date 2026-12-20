"""Shared persistent httpx transport and SSE/JSON runner for LLM wire clients.

All four LLM protocol clients (OpenAI Chat Completions, OpenAI Responses,
Anthropic Messages, Google Native) delegate HTTP client pooling, proxy wiring,
status/transport error normalization, and SSE ``data:`` framing here instead of
creating and tearing down an ``httpx.AsyncClient`` per round.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from core.llm.errors import LlmApiError
from core.providers.llm_clients.egress import http_client_kwargs
from core.providers.llm_clients.http_errors import (
    raise_for_status,
    raise_for_status_stream,
    transport_error,
)
from core.providers.llm_clients.public_https import PublicHttpsTransport

DEFAULT_LLM_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
DEFAULT_LLM_LIMITS = httpx.Limits(
    max_connections=100,
    max_keepalive_connections=20,
    keepalive_expiry=30.0,
)


class LlmHttpTransport:
    """Persistent, lazily-created ``httpx.AsyncClient`` wrapper per provider client.

    Lazy initialization avoids binding a client to a non-existent or transient
    event loop during synchronous construction, while keeping TCP/TLS pools warm
    across agent tool-loop iterations. Custom public BYOK endpoints keep
    ``PublicHttpsTransport`` (which disables keep-alive to prevent DNS rebinding).

    Active-request refcounting allows ``retire()`` to drain in-flight streams
    gracefully on catalog hot-reloads without aborting active responses, closing
    the underlying pool as soon as the final active request finishes.
    """

    def __init__(
        self,
        *,
        base_url: str,
        provider_label: str,
        egress_proxy: str = "",
        trust_env: bool = True,
        public_endpoint: bool = False,
        default_headers: dict[str, str] | None = None,
        timeout: float | httpx.Timeout = DEFAULT_LLM_TIMEOUT,
        limits: httpx.Limits = DEFAULT_LLM_LIMITS,
    ) -> None:
        self._base_url = base_url
        self._provider_label = provider_label
        self._egress_proxy = egress_proxy
        self._trust_env = trust_env
        self._public_endpoint = public_endpoint
        self._default_headers = dict(default_headers) if default_headers else None
        self._timeout = timeout
        self._limits = limits
        self._client: httpx.AsyncClient | None = None
        self._in_flight: int = 0
        self._close_requested: bool = False

    def _build_client(self) -> httpx.AsyncClient:
        if self._public_endpoint:
            kwargs: dict[str, Any] = {
                "timeout": self._timeout,
                "transport": PublicHttpsTransport(),
                "trust_env": False,
                "follow_redirects": False,
            }
            if self._default_headers:
                kwargs["headers"] = self._default_headers
            return httpx.AsyncClient(**kwargs)
        kwargs = http_client_kwargs(
            timeout=self._timeout,
            base_url=self._base_url,
            egress_proxy=self._egress_proxy,
            trust_env=self._trust_env,
        )
        if self._default_headers:
            kwargs["headers"] = self._default_headers
        kwargs["limits"] = self._limits
        return httpx.AsyncClient(**kwargs)

    def get_client(self) -> httpx.AsyncClient:
        """Return the persistent ``httpx.AsyncClient``, creating it lazily on demand."""
        if self._client is None or self._client.is_closed:
            self._close_requested = False
            self._client = self._build_client()
        return self._client

    async def retire(self) -> None:
        """Gracefully close pool once all in-flight requests finish (non-blocking)."""
        self._close_requested = True
        if self._in_flight <= 0:
            await self._close_now()

    async def aclose(self) -> None:
        """Force-close the underlying connection pool immediately (for shutdown)."""
        self._close_requested = True
        await self._close_now()

    async def _close_now(self) -> None:
        client = self._client
        self._client = None
        if client is not None and not client.is_closed:
            await client.aclose()

    async def _release_request(self, client: httpx.AsyncClient) -> None:
        self._in_flight = max(0, self._in_flight - 1)
        if self._close_requested and self._in_flight == 0 and self._client is client:
            self._client = None
            if not client.is_closed:
                with contextlib.suppress(Exception):
                    await asyncio.shield(client.aclose())

    async def post_json(
        self,
        url: str,
        *,
        json_body: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Send a JSON POST request and return a parsed JSON object."""
        client = self.get_client()
        self._in_flight += 1
        try:
            response = await client.post(url, json=json_body, headers=headers)
            raise_for_status(response, provider_label=self._provider_label)
            try:
                data = response.json()
            except ValueError as exc:
                raise LlmApiError(
                    f"{self._provider_label} returned invalid JSON response",
                    error_class="transient",
                ) from exc
            if not isinstance(data, dict):
                raise LlmApiError(
                    f"{self._provider_label} returned non-object JSON response",
                    error_class="transient",
                )
            return data
        except httpx.TransportError as exc:
            raise transport_error(exc, provider_label=self._provider_label) from exc
        finally:
            await self._release_request(client)

    @asynccontextmanager
    async def stream_sse_data(
        self,
        url: str,
        *,
        json_body: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> AsyncIterator[AsyncIterator[str]]:
        """Open a POST SSE stream with deterministic cleanup on return, break, or error."""
        client = self.get_client()
        self._in_flight += 1
        try:
            async with client.stream("POST", url, json=json_body, headers=headers) as response:
                await raise_for_status_stream(response, provider_label=self._provider_label)

                async def _iter_data() -> AsyncIterator[str]:
                    try:
                        async for line in response.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data:
                                yield data
                    except httpx.TransportError as exc:
                        raise transport_error(exc, provider_label=self._provider_label) from exc

                yield _iter_data()
        except httpx.TransportError as exc:
            raise transport_error(exc, provider_label=self._provider_label) from exc
        finally:
            await self._release_request(client)

    @asynccontextmanager
    async def stream_sse_json(
        self,
        url: str,
        *,
        json_body: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> AsyncIterator[AsyncIterator[dict[str, Any]]]:
        """Open a POST SSE stream yielding parsed JSON objects with deterministic cleanup."""
        async with self.stream_sse_data(url, json_body=json_body, headers=headers) as data_stream:

            async def _iter_json() -> AsyncIterator[dict[str, Any]]:
                async for data in data_stream:
                    if data == "[DONE]":
                        continue
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(event, dict):
                        yield event

            yield _iter_json()


async def drain_sse_eof(events: AsyncIterator[Any], *, timeout: float = 0.25) -> None:
    """Briefly drain trailing EOF bytes for HTTP/1.1 keep-alive without risking a completed turn.

    Clean servers deliver EOF (e.g. ``0\\r\\n\\r\\n``) in <1ms so the socket returns to IDLE.
    Abruptly-closing proxies raise ``LlmApiError`` (wrapping ``RemoteProtocolError``) and
    stalled proxies hit ``timeout``; both are safely suppressed after the terminal SSE event.
    """
    with contextlib.suppress(LlmApiError, TimeoutError):
        async with asyncio.timeout(timeout):
            async for _ in events:
                pass
