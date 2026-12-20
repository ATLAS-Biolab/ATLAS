"""Artifact index service — reads/writes a per-scope artifact manifest.

The manifest is an append-style JSONL file kept under an internal
``.artifacts`` directory inside each workspace scope. It is deliberately not
exposed through the generic filesystem tools/API (see
``FilesystemService.INTERNAL_WORKSPACE_DIRS``): artifacts are addressed through
their dedicated endpoint, not browsed as files.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_hex

from core.artifacts.models import ArtifactRecord
from core.tools.paths import WorkspaceScope, metadata_root

_INDEX_DIRNAME = ".artifacts"
_INDEX_FILENAME = "index.jsonl"

_KIND_BY_SUFFIX: dict[str, str] = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".gif": "image",
    ".webp": "image",
    ".svg": "image",
    ".csv": "data",
    ".tsv": "data",
    ".json": "data",
    ".parquet": "data",
    ".xlsx": "data",
    ".pdf": "document",
    ".html": "document",
    ".htm": "document",
    ".py": "code",
    ".js": "code",
    ".ts": "code",
    ".sh": "code",
    ".sql": "code",
    ".yaml": "code",
    ".yml": "code",
    ".pdb": "structure",
    ".cif": "structure",
    ".mol": "structure",
    ".sdf": "structure",
}


def infer_kind(path: str) -> str:
    """Best-effort artifact kind derived from a file extension."""
    return _KIND_BY_SUFFIX.get(Path(path).suffix.lower(), "file")


class ArtifactService:
    """Persist and read the artifact index for a workspace scope."""

    def __init__(self, *, storage_root: str) -> None:
        self._storage_root = storage_root

    def _index_path(self, scope: WorkspaceScope) -> Path:
        return metadata_root(self._storage_root, scope) / _INDEX_DIRNAME / _INDEX_FILENAME

    def record(
        self,
        scope: WorkspaceScope,
        *,
        path: str,
        title: str | None = None,
        kind: str | None = None,
        summary: str = "",
        origin: str = "user",
        agent_key: str = "",
        team_run_id: str = "",
        round: int = 0,
    ) -> ArtifactRecord:
        """Register (or refresh) an artifact for ``scope`` and return it.

        Re-emitting the same ``path`` replaces the previous entry so the panel
        never shows duplicates while still reflecting the latest round. Team-run
        callers pass provenance tags (``origin``/``agent_key``/``round``) so the
        panel can group and filter by contributor.
        """
        normalized = _normalize_path(path)
        record = ArtifactRecord(
            id=f"art_{token_hex(6)}",
            title=(title or Path(normalized).name or normalized).strip(),
            path=normalized,
            kind=(kind or infer_kind(normalized)).strip() or "file",
            summary=summary.strip(),
            created_at=datetime.now(UTC).isoformat(timespec="seconds"),
            origin=(origin or "user").strip() or "user",
            agent_key=agent_key.strip(),
            team_run_id=team_run_id.strip(),
            round=max(0, int(round or 0)),
        )
        existing = [item for item in self._read(scope) if item.path != normalized]
        existing.append(record)
        self._write(scope, existing)
        return record

    def list(self, scope: WorkspaceScope) -> list[ArtifactRecord]:
        """Return artifacts newest-first for panel/summary rendering."""
        return list(reversed(self._read(scope)))

    def _read(self, scope: WorkspaceScope) -> list[ArtifactRecord]:
        index = self._index_path(scope)
        if not index.is_file() and scope.kind == "member":
            # Read-only fallback for legacy project artifacts stored under workspace/.artifacts.
            from core.tools.paths import workspace_root

            legacy = workspace_root(self._storage_root, scope) / _INDEX_DIRNAME / _INDEX_FILENAME
            if legacy.is_file():
                index = legacy
        if not index.is_file():
            return []
        records: list[ArtifactRecord] = []
        for line in index.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(ArtifactRecord.from_dict(json.loads(line)))
            except (ValueError, json.JSONDecodeError):
                continue
        return records

    def _write(self, scope: WorkspaceScope, records: list[ArtifactRecord]) -> None:
        index = self._index_path(scope)
        index.parent.mkdir(parents=True, exist_ok=True)
        payload = "\n".join(json.dumps(item.to_dict(), ensure_ascii=False) for item in records)
        index.write_text(f"{payload}\n" if payload else "", encoding="utf-8")


def _normalize_path(path: str) -> str:
    normalized = str(path or "").replace("\\", "/").strip()
    if not normalized:
        raise ValueError("artifact path is required")
    if not normalized.startswith("/"):
        normalized = f"/workspace/{normalized}"
    return normalized
