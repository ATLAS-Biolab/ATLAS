"""Todo item model."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum


class TodoStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


_VALID = {status.value for status in TodoStatus}


def normalize_status(value: str | None) -> str:
    text = str(value or "").strip().lower()
    return text if text in _VALID else TodoStatus.PENDING.value


@dataclass
class TodoItem:
    id: str
    title: str
    status: str
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> TodoItem:
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            status=normalize_status(data.get("status")),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
        )
