"""Composer context injection for resolved mentions."""

from __future__ import annotations

from dataclasses import dataclass, field

from core.resources import ComposerMention, ResolvedMention, ResolvedToolBinding, ResourceResolver
from core.skills.models import SkillRequirement
from core.skills.session_tracker import InvokedSkill, invoked_from_skill_mention


@dataclass
class ComposerInjectionResult:
    """Aggregated injection data from resolved composer mentions."""

    system_fragments: list[str] = field(default_factory=list)
    user_fragments: list[str] = field(default_factory=list)
    cite_lines: list[str] = field(default_factory=list)
    invoke_bodies: list[str] = field(default_factory=list)
    extra_tools: list[str] = field(default_factory=list)
    tool_bindings: list[ResolvedToolBinding] = field(default_factory=list)
    denied_mentions: list[tuple[ComposerMention, str]] = field(default_factory=list)
    # Accepted mentions for UI projection (chips); never includes deny-listed ones.
    mentions: list[ComposerMention] = field(default_factory=list)
    # /skill full injects only; @skill cite does not record an invoke.
    invoked_skills: list[InvokedSkill] = field(default_factory=list)
    # skill_id -> declared `requires.resources[]` of every invoked skill (5.7f).
    # The session owner activates these (mount) and appends outcome lines.
    skill_requirements: dict[str, list[SkillRequirement]] = field(default_factory=dict)

    def add_hint_lines(self, lines: list[str]) -> None:
        """Append post-resolution lines (e.g. requirement outcomes) to the cite block."""
        for line in lines:
            if line and line not in self.cite_lines:
                self.cite_lines.append(line)
        self.user_fragments = [*self.cite_lines, *self.invoke_bodies]

    @property
    def is_empty(self) -> bool:
        return not (
            self.system_fragments
            or self.user_fragments
            or self.cite_lines
            or self.invoke_bodies
            or self.extra_tools
            or self.tool_bindings
            or self.denied_mentions
            or self.mentions
        )


class ComposerContextInjector:
    """Resolves composer mentions and aggregates injection content."""

    def __init__(self, resolver: ResourceResolver) -> None:
        self._resolver = resolver

    async def resolve_mentions(
        self,
        mentions: list[ComposerMention],
        *,
        workspace_scope,
        user_id: str,
        pack_credentials: dict[str, str] | None = None,
        session_id: str | None = None,
    ) -> ComposerInjectionResult:
        """Resolve all mentions and collect injection fragments."""
        result = ComposerInjectionResult()
        seen: set[tuple[str, str]] = set()
        for mention in mentions:
            key = (mention.id, mention.intent)
            if mention.id and key in seen:
                continue
            if mention.id:
                seen.add(key)
            resolved: ResolvedMention = await self._resolver.resolve(
                mention,
                workspace_scope=workspace_scope,
                user_id=user_id,
                pack_credentials=pack_credentials,
                session_id=session_id,
            )
            if resolved.denied:
                result.denied_mentions.append((mention, resolved.deny_reason or "access denied"))
                continue
            result.mentions.append(mention)
            _collect_resolved(result, resolved)
            for tool_name in resolved.extra_tools:
                if tool_name not in result.extra_tools:
                    result.extra_tools.append(tool_name)
            for binding in resolved.tool_bindings:
                if all(existing.name != binding.name for existing in result.tool_bindings):
                    result.tool_bindings.append(binding)
            if resolved.skill_requirements and resolved.skill_id:
                bucket = result.skill_requirements.setdefault(resolved.skill_id, [])
                for req in resolved.skill_requirements:
                    if req not in bucket:
                        bucket.append(req)
        result.user_fragments = [*result.cite_lines, *result.invoke_bodies]
        return result


def _append_cite_line(items: list[str], value: str) -> None:
    if not value:
        return
    tag = value.split("]", 1)[0] + "]" if value.startswith("[") else value
    for index, existing in enumerate(items):
        if existing.startswith(tag):
            if len(value) > len(existing):
                items[index] = value
            return
    items.append(value)


def _collect_resolved(result: ComposerInjectionResult, resolved: ResolvedMention) -> None:
    body = resolved.inject_user or ""
    invoked = invoked_from_skill_mention(resolved.inject_system, resolved.inject_user)
    if invoked is not None:
        if all(item.skill_id != invoked.skill_id for item in result.invoked_skills):
            result.invoked_skills.append(invoked)
            result.invoke_bodies.append(body)
        if resolved.inject_system:
            _append_cite_line(result.cite_lines, resolved.inject_system)
        return
    line = body or resolved.inject_system
    if line:
        _append_cite_line(result.cite_lines, line)
