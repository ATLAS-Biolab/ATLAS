"""Domain models for personal assistant Dream."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import uuid4

DREAM_PORT = "assistant_dream"

LoopKind = Literal["hesitation", "awaiting_project", "cross_project_thread"]
LoopStatus = Literal["open", "resolved", "nudged", "dismissed"]
InsightCategory = Literal["pitfall_overlap", "conflict_detected", "loop_ready"]
InsightState = Literal["pending", "opened", "dismissed", "expired"]


def new_loop_id() -> str:
    return f"loop_{uuid4().hex[:12]}"


def new_insight_id() -> str:
    return f"ins_{uuid4().hex[:12]}"


@dataclass(frozen=True)
class SourceRef:
    session_id: str
    turn_id: str = ""
    project_id: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "project_id": self.project_id,
        }

    @classmethod
    def from_dict(cls, raw: dict) -> SourceRef:
        return cls(
            session_id=str(raw.get("session_id") or ""),
            turn_id=str(raw.get("turn_id") or ""),
            project_id=str(raw["project_id"]) if raw.get("project_id") else None,
        )


@dataclass(frozen=True)
class EvidenceLink:
    label: str
    href: str

    def to_dict(self) -> dict[str, str]:
        return {"label": self.label, "href": self.href}

    @classmethod
    def from_dict(cls, raw: dict) -> EvidenceLink:
        return cls(label=str(raw.get("label") or ""), href=str(raw.get("href") or ""))


@dataclass(frozen=True)
class DreamState:
    user_id: str
    last_dream_at: datetime | None = None
    last_activity_at: datetime | None = None
    assistant_cursor_index: int = -1
    project_cursors: dict[str, int] = field(default_factory=dict)
    last_insight_at: datetime | None = None
    consecutive_dismissals: int = 0
    consecutive_failures: int = 0
    updated_at: datetime | None = None


@dataclass(frozen=True)
class OpenLoop:
    id: str
    user_id: str
    kind: LoopKind
    summary: str
    watch_hint: str
    source_refs: list[SourceRef]
    status: LoopStatus
    created_at: datetime
    updated_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class PendingInsight:
    id: str
    user_id: str
    loop_id: str | None
    category: InsightCategory
    title: str
    body: str
    evidence_links: list[EvidenceLink]
    state: InsightState
    created_at: datetime
    expires_at: datetime
    resolved_at: datetime | None = None

    def to_api_dict(self) -> dict:
        return {
            "id": self.id,
            "category": self.category,
            "title": self.title,
            "body": self.body,
            "evidence_links": [item.to_dict() for item in self.evidence_links],
            "loop_id": self.loop_id,
            "state": self.state,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
        }


@dataclass(frozen=True)
class DreamMemoryOp:
    op: Literal["add", "replace", "remove"]
    category: Literal["profile", "notes"]
    content: str = ""
    old_text: str = ""


@dataclass(frozen=True)
class DreamLoopOp:
    op: Literal["open", "resolve"]
    kind: LoopKind = "hesitation"
    summary: str = ""
    watch_hint: str = ""
    source_refs: list[SourceRef] = field(default_factory=list)
    loop_id: str = ""


@dataclass(frozen=True)
class DreamInsightProposal:
    category: InsightCategory
    title: str
    body: str
    evidence_links: list[EvidenceLink]
    loop_id: str | None = None


@dataclass(frozen=True)
class DreamPlan:
    memory_ops: list[DreamMemoryOp] = field(default_factory=list)
    loop_ops: list[DreamLoopOp] = field(default_factory=list)
    insight: DreamInsightProposal | None = None


@dataclass(frozen=True)
class DreamRunOutcome:
    status: Literal["ran", "skipped_no_activity", "skipped_cooldown", "failed"]
    memory_applied: int = 0
    memory_rejected: int = 0
    loops_opened: int = 0
    loops_resolved: int = 0
    insight_created: bool = False
    iterations: int = 0
    tool_calls: int = 0
    reason: str = ""
