"""LLM streaming events for orchestration."""

from __future__ import annotations

from dataclasses import dataclass

from core.messages.parsed import RawResponse


@dataclass(frozen=True)
class StreamTextChunk:
    text: str


@dataclass(frozen=True)
class StreamToolStarted:
    """Tool name known from a stream delta — arguments may still be arriving."""

    tool_name: str


@dataclass(frozen=True)
class StreamRoundComplete:
    response: RawResponse
