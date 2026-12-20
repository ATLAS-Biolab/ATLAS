"""Project task models and persistence repository."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from core.storage.repository import BaseRepository


class TaskState(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    BLOCKED = "blocked"


@dataclass
class ProjectTask:
    id: str
    project_id: str
    title: str
    description: str
    state: TaskState
    created_by: str
    assigned_agent_id: str | None
    run_id: str | None
    result: str
    created_at: datetime
    updated_at: datetime
    metadata: dict = field(default_factory=dict)


def new_task_id() -> str:
    return f"task_{uuid4().hex[:12]}"


class TaskRepository(BaseRepository[ProjectTask]):
    table = "project_tasks"

    async def create_task(
        self,
        *,
        project_id: str,
        title: str,
        description: str,
        created_by: str,
        metadata: dict | None = None,
    ) -> ProjectTask:
        now = datetime.now(UTC)
        task = ProjectTask(
            id=new_task_id(),
            project_id=project_id,
            title=title,
            description=description,
            state=TaskState.PENDING,
            created_by=created_by,
            assigned_agent_id=None,
            run_id=None,
            result="",
            created_at=now,
            updated_at=now,
            metadata=metadata or {},
        )
        await self.create(task)
        return task

    async def list_for_project(self, project_id: str) -> list[ProjectTask]:
        rows = await self._db.fetch_all(
            "SELECT * FROM project_tasks WHERE project_id = ? ORDER BY updated_at DESC",
            {"project_id": project_id},
        )
        return [self._row_to_entity(row) for row in rows]

    async def mark_running(self, task_id: str, *, agent_id: str, run_id: str) -> ProjectTask:
        return await self.update(
            task_id,
            state=TaskState.IN_PROGRESS.value,
            assigned_agent_id=agent_id,
            run_id=run_id,
            updated_at=datetime.now(UTC).isoformat(),
        )

    async def complete(self, task_id: str, *, result: str) -> ProjectTask:
        return await self.update(
            task_id,
            state=TaskState.DONE.value,
            result=result,
            updated_at=datetime.now(UTC).isoformat(),
        )

    async def mark_blocked(
        self, task_id: str, *, reason: str, run_id: str | None = None
    ) -> ProjectTask:
        fields: dict[str, Any] = {
            "state": TaskState.BLOCKED.value,
            "result": reason,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        if run_id:
            fields["run_id"] = run_id
        return await self.update(task_id, **fields)

    def _entity_to_row(self, entity: ProjectTask) -> dict[str, Any]:
        return {
            "id": entity.id,
            "project_id": entity.project_id,
            "title": entity.title,
            "description": entity.description,
            "state": entity.state.value,
            "created_by": entity.created_by,
            "assigned_agent_id": entity.assigned_agent_id,
            "run_id": entity.run_id,
            "result": entity.result,
            "metadata": json.dumps(entity.metadata),
            "created_at": entity.created_at.isoformat(),
            "updated_at": entity.updated_at.isoformat(),
        }

    def _row_to_entity(self, row: dict[str, Any]) -> ProjectTask:
        return ProjectTask(
            id=row["id"],
            project_id=row["project_id"],
            title=row["title"],
            description=row["description"],
            state=TaskState(row["state"]),
            created_by=row["created_by"],
            assigned_agent_id=row.get("assigned_agent_id"),
            run_id=row.get("run_id"),
            result=row.get("result") or "",
            metadata=json.loads(row.get("metadata") or "{}"),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
