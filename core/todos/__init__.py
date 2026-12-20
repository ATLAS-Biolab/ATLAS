"""Todo index — per-scope structured task list for the agent.

Todos are the agent's live plan for the current chat session: a short, ordered
checklist it maintains with ``todo_write``. The Composer bar renders the list;
it is not a substitute for project tasks (`core/collab`).
"""

from __future__ import annotations

from core.todos.models import TodoItem, TodoStatus
from core.todos.service import (
    TODO_RESTORE_HEADING,
    TodoService,
    format_todo_lines,
    format_todo_restore,
    has_open_todos,
)

__all__ = [
    "TODO_RESTORE_HEADING",
    "TodoItem",
    "TodoService",
    "TodoStatus",
    "format_todo_lines",
    "format_todo_restore",
    "has_open_todos",
]
