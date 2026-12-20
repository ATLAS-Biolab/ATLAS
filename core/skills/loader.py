"""Load Atlas SKILL.md files from scoped storage."""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Collection
from pathlib import Path
from typing import Any

import yaml

from core.skills.models import (
    DEFAULT_SKILL_VERSION,
    SkillDocument,
    SkillRequirement,
    SkillSummary,
)
from core.skills.paths import (
    community_quarantine_root,
    community_skills_root,
    platform_disabled_skills_root,
    platform_skills_root,
)
from core.skills.settings import setting_key_for_skill_root
from core.tools.paths import (
    WorkspaceScope,
    workspace_root,
)

# Per-file parse cache for list() / load_skill_summary only (SkillSummary).
# load_skill_file (get) always reads the full SKILL.md and never stores body.
# Directory listing is NOT cached — load_skills still globs so add/remove show
# up next turn.
PARSE_CACHE_MAX_ENTRIES = 256
# Stop reading SKILL.md for list() once the closing frontmatter fence is seen.
FRONTMATTER_PREFIX_MAX_CHARS = 16_384
_ParseCacheEntry = tuple[int, int, SkillSummary]
_parse_cache: OrderedDict[str, _ParseCacheEntry] = OrderedDict()
_parse_cache_lock = threading.Lock()


def discover_skill_roots(
    storage_root: str,
    scope: WorkspaceScope | None = None,
    *,
    user_id: str | None = None,
    extra_roots: Collection[Path | str] | None = None,
    include_disabled: bool = False,
) -> list[Path]:
    """Skill roots in **descending precedence** (highest-priority first).

    Precedence (aligned with ``core.skills.resolver.LAYER_PRIORITY``,
    and ``core.skills.visibility``):
    ``user > platform > plugin`` (enabled plugin packs).
    When *include_disabled* is True (Admin only), quarantined
    ``skills/platform-disabled`` is also included.
    Both consumers resolve *first match wins*, so a user fork of ``id``
    overrides the platform skill of the same ``id`` uniformly in
    ``load_skills`` and in ``skill_get`` resolution.
    """
    roots: list[Path] = []
    # 用户私有/fork 层（最高优先级）：跨该用户所有会话/项目均可发现，不受当前
    # workspace scope 是否为用户个人区影响。
    if user_id:
        user_root = workspace_root(storage_root, WorkspaceScope(kind="user", id=user_id))
        roots.append(user_root / "skills")
    # 项目内 /workspace/skills 与 /shared/skills 均仅为普通文件，不作为技能层。
    # 无项目会话沿用各自工作区根。
    if scope is not None and scope.kind not in {"local_root", "member", "project"}:
        roots.append(workspace_root(storage_root, scope) / "skills")
    # 平台层（高于外部插件包，低于 user，对齐）。
    roots.append(platform_skills_root(storage_root))
    if include_disabled:
        roots.append(platform_disabled_skills_root(storage_root))
    for extra in extra_roots or ():
        roots.append(Path(extra))
    # De-duplicate while preserving order.
    seen: set[Path] = set()
    unique: list[Path] = []
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        unique.append(root)
    return unique


def _layer_for_skill_root(
    root: Path,
    *,
    storage_root: str,
    user_id: str | None = None,
    extra_roots: Collection[Path | str] | None = None,
) -> str:
    resolved = root.resolve()
    if user_id:
        user_skills = (
            workspace_root(storage_root, WorkspaceScope(kind="user", id=user_id)) / "skills"
        ).resolve()
        if resolved == user_skills or user_skills in resolved.parents:
            return "user"
    extra_resolved = {Path(item).resolve() for item in (extra_roots or ())}
    if resolved in extra_resolved:
        return "plugin"
    for comm_dir in (
        community_skills_root(storage_root).resolve(),
        community_quarantine_root(storage_root).resolve(),
    ):
        if resolved == comm_dir or comm_dir in resolved.parents:
            return "community"
    for pdir in (
        platform_skills_root(storage_root).resolve(),
        platform_disabled_skills_root(storage_root).resolve(),
    ):
        if resolved == pdir or pdir in resolved.parents:
            return "platform"
    if "plugins" in resolved.parts:
        return "plugin"
    return "platform"


