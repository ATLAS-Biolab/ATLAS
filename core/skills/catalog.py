"""L1 skill metadata catalog for system prompts (Agent Skills progressive disclosure)."""

from __future__ import annotations

import heapq
import logging
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace

from core.config.models import (
    DEFAULT_SKILLS_CATALOG_CONTEXT_PERCENT,
    DEFAULT_SKILLS_CATALOG_DEFAULT_CHARS,
    DEFAULT_SKILLS_CATALOG_MAX_ENTRIES,
)
from core.skills.loader import load_skills
from core.skills.models import SkillMeta, SkillRef
from core.skills.resolver import layer_display_label
from core.tools.paths import WorkspaceScope

logger = logging.getLogger("atlas.skills.catalog")

# Soft entry cap. Bound skills are always kept even if > T.
CATALOG_MAX_ENTRIES = DEFAULT_SKILLS_CATALOG_MAX_ENTRIES
# L1 line display cap (full description may be longer on disk, up to DESCRIPTION_MAX).
DESCRIPTION_PROMPT_MAX_CHARS = 200

CHARS_PER_TOKEN = 4
CATALOG_CONTEXT_PERCENT = DEFAULT_SKILLS_CATALOG_CONTEXT_PERCENT
DEFAULT_CATALOG_CHARS = DEFAULT_SKILLS_CATALOG_DEFAULT_CHARS
DESC_SHRINK_STEP = 32
DESC_SHRINK_FLOOR = 24

# How-to-use discipline lives in the catalog block; keep platform
# Skills rules as a short pointer to avoid contradictory duplicate guidance.
_CATALOG_PREAMBLE = """[Available skills]
How to use skills:
1. When a task matches a skill description below, call skill_get(skill_id="...") in this
   turn using the listed skill name — or the explicit skill_id in parentheses when shown
   for disambiguation (you may load multiple skills). Follow the returned body before improvising.
2. After skill_get, use skill_root (under /skills/...) or companions[].workspace_path.
   Open companions with file_read; run scripts with bash/python after cd skill_root or via
   absolute /skills/... paths. Relative companion paths are relative to the skill directory,
   not /workspace. Do not rewrite companion scripts into /workspace.
3. Do not delegate reading SKILL.md to a subagent (delegate) for skills in this catalog;
   specialist subagents load their own bound skills directly.
4. Prefer executing scripts under the skill's scripts/ instead of pasting large script
   bodies into context.
5. Do not invent skill names or ids that are not listed. Do not use skill_get to list skills.
6. If a needed skill is missing from this catalog (or truncated), use skill_search
   (pass query=..., tag=..., layer=..., or query="" to browse), then call
   skill_get(skill_id=<hit.skill_id>) using the skill_id field on hits
   (never guess from title).

### Catalog"""

# Dedicated L1 preamble for agents running under skills_mode="explicit" (e.g. bound
# specialists): omits main-only delegation warnings and denied skill_search instructions.
_EXPLICIT_CATALOG_PREAMBLE = """[Available skills]
How to use bound skills:
1. Your role is explicitly bound to the skills listed below. When a subtask matches a
   skill description, call skill_get(skill_id="...") in this turn using the listed skill
   name — or the explicit skill_id in parentheses when shown for disambiguation (you may
   load multiple skills). Follow the returned SKILL.md before improvising.
2. After skill_get, use skill_root (under /skills/...) or companions[].workspace_path.
   Open companions with file_read; run scripts with bash/python after cd skill_root or via
   absolute /skills/... paths. Relative companion paths are relative to the skill directory,
   not /workspace. Do not rewrite companion scripts into /workspace.
3. Prefer executing scripts under the skill's scripts/ instead of pasting large script
   bodies into context.
4. Only the skills listed below are authorized for this agent. Do not invent skill names
   or ids that are not listed, and do not use skill_get to list skills.

### Catalog"""


@dataclass(frozen=True)
class SkillCatalogEntry:
    skill_id: str
    name: str
    description: str
    version: str
    priority: int = 0
    bound: bool = False
    layer: str = ""
    author: str = ""


@dataclass(frozen=True)
class SkillCatalogRender:
    text: str
    entries: tuple[SkillCatalogEntry, ...]
    shown: int
    total: int
    truncated: bool
    budget_chars: int
    budget_chars_used: int
    degradation_level: int
    mode: str = "catalog"
    over_budget: bool = False


