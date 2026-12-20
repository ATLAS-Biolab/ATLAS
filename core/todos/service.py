"""Todo index service — reads/writes a per-scope todo list.

Stored as a single JSON document under an internal ``.todos`` directory inside
each workspace scope (filtered from the generic filesystem API just like
``.artifacts``/``.memory``). ``todo_write`` replaces the whole list in stored
order while preserving stable item ids across title matches.
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_hex

from core.prompts.directives import wrap_system_reminder
from core.todos.models import TodoItem, TodoStatus, normalize_status
from core.tools.paths import WorkspaceScope, metadata_root

_INDEX_DIRNAME = ".todos"
_INDEX_FILENAME = "todos.json"
_OPEN_STATUSES = frozenset({TodoStatus.PENDING.value, TodoStatus.IN_PROGRESS.value})

TODO_RESTORE_HEADING = "[Active todos]"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def has_open_todos(items: Iterable[TodoItem]) -> bool:
    """Return True when at least one item is still pending or in_progress."""
    return any(item.status in _OPEN_STATUSES for item in items)


def format_todo_lines(items: Iterable[TodoItem]) -> str:
    """Render compact ``- [status] title`` lines shared by tool output and compaction restore."""
    return "\n".join(f"- [{item.status}] {item.title}" for item in items)


def format_todo_restore(items: Iterable[TodoItem], *, stale: bool = False) -> str:
    """Format a model-only restore block after compaction when open todos remain."""
    item_list = list(items)
    if not has_open_todos(item_list):
        return ""
    if stale:
        guidance = (
            "Note: this checklist was not updated during recent turn(s) and may belong to "
            "an earlier completed task. Clear or replace it via todo_write if obsolete — "
            "do NOT resume finished or unrelated items:"
        )
    else:
        guidance = (
            "Reconcile it against the latest progress via todo_write — close finished items "
            "or replace it if the task has moved on, rather than re-doing completed work:"
        )
    return wrap_system_reminder(
        "\n".join(
            [
                TODO_RESTORE_HEADING,
                "This checklist from before context compaction is still displayed to the user.",
                guidance,
                "",
                format_todo_lines(item_list),
            ]
        )
    )


class TodoService:
    """Persist and read the todo list for a workspace scope."""

    def __init__(self, *, storage_root: str) -> None:
        self._storage_root = storage_root

    def _index_path(self, scope: WorkspaceScope) -> Path:
        return metadata_root(self._storage_root, scope) / _INDEX_DIRNAME / _INDEX_FILENAME

    def read(self, scope: WorkspaceScope) -> list[TodoItem]:
        index = self._index_path(scope)
        if not index.is_file():
            return []
        try:
            data = json.loads(index.read_text(encoding="utf-8"))
        except (ValueError, json.JSONDecodeError):
            return []
        raw = data.get("items") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            return []
        return [TodoItem.from_dict(item) for item in raw if isinstance(item, dict)]

    def write(
        self,
        scope: WorkspaceScope,
        todos: list[dict],
        *,
        merge: bool = False,
    ) -> list[TodoItem]:
        """Replace (or merge) the todo list for ``scope`` and return it."""
        now = _now()
        previous = self.read(scope)
        if merge:
            existing = {item.id: item for item in previous}
            order = [item.id for item in previous]
            for entry in todos:
                item = self._coerce(entry, now)
                if item.id in existing:
                    item.created_at = existing[item.id].created_at
                else:
                    order.append(item.id)
                existing[item.id] = item
            items = [existing[item_id] for item_id in order]
        else:
            prev_by_id = {item.id: item for item in previous}
            prev_by_title: dict[str, deque[TodoItem]] = defaultdict(deque)
            for prev in previous:
                prev_by_title[prev.title].append(prev)
            items = []
            for entry in todos:
                raw_id = str(entry.get("id") or "").strip()
                title = str(entry.get("title") or "").strip()
                matched = prev_by_id.get(raw_id) if raw_id else None
                if matched is None and not raw_id and prev_by_title[title]:
                    matched = prev_by_title[title].popleft()
                item = self._coerce(entry, now, matched=matched)
                items.append(item)

        self._persist(scope, items)
        return items

    def _coerce(
        self,
        entry: dict,
        now: str,
        *,
        matched: TodoItem | None = None,
    ) -> TodoItem:
        raw_id = str(entry.get("id") or "").strip()
        item_id = raw_id or (matched.id if matched is not None else f"todo_{token_hex(5)}")
        created_at = str(entry.get("created_at") or "").strip() or (
            matched.created_at if matched is not None else now
        )
        return TodoItem(
            id=item_id,
            title=str(entry.get("title") or "").strip(),
            status=normalize_status(entry.get("status")),
            created_at=created_at,
            updated_at=now,
        )

    def _persist(self, scope: WorkspaceScope, items: list[TodoItem]) -> None:
        index = self._index_path(scope)
        index.parent.mkdir(parents=True, exist_ok=True)
        payload = {"items": [item.to_dict() for item in items]}
        index.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