def load_skills(
    storage_root: str,
    scope: WorkspaceScope | None = None,
    *,
    user_id: str | None = None,
    disabled_keys: Collection[str] | None = None,
    include_disabled: bool = False,
    extra_roots: Collection[Path | str] | None = None,
) -> list[SkillSummary]:
    """Discover visible skills (list): frontmatter summaries, no SKILL.md body."""
    # Roots are ordered highest-precedence first → keep the first occurrence of
    # each skill_id so user/project layers override the platform layer.
    disabled = frozenset(disabled_keys or ())
    skills: dict[str, SkillSummary] = {}
    from dataclasses import replace

    from core.providers.plugin_packs import (
        allow_pack_skill_from_root,
        get_pack_ownership_index,
    )

    ownership = get_pack_ownership_index()
    owned, retired = ownership.claimed_skill_ids, ownership.retired_skill_ids
    for root in discover_skill_roots(
        storage_root,
        scope,
        user_id=user_id,
        extra_roots=extra_roots,
        include_disabled=include_disabled,
    ):
        if not root.exists():
            continue
        root_layer = _layer_for_skill_root(
            root,
            storage_root=storage_root,
            user_id=user_id,
            extra_roots=extra_roots,
        )
        for path in sorted(root.glob("*/SKILL.md")):
            folder_id = path.parent.name
            if not allow_pack_skill_from_root(
                folder_id, root, extra_roots, owned=owned, retired=retired
            ):
                continue
            skill = load_skill_summary(path)
            if not allow_pack_skill_from_root(
                skill.skill_id, root, extra_roots, owned=owned, retired=retired
            ):
                continue
            if skill.visibility != "public":
                continue
            if disabled:
                key = setting_key_for_skill_root(
                    root, skill.skill_id, storage_root=storage_root, user_id=user_id
                )
                if key in disabled:
                    continue
            if not skill.layer:
                skill = replace(skill, layer=root_layer)
            skills.setdefault(skill.skill_id, skill)
    return list(skills.values())


def invalidate_skill_parse_cache(path: Path | None = None) -> None:
    """Drop cached parses. ``path=None`` clears the whole process cache."""
    with _parse_cache_lock:
        if path is None:
            _parse_cache.clear()
            return
        key = _cache_key(Path(path))
        if key is not None:
            _parse_cache.pop(key, None)


def load_skill_summary(path: Path) -> SkillSummary:
    """Parse YAML frontmatter from a SKILL.md without loading the Markdown body."""
    source = Path(path)
    fingerprint = _file_fingerprint(source)
    if fingerprint is not None:
        cached = _cache_get(fingerprint[0], fingerprint[1], fingerprint[2])
        if cached is not None:
            return cached
    text, complete = _read_frontmatter_prefix(source)
    if not complete:
        text = _read_skill_markdown(source)
    frontmatter, _body = _split_frontmatter(text)
    resolved = _resolved_path(source) or source
    summary = _summary_from_frontmatter(frontmatter, path=resolved)
    post = _file_fingerprint(resolved)
    if post is not None:
        _cache_put(post[0], post[1], post[2], summary)
    return summary


def load_skill_file(path: Path) -> SkillDocument:
    """Read and parse one full SKILL.md (get). Never caches the Markdown body."""
    source = Path(path)
    text = _read_skill_markdown(source)
    resolved = _resolved_path(source) or source
    return parse_skill_document(text, path=resolved)


def parse_skill_document(text: str, *, path: Path) -> SkillDocument:
    """Parse SKILL.md text into a SkillDocument (no disk read; validation-safe).

    ``path`` supplies the fallback ``skill_id`` (parent dir name) and is stored
    on the returned document; callers may pass a not-yet-written target path.
    """
    frontmatter, body = _split_frontmatter(text)
    summary = _summary_from_frontmatter(frontmatter, path=path)
    return SkillDocument(
        skill_id=summary.skill_id,
        name=summary.name,
        description=summary.description,
        body=body.strip(),
        path=summary.path,
        tags=summary.tags,
        version=summary.version,
        forked_from=summary.forked_from,
        priority=summary.priority,
        triggers=summary.triggers,
        visibility=summary.visibility,
        requires=summary.requires,
    )


def _read_frontmatter_prefix(
    path: Path,
    *,
    max_chars: int = FRONTMATTER_PREFIX_MAX_CHARS,
) -> tuple[str, bool]:
    """Read YAML frontmatter only. ``complete=False`` means the cap was hit first."""
    with path.open(encoding="utf-8") as handle:
        first = handle.readline()
        if first.strip() != "---":
            return "", True
        chunks = [first]
        chars = len(first)
        while chars < max_chars:
            line = handle.readline()
            if not line:
                return "".join(chunks), True
            chunks.append(line)
            chars += len(line)
            if line.strip() == "---":
                return "".join(chunks), True
    return "".join(chunks), False


