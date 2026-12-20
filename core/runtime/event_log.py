"""JSONL event log for runs."""

from __future__ import annotations

import json
from typing import Any

from core.runtime.models import RunEvent
from core.tools.paths import WorkspaceScope, metadata_root


class EventLog:
    def __init__(
        self,
        storage_root: str,
        scope: WorkspaceScope,
        *,
        session_id: str | None = None,
        workspace_resolver: Any | None = None,
    ) -> None:
        base_meta = (
            workspace_resolver.metadata_root_for(scope)
            if workspace_resolver is not None
            else metadata_root(storage_root, scope)
        )
        root = base_meta / ".atlas" / "runs"
        if session_id:
            self._path = root / session_id / "event_log.jsonl"
        else:
            self._path = root / "event_log.jsonl"

    def append(self, event: RunEvent) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "run_id": event.run_id,
                        "event_type": event.event_type,
                        "payload": event.payload,
                        "created_at": event.created_at.isoformat(),
                    },
                    ensure_ascii=False,
                )
            )
            fh.write("\n")

    def list(self, run_id: str | None = None) -> list[dict]:
        if not self._path.exists():
            return []
        events = [json.loads(line) for line in self._path.read_text(encoding="utf-8").splitlines()]
        if run_id is not None:
            return [event for event in events if event.get("run_id") == run_id]
        return events

    def list_run_summaries(
        self,
        *,
        limit: int = 20,
        session_id: str | None = None,
    ) -> list[dict]:
        """Return latest run summaries for reconnect replay."""
        events = self.list()
        summaries: dict[str, dict] = {}
        for event in events:
            run_id = str(event.get("run_id") or "")
            if not run_id:
                continue
            payload = event.get("payload") or {}
            if session_id is not None:
                run_session_id = str(payload.get("session_id") or "")
                if run_session_id and run_session_id != session_id:
                    continue
            event_ts = str(event.get("created_at") or payload.get("created_at") or "")
            summary = summaries.setdefault(
                run_id,
                {
                    "run_id": run_id,
                    "session_id": payload.get("session_id"),
                    "agent_id": payload.get("agent_id"),
                    "state": payload.get("state", "running"),
                    "kind": payload.get("kind"),
                    "output": "",
                    "created_at": event_ts,
                    "updated_at": event_ts,
                },
            )
            summary["state"] = payload.get("state", summary["state"])
            summary["agent_id"] = payload.get("agent_id", summary["agent_id"])
            summary["session_id"] = payload.get("session_id", summary["session_id"])
            if event_ts:
                if not summary.get("created_at"):
                    summary["created_at"] = event_ts
                summary["updated_at"] = event_ts
            # Keep non-empty output from succeeded events for reconnect replay.
            output = payload.get("output")
            if isinstance(output, str) and output.strip():
                summary["output"] = output
        ordered = list(summaries.values())
        return ordered[-limit:]
