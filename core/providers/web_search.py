"""Web search provider port — pluggable backends for builtin ``web_search``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class SearchHit:
    title: str
    url: str
    snippet: str


@dataclass(frozen=True)
class WebSearchResult:
    """Provider outcome: structured hits and/or provider-native raw body."""

    hits: tuple[SearchHit, ...] = ()
    raw: str | None = None

    @classmethod
    def from_hits(cls, hits: list[SearchHit] | tuple[SearchHit, ...]) -> WebSearchResult:
        return cls(hits=tuple(hits))

    @classmethod
    def from_raw(cls, text: str) -> WebSearchResult:
        return cls(raw=text)


@runtime_checkable
class WebSearchClient(Protocol):
    """External web search; implementations live under ``web_search_clients``."""

    async def search(self, query: str, *, max_results: int = 5) -> WebSearchResult: ...
