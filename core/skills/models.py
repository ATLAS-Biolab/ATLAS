"""Atlas SKILL.md models."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

DEFAULT_SKILL_VERSION = "0.1.0"
DEFAULT_SKILL_VISIBILITY = "public"
SKILL_VISIBILITIES = frozenset({"public"})
# `requires.resources[].kind` values the runtime knows how to activate.
SKILL_REQUIREMENT_KINDS = frozenset({"mcp_server"})


@dataclass(frozen=True)
class SkillRequirement:
    """One `requires.resources[]` entry: a catalog resource this skill leans on.

    `slug` is the ResourceBinding slug (not an id) so the same SKILL.md works on
    every deployment that registers a resource under that slug. `optional`
    requirements only produce a hint when missing; required ones are surfaced as
    a structured warning. Only `mcp_server` is activatable in v1.
    """

    kind: str
    slug: str
    optional: bool = False
    reason: str = ""

    @property
    def spec(self) -> str:
        return f"{self.kind}:{self.slug}"


class SkillMeta(Protocol):
    """Frontmatter fields shared by list summaries and full documents."""

    skill_id: str
    name: str
    description: str
    path: Path
    tags: list[str]
    version: str
    visibility: str
    forked_from: str | None
    priority: int
    triggers: list[str]
    requires: list[SkillRequirement]


@dataclass(frozen=True)
class SkillSummary:
    """L1 list() result: YAML frontmatter only, no SKILL.md body."""

    skill_id: str
    name: str
    description: str
    path: Path
    tags: list[str] = field(default_factory=list)
    version: str = DEFAULT_SKILL_VERSION
    visibility: str = DEFAULT_SKILL_VISIBILITY
    forked_from: str | None = None
    priority: int = 0
    triggers: list[str] = field(default_factory=list)
    requires: list[SkillRequirement] = field(default_factory=list)
    layer: str = ""
    author: str = ""


@dataclass(frozen=True)
class SkillDocument:
    skill_id: str
    name: str
    description: str
    body: str
    path: Path
    tags: list[str] = field(default_factory=list)
    version: str = DEFAULT_SKILL_VERSION
    # public: normal user/runtime surfaces; internal: exact platform backend use only.
    visibility: str = DEFAULT_SKILL_VISIBILITY
    # fork 溯源：`public/<id>@<v>` 或 `community/<id>@<v>`（仅用户层 fork 有）。
    forked_from: str | None = None
    # 检索排序权重（越大越优先，参与 UnifiedRetriever 技能排序）。
    priority: int = 0
    # 触发词列表，用于自动匹配注入对话上下文。
    triggers: list[str] = field(default_factory=list)
    # 声明式资源依赖（`requires.resources[]`），激活技能时按 slug 解析并挂载（5.7f）。
    requires: list[SkillRequirement] = field(default_factory=list)
    layer: str = ""
    author: str = ""

    def searchable_text(self) -> str:
        return "\n".join([self.name, self.description, " ".join(self.tags), self.body])


def as_skill_summary(skill: SkillMeta) -> SkillSummary:
    """Copy frontmatter fields; SkillSummary is returned as-is."""
    if isinstance(skill, SkillSummary):
        return skill
    return SkillSummary(
        skill_id=skill.skill_id,
        name=skill.name,
        description=skill.description,
        path=skill.path,
        tags=list(skill.tags),
        version=skill.version,
        visibility=skill.visibility,
        forked_from=skill.forked_from,
        priority=skill.priority,
        triggers=list(skill.triggers),
        requires=list(skill.requires),
        layer=str(getattr(skill, "layer", "") or ""),
        author=str(getattr(skill, "author", "") or ""),
    )


@dataclass(frozen=True)
class SkillRef:
    """Versioned skill dependency: `resource_id[@constraint]`。"""

    resource_id: str
    version_constraint: str = ""

    @classmethod
    def parse(cls, spec: str) -> SkillRef:
        text = str(spec or "").strip()
        if "@" in text:
            resource_id, constraint = text.split("@", 1)
            return cls(resource_id=resource_id.strip(), version_constraint=constraint.strip())
        return cls(resource_id=text)

    def spec(self) -> str:
        if self.version_constraint:
            return f"{self.resource_id}@{self.version_constraint}"
        return self.resource_id


@dataclass(frozen=True, slots=True)
class SkillVisibilityScope:
    """Resolved per-turn skill visibility sets for sandbox mounts and host path guards."""

    enabled_user_ids: frozenset[str] = frozenset()
    disabled_user_ids: frozenset[str] = frozenset()
    visible_platform_ids: frozenset[str] = frozenset()
    disabled_platform_ids: frozenset[str] = frozenset()
    enabled_community_ids: frozenset[str] = frozenset()
    # Dedicated private agent skills (strict opt-in; empty for primary and unbound agents).
    agent_skill_ids: frozenset[str] = frozenset()
    # Plugin skill pack names explicitly bound in strict_allowlist mode (empty = none).
    allowed_plugin_packs: frozenset[str] = frozenset()
    # When True (subagents under skills_mode="explicit" or "none"),
    # /skills mounts and host path guards use strict opt-in allowlists.
    strict_allowlist: bool = False
