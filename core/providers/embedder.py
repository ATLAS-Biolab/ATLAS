"""Embedder Port for retrieval and future vector stores."""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class Embedder(Protocol):
    model_id: str

    async def embed(self, texts: list[str]) -> list[list[float]]: ...