def bound_ids_from_specs(specs: Sequence[str]) -> list[str]:
    """Extract resource ids from `id` / `id@constraint` specs (stable unique order)."""
    seen: set[str] = set()
    ordered: list[str] = []
    for spec in specs:
        ref = SkillRef.parse(str(spec))
        if not ref.resource_id or ref.resource_id in seen:
            continue
        seen.add(ref.resource_id)
        ordered.append(ref.resource_id)
    return ordered


def compute_catalog_budget_chars(
    *,
    context_window_tokens: int | None = None,
    override_chars: int | None = None,
    context_percent: float = CATALOG_CONTEXT_PERCENT,
    default_chars: int = DEFAULT_CATALOG_CHARS,
    chars_per_token: int = CHARS_PER_TOKEN,
) -> int:
    """Resolve L1 catalog character budget (How-to preamble not counted)."""
    if override_chars is not None and int(override_chars) > 0:
        return int(override_chars)
    if context_window_tokens is not None and int(context_window_tokens) > 0:
        raw = int(int(context_window_tokens) * chars_per_token * float(context_percent))
        return min(max(raw, 1), int(default_chars))
    return int(default_chars)


def build_skill_catalog_entries(
    skills: Sequence[SkillMeta],
    *,
    bound_ids: Sequence[str] = (),
    max_entries: int = CATALOG_MAX_ENTRIES,
) -> tuple[list[SkillCatalogEntry], bool, int]:
    """Build a deterministic L1 catalog candidate list (before budget degradation).

    Returns ``(entries, truncated, total_visible)``.
    Bound ids are always included (even if that exceeds *max_entries*); remaining
    slots are filled deterministically by ``(name.casefold(), skill_id)``.
    """
    by_id = {skill.skill_id: skill for skill in skills}
    bound_set = set(bound_ids)
    total_visible = len(set(by_id) | bound_set)

    bound_entries: list[SkillCatalogEntry] = []
    for skill_id in sorted(bound_ids):
        skill = by_id.get(skill_id)
        if skill is None:
            bound_entries.append(
                SkillCatalogEntry(
                    skill_id=skill_id,
                    name=skill_id,
                    description="",
                    version="",
                    priority=0,
                    bound=True,
                )
            )
        else:
            bound_entries.append(_entry_from_skill(skill, bound=True))

    unbound = [
        _entry_from_skill(skill, bound=False)
        for skill_id, skill in by_id.items()
        if skill_id not in bound_set
    ]
    unbound.sort(key=_entry_alpha_key)

    slots = max(0, max_entries - len(bound_entries))
    chosen_unbound = unbound[:slots]
    truncated = len(bound_entries) + len(unbound) > len(bound_entries) + len(chosen_unbound)
    return bound_entries + chosen_unbound, truncated, total_visible


