"""Artifact record model."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class ArtifactRecord:
    """A single agent-submitted artifact pointing at a workspace file.

    Only metadata lives here; the referenced ``path`` is resolved lazily by the
    frontend preview pane so the artifact panel stays a list, never a content
    dump.
    """

    id: str
    title: str
    path: str
    kind: str
    summary: str
    created_at: str
    # Provenance tags (optional; empty for plain single-session artifacts).
    origin: str = "user"
    agent_key: str = ""
    team_run_id: str = ""
    round: int = 0

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> ArtifactRecord:
        try:
            round_no = int(data.get("round", 0) or 0)
        except (TypeError, ValueError):
            round_no = 0
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title", "")),
            path=str(data.get("path", "")),
            kind=str(data.get("kind", "file")),
            summary=str(data.get("summary", "")),
            created_at=str(data.get("created_at", "")),
            origin=str(data.get("origin", "user") or "user"),
            agent_key=str(data.get("agent_key", "")),
            team_run_id=str(data.get("team_run_id", "")),
            round=round_no,
        )
