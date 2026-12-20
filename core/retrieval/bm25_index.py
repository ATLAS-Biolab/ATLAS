"""BM25 index with on-disk persistence for the UnifiedRetriever corpus.

Zero external dependencies: BM25 scored inline, tokenizer is a regex that
treats latin/numeric runs as words and each CJK char as a token (jieba is an
optional upgrade path, degraded gracefully when absent).
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]")
_K1 = 1.5
_B = 0.75


@dataclass(frozen=True)
class IndexedDoc:
    """A retrievable document projected from skill/plugin/memory/workspace."""

    doc_id: str
    source: str
    title: str
    content: str
    uri: str


def tokenize(text: str) -> list[str]:
    return [m.group(0).lower() for m in _TOKEN_RE.finditer(text)]


@dataclass
class _CorpusStats:
    n_docs: int
    avgdl: float
    doc_len: dict[str, int]
    term_freqs: dict[str, dict[str, int]]
    doc_freq: dict[str, int]


@dataclass
class BM25Index:
    """BM25 over an in-memory corpus, persisted to disk keyed by corpus fingerprint."""

    persist_path: Path | None = None
    _stats: _CorpusStats = field(default_factory=lambda: _CorpusStats(0, 0.0, {}, {}, {}))
    _docs: dict[str, IndexedDoc] = field(default_factory=dict)

    def build(self, docs: list[IndexedDoc]) -> None:
        self._docs = {d.doc_id: d for d in docs}
        doc_len: dict[str, int] = {}
        term_freqs: dict[str, dict[str, int]] = {}
        doc_freq: dict[str, int] = {}
        total_len = 0
        for doc in docs:
            tokens = tokenize(doc.title + " " + doc.content)
            doc_len[doc.doc_id] = len(tokens)
            total_len += len(tokens)
            tf: dict[str, int] = {}
            for tok in tokens:
                tf[tok] = tf.get(tok, 0) + 1
            term_freqs[doc.doc_id] = tf
            for term in tf:
                doc_freq[term] = doc_freq.get(term, 0) + 1
        n = len(docs)
        self._stats = _CorpusStats(
            n_docs=n,
            avgdl=(total_len / n) if n else 0.0,
            doc_len=doc_len,
            term_freqs=term_freqs,
            doc_freq=doc_freq,
        )
        self._save()

    def _save(self) -> None:
        if self.persist_path is None:
            return
        self.persist_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "n_docs": self._stats.n_docs,
            "avgdl": self._stats.avgdl,
            "doc_len": self._stats.doc_len,
            "term_freqs": self._stats.term_freqs,
            "doc_freq": self._stats.doc_freq,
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

    def load(self, fingerprint: str) -> bool:
        if self.persist_path is None or not self.persist_path.exists():
            return False
        try:
            payload = json.loads(self.persist_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if payload.get("fingerprint") != fingerprint:
            return False
        self._stats = _CorpusStats(
            n_docs=payload["n_docs"],
            avgdl=payload["avgdl"],
            doc_len=payload["doc_len"],
            term_freqs=payload["term_freqs"],
            doc_freq=payload["doc_freq"],
        )
        return True

    def search(self, query: str, top_k: int) -> list[tuple[str, float]]:
        terms = tokenize(query)
        if not terms or not self._stats.n_docs:
            return []
        avgdl = self._stats.avgdl or 1.0
        scores: dict[str, float] = {}
        for term in set(terms):
            df = self._stats.doc_freq.get(term, 0)
            if not df:
                continue
            idf = math.log(1 + (self._stats.n_docs - df + 0.5) / (df + 0.5))
            for doc_id, tf in self._stats.term_freqs.items():
                f = tf.get(term, 0)
                if not f:
                    continue
                dl = self._stats.doc_len.get(doc_id, 0)
                denom = f + _K1 * (1 - _B + _B * (dl / avgdl))
                score = idf * (f * (_K1 + 1)) / denom
                scores[doc_id] = scores.get(doc_id, 0.0) + score
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        return ranked[:top_k]

    def doc(self, doc_id: str) -> IndexedDoc | None:
        return self._docs.get(doc_id)