def fit_catalog_to_budget(
    entries: Sequence[SkillCatalogEntry],
    *,
    budget_chars: int,
    total: int,
    truncated: bool = False,
    mode: str = "catalog",
    extra_ambiguous_names: Collection[str] = (),
    all_skills: Sequence[SkillMeta] | None = None,
) -> SkillCatalogRender:
    """Apply Level 0–3 degradation until catalog lines fit *budget_chars*."""
    if not entries:
        return SkillCatalogRender(
            text="",
            entries=(),
            shown=0,
            total=total,
            truncated=truncated,
            budget_chars=budget_chars,
            budget_chars_used=0,
            degradation_level=0,
            mode=mode,
        )

    working = list(entries)
    # Per-entry description display caps (Level 0/1).
    caps = {
        e.skill_id: min(DESCRIPTION_PROMPT_MAX_CHARS, len((e.description or "").strip()) or 0)
        for e in working
    }
    name_only = False
    level = 0

    extra_ambiguous = frozenset(name.strip().lower() for name in extra_ambiguous_names if name)

    ambiguous = _ambiguous_entry_names(working) | extra_ambiguous
    is_amb_flags = [_entry_is_ambiguous(entry, ambiguous) for entry in working]

    def _entry_line_len(idx: int, *, use_name_only: bool) -> int:
        entry = working[idx]
        if use_name_only:
            line = _format_entry_line(
                entry, description=None, name_only=True, ambiguous=is_amb_flags[idx]
            )
        else:
            raw = (entry.description or "").strip()
            blurb = _clip_description(raw, max_chars=max(caps.get(entry.skill_id, 0), 0))
            line = _format_entry_line(
                entry, description=blurb, name_only=False, ambiguous=is_amb_flags[idx]
            )
        return len(line) + 1

    line_lens = [_entry_line_len(i, use_name_only=False) for i in range(len(working))]
    used = sum(line_lens)

    if used > budget_chars:
        level = 1
        # Max-heap (unbound before bound, longest cap first, skill_id tie-break)
        # gives O((N + steps) log N) incremental budget fitting instead of O(N^2 * steps).
        heap: list[tuple[int, int, str, int]] = []
        for idx, entry in enumerate(working):
            cap = caps.get(entry.skill_id, 0)
            if (entry.description or "").strip() and cap > DESC_SHRINK_FLOOR:
                heapq.heappush(heap, (1 if entry.bound else 0, -cap, entry.skill_id, idx))
        while used > budget_chars and heap:
            bound_rank, _neg_cap, sid, idx = heapq.heappop(heap)
            new_cap = max(DESC_SHRINK_FLOOR, caps[sid] - DESC_SHRINK_STEP)
            caps[sid] = new_cap
            new_len = _entry_line_len(idx, use_name_only=False)
            used += new_len - line_lens[idx]
            line_lens[idx] = new_len
            if new_cap > DESC_SHRINK_FLOOR:
                heapq.heappush(heap, (bound_rank, -new_cap, sid, idx))

    if used > budget_chars:
        level = 2
        name_only = True
        line_lens = [_entry_line_len(i, use_name_only=True) for i in range(len(working))]
        used = sum(line_lens)

    if used > budget_chars:
        level = 3
        discard_indices = sorted(
            [i for i, e in enumerate(working) if not e.bound],
            key=lambda i: _entry_alpha_key(working[i]),
            reverse=True,
        )
        dropped: set[int] = set()
        for idx in discard_indices:
            if used <= budget_chars:
                break
            dropped.add(idx)
            truncated = True
            used -= line_lens[idx]
        if dropped:
            working = [entry for i, entry in enumerate(working) if i not in dropped]
            ambiguous = _ambiguous_entry_names(working) | extra_ambiguous
            used = sum(
                len(
                    _format_entry_line(
                        entry,
                        description=None,
                        name_only=True,
                        ambiguous=_entry_is_ambiguous(entry, ambiguous),
                    )
                )
                + 1
                for entry in working
            )

    over_budget = used > budget_chars
    if over_budget:
        logger.warning(
            "skills.catalog.render over_budget bound_only used=%s budget=%s",
            used,
            budget_chars,
        )

    # Apply shortened descriptions onto entries for the render snapshot.
    final_entries: list[SkillCatalogEntry] = []
    for entry in working:
        if name_only:
            final_entries.append(replace(entry, description=""))
        else:
            raw = (entry.description or "").strip()
            cap = max(0, caps.get(entry.skill_id, DESCRIPTION_PROMPT_MAX_CHARS))
            blurb = _clip_description(raw, max_chars=cap) if raw else ""
            display = "" if not raw else (blurb if blurb != "(no description)" else raw[:cap])
            final_entries.append(replace(entry, description=display if raw else ""))

    hidden_tags: list[tuple[str, int]] = []
    if all_skills is not None and len(final_entries) < total:
        from core.skills.search import summarize_hidden_tags

        hidden_tags = summarize_hidden_tags(
            all_skills,
            shown_ids={entry.skill_id for entry in final_entries},
        )

    show_footnote = truncated or len(final_entries) < total or level >= 1 or over_budget
    text = _assemble_prompt(
        final_entries,
        name_only=name_only,
        caps=caps,
        footnote=_footnote(
            shown=len(final_entries),
            total=total,
            level=level,
            over_budget=over_budget,
            hidden_tags=hidden_tags,
            mode=mode,
        )
        if show_footnote
        else None,
        extra_ambiguous_names=extra_ambiguous,
        mode=mode,
    )

    # Recompute used from actual catalog lines in text for accuracy.
    body_lines = [ln for ln in text.splitlines() if ln.startswith("- `")]
    used = _catalog_lines_chars(body_lines)

    render = SkillCatalogRender(
        text=text,
        entries=tuple(final_entries),
        shown=len(final_entries),
        total=total,
        truncated=truncated or len(final_entries) < total,
        budget_chars=budget_chars,
        budget_chars_used=used,
        degradation_level=level,
        mode=mode,
        over_budget=over_budget,
    )
    logger.info(
        "skills.catalog.render mode=%s total=%s shown=%s budget=%s used=%s "
        "level=%s truncated=%s over_budget=%s",
        render.mode,
        render.total,
        render.shown,
        render.budget_chars,
        render.budget_chars_used,
        render.degradation_level,
        render.truncated,
        render.over_budget,
    )
    return render


