"""Composer @skill mention injection (full content or metadata)."""

from __future__ import annotations

from typing import Literal

from core.skills.models import SkillDocument, SkillMeta

SkillInjectMode = Literal["full", "metadata"]

DEFAULT_SKILL_INJECT_MODE: SkillInjectMode = "full"
# Hard cap for full-body mention injection (chars); overflow is truncated with a hint.
SKILL_MENTION_FULL_MAX_CHARS = 32_768


def normalize_skill_inject_mode(value: object | None) -> SkillInjectMode:
    text = str(value or "").strip().lower()
    if text == "metadata":
        return "metadata"
    return "full"


def format_skill_mention_injection(
    skill: SkillMeta,
    *,
    mode: SkillInjectMode = DEFAULT_SKILL_INJECT_MODE,
    max_chars: int = SKILL_MENTION_FULL_MAX_CHARS,
) -> tuple[str, str]:
    """Return ``(inject_system, inject_user)`` for a Composer skill mention.

    ``metadata`` only needs frontmatter (``SkillSummary``). ``full`` requires a
    ``SkillDocument`` so the Markdown body can be injected.
    """
    inject_system = f"[skill:{skill.skill_id}] {skill.name}"
    if mode == "metadata":
        blurb = (skill.description or "").strip() or "(no description)"
        inject_user = (
            f"{blurb}\n\n"
            f"Full instructions were not injected (inject_mode=metadata). "
            f'Call skill_get(skill_id="{skill.skill_id}") before following this skill.'
        )
        return inject_system, inject_user

    if not isinstance(skill, SkillDocument):
        raise TypeError("full mention injection requires SkillDocument")
    body = (skill.body or "").strip()
    header = f"<skill>\n<id>{skill.skill_id}</id>\n<name>{skill.name}</name>\n"
    if skill.description:
        header += f"<description>{skill.description.strip()}</description>\n"
    footer = "\n</skill>"
    overhead = len(header) + len(footer)
    budget = max(0, max_chars - overhead)
    if len(body) <= budget:
        inject_user = f"{header}{body}{footer}"
    else:
        clipped = body[: max(0, budget - 1)] + "…"
        inject_user = (
            f"{header}{clipped}{footer}\n"
            f"(Skill body truncated to {max_chars} chars; "
            f'call skill_get(skill_id="{skill.skill_id}") or file_read companions for the rest.)'
        )
    return inject_system, inject_user
