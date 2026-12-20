"""Vector index with on-disk persistence for the UnifiedRetriever corpus.

Caches document embeddings keyed by (embedder.model_id, corpus fingerprint)
so repeated queries skip re-embedding unchanged corpora. Falls back to no
vector scoring when the Embedder has no synchronous entry point (degradation:
event-loop-only embedders stay BM25-only).
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from core.providers.embedder import Embedder
from core.retrieval.bm25_index import IndexedDoc


@dataclass
class VectorIndex:
    embedder: Embedder
    persist_path: Path | None = None
    _vectors: dict[str, list[float]] = field(default_factory=dict)
    _docs: dict[str, IndexedDoc] = field(default_factory=dict)

    @property
    def model_id(self) -> str:
        return getattr(self.embedder, "model_id", "unknown")

    def build(self, docs: list[IndexedDoc]) -> None:
        self._docs = {d.doc_id: d for d in docs}
        embed_sync = getattr(self.embedder, "embed_sync", None)
        if embed_sync is None:
            self._vectors = {}
            return
        # Reuse persisted vectors when the corpus + model unchanged.
        if self._load_if_valid(docs):
            return
        texts = [d.title + " " + d.content for d in docs]
        vecs = embed_sync(texts) if texts else []
        self._vectors = {d.doc_id: v for d, v in zip(docs, vecs, strict=False)}
        self._save()

    def _fingerprint(self, docs: list[IndexedDoc]) -> str:
        # Cheap, content-aware key: doc_id + length hash. Good enough to
        # invalidate on edit without hashing full bodies each build.
        parts = [f"{d.doc_id}:{len(d.content)}:{len(d.title)}" for d in docs]
        return "|".join(sorted(parts))

    def _load_if_valid(self, docs: list[IndexedDoc]) -> bool:
        if self.persist_path is None or not self.persist_path.exists():
            return False
        try:
            payload = json.loads(self.persist_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if payload.get("model_id") != self.model_id:
            return False
        if payload.get("fingerprint") != self._fingerprint(docs):
            return False
        vectors = payload.get("vectors", {})
        self._vectors = {k: list(v) for k, v in vectors.items()}
        return True

    def _save(self) -> None:
        if self.persist_path is None or not self._vectors:
            return
        self.persist_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "model_id": self.model_id,
            "fingerprint": self._fingerprint(list(self._docs.values())),
            "vectors": self._vectors,
        }
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.persist_path.parent,
                prefix=f".{self.persist_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(json.dumps(payload, ensure_ascii=False))
            os.replace(tmp_path, self.persist_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

    def search(self, query: str, top_k: int) -> list[tuple[str, float]]:
        if not self._vectors:
            return []
        embed_sync = getattr(self.embedder, "embed_sync", None)
        if embed_sync is None:
            return []
        query_vec = embed_sync([query])[0]
        scored = [(doc_id, _cosine(query_vec, vec)) for doc_id, vec in self._vectors.items()]
        scored.sort(key=lambda kv: kv[1], reverse=True)
        return scored[:top_k]

    def doc(self, doc_id: str) -> IndexedDoc | None:
        return self._docs.get(doc_id)


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=False))
    left_norm = math.sqrt(sum(a * a for a in left)) or 1.0
    right_norm = math.sqrt(sum(b * b for b in right)) or 1.0
    return dot / (left_norm * right_norm)