def render_skills_catalog(
    skills: Sequence[SkillMeta],
    *,
    bound_ids: Sequence[str] = (),
    max_entries: int = CATALOG_MAX_ENTRIES,
    budget_chars: int | None = None,
    context_window_tokens: int | None = None,
    catalog_context_percent: float = CATALOG_CONTEXT_PERCENT,
    catalog_default_chars: int = DEFAULT_CATALOG_CHARS,
    explicit: bool = False,
) -> SkillCatalogRender:
    """Deterministic L1 pipeline: soft T → budget degradation (cache-stable across turns)."""
    budget = compute_catalog_budget_chars(
        context_window_tokens=context_window_tokens,
        override_chars=budget_chars,
        context_percent=catalog_context_percent,
        default_chars=catalog_default_chars,
    )

    from core.skills.resolver import ambiguous_skill_names

    full_pool_ambiguous = ambiguous_skill_names(skills)
    entries, truncated, total = build_skill_catalog_entries(
        skills,
        bound_ids=bound_ids,
        max_entries=max_entries,
    )
    render = fit_catalog_to_budget(
        entries,
        budget_chars=budget,
        total=total,
        truncated=truncated,
        mode="explicit" if explicit else "catalog",
        extra_ambiguous_names=full_pool_ambiguous,
        all_skills=skills,
    )
    return render


def resolve_skills_catalog(
    storage_root: str,
    *,
    user_id: str | None = None,
    bound_specs: Sequence[str] = (),
    scope: WorkspaceScope | None = None,
    max_entries: int = CATALOG_MAX_ENTRIES,
    context_window_tokens: int | None = None,
    budget_chars: int | None = None,
    catalog_context_percent: float = CATALOG_CONTEXT_PERCENT,
    catalog_default_chars: int = DEFAULT_CATALOG_CHARS,
    disabled_keys: Collection[str] | None = None,
    skills: Sequence[SkillMeta] | None = None,
) -> SkillCatalogRender:
    """Load visible skills (or use pre-resolved DB summaries) and render L1."""
    loaded = (
        list(skills)
        if skills is not None
        else load_skills(storage_root, scope, user_id=user_id, disabled_keys=disabled_keys)
    )
    bound_ids = bound_ids_from_specs(bound_specs)
    return render_skills_catalog(
        loaded,
        bound_ids=bound_ids,
        max_entries=max_entries,
        budget_chars=budget_chars,
        context_window_tokens=context_window_tokens,
        catalog_context_percent=catalog_context_percent,
        catalog_default_chars=catalog_default_chars,
    )


def resolve_skills_prompt(
    storage_root: str,
    *,
    user_id: str | None = None,
    bound_specs: Sequence[str] = (),
    scope: WorkspaceScope | None = None,
    max_entries: int = CATALOG_MAX_ENTRIES,
    context_window_tokens: int | None = None,
    budget_chars: int | None = None,
    catalog_context_percent: float = CATALOG_CONTEXT_PERCENT,
    catalog_default_chars: int = DEFAULT_CATALOG_CHARS,
    disabled_keys: Collection[str] | None = None,
    skills: Sequence[SkillMeta] | None = None,
) -> str:
    """Load visible skills and render the L1 catalog for the main-session prompt."""
    return resolve_skills_catalog(
        storage_root,
        user_id=user_id,
        bound_specs=bound_specs,
        scope=scope,
        max_entries=max_entries,
        context_window_tokens=context_window_tokens,
        budget_chars=budget_chars,
        catalog_context_percent=catalog_context_percent,
        catalog_default_chars=catalog_default_chars,
        disabled_keys=disabled_keys,
        skills=skills,
    ).text


