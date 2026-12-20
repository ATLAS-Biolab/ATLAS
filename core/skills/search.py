"""Pure in-memory skill filtering and catalog browsing (zero IO, zero BM25/vectors).

Operates directly on the per-turn visible ``SkillMeta`` pool already resolved
from ``skill_catalog`` + ``user_skill_preferences``:
- Empty query or ``*`` lists matching skills in deterministic alphabetical order.
- Quoted phrases (``"molecular docking"``) and negated terms (``-draft``) are
  supported alongside case-insensitive substring matching for both English and
  Chinese queries.
- No arbitrary numeric scoring or priority weights: exact id/name hits come
  first, then name/tags/triggers hits, then description hits, with alphabetical
  tie-breaking.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from core.skills.models import SkillMeta
from core.skills.resolver import layer_display_label

DEFAULT_SEARCH_LIMIT = 20
MAX_SEARCH_LIMIT = 50
_ID_SEP_RE = re.compile(r"[\s_]+")
# Double-quote-only tokenizer: keeps scientific single-quote primes (5'-UTR, 2',3'-cGAMP)
# and backslashes intact instead of treating them as shell quotes/escapes.
_QUERY_TOKEN_RE = re.compile(r'-?"[^"]*"|\S+')


@dataclass(frozen=True)
class ParsedSkillQuery:
    positive: tuple[str, ...]
    negative: tuple[str, ...]
    exact_phrase: str
    list_all: bool


@dataclass(frozen=True)
class SkillSearchResult:
    items: tuple[SkillMeta, ...]
    total: int
    offset: int
    limit: int
    available_tags: tuple[tuple[str, int], ...] = ()


def parse_skill_search_query(query: str | None) -> ParsedSkillQuery:
    """Parse free-text query into positive/negative lowercase terms."""
    raw = str(query or "").strip()
    if not raw or raw == "*":
        return ParsedSkillQuery(positive=(), negative=(), exact_phrase="", list_all=True)
    positive: list[str] = []
    negative: list[str] = []
    for match in _QUERY_TOKEN_RE.finditer(raw):
        tok = match.group(0).strip()
        if not tok or tok == "*":
            continue
        is_neg = tok.startswith("-") and len(tok) > 1
        body = tok[1:] if is_neg else tok
        if len(body) >= 2 and body.startswith('"') and body.endswith('"'):
            body = body[1:-1]
        term = body.strip().lower()
        if not term or term == "*":
            continue
        if is_neg:
            negative.append(term)
        else:
            positive.append(term)
    if not positive and not negative:
        return ParsedSkillQuery(positive=(), negative=(), exact_phrase="", list_all=True)
    return ParsedSkillQuery(
        positive=tuple(positive),
        negative=tuple(negative),
        exact_phrase=" ".join(positive),
        list_all=not positive,
    )


def search_skills(
    skills: Sequence[SkillMeta],
    *,
    query: str | None = "",
    tag: str | None = None,
    layer: str | None = None,
    limit: int = DEFAULT_SEARCH_LIMIT,
    offset: int = 0,
) -> SkillSearchResult:
    """Filter, order, and paginate visible skills in memory without disk IO."""
    safe_limit = max(1, min(int(limit or DEFAULT_SEARCH_LIMIT), MAX_SEARCH_LIMIT))
    safe_offset = max(0, int(offset or 0))
    parsed = parse_skill_search_query(query)
    layer_filter = _normalize_layer_filter(layer)
    tag_filter = str(tag or "").strip().lower()

    filtered: list[SkillMeta] = []
    for skill in skills:
        if layer_filter and not _layer_matches(skill, layer_filter):
            continue
        if tag_filter and not _tag_matches(skill, tag_filter):
            continue
        if parsed.negative and _matches_any_term(skill, parsed.negative):
            continue
        filtered.append(skill)

    if parsed.list_all:
        ordered = sorted(filtered, key=_alpha_key)
    else:
        ordered = _match_and_order(filtered, parsed)

    tag_counts = _count_tags(ordered)
    page = tuple(ordered[safe_offset : safe_offset + safe_limit])
    return SkillSearchResult(
        items=page,
        total=len(ordered),
        offset=safe_offset,
        limit=safe_limit,
        available_tags=tuple(tag_counts[:15]),
    )


def summarize_hidden_tags(
    skills: Sequence[SkillMeta],
    *,
    shown_ids: Collection[str],
    max_tags: int = 15,
) -> list[tuple[str, int]]:
    """Return top ``(tag, count)`` pairs for visible skills omitted from L1."""
    shown = set(shown_ids)
    hidden = [skill for skill in skills if skill.skill_id not in shown]
    if not hidden or max_tags <= 0:
        return []
    return _count_tags(hidden)[:max_tags]


def _normalize_id(value: str) -> str:
    return _ID_SEP_RE.sub("-", value.strip().lower()).strip("-")


def _normalize_layer_filter(layer: str | None) -> str:
    raw = str(layer or "").strip().lower()
    if not raw:
        return ""
    aliases = {
        "平台": "platform",
        "个人": "user",
        "个人层": "user",
        "社区": "community",
        "社区层": "community",
        "插件": "plugin",
        "插件层": "plugin",
    }
    return aliases.get(raw, raw)


def _layer_matches(skill: SkillMeta, expected: str) -> bool:
    actual = str(getattr(skill, "layer", "") or "").strip().lower()
    if actual == expected:
        return True
    display = layer_display_label(actual).lower()
    return bool(display and display == expected)


def _tag_matches(skill: SkillMeta, expected: str) -> bool:
    return any(expected in str(item).strip().lower() for item in skill.tags or ())


def _searchable_fields(skill: SkillMeta) -> tuple[str, str, str, str]:
    sid = (skill.skill_id or "").strip().lower()
    name = (skill.name or "").strip().lower()
    meta = " ".join(
        [
            *(str(t).strip().lower() for t in (skill.tags or ())),
            *(str(t).strip().lower() for t in (skill.triggers or ())),
        ]
    )
    desc = (skill.description or "").strip().lower()
    return sid, name, meta, desc


def _matches_any_term(skill: SkillMeta, terms: Sequence[str]) -> bool:
    hay = " ".join(_searchable_fields(skill))
    return any(term in hay for term in terms)


def _match_bucket(skill: SkillMeta, parsed: ParsedSkillQuery, terms: Sequence[str]) -> int:
    sid, name, meta, _desc = _searchable_fields(skill)
    phrase = parsed.exact_phrase
    norm_phrase = _normalize_id(phrase)
    # Bucket 0: exact skill_id or exact name match (ignoring quotes and -exclude terms).
    if phrase and (
        sid == phrase or (norm_phrase and _normalize_id(sid) == norm_phrase) or name == phrase
    ):
        return 0
    # Bucket 1: matched in skill_id, name, tags, or triggers.
    header_hay = f"{sid} {name} {meta}"
    if any(term in header_hay for term in terms):
        return 1
    # Bucket 2: matched in description only.
    return 2


def _match_and_order(skills: Sequence[SkillMeta], parsed: ParsedSkillQuery) -> list[SkillMeta]:
    and_matches: list[tuple[int, str, str, SkillMeta]] = []
    or_matches: list[tuple[int, int, str, str, SkillMeta]] = []
    terms = parsed.positive
    for skill in skills:
        hay = " ".join(_searchable_fields(skill))
        matched = [term for term in terms if term in hay]
        if not matched:
            continue
        bucket = _match_bucket(skill, parsed, matched)
        name_key, id_key = _alpha_key(skill)
        if len(matched) == len(terms):
            and_matches.append((bucket, name_key, id_key, skill))
        else:
            or_matches.append((-len(matched), bucket, name_key, id_key, skill))

    if and_matches:
        and_matches.sort(key=lambda row: (row[0], row[1], row[2]))
        return [row[3] for row in and_matches]
    if len(terms) > 1 and or_matches:
        or_matches.sort(key=lambda row: (row[0], row[1], row[2], row[3]))
        return [row[4] for row in or_matches]
    return []


def _alpha_key(skill: SkillMeta) -> tuple[str, str]:
    return ((skill.name or skill.skill_id).strip().casefold(), skill.skill_id)


def _count_tags(skills: Sequence[SkillMeta]) -> list[tuple[str, int]]:
    counts: Counter[str] = Counter()
    canonical: dict[str, str] = {}
    for skill in skills:
        seen_in_skill: set[str] = set()
        for raw_tag in skill.tags or ():
            clean = str(raw_tag).strip()
            if not clean:
                continue
            key = clean.casefold()
            if key in seen_in_skill:
                continue
            seen_in_skill.add(key)
            canonical.setdefault(key, clean)
            counts[key] += 1
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [(canonical[key], count) for key, count in ranked]


__all__ = [
    "DEFAULT_SEARCH_LIMIT",
    "MAX_SEARCH_LIMIT",
    "ParsedSkillQuery",
    "SkillSearchResult",
    "parse_skill_search_query",
    "search_skills",
    "summarize_hidden_tags",
]
