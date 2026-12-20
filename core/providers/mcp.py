"""MCP client port — the only way core talks to external MCP servers (R3).

Implementations (official ``mcp`` SDK, stdio/http/sse transports, connection
pooling) live in the BFF adapter layer or plugins; core only sees this
Protocol plus the frozen value objects below. Tests use ``FakeMcpClient``
from ``tests/fixtures/mcp_fake.py``.

Lifecycle contract:

- Connections are lazy: ``discover`` / ``call_tool`` open a session on demand.
- With ``session_id`` (Atlas chat id), the adapter pools per
  ``(session_id, spec.cache_key())`` and must not share transports across chats.
- Without ``session_id``, the adapter uses a one-shot connection and discards it
  when the RPC returns (health / Admin catalog).
- ``release`` drops every pooled connection for one server slug (all chats);
  ``release_session`` drops every connection for one chat (call when the query
  ends); ``close_all`` is wired to application shutdown.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable
from urllib.parse import urlparse

McpTransport = Literal["stdio", "http", "sse"]
"""``http`` denotes MCP streamable HTTP; ``sse`` the legacy SSE transport."""

McpErrorCode = Literal[
    "transport_disabled",
    "command_not_allowed",
    "invalid_spec",
    "connect_failed",
    "timeout",
    "tool_not_found",
    "protocol_error",
    "client_unavailable",
]


class McpClientError(Exception):
    """Structured failure surfaced to tools / health checks (never leaks secrets)."""

    def __init__(self, code: McpErrorCode, message: str, *, slug: str | None = None) -> None:
        super().__init__(message)
        self.code: McpErrorCode = code
        self.slug = slug

    def __str__(self) -> str:  # pragma: no cover - trivial
        prefix = f"[{self.code}]"
        if self.slug:
            prefix = f"{prefix} {self.slug}:"
        return f"{prefix} {super().__str__()}"


def redact_mcp_url(url: str | None) -> str | None:
    """Strip query/fragment and secret path tokens from an MCP URL for safe logging."""
    if not url:
        return url
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return "[redacted-url]"
    base = f"{parsed.scheme}://{parsed.netloc}"
    segments = [seg for seg in parsed.path.split("/") if seg]
    if len(segments) > 1 or parsed.query or parsed.fragment:
        prefix = f"/{segments[0]}/…" if segments else "/…"
        return f"{base}{prefix}"
    return f"{base}{parsed.path}"


@dataclass(frozen=True)
class McpServerSpec:
    """Connection parameters for one MCP server, secrets already resolved.

    Built in the composition root from a ``ResourceBinding`` (kind=``mcp_server``)
    plus platform credentials; core code must not log or display ``env`` /
    ``headers`` values.
    """

    slug: str
    transport: McpTransport
    command: tuple[str, ...] = ()
    url: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    tool_filter: tuple[str, ...] = ()
    timeout_ms: int = 30_000

    def cache_key(self) -> str:
        """Stable pool key: same slug + same effective config → same session."""
        payload = {
            "slug": self.slug,
            "transport": self.transport,
            "command": list(self.command),
            "url": self.url,
            "env": sorted(self.env.items()),
            "headers": sorted(self.headers.items()),
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        return f"{self.slug}:{digest[:16]}"

    def redacted(self) -> dict[str, Any]:
        """Log/UI-safe projection: secret-bearing maps and URL tokens are redacted."""
        return {
            "slug": self.slug,
            "transport": self.transport,
            "command": list(self.command),
            "url": redact_mcp_url(self.url),
            "env_keys": sorted(self.env),
            "header_keys": sorted(self.headers),
            "tool_filter": list(self.tool_filter),
            "timeout_ms": self.timeout_ms,
        }


@dataclass(frozen=True)
class McpToolDescriptor:
    """One remote tool as reported by ``tools/list``.

    ``read_only`` / ``destructive`` mirror MCP ``annotations.readOnlyHint`` /
    ``destructiveHint``; ``None`` means the server did not declare it, and the
    resolver must treat the tool as side-effecting.
    """

    remote_name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=lambda: {"type": "object"})
    read_only: bool | None = None
    destructive: bool | None = None
    title: str | None = None


@dataclass(frozen=True)
class McpDiscoveryResult:
    tools: tuple[McpToolDescriptor, ...] = ()
    server_name: str | None = None
    server_version: str | None = None
    protocol_version: str | None = None


McpContentType = Literal["text", "image", "audio", "resource"]


@dataclass(frozen=True)
class McpContentBlock:
    type: McpContentType
    text: str | None = None
    mime_type: str | None = None
    # base64 payload for image/audio; resource blobs are surfaced as text/uri only.
    data: str | None = None
    uri: str | None = None


@dataclass(frozen=True)
class McpCallResult:
    content: tuple[McpContentBlock, ...] = ()
    is_error: bool = False
    structured: dict[str, Any] | None = None

    def text(self) -> str:
        """Concatenate text blocks; non-text blocks become short placeholders."""
        parts: list[str] = []
        for block in self.content:
            if block.type == "text" and block.text:
                parts.append(block.text)
            elif block.type in {"image", "audio"}:
                parts.append(f"[{block.type}: {block.mime_type or 'binary'}]")
            elif block.type == "resource":
                label = block.uri or block.mime_type or "resource"
                parts.append(block.text if block.text else f"[resource: {label}]")
        return "\n".join(parts)


@runtime_checkable
class McpClientPort(Protocol):
    """Adapter contract; implementations must map SDK errors to ``McpClientError``.

    ``session_id`` is the Atlas chat id. Connections are pooled per
    ``(session_id, spec.cache_key())`` and must not be shared across chats.
    Omit it for one-shot work (health / admin catalog); those connections are
    discarded when the RPC returns. ``release_session`` drops every
    connection for one chat (call when the query ends).
    """

    async def discover(
        self, spec: McpServerSpec, *, session_id: str | None = None
    ) -> McpDiscoveryResult: ...

    async def call_tool(
        self,
        spec: McpServerSpec,
        remote_name: str,
        arguments: dict[str, Any],
        *,
        timeout_ms: int | None = None,
        session_id: str | None = None,
    ) -> McpCallResult: ...

    async def release(self, slug: str) -> None: ...

    async def release_session(self, session_id: str) -> None: ...

    async def close_all(self) -> None: ...
