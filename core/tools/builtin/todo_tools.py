"""Todo tool — agent maintains a per-session task checklist."""

from __future__ import annotations

from collections.abc import AsyncIterator

from core.todos.models import TodoItem, TodoStatus
from core.todos.service import TodoService, format_todo_lines, has_open_todos
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.paths import conversation_scope

_STATUS_VALUES = [status.value for status in TodoStatus]


def _counts(items: list[TodoItem]) -> tuple[int, int, int, int]:
    done = sum(1 for item in items if item.status == TodoStatus.COMPLETED.value)
    active = sum(1 for item in items if item.status == TodoStatus.IN_PROGRESS.value)
    pending = sum(1 for item in items if item.status == TodoStatus.PENDING.value)
    cancelled = sum(1 for item in items if item.status == TodoStatus.CANCELLED.value)
    return done, active, pending, cancelled


def _format_closed_parts(done: int, cancelled: int) -> str:
    parts: list[str] = []
    if done:
        parts.append(f"{done} completed")
    if cancelled:
        parts.append(f"{cancelled} cancelled")
    return ", ".join(parts) or "0 completed"


def _format_tool_feedback(items: list[TodoItem]) -> tuple[str, str]:
    if not items:
        return "Todos cleared", "Todo checklist cleared."
    done, active, pending, cancelled = _counts(items)
    lines = format_todo_lines(items)
    if not has_open_todos(items):
        closed = _format_closed_parts(done, cancelled)
        return f"Todos closed: {closed}", f"Checklist closed ({closed}):\n{lines}"
    summary = f"Todos updated: {len(items)} todos ({done} done, {active} in progress)"
    details = (
        f"Checklist updated ({done}/{len(items)} completed, {active} in_progress, "
        f"{pending} pending):\n"
        f"{lines}\n"
        "Keep updating via todo_write at step transitions, and close finished steps "
        "before your final answer."
    )
    return summary, details


def _todo_scope(ctx: ToolExecutionContext):
    return conversation_scope(user_id=ctx.user_id, session_id=ctx.session_id)


class TodoWriteTool:
    name = "todo_write"
    description = (
        "Full replacement: update the user's live step checklist ([] clears). Update at "
        "each transition (never batch); allow multiple in_progress for parallel sub-agents. "
        "Never mark unfinished, paused, or failed work completed; close all items before final reply."
    )
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="auto",
        timeout_seconds=30.0,
        ui_role="side_channel",
    )

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "maxItems": 10,
                    "description": "Ordered list in execution order",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {
                                "type": "string",
                                "description": (
                                    "Short imperative phrase in user's language "
                                    "(no numbering, IDs, emojis, or tool names)"
                                ),
                            },
                            "status": {
                                "type": "string",
                                "enum": _STATUS_VALUES,
                            },
                        },
                        "required": ["title", "status"],
                    },
                },
            },
            "required": ["todos"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        raw = parameters.get("todos")
        if not isinstance(raw, list):
            yield ToolOutput(
                summary="todo_write rejected",
                details="'todos' must be a list of items.",
                details_format="text",
                is_error=True,
            )
            return
        todos = [
            item for item in raw if isinstance(item, dict) and str(item.get("title") or "").strip()
        ]

        service = TodoService(storage_root=ctx.storage_root)
        items = service.write(_todo_scope(ctx), todos)

        summary, details = _format_tool_feedback(items)
        yield ToolOutput(
            summary=summary,
            details=details,
            details_format="text",
            extra_data={"todos": [item.to_dict() for item in items]},
        )
