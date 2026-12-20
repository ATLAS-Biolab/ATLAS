"""Parse the optional continue-rail block at the end of an assistant reply.

The model may append ``--- CONTINUE ---`` (follow-ups) or ``--- CHOOSE ---``
(next-step options) followed by a short numbered list and ``--- END ---``.
``DisplayMessage.from_unified`` hides it from ``display_content`` and exposes
``data.continue_rail`` so the chat UI can render clickable next steps
. Canonical ``content`` keeps the original text.

Parsing never raises. A block that is unclosed or whose body holds no list
items yields no rail, and its raw markers are hidden rather than shown to the
user — a half-streamed or malformed block must never render as chat text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

ContinueKind = Literal["continue", "choose"]

_MARKER = re.compile(
    r"^[ \t]*-{2,}[ \t]*"
    r"(?:(CONTINUE|CHOOSE)[ \t]*-{2,}|\r?\n[ \t]*(CONTINUE|CHOOSE)(?:[ \t]*-{2,})?)[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)
_END_MARKER = re.compile(
    r"^[ \t]*-{2,}[ \t]*END(?:[ \t_-]*(?:CONTINUE|CHOOSE))?[ \t]*-{2,}[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)
_BARE_RULE = re.compile(r"^[ \t]*-{3,}[ \t]*$", re.MULTILINE)
_ITEM = re.compile(r"^\s*(?:\d+[\.\)、]|[-*])\s+(.+?)\s*$")

MAX_ITEMS = 4
MAX_ITEM_LEN = 240


@dataclass(frozen=True)
class ContinueRail:
    kind: ContinueKind
    items: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "items": list(self.items)}


@dataclass(frozen=True)
class ContinueRailParse:
    visible: str
    rail: ContinueRail | None


def extract_continue_rail(text: str) -> ContinueRailParse:
    """Split *text* into visible prose and the trailing continue rail.

    Every marked block is removed (raw markers must never reach the user); the
    last parseable one becomes the rail.
    """
    visible = text or ""
    rail: ContinueRail | None = None
    while True:
        marker = None
        for match in _MARKER.finditer(visible):
            marker = match
        if marker is None:
            return _extract_orphan_end_rail(visible, rail)

        head = visible[: marker.start()].rstrip()
        rest = visible[marker.end() :]
        end = _END_MARKER.search(rest)
        if end is None:
            # Unclosed (still streaming, or the model dropped `--- END ---`): hide it.
            visible = head
            continue

        items = _parse_items(rest[: end.start()])
        if rail is None and items:
            kind_token = (marker.group(1) or marker.group(2) or "").lower()
            kind: ContinueKind = "choose" if kind_token == "choose" else "continue"
            rail = ContinueRail(kind=kind, items=tuple(items))
        tail = rest[end.end() :].strip()
        visible = f"{head}\n\n{tail}" if head and tail else (head or tail)


def strip_continue_rail(text: str) -> str:
    return extract_continue_rail(text).visible


def _parse_items(body: str) -> list[str]:
    items: list[str] = []
    for raw in body.splitlines():
        line = raw.strip()
        if not line or len(items) >= MAX_ITEMS:
            continue
        item = _ITEM.match(line)
        if item is not None:
            items.append(_clip(item.group(1)))
    return items


def _parse_strict_items(body: str) -> list[str]:
    """Parse list items only when every non-empty line in *body* is a list item."""
    items: list[str] = []
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        item = _ITEM.match(line)
        if item is None:
            return []
        if len(items) < MAX_ITEMS:
            items.append(_clip(item.group(1)))
    return items


def _extract_orphan_end_rail(visible: str, rail: ContinueRail | None) -> ContinueRailParse:
    """Recover bare ``---`` + list + ``--- END ---`` blocks and strip stray end markers."""
    while True:
        end = None
        for match in _END_MARKER.finditer(visible):
            end = match
        if end is None:
            return ContinueRailParse(visible=visible, rail=rail)

        before = visible[: end.start()]
        tail = visible[end.end() :].strip()
        bare_open = None
        for match in _BARE_RULE.finditer(before):
            bare_open = match

        if bare_open is not None and not tail:
            items = _parse_strict_items(before[bare_open.end() :])
            if items:
                if rail is None:
                    rail = ContinueRail(kind="continue", items=tuple(items))
                visible = before[: bare_open.start()].rstrip()
                continue

        # Stray `--- END ---` without a valid rail opener: strip only the marker line.
        head = before.rstrip()
        visible = f"{head}\n\n{tail}" if head and tail else (head or tail)


def _clip(value: str) -> str:
    if len(value) <= MAX_ITEM_LEN:
        return value
    return value[: MAX_ITEM_LEN - 1].rstrip() + "…"
