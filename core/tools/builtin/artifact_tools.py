"""Open a workspace file in the user's preview pane."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.paths import (
    PathEscapeError,
    resolve_workspace_path,
    to_display_path,
)


class EmitArtifactTool:
    name = "emit_artifact"
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=False,
        permission_tier="auto",
        timeout_seconds=30.0,
    )
    description = (
        "Open an existing workspace file in the preview pane (does not create or copy it)."
    )

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Existing file (e.g. /workspace/report.md)",
                },
            },
            "required": ["path"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        path = str(parameters.get("path") or "").strip()
        if not path:
            yield ToolOutput(
                summary="preview rejected",
                details="A 'path' pointing at an existing workspace file is required.",
                details_format="text",
                is_error=True,
            )
            return

        resolver = ctx.tool_services.workspace_resolver
        try:
            if resolver is not None:
                resolved = resolver.resolve_path(ctx.workspace_scope, path, user_id=ctx.user_id)
            else:
                resolved = resolve_workspace_path(ctx.storage_root, ctx.workspace_scope, path)
        except PathEscapeError as exc:
            yield ToolOutput(
                summary="preview rejected",
                details=str(exc),
                details_format="text",
                is_error=True,
            )
            return
        display_path = (
            resolver.display_path(ctx.workspace_scope, path, user_id=ctx.user_id)
            if resolver is not None
            else to_display_path(ctx.storage_root, ctx.workspace_scope, path)
        )
        if not resolved.is_file():
            yield ToolOutput(
                summary="preview rejected",
                details=f"File not found: {display_path}. Write the file before opening it.",
                details_format="text",
                is_error=True,
            )
            return

        title = str(parameters.get("title") or "").strip() or Path(display_path).name

        yield ToolOutput(
            summary=display_path,
            details=f"Opened in preview: {title} → {display_path}",
            details_format="text",
            artifacts=[display_path],
            extra_data={"path": display_path},
        )
