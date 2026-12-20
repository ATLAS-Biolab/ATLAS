"""Skill quality validation.

Validates SkillDocument against structural rules before install/promote.
Issues are categorized as error (blocks install), warning, or info.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from core.skills.models import SKILL_REQUIREMENT_KINDS, SKILL_VISIBILITIES, SkillDocument


@dataclass(frozen=True)
class ValidationIssue:
    level: str  # "error", "warning", "info"
    field: str
    message: str


class SkillValidationError(ValueError):
    """Raised when validation produces errors."""

    def __init__(self, issues: list[ValidationIssue]) -> None:
        self.issues = issues
        errors = [i for i in issues if i.level == "error"]
        super().__init__("; ".join(i.message for i in errors) if errors else "validation failed")


_ID_PATTERN = re.compile(r"^[a-z0-9_-]+$")
_VERSION_PATTERN = re.compile(r"^\d+\.\d+(\.\d+)?(-[\w.]+)?$")
DESCRIPTION_MAX_CHARS = 1024
# Soft authoring guidance; warnings only.
BODY_LINE_SOFT_MAX = 500
_FUZZY_SKILL_IDS = frozenset(
    {"helper", "helpers", "utils", "util", "misc", "temp", "tmp", "test", "foo", "bar"}
)


def validate_skill_document(
    skill: SkillDocument,
    *,
    require_description: bool = False,
) -> list[ValidationIssue]:
    """Validate a SkillDocument and return a list of issues.

    Parameters:
        skill: SkillDocument to validate
        require_description: if True, missing description is an error
            (install/update paths should pass True)
    """
    issues: list[ValidationIssue] = []

    # skill_id: required, format [a-z0-9_-]+, max 64 chars
    if not skill.skill_id:
        issues.append(ValidationIssue("error", "skill_id", "skill_id is required"))
    elif not _ID_PATTERN.match(skill.skill_id):
        issues.append(
            ValidationIssue(
                "error",
                "skill_id",
                "skill_id must match [a-z0-9_-]+",
            )
        )
    elif len(skill.skill_id) > 64:
        issues.append(ValidationIssue("error", "skill_id", "skill_id must be ≤ 64 characters"))

    # name: required
    if not skill.name:
        issues.append(ValidationIssue("error", "name", "name is required"))

    # body: non-empty
    if not skill.body or not skill.body.strip():
        issues.append(ValidationIssue("error", "body", "body must not be empty"))

    # description: warning if missing (or error if require_description); hard max 1024
    if not skill.description:
        level = "error" if require_description else "warning"
        msg = "description is required" if require_description else "description is recommended"
        issues.append(ValidationIssue(level, "description", msg))
    elif len(skill.description) > DESCRIPTION_MAX_CHARS:
        issues.append(
            ValidationIssue(
                "error",
                "description",
                f"description must be ≤ {DESCRIPTION_MAX_CHARS} characters",
            )
        )
    elif _is_mostly_ascii(skill.description) and "use when" not in skill.description.casefold():
        issues.append(
            ValidationIssue(
                "warning",
                "description",
                "prefer '{what}. Use when {scene}.' so Catalog routing matches WHEN",
            )
        )

    if skill.skill_id and skill.skill_id.casefold() in _FUZZY_SKILL_IDS:
        issues.append(
            ValidationIssue(
                "warning",
                "skill_id",
                f"skill_id '{skill.skill_id}' is too generic; prefer a specific kebab-case id",
            )
        )

    body_lines = len((skill.body or "").splitlines())
    if body_lines > BODY_LINE_SOFT_MAX:
        issues.append(
            ValidationIssue(
                "warning",
                "body",
                f"body has {body_lines} lines; prefer <{BODY_LINE_SOFT_MAX} and move detail to "
                "references/ or scripts/",
            )
        )

    # triggers: format check (non-empty strings)
    if skill.triggers:
        for i, trigger in enumerate(skill.triggers):
            if not trigger or not isinstance(trigger, str) or not trigger.strip():
                issues.append(
                    ValidationIssue(
                        "warning",
                        "triggers",
                        f"trigger[{i}] is empty or invalid",
                    )
                )

    # version: semver-like check
    if skill.version and not _VERSION_PATTERN.match(skill.version):
        issues.append(
            ValidationIssue(
                "warning",
                "version",
                f"version '{skill.version}' doesn't look like semver",
            )
        )

    if skill.visibility not in SKILL_VISIBILITIES:
        issues.append(
            ValidationIssue(
                "error",
                "visibility",
                "visibility must be 'public'",
            )
        )

    # requires.resources[]: kind must be activatable, slug must be a resource slug.
    for i, req in enumerate(skill.requires):
        field = f"requires.resources[{i}]"
        if req.kind not in SKILL_REQUIREMENT_KINDS:
            issues.append(
                ValidationIssue(
                    "error",
                    field,
                    f"unsupported requirement kind '{req.kind}'; "
                    f"allowed: {', '.join(sorted(SKILL_REQUIREMENT_KINDS))}",
                )
            )
        if not req.slug or not _ID_PATTERN.match(req.slug):
            issues.append(
                ValidationIssue(
                    "error",
                    field,
                    "requirement slug is required and must match [a-z0-9_-]+",
                )
            )

    return issues


def has_errors(issues: list[ValidationIssue]) -> bool:
    """Return True if any issue has level='error'."""
    return any(i.level == "error" for i in issues)


def _is_mostly_ascii(text: str) -> bool:
    if not text:
        return True
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    return ascii_chars / max(1, len(text)) >= 0.85
