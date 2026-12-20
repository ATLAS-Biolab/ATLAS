"""Artifact index — per-scope registry of agent work outputs.

An artifact is an agent-submitted work output for the current scope (project or
session). The index stores lightweight *records* pointing at workspace files;
file contents are never duplicated here — the frontend opens the referenced
path in the preview pane on demand.
"""

from __future__ import annotations

from core.artifacts.models import ArtifactRecord
from core.artifacts.service import ArtifactService

__all__ = ["ArtifactRecord", "ArtifactService"]