def _summary_from_frontmatter(frontmatter: dict[str, Any], *, path: Path) -> SkillSummary:
    skill_id = str(frontmatter.get("id") or path.parent.name).strip() or path.parent.name
    name = str(frontmatter.get("name") or "").strip() or skill_id
    description = str(frontmatter.get("description") or frontmatter.get("when_to_use") or "")
    tags_raw = frontmatter.get("tags") or []
    tags = [str(item) for item in tags_raw] if isinstance(tags_raw, list) else []
    triggers_raw = frontmatter.get("triggers") or []
    triggers = [str(item) for item in triggers_raw] if isinstance(triggers_raw, list) else []
    version = str(frontmatter.get("version") or DEFAULT_SKILL_VERSION)
    forked_from = str(frontmatter.get("forked_from") or "").strip() or None
    visibility = str(frontmatter.get("visibility") or "public").strip().lower()
    try:
        priority = int(frontmatter.get("priority") or 0)
    except (TypeError, ValueError):
        priority = 0
    return SkillSummary(
        skill_id=skill_id,
        name=name,
        description=description,
        path=path,
        tags=tags,
        version=version,
        forked_from=forked_from,
        priority=priority,
        triggers=triggers,
        visibility=visibility,
        requires=parse_skill_requirements(frontmatter.get("requires")),
    )


def parse_skill_requirements(raw: Any) -> list[SkillRequirement]:
    """Parse ``requires.resources[]`` leniently; the validator reports bad entries.

    Accepted item shapes::

        requires:
          resources:
            - mcp_server:github                # "<kind>:<slug>" shorthand
            - kind: mcp_server                 # mapping form
              slug: github
              optional: true
              reason: needed for PR lookups

    Unparseable items are kept with an empty ``slug`` / ``kind`` so
    ``validate_skill_document`` can point at them instead of silently dropping.
    """
    if not isinstance(raw, dict):
        return []
    items = raw.get("resources")
    if not isinstance(items, list):
        return []
    out: list[SkillRequirement] = []
    seen: set[str] = set()
    for item in items:
        req = _requirement_from_item(item)
        if req is None or req.spec in seen:
            continue
        seen.add(req.spec)
        out.append(req)
    return out


def _requirement_from_item(item: Any) -> SkillRequirement | None:
    if isinstance(item, str):
        text = item.strip()
        if not text:
            return None
        kind, sep, slug = text.partition(":")
        if not sep:
            # Bare slug: assume the only activatable kind so authors can write
            # `- github`; validator still checks the slug shape.
            return SkillRequirement(kind="mcp_server", slug=kind.strip())
        return SkillRequirement(kind=kind.strip().lower(), slug=slug.strip())
    if isinstance(item, dict):
        kind = str(item.get("kind") or "mcp_server").strip().lower()
        slug = str(item.get("slug") or "").strip()
        reason = str(item.get("reason") or "").strip()
        return SkillRequirement(
            kind=kind, slug=slug, optional=bool(item.get("optional", False)), reason=reason
        )
    return None


def _read_skill_markdown(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _resolved_path(path: Path) -> Path | None:
    try:
        return path.expanduser().resolve()
    except OSError:
        return None


def _cache_key(path: Path) -> str | None:
    resolved = _resolved_path(path)
    return None if resolved is None else str(resolved)


def _file_fingerprint(path: Path) -> tuple[str, int, int] | None:
    """Return ``(cache_key, mtime_ns, size)`` or None if the file is unreadable."""
    key = _cache_key(path)
    if key is None:
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    return key, int(stat.st_mtime_ns), int(stat.st_size)


def _cache_get(key: str, mtime_ns: int, size: int) -> SkillSummary | None:
    with _parse_cache_lock:
        entry = _parse_cache.get(key)
        if entry is None:
            return None
        cached_mtime, cached_size, summary = entry
        if cached_mtime != mtime_ns or cached_size != size:
            return None
        _parse_cache.move_to_end(key)
        return summary


def _cache_put(key: str, mtime_ns: int, size: int, summary: SkillSummary) -> None:
    with _parse_cache_lock:
        _parse_cache[key] = (mtime_ns, size, summary)
        _parse_cache.move_to_end(key)
        while len(_parse_cache) > PARSE_CACHE_MAX_ENTRIES:
            _parse_cache.popitem(last=False)


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    data = yaml.safe_load(parts[1]) or {}
    return (data if isinstance(data, dict) else {}), parts[2]
