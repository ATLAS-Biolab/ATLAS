"""Publish a member's file into the project shared area."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

from core.filesystem.quota import StorageQuotaExceededError
from core.projects.markdown_assets import AssetWarning, PlannedAsset
from core.projects.shared_files import (
    DocumentPublishResult,
    FolderPublishResult,
    SharedFileError,
    shared_virtual_path,
)
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.paths import PathEscapeError

if TYPE_CHECKING:
    from core.projects.models import ProjectMember
    from core.projects.shared_files import SharedFileService


_SHARED_PUBLISH_MAX_LISTED_ITEMS = 20


def _cap_display_lines(items: list[str], *, noun: str) -> list[str]:
    if len(items) <= _SHARED_PUBLISH_MAX_LISTED_ITEMS:
        return items
    omitted = len(items) - _SHARED_PUBLISH_MAX_LISTED_ITEMS
    return [*items[:_SHARED_PUBLISH_MAX_LISTED_ITEMS], f"... and {omitted} more {noun}"]


def _asset_lines(planned: list[PlannedAsset], warnings: list[AssetWarning]) -> str:
    lines: list[str] = []
    if planned:
        lines.append("Local images published with the shared copy:")
        lines.extend(
            _cap_display_lines(
                [f"- {asset.source} → {asset.target}" for asset in planned],
                noun="image(s)",
            )
        )
    if warnings:
        lines.append("References left unchanged:")
        lines.extend(
            _cap_display_lines(
                [f"- {warning.ref} ({warning.reason})" for warning in warnings],
                noun="warning(s)",
            )
        )
    return ("\n" + "\n".join(lines)) if lines else ""


async def _publish_folder(
    service: SharedFileService,
    member: ProjectMember,
    source: str,
    target: str | None,
    *,
    overwrite: bool,
    include_assets: bool,
) -> ToolOutput:
    try:
        results: FolderPublishResult = await service.publish_folder(
            member,
            source=source,
            target=target,
            overwrite=overwrite,
            include_assets=include_assets,
        )
    except (SharedFileError, PathEscapeError, StorageQuotaExceededError) as exc:
        return _error(str(exc))
    paths = [shared_virtual_path(entry.path) for entry, _ in results.files]
    shown_paths = _cap_display_lines(paths, noun="file(s)")
    created = sum(1 for _, is_new in results.files if is_new)
    return ToolOutput(
        summary=f"Published folder: {len(paths)} file(s)",
        details=(
            f"{source} → {len(paths)} shared file(s) ({created} new, "
            f"{len(paths) - created} updated). Project members can now read them:\n"
            + "\n".join(shown_paths)
            + _asset_lines(results.planned, results.warnings)
        ),
        details_format="text",
        artifacts=paths,
        extra_data={
            "shared_files": [
                entry.model_dump(mode="json")
                for entry, _ in results.files[:_SHARED_PUBLISH_MAX_LISTED_ITEMS]
            ],
            "total_files": len(paths),
            "created": created,
            "warnings": [
                {"ref": item.ref, "reason": item.reason}
                for item in results.warnings[:_SHARED_PUBLISH_MAX_LISTED_ITEMS]
            ],
            "total_warnings": len(results.warnings),
        },
    )


def _error(details: str) -> ToolOutput:
    return ToolOutput(
        summary="shared_publish rejected",
        details=details,
        details_format="text",
        is_error=True,
    )


class SharedPublishTool:
    name = "shared_publish"
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="always_confirm",
        timeout_seconds=120.0,
    )

    def __init__(self, *, shared_files: Any | None = None) -> None:
        self._shared_files = shared_files

    description = (
        "Publish a one-way snapshot of a /workspace file or folder to /shared "
        "(project sessions only; requires confirmation; leaves source intact)."
    )

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "source": {
                    "type": "string",
                    "description": "/workspace file or folder (e.g. /workspace/report.md)",
                },
                "target": {
                    "type": "string",
                    "description": (
                        "Path under /shared (default /shared/<name>; nested paths create folders)"
                    ),
                },
                "overwrite": {
                    "type": "boolean",
                    "default": False,
                    "description": "Replace existing owned file(s) (checked per file for folders)",
                },
                "expected_version": {
                    "type": "integer",
                    "description": (
                        "Single-file optimistic lock (requires overwrite=true; "
                        "excludes bundled images)"
                    ),
                },
                "include_assets": {
                    "type": "boolean",
                    "default": True,
                    "description": "For Markdown, copy local images and rewrite links",
                },
            },
            "required": ["source"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return True

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        service = self._shared_files or ctx.tool_services.shared_files
        current_member = ctx.turn_capabilities.project_member
        if service is None or current_member is None:
            yield _error("shared_publish is only available in project sessions.")
            return
        member = await current_member()
        if member is None:
            yield _error("You are no longer a member of this project.")
            return
        source = str(parameters.get("source") or "").strip()
        if not source:
            yield _error("A 'source' file under /workspace is required.")
            return
        target = str(parameters.get("target") or "").strip() or None
        include_assets = _include_assets(parameters)
        if service.is_folder_source(member, source):
            yield await _publish_folder(
                service,
                member,
                source,
                target,
                overwrite=bool(parameters.get("overwrite")),
                include_assets=include_assets,
            )
            return
        expected = parameters.get("expected_version")
        try:
            result = await service.publish_document(
                member,
                source=source,
                target=target,
                overwrite=bool(parameters.get("overwrite")),
                expected_version=int(expected) if expected is not None else None,
                include_assets=include_assets,
            )
        except (SharedFileError, PathEscapeError, StorageQuotaExceededError) as exc:
            yield _error(str(exc))
            return
        yield _document_output(source, result)


def _include_assets(parameters: dict) -> bool:
    raw = parameters.get("include_assets", True)
    return True if raw is None else bool(raw)


def _document_output(source: str, result: DocumentPublishResult) -> ToolOutput:
    shared_path = shared_virtual_path(result.file.path)
    action = "Published" if result.created else f"Updated to version {result.file.version}"
    image_paths = [asset.target for asset in result.planned]
    return ToolOutput(
        summary=f"{action}: {shared_path}",
        details=(
            f"{source} → {shared_path} (version {result.file.version}, "
            f"{result.file.size_bytes} bytes). Project members can now read it."
            + _asset_lines(result.planned, result.warnings)
        ),
        details_format="text",
        artifacts=[shared_path, *image_paths],
        extra_data={
            "shared_file": result.file.model_dump(mode="json"),
            "created": result.created,
            "warnings": [{"ref": item.ref, "reason": item.reason} for item in result.warnings],
        },
    )
