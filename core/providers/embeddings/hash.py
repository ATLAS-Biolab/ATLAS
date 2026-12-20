"""Deterministic hash embedder for dev and tests."""

from __future__ import annotations

import hashlib
import math


class HashEmbedder:
    model_id = "hash-embed-v1"

    def __init__(self, *, dimensions: int = 64) -> None:
        self._dimensions = dimensions

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return self.embed_sync(texts)

    def embed_sync(self, texts: list[str]) -> list[list[float]]:
        return [_hash_vector(text, self._dimensions) for text in texts]


def _hash_vector(text: str, dimensions: int) -> list[float]:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    values: list[float] = []
    for index in range(dimensions):
        byte = digest[index % len(digest)]
        values.append((byte / 127.5) - 1.0)
    norm = math.sqrt(sum(value * value for value in values)) or 1.0
    return [value / norm for value in values]