def _entry_from_skill(skill: SkillMeta, *, bound: bool) -> SkillCatalogEntry:
    return SkillCatalogEntry(
        skill_id=skill.skill_id,
        name=skill.name,
        description=skill.description,
        version=skill.version,
        priority=skill.priority,
        bound=bound,
        layer=str(getattr(skill, "layer", "") or ""),
        author=str(getattr(skill, "author", "") or ""),
    )


def _ambiguous_entry_names(entries: Sequence[SkillCatalogEntry]) -> set[str]:
    counts = Counter(
        (entry.name or "").strip().lower() for entry in entries if (entry.name or "").strip()
    )
    return {name for name, count in counts.items() if count > 1}


def _entry_is_ambiguous(entry: SkillCatalogEntry, ambiguous_names: set[str]) -> bool:
    key = (entry.name or "").strip().lower()
    return bool(key and key in ambiguous_names)


def _entry_alpha_key(entry: SkillCatalogEntry) -> tuple[str, str]:
    return ((entry.name or entry.skill_id).strip().casefold(), entry.skill_id)


def _format_entry_line(
    entry: SkillCatalogEntry,
    *,
    description: str | None = None,
    name_only: bool = False,
    ambiguous: bool = False,
) -> str:
    display = (entry.name or "").strip() or entry.skill_id
    disambig = ""
    if ambiguous:
        if entry.author:
            disambig = f" (`{entry.skill_id}`, by {entry.author})"
        else:
            disambig = f" (`{entry.skill_id}`)"
    bound_mark = " (bound)" if entry.bound else ""
    layer_label = layer_display_label(entry.layer)
    layer_tag = f" [{layer_label}]" if layer_label else ""
    header = f"- `{display}`{disambig}{bound_mark}{layer_tag}"
    if name_only:
        return header
    blurb = description if description is not None else _clip_description(entry.description)
    return f"{header}: {blurb}"


def _clip_description(description: str, *, max_chars: int = DESCRIPTION_PROMPT_MAX_CHARS) -> str:
    text = (description or "").strip()
    if not text:
        return "(no description)"
    if max_chars <= 0:
        return "(no description)"
    if len(text) <= max_chars:
        return text
    if max_chars == 1:
        return "…"
    return text[: max_chars - 1] + "…"


def _catalog_lines_chars(lines: Sequence[str]) -> int:
    if not lines:
        return 0
    return sum(len(line) + 1 for line in lines)


def _footnote(
    *,
    shown: int,
    total: int,
    level: int,
    over_budget: bool,
    hidden_tags: Sequence[tuple[str, int]] = (),
    mode: str = "catalog",
) -> str:
    flag = ", over_budget" if over_budget else ""
    tags_part = ""
    if shown < total and hidden_tags:
        summary = ", ".join(f"{tag}({count})" for tag, count in hidden_tags)
        tags_part = f"; hidden tags: {summary}"
    if mode == "explicit":
        return (
            f"(Bound skill catalog fitted to budget: shown={shown}/total={total}, "
            f"level={level}{flag}.)"
        )
    return (
        f"(Catalog fitted to budget: shown={shown}/total={total}, "
        f"level={level}{flag}{tags_part}; "
        'use skill_search(query=..., tag=...) or skill_search(query="") to discover others.)'
    )


def _assemble_prompt(
    entries: Sequence[SkillCatalogEntry],
    *,
    name_only: bool,
    caps: dict[str, int],
    footnote: str | None,
    extra_ambiguous_names: Collection[str] = (),
    mode: str = "catalog",
) -> str:
    ambiguous = _ambiguous_entry_names(entries) | frozenset(extra_ambiguous_names)
    preamble = _EXPLICIT_CATALOG_PREAMBLE if mode == "explicit" else _CATALOG_PREAMBLE
    lines = [preamble, ""]
    for entry in entries:
        is_amb = _entry_is_ambiguous(entry, ambiguous)
        if name_only:
            lines.append(_format_entry_line(entry, name_only=True, ambiguous=is_amb))
        else:
            raw = (entry.description or "").strip()
            cap = max(0, caps.get(entry.skill_id, DESCRIPTION_PROMPT_MAX_CHARS))
            blurb = _clip_description(raw, max_chars=cap)
            lines.append(
                _format_entry_line(entry, description=blurb, name_only=False, ambiguous=is_amb)
            )
    if footnote:
        lines.append("")
        lines.append(footnote)
    return "\n".join(lines)
