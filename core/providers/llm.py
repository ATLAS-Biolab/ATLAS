"""LLM provider port protocols."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class MessageRenderer(Protocol):
    """Render domain messages to provider wire format."""

    def render(self, messages: Sequence[Any]) -> list[dict[str, Any]]: ...


@runtime_checkable
class MessageParser(Protocol):
    """Parse provider response into domain structures."""

    def parse(self, raw: Any) -> dict[str, Any]: ...


@runtime_checkable
class LlmClient(Protocol):
    """Call an LLM backend; implementations injected at composition root."""

    async def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]: ...

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]: ...
