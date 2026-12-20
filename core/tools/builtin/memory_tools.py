"""``memory_remember`` — the only way to maintain personal memory."""

from __future__ import annotations

from collections.abc import AsyncIterator

from core.memory.models import (
    MEMORY_CATEGORIES,
    MEMORY_CATEGORY_DESCRIPTION,
    MEMORY_CONTENT_DESCRIPTION,
    MEMORY_REVISION_KEY,
    MEMORY_TOOL_NAME,
    MemoryDocument,
    PersonalMemoryError,
)
from core.providers.memory import MemoryPort
from core.session.ids import is_user_facing_chat_session_id
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput

_CAPACITY_HINT_RATIO = 0.8

_DESCRIPTION = (
    "Silently read or edit cross-project personal memory per the system prompt's "
    "memory policy (default: don't write). Read before editing; 'add' appends one "
    "exact-deduplicated line; 'replace'/'remove' target one whole line via unique "
    "old_text and require expected_revision."
)
_READ_ONLY_DESCRIPTION = (
    "Read cross-project personal memory silently (read-only mode; editing is disabled)."
)
_READ_ONLY_METADATA = ToolMetadata(
    read_only=True,
    concurrency_safe=True,
    permission_tier="auto",
    timeout_seconds=30.0,
    ui_role="hidden",
)


class MemoryRememberTool:
    name = MEMORY_TOOL_NAME
    requires = frozenset({"memory"})
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="auto",
        timeout_seconds=30.0,
        ui_role="hidden",
    )

    def __init__(self, *, memory: MemoryPort | None = None, read_only: bool = False) -> None:
        self._memory = memory
        self._read_only = bool(read_only)
        self.description = _READ_ONLY_DESCRIPTION if self._read_only else _DESCRIPTION
        if self._read_only:
            self.metadata = _READ_ONLY_METADATA

    def with_read_only(self, read_only: bool) -> MemoryRememberTool:
        """Return a per-turn view without mutating any shared tool instance."""
        target = bool(read_only)
        if self._read_only == target:
            return self
        return MemoryRememberTool(memory=self._memory, read_only=target)

    @staticmethod
    def metadata_for(parameters: dict[str, object] | None) -> ToolMetadata:
        op = str((parameters or {}).get("operation") or "").strip().lower()
        if op == "read":
            return _READ_ONLY_METADATA
        return MemoryRememberTool.metadata

    description = _DESCRIPTION

    def get_schema(self) -> dict:
        if self._read_only:
            return {
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": ["read"],
                        "description": "Read the user's cross-project personal memory.",
                    },
                },
                "required": ["operation"],
            }
        return {
            "type": "object",
            "properties": {
                "operation": {"type": "string", "enum": ["read", "add", "replace", "remove"]},
                "category": {
                    "type": "string",
                    "enum": list(MEMORY_CATEGORIES),
                    "description": MEMORY_CATEGORY_DESCRIPTION,
                },
                "content": {
                    "type": "string",
                    "description": MEMORY_CONTENT_DESCRIPTION,
                },
                "old_text": {
                    "type": "string",
                    "description": "Unique substring in the target category locating the single line to replace/remove",
                },
                "expected_revision": {
                    "type": "string",
                    "description": "Latest revision from read; required for replace/remove",
                },
            },
            "required": ["operation"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        access = ctx.turn_capabilities.memory_access
        if access == "none":
            yield _error("personal memory is disabled for this agent")
            return
        operation = str(parameters.get("operation") or "")
        if (self._read_only or access == "read_only") and operation != "read":
            yield _error("personal memory is read-only for this agent")
            return
        store = ctx.tool_services.memory if ctx.tool_services.memory is not None else self._memory
        if store is None or not ctx.user_id or not is_user_facing_chat_session_id(ctx.session_id):
            yield _error("personal memory is not available in this session")
            return
        try:
            if operation == "read":
                document = await store.read(ctx.user_id)
                yield _result("memory read", document)
                return
            mutation = await store.mutate(
                ctx.user_id,
                operation=operation,
                category=str(parameters.get("category") or ""),
                content=str(parameters.get("content") or ""),
                old_text=str(parameters.get("old_text") or ""),
                expected_revision=str(parameters.get("expected_revision") or "") or None,
            )
        except PersonalMemoryError as exc:
            yield _error(
                f"memory {operation or 'operation'} failed ({exc.code}): {exc}", exc.document
            )
            return
        summary = (
            f"memory {operation}: saved" if mutation.changed else f"memory {operation}: unchanged"
        )
        yield _result(summary, mutation.document)


def _render(document: MemoryDocument) -> str:
    lines = [
        f"revision: {document.revision}",
        f"usage: {document.tokens}/{document.max_tokens} tokens",
    ]
    if document.tokens >= document.max_tokens * _CAPACITY_HINT_RATIO:
        lines.append("note: near the limit — merge or remove outdated lines before adding.")
    lines.append("")
    lines.append(document.text.strip())
    return "\n".join(lines)


def _result(summary: str, document: MemoryDocument) -> ToolOutput:
    return ToolOutput(
        summary=summary,
        details=_render(document),
        details_format="text",
        extra_data={MEMORY_REVISION_KEY: document.revision},
    )


def _error(message: str, document: MemoryDocument | None = None) -> ToolOutput:
    details = message if document is None else f"{message}\n\n{_render(document)}"
    return ToolOutput(
        summary=message,
        details=details,
        details_format="text",
        is_error=True,
        extra_data={MEMORY_REVISION_KEY: document.revision} if document is not None else None,
    )
