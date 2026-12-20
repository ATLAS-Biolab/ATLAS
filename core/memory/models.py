"""Personal memory document model — two Markdown sections per account.

Pure text logic only: parsing/serialising the two sections and applying
add / replace / remove. Storage, locking and capacity live in ``store.py``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Literal

MemoryCategory = Literal["profile", "notes"]
MemoryOperation = Literal["add", "replace", "remove"]

MEMORY_CATEGORIES: tuple[str, ...] = ("profile", "notes")
MEMORY_OPERATIONS: tuple[str, ...] = ("add", "replace", "remove")

MEMORY_CATEGORY_DESCRIPTION = (
    "Required for writes. "
    "'profile': who the user is and standing collaboration/style/delivery preferences, "
    "or a confirmed default report audience id "
    "(domain-peer | adjacent-tech | clinical | exec-decision | mixed; "
    "only when stated directly, never inferred). "
    "'notes' (default empty): durable external constraints and operational boundaries "
    "outside style whose omission causes a concrete mistake (environment/directory/license "
    "limits, delivery targets, explicit authorization gates, or recurring domain "
    "conventions; prefix narrow rules with their scope)."
)
MEMORY_CONTENT_DESCRIPTION = (
    "One atomic declarative sentence (fact or rule only; no # headings, examples, "
    "reasoning, relative dates, or newlines). On 'replace', only correct or tighten — "
    "never append clauses."
)

PROFILE_HEADING = "## 用户画像"
NOTES_HEADING = "## 重要记事"

MEMORY_TOOL_NAME = "memory_remember"
# Revision the model last saw: on snapshot messages and memory tool results.
MEMORY_REVISION_KEY = "memory_revision"

_BULLET_RESIDUE = {"-", "*", "•"}
_BLANK_RUN = re.compile(r"\n{3,}")


@dataclass(frozen=True)
class MemoryDocument:
    profile: str
    notes: str
    revision: str
    tokens: int
    max_tokens: int

    @property
    def text(self) -> str:
        return render_memory(self.profile, self.notes)

    @property
    def is_empty(self) -> bool:
        return not self.profile and not self.notes

    @property
    def over_capacity(self) -> bool:
        return self.tokens > self.max_tokens


@dataclass(frozen=True)
class MemoryMutation:
    document: MemoryDocument
    changed: bool


class PersonalMemoryError(Exception):
    """Base failure; the memory file is guaranteed unchanged."""

    code = "error"

    def __init__(self, message: str, *, document: MemoryDocument | None = None) -> None:
        super().__init__(message)
        self.document = document


class MemoryInvalid(PersonalMemoryError):
    code = "invalid"


class MemoryMatchError(PersonalMemoryError):
    code = "match"


class MemoryConflict(PersonalMemoryError):
    code = "conflict"


class MemoryCapacityExceeded(PersonalMemoryError):
    code = "capacity_exceeded"


class MemoryReadOnlyError(PersonalMemoryError):
    code = "read_only"


class MemoryLockBusy(PersonalMemoryError):
    code = "busy"


class MemoryStorageError(PersonalMemoryError):
    code = "storage"


def render_memory(profile: str, notes: str) -> str:
    return f"{_section(PROFILE_HEADING, profile)}\n{_section(NOTES_HEADING, notes)}"


def memory_revision(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_memory(text: str) -> tuple[str, str]:
    """Split stored Markdown into (profile, notes); unknown leading text joins profile."""
    profile_lines: list[str] = []
    notes_lines: list[str] = []
    target = profile_lines
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == PROFILE_HEADING:
            target = profile_lines
            continue
        if stripped == NOTES_HEADING:
            target = notes_lines
            continue
        target.append(line)
    return normalize_body("\n".join(profile_lines)), normalize_body("\n".join(notes_lines))


def normalize_body(body: str) -> str:
    lines = [line.rstrip() for line in body.replace("\r\n", "\n").split("\n")]
    lines = [line for line in lines if line.strip() not in _BULLET_RESIDUE]
    return _BLANK_RUN.sub("\n\n", "\n".join(lines)).strip("\n").strip()


def apply_mutation(
    profile: str,
    notes: str,
    *,
    operation: str,
    category: str,
    content: str = "",
    old_text: str = "",
) -> tuple[str, str]:
    """Return the new (profile, notes); raise ``MemoryInvalid`` / ``MemoryMatchError``."""
    if operation not in MEMORY_OPERATIONS:
        raise MemoryInvalid(f"unknown operation {operation!r}; use add, replace or remove")
    if category not in MEMORY_CATEGORIES:
        raise MemoryInvalid(f"unknown category {category!r}; use profile or notes")
    body = profile if category == "profile" else notes
    if operation == "add":
        updated = _add(body, _validated_content(content))
    else:
        target = old_text.strip()
        if not target:
            raise MemoryInvalid(f"{operation} requires old_text")
        occurrences = body.count(target)
        if occurrences == 0:
            raise MemoryMatchError(f"old_text not found in {category}")
        if occurrences > 1:
            raise MemoryMatchError(
                f"old_text matches {occurrences} places in {category}; quote more context"
            )
        replacement = _validated_content(content) if operation == "replace" else ""
        start, end = _line_span(body, body.index(target), len(target))
        if not replacement:
            if end < len(body):
                end += 1
            elif start > 0:
                start -= 1
        updated = normalize_body(f"{body[:start]}{replacement}{body[end:]}")
    if category == "profile":
        return updated, notes
    return profile, updated


def _line_span(body: str, index: int, length: int) -> tuple[int, int]:
    """Widen a match to whole lines so a partial quote never leaves a fragment behind."""
    start = body.rfind("\n", 0, index) + 1
    end = body.find("\n", index + length)
    return start, len(body) if end < 0 else end


def _add(body: str, content: str) -> str:
    if f"\n{content}\n" in f"\n{body}\n":
        return body
    return f"{body}\n{content}" if body else content


def _validated_content(content: str) -> str:
    text = normalize_body(content or "")
    if not text:
        raise MemoryInvalid("content must not be empty")
    if any(line.lstrip().startswith("#") for line in text.split("\n")):
        raise MemoryInvalid("content must not contain Markdown headings (lines starting with #)")
    return text


def _section(heading: str, body: str) -> str:
    return f"{heading}\n\n{body}\n" if body else f"{heading}\n"
