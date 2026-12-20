"""``FakeMcpClient`` — scripted ``McpClientPort`` test double.

Behaviour is fully deterministic and IO-free:

- ``tools`` maps ``slug`` → discovered descriptors.
- ``results`` maps ``(slug, remote_name)`` → ``McpCallResult`` or an exception
  to raise; unknown tools raise ``tool_not_found``.
- Every call / discover / release is recorded so tests can assert pooling and
  lifecycle invariants without touching a transport.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.providers.mcp import (
    McpCallResult,
    McpClientError,
    McpContentBlock,
    McpDiscoveryResult,
    McpServerSpec,
    McpToolDescriptor,
)


def text_result(text: str, *, is_error: bool = False) -> McpCallResult:
    return McpCallResult(content=(McpContentBlock(type="text", text=text),), is_error=is_error)


@dataclass
class FakeMcpClient:
    tools: dict[str, list[McpToolDescriptor]] = field(default_factory=dict)
    results: dict[tuple[str, str], McpCallResult | Exception] = field(default_factory=dict)
    # slug → exception raised by discover (simulates unreachable server)
    discover_failures: dict[str, Exception] = field(default_factory=dict)
    discover_calls: list[str] = field(default_factory=list)
    call_log: list[tuple[str, str, dict[str, Any], int | None]] = field(default_factory=list)
    released: list[str] = field(default_factory=list)
    released_sessions: list[str] = field(default_factory=list)
    closed: bool = False
    # Every spec seen, for asserting that secrets were resolved before reaching the port.
    specs_seen: list[McpServerSpec] = field(default_factory=list)

    async def discover(
        self, spec: McpServerSpec, *, session_id: str | None = None
    ) -> McpDiscoveryResult:
        del session_id
        self.specs_seen.append(spec)
        self.discover_calls.append(spec.slug)
        if spec.slug in self.discover_failures:
            raise self.discover_failures[spec.slug]
        return McpDiscoveryResult(
            tools=tuple(self.tools.get(spec.slug, [])),
            server_name=f"fake-{spec.slug}",
            server_version="0.0.0",
            protocol_version="2025-06-18",
        )

    async def call_tool(
        self,
        spec: McpServerSpec,
        remote_name: str,
        arguments: dict[str, Any],
        *,
        timeout_ms: int | None = None,
        session_id: str | None = None,
    ) -> McpCallResult:
        del session_id
        self.specs_seen.append(spec)
        self.call_log.append((spec.slug, remote_name, dict(arguments), timeout_ms))
        outcome = self.results.get((spec.slug, remote_name))
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is not None:
            return outcome
        if any(d.remote_name == remote_name for d in self.tools.get(spec.slug, [])):
            return text_result(f"fake {spec.slug}.{remote_name} ok")
        raise McpClientError("tool_not_found", f"unknown tool {remote_name}", slug=spec.slug)

    async def release(self, slug: str) -> None:
        self.released.append(slug)

    async def release_session(self, session_id: str) -> None:
        self.released_sessions.append(session_id)

    async def close_all(self) -> None:
        self.closed = True
