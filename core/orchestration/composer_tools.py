"""Dynamic tools derived from Composer resource mentions."""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any

from core.media.sniff import is_supported_image, sniff_image_mime
from core.providers.mcp import McpCallResult, McpClientError
from core.resources import ResolvedToolBinding
from core.resources.mcp_discovery import McpCallActor, McpToolInvoker
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.builtin.filesystem import write_workspace_bytes
from core.tools.paths import PathEscapeError, resolve_workspace_path

MCP_SUMMARY_MAX_CHARS = 200

WRITE_SQL_PREFIXES = (
    "alter",
    "create",
    "delete",
    "drop",
    "insert",
    "merge",
    "replace",
    "truncate",
    "update",
)


class ComposerResourceTool:
    def __init__(
        self,
        binding: ResolvedToolBinding,
        *,
        mcp_invoker: McpToolInvoker | None = None,
    ) -> None:
        self._binding = binding
        self._mcp_invoker = mcp_invoker
        self.name = binding.name
        self.description = binding.description

    def get_schema(self) -> dict[str, Any]:
        return self._binding.parameters or {"type": "object", "properties": {}}

    @property
    def metadata(self) -> ToolMetadata:
        readonly = not self._binding.side_effect
        # Leave framework timeout unset: McpDiscoveryService enforces spec.timeout_ms
        # (e.g. 600s for long-running scientific connectors) and HTTP/DB paths enforce
        # their own transport timeouts.
        return ToolMetadata(
            read_only=readonly,
            concurrency_safe=readonly,
            permission_tier="auto" if readonly else "confirm",
            timeout_seconds=None,
        )

    async def needs_permission(self, parameters: dict[str, Any]) -> bool:
        del parameters
        return self._binding.side_effect

    async def call(
        self,
        parameters: dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> AsyncIterator[ToolOutput]:
        if self._binding.kind == "database":
            yield self._call_database(parameters)
            return
        if self._binding.kind == "mcp_server":
            yield await self._call_mcp(parameters, ctx)
            return
        if self._binding.kind == "http_api":
            yield self._call_http_api(parameters)
            return
        if self._binding.kind == "cloud_service":
            yield self._call_cloud_service(parameters)
            return
        if self._binding.kind == "software_package":
            yield self._call_software_package(parameters)
            return
        yield ToolOutput(
            summary=f"Unsupported Composer tool kind: {self._binding.kind}",
            details=f"Unsupported Composer tool kind: {self._binding.kind}",
            is_error=True,
        )

    async def _call_mcp(self, parameters: dict[str, Any], ctx: ToolExecutionContext) -> ToolOutput:
        """Forward to the MCP port; every failure is explicit and secret-free (MCP-7)."""
        meta = self._binding.metadata
        remote_tool = str(meta.get("remote_tool") or self.name)
        slug = str(meta.get("slug") or "")
        base_extra = {"slug": slug, "remote_tool": remote_tool}
        if self._mcp_invoker is None:
            return ToolOutput(
                summary=f"MCP tool {self.name} unavailable",
                details=(
                    "MCP client is not configured on this deployment "
                    "(mcp.enabled=false or the `mcp` extra is missing); the call was not made."
                ),
                is_error=True,
                extra_data={**base_extra, "degraded": True, "code": "client_unavailable"},
            )
        try:
            result = await self._mcp_invoker.call(
                self._binding,
                dict(parameters),
                actor=McpCallActor(user_id=ctx.user_id, session_id=ctx.session_id),
            )
        except McpClientError as exc:
            return ToolOutput(
                summary=f"MCP tool {self.name} failed: {exc.code}",
                details=f"{exc.code}: {exc.args[0]}",
                is_error=True,
                extra_data={**base_extra, "degraded": True, "code": exc.code},
            )
        files = _materialize_mcp_images(result, ctx, stem=remote_tool)
        return _mcp_result_to_output(self.name, result, base_extra, files=files)

    def _call_http_api(self, parameters: dict[str, Any]) -> ToolOutput:
        method = str(parameters.get("method") or "GET").upper()
        if method != "GET":
            return ToolOutput(
                summary="HTTP API resource is read-only",
                details="Only GET requests are allowed for http_api resources by default.",
                is_error=True,
            )
        path = str(parameters.get("path") or "").strip()
        if not path.startswith("/"):
            return ToolOutput(
                summary="Invalid API path",
                details="HTTP API resource calls require an absolute path beginning with `/`.",
                is_error=True,
            )
        return ToolOutput(
            summary=f"Read-only HTTP API request accepted by {self.name}",
            details="HTTP execution is not connected in v1; request was validated as read-only.",
            extra_data={
                "method": method,
                "path": path,
                "query": parameters.get("query") or {},
                "degraded": True,
            },
        )

    def _call_cloud_service(self, parameters: dict[str, Any]) -> ToolOutput:
        return ToolOutput(
            summary=f"Cloud service request staged by {self.name}",
            details="Cloud service execution is not connected in v1; request was staged only.",
            extra_data={
                "service_type": self._binding.metadata.get("service_type"),
                "research_only": self._binding.metadata.get("research_only", False),
                "input": parameters.get("input") or {},
                "degraded": True,
            },
        )

    def _call_software_package(self, parameters: dict[str, Any]) -> ToolOutput:
        return ToolOutput(
            summary=f"Software package run staged by {self.name}",
            details="Software execution is not connected in v1; run was staged only.",
            extra_data={
                "package": self._binding.metadata.get("package"),
                "runtime": self._binding.metadata.get("runtime"),
                "research_only": self._binding.metadata.get("research_only", False),
                "input": parameters.get("input") or {},
                "degraded": True,
            },
        )

    def _call_database(self, parameters: dict[str, Any]) -> ToolOutput:
        sql = str(parameters.get("sql") or "").strip()
        if not sql:
            return ToolOutput(
                summary="Missing SQL",
                details="Missing required `sql` parameter.",
                is_error=True,
            )
        first_token = sql.split(None, 1)[0].lower() if sql.split(None, 1) else ""
        if first_token in WRITE_SQL_PREFIXES:
            return ToolOutput(
                summary="Write SQL is not allowed",
                details="Database resource tools are read-only by default.",
                is_error=True,
            )
        return ToolOutput(
            summary=f"Read-only database query accepted by {self.name}",
            details="Database execution is not connected in v1; query was validated as read-only.",
            extra_data={"sql": sql, "degraded": True},
        )


def _mcp_result_to_output(
    tool_name: str,
    result: McpCallResult,
    base_extra: dict[str, Any],
    *,
    files: Sequence[str | None] | None = None,
) -> ToolOutput:
    slots: list[str | None] = list(files or ())
    saved = [path for path in slots if path]
    text = _mcp_details(result, slots).strip()
    extra: dict[str, Any] = {
        **base_extra,
        "content_types": sorted({block.type for block in result.content}),
    }
    if saved:
        extra["workspace_files"] = saved
        extra["workspace_relpaths"] = [path.removeprefix("/workspace/") for path in saved]
    if result.is_error:
        return ToolOutput(
            summary=f"MCP tool {tool_name} returned an error",
            details=text or "(server returned isError without a message)",
            is_error=True,
            extra_data={**extra, "is_error": True},
            artifacts=saved or None,
        )
    if not text and result.structured is not None:
        text = json.dumps(result.structured, ensure_ascii=False, indent=2)
    first_line = text.splitlines()[0] if text else ""
    summary = first_line[:MCP_SUMMARY_MAX_CHARS] or f"MCP tool {tool_name} completed"
    if result.structured is not None:
        extra["structured"] = result.structured
    return ToolOutput(
        summary=summary, details=text or summary, extra_data=extra, artifacts=saved or None
    )


def _mcp_details(result: McpCallResult, files: Sequence[str | None]) -> str:
    """Text projection: keep text; tell the agent the workspace-relative path."""
    slots = iter(files)
    lines: list[str] = []
    for block in result.content:
        if block.type == "text" and block.text:
            lines.append(block.text)
            continue
        if block.type == "image":
            path = next(slots, None)
            if path:
                rel = path.removeprefix("/workspace/")
                lines.append(
                    f"Saved image to workspace root as `{rel}` "
                    f"(`{path}`, {block.mime_type or 'image'}). "
                    "file_read that path if you need the pixels; do not invent a download."
                )
            else:
                lines.append(f"[image: {block.mime_type or 'binary'}; not saved to workspace]")
            continue
        if block.type == "audio":
            lines.append(f"[audio: {block.mime_type or 'binary'}]")
        elif block.type == "resource":
            lines.append(block.text or f"[resource: {block.uri or block.mime_type or 'resource'}]")
    return "\n".join(lines)


def _materialize_mcp_images(
    result: McpCallResult, ctx: ToolExecutionContext, *, stem: str
) -> list[str | None]:
    """Decode MCP image/base64 blocks onto the workspace root. No MediaAsset."""
    slots: list[str | None] = []
    for block in result.content:
        if block.type != "image":
            continue
        raw = _decode_mcp_image_bytes(block.data)
        if raw is None:
            slots.append(None)
            continue
        mime = sniff_image_mime(raw) or block.mime_type or "image/png"
        name = _unused_root_filename(ctx, stem, _ext_for(mime))
        try:
            slots.append(write_workspace_bytes(ctx, f"/workspace/{name}", raw))
        except (OSError, PathEscapeError):
            slots.append(None)
    return slots


def _decode_mcp_image_bytes(payload: str | None) -> bytes | None:
    if not payload:
        return None
    try:
        raw = base64.b64decode(payload, validate=False)
    except (ValueError, binascii.Error):
        return None
    return raw if is_supported_image(raw) else None


_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def _ext_for(mime: str) -> str:
    return _EXT.get(mime, ".png")


def _safe_stem(stem: str) -> str:
    cleaned = _UNSAFE_NAME.sub("_", stem.strip()) or "mcp_image"
    return cleaned.strip("._") or "mcp_image"


def _unused_root_filename(ctx: ToolExecutionContext, stem: str, ext: str) -> str:
    base = _safe_stem(stem)
    name = f"{base}{ext}"
    n = 1
    while _workspace_root_exists(ctx, name):
        name = f"{base}-{n}{ext}"
        n += 1
        if n > 999:
            return f"{base}-{n}{ext}"
    return name


def _workspace_root_exists(ctx: ToolExecutionContext, filename: str) -> bool:
    try:
        target = resolve_workspace_path(
            ctx.storage_root,
            ctx.workspace_scope,
            f"/workspace/{filename}",
            user_id=ctx.user_id,
        )
    except PathEscapeError:
        return True
    return target.exists()


def build_composer_tool(
    binding: ResolvedToolBinding,
    *,
    mcp_invoker: McpToolInvoker | None = None,
) -> ComposerResourceTool:
    return ComposerResourceTool(binding, mcp_invoker=mcp_invoker)
