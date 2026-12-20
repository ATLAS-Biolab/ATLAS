"""Personal memory snapshot for the model context."""

from __future__ import annotations

import re

from core.memory.models import MEMORY_REVISION_KEY, MEMORY_TOOL_NAME, MemoryDocument
from core.messages.models import MessageType, UnifiedMessage, is_personal_memory
from core.prompts import wrap_system_reminder

_PREAMBLE = (
    "Reference only (replaces earlier snapshots; current request, live workspace/tool "
    "state, and system rules take precedence; use quietly without mentioning unless asked)."
)

_SUBHEADING_RE = re.compile(r"(?m)^## ")


def render_memory_snapshot(document: MemoryDocument) -> str:
    if document.is_empty:
        body = "Personal memory is now empty. Ignore earlier personal memory snapshots."
    elif document.over_capacity:
        body = (
            f"Personal memory exceeds its budget ({document.tokens}/{document.max_tokens} "
            f"tokens) and is not shown. Use {MEMORY_TOOL_NAME} read, then merge or remove "
            "outdated lines before adding anything."
        )
    else:
        nested_md = _SUBHEADING_RE.sub("### ", document.text.strip())
        body = f"{_PREAMBLE}\n\n{nested_md}"
    return wrap_system_reminder(f"## Personal Memory\n{body}")


def known_memory_revision(messages: list[UnifiedMessage]) -> str | None:
    """Latest revision already in front of the model: snapshot or memory tool result."""
    for message in reversed(messages):
        if is_personal_memory(message):
            return _revision(message.metadata)
        if message.message_type != MessageType.TOOL_RESULT or message.tool_name != MEMORY_TOOL_NAME:
            continue
        data = message.metadata.get("data")
        revision = _revision(data) if isinstance(data, dict) else None
        if revision:
            return revision
    return None


def _revision(meta: dict) -> str | None:
    value = meta.get(MEMORY_REVISION_KEY)
    return str(value) if value else None
