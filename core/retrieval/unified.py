"""Unified retriever for skills and workspace text.

Implements unified retrieval: BM25 + vector backends with on-disk persistence and
a hybrid blend. Keeps the legacy ``scope``/``limit`` call signature backward
compatible while exposing ``method``/``top_k``/``bm25_weight``/``vector_weight``.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from core.providers.embedder import Embedder
from core.retrieval.bm25_index import BM25Index, IndexedDoc
from core.retrieval.vector_index import VectorIndex
from core.skills import load_skills
from core.skills.models import SkillMeta
from core.tools.paths import WorkspaceScope, workspace_root


@dataclass(frozen=True)
class RetrievalHit:
    source: str
    title: str
    content: str
    score: float
    uri: str
    # Present when source == "skill" — canonical id for skill_get (do not infer from uri/title).
    skill_id: str | None = None


_INDEX_DIR = ".retrieval"
_USER_BUCKET_SEP = "__u_"
_METHOD_BM25 = "bm25"
_METHOD_VECTOR = "vector"
_METHOD_HYBRID = "hybrid"
_SKILL_ID_SEP_RE = re.compile(r"[\s_]+")


class UnifiedRetriever:
    def __init__(
        self,
        *,
        storage_root: str,
        embedder: Embedder | None = None,
    ) -> None:
        self._storage_root = storage_root
        self._embedder = embedder

    def search(
        self,
        query: str,
        *,
        scope: WorkspaceScope | None = None,
        user_id: str | None = None,
        top_k: int = 8,
        method: str = _METHOD_HYBRID,
        bm25_weight: float = 0.5,
        vector_weight: float = 0.5,
        limit: int | None = None,
        disabled_keys: Collection[str] | None = None,
        skills: Sequence[SkillMeta] | None = None,
    ) -> list[RetrievalHit]:
        if limit is not None:
            top_k = limit
        method = (
            method if method in (_METHOD_BM25, _METHOD_VECTOR, _METHOD_HYBRID) else _METHOD_HYBRID
        )
        # Load skills once for docs + ranking boosts (avoid double disk walk).
        if skills is None:
            skills = load_skills(
                self._storage_root, scope, user_id=user_id, disabled_keys=disabled_keys
            )
        # Literal skill_id (or space/underscore form) must beat BM25 overlap
        # with sibling skills, so lexical search alone often returns the wrong
        # skill when the user or prompt names the id literally.
        exact = _exact_skill_match(query, skills)
        if exact is not None:
            remaining = max(0, top_k - 1)
            rest = (
                self._ranked_hits(
                    query,
                    scope=scope,
                    user_id=user_id,
                    top_k=remaining + 4,
                    method=method,
                    bm25_weight=bm25_weight,
                    vector_weight=vector_weight,
                    skills=skills,
                )
                if remaining
                else []
            )
            hits = [
                RetrievalHit(
                    source="skill",
                    title=exact.name,
                    content=exact.description,
                    score=1.0,
                    uri=str(exact.path),
                    skill_id=exact.skill_id,
                )
            ]
            for hit in rest:
                if hit.skill_id == exact.skill_id:
                    continue
                hits.append(hit)
                if len(hits) >= top_k:
                    break
            return hits

        return self._ranked_hits(
            query,
            scope=scope,
            user_id=user_id,
            top_k=top_k,
            method=method,
            bm25_weight=bm25_weight,
            vector_weight=vector_weight,
            skills=skills,
        )

    def _ranked_hits(
        self,
        query: str,
        *,
        scope: WorkspaceScope | None,
        user_id: str | None,
        top_k: int,
        method: str,
        bm25_weight: float,
        vector_weight: float,
        skills: Sequence[SkillMeta],
    ) -> list[RetrievalHit]:
        docs = self._collect_docs(scope, user_id=user_id, skills=skills)
        if not docs:
            return []

        bm25 = BM25Index(persist_path=self._persist_path(scope, "bm25.json", user_id=user_id))
        bm25.build(docs)
        vector: VectorIndex | None = None
        if self._embedder is not None and method in (_METHOD_VECTOR, _METHOD_HYBRID):
            vector = VectorIndex(
                self._embedder,
                persist_path=self._persist_path(scope, "vectors.json", user_id=user_id),
            )
            vector.build(docs)

        if method in (_METHOD_BM25, _METHOD_HYBRID):
            bm25_scores = dict(bm25.search(query, top_k * 4))
        else:
            bm25_scores = {}
        vector_scores = dict(vector.search(query, top_k * 4)) if vector is not None else {}

        if method == _METHOD_BM25:
            ranked = self._normalize(bm25_scores)
        elif method == _METHOD_VECTOR:
            ranked = self._normalize(vector_scores)
        else:
            bm25_norm = self._normalize(bm25_scores)
            vec_norm = self._normalize(vector_scores)
            total_w = bm25_weight + vector_weight
            bw = bm25_weight / total_w if total_w else 0.5
            vw = vector_weight / total_w if total_w else 0.5
            keys = set(bm25_norm) | set(vec_norm)
            ranked = {k: bw * bm25_norm.get(k, 0.0) + vw * vec_norm.get(k, 0.0) for k in keys}

        ranked = self._apply_skill_boosts(ranked, scope, user_id=user_id, skills=skills)
        ranked_pairs = sorted(ranked.items(), key=lambda kv: kv[1], reverse=True)
        hits: list[RetrievalHit] = []
        for doc_id, score in ranked_pairs:
            if score <= 0:
                continue
            doc = bm25.doc(doc_id) or (vector.doc(doc_id) if vector else None)
            if doc is None:
                continue
            skill_id = None
            if doc.source == "skill" and doc.doc_id.startswith("skill:"):
                skill_id = doc.doc_id[len("skill:") :]
            hits.append(
                RetrievalHit(
                    source=doc.source,
                    title=doc.title,
                    content=doc.content,
                    score=score,
                    uri=doc.uri,
                    skill_id=skill_id,
                )
            )
            if len(hits) >= top_k:
                break
        return hits

    def _apply_skill_boosts(
        self,
        ranked: dict[str, float],
        scope: WorkspaceScope | None,
        *,
        user_id: str | None = None,
        skills: Sequence[SkillMeta] | None = None,
    ) -> dict[str, float]:
        """Skill ranking boosts from frontmatter `priority`."""
        if not any(doc_id.startswith("skill:") for doc_id in ranked):
            return ranked
        boosts = self._skill_boosts(scope, user_id=user_id, skills=skills)
        if not boosts:
            return ranked
        return {
            doc_id: score * (1.0 + boosts.get(doc_id[len("skill:") :], 0.0))
            if doc_id.startswith("skill:")
            else score
            for doc_id, score in ranked.items()
        }

    def _skill_boosts(
        self,
        scope: WorkspaceScope | None,
        *,
        user_id: str | None = None,
        skills: Sequence[SkillMeta] | None = None,
    ) -> dict[str, float]:
        skill_list = (
            list(skills)
            if skills is not None
            else load_skills(self._storage_root, scope, user_id=user_id)
        )
        boosts: dict[str, float] = {}
        for skill in skill_list:
            if skill.priority:
                # 每级 5%，上下限 ±50%，避免 priority 淹没相关性。
                boosts[skill.skill_id] = max(-0.5, min(0.5, skill.priority * 0.05))
        return boosts

    @staticmethod
    def _normalize(scores: dict[str, float]) -> dict[str, float]:
        if not scores:
            return {}
        top = max(scores.values())
        if top <= 0:
            return {}
        return {k: v / top for k, v in scores.items()}

    def _persist_path(
        self, scope: WorkspaceScope | None, name: str, *, user_id: str | None = None
    ) -> Path:
        bucket = "global" if scope is None else _scope_bucket(scope)
        # Private user skills are folded into the doc set → key the persisted
        # index by user too, so one user's skills never leak into another's
        # index for the same (shared) scope.
        if user_id and (scope is None or scope.kind != "user"):
            bucket = f"{bucket}{_USER_BUCKET_SEP}{_safe(user_id)}"
        return Path(self._storage_root) / _INDEX_DIR / bucket / name

    def _collect_docs(
        self,
        scope: WorkspaceScope | None,
        *,
        user_id: str | None = None,
        skills: Sequence[SkillMeta] | None = None,
    ) -> list[IndexedDoc]:
        docs: list[IndexedDoc] = []
        docs.extend(self._skill_docs(scope, user_id=user_id, skills=skills))
        if scope is not None:
            docs.extend(self._workspace_docs(scope))
        # Stable ordering → stable fingerprints.
        return sorted(docs, key=lambda d: d.doc_id)

    def _skill_docs(
        self,
        scope: WorkspaceScope | None,
        *,
        user_id: str | None = None,
        skills: Sequence[SkillMeta] | None = None,
    ) -> list[IndexedDoc]:
        skill_list = (
            list(skills)
            if skills is not None
            else load_skills(self._storage_root, scope, user_id=user_id)
        )
        out: list[IndexedDoc] = []
        for skill in skill_list:
            out.append(
                IndexedDoc(
                    doc_id=f"skill:{skill.skill_id}",
                    source="skill",
                    title=skill.name,
                    content=skill.description,
                    uri=str(skill.path),
                )
            )
        return out

    def _workspace_docs(self, scope: WorkspaceScope) -> list[IndexedDoc]:
        root = workspace_root(self._storage_root, scope)
        if not root.exists():
            return []
        out: list[IndexedDoc] = []
        for path in sorted(root.rglob("*")):
            if not path.is_file() or ".memory" in path.parts or ".retrieval" in path.parts:
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if not content.strip():
                continue
            rel = str(path.relative_to(root))
            out.append(
                IndexedDoc(
                    doc_id=f"workspace:{scope.kind}/{scope.id}/{rel}",
                    source="workspace",
                    title=rel,
                    content=content[:800],
                    uri=str(path),
                )
            )
        return out


def purge_scope_indexes(storage_root: str, scope: WorkspaceScope) -> int:
    """Remove a workspace's persisted indexes, including per-user variants.

    Buckets live under ``<storage_root>/.retrieval``, outside the workspace
    directory, so deleting a session or member disk does not reach them.
    """
    base = Path(storage_root).expanduser().resolve() / _INDEX_DIR
    if not base.is_dir():
        return 0
    bucket = _scope_bucket(scope)
    removed = 0
    for path in base.iterdir():
        if path.name == bucket or path.name.startswith(f"{bucket}{_USER_BUCKET_SEP}"):
            shutil.rmtree(path, ignore_errors=True)
            removed += 1
    return removed


def _scope_bucket(scope: WorkspaceScope) -> str:
    return f"{scope.kind}_{_safe(scope.id)}"


def _safe(value: str) -> str:
    digest = hashlib.sha1(value.encode("utf-8")).hexdigest()[:12]
    safe_chars = "".join(c if c.isalnum() else "_" for c in value)
    return f"{safe_chars[:24]}_{digest}"


def _exact_skill_match(query: str, skills: Sequence[SkillMeta]) -> SkillMeta | None:
    """Return the skill whose id equals the query (literal or space/underscore form)."""
    raw = str(query or "").strip()
    if not raw:
        return None
    by_id = {skill.skill_id: skill for skill in skills}
    if raw in by_id:
        return by_id[raw]
    normalized = _SKILL_ID_SEP_RE.sub("-", raw.lower()).strip("-")
    if not normalized:
        return None
    for skill_id, skill in by_id.items():
        if skill_id.lower() == normalized:
            return skill
    return None


__all__ = ["RetrievalHit", "UnifiedRetriever"]
