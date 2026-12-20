"""Search and retrieval helper tools."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput


class SkillSearchTool:
    name = "skill_search"
    description = (
        "Search or browse enabled skills (read-only). Returns skill_id entries for skill_get."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=30.0,
    )

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords, quoted phrase, or -exclude; omit/''/'*' to browse all",
                },
                "tag": {
                    "type": "string",
                    "description": "Case-insensitive substring match",
                },
                "layer": {
                    "type": "string",
                    "enum": ["user", "project", "platform", "plugin", "community"],
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                "offset": {"type": "integer", "minimum": 0},
            },
            "required": [],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        from core.skills.resolver import layer_display_label
        from core.skills.search import DEFAULT_SEARCH_LIMIT, search_skills

        query = str(parameters.get("query") or "")
        tag = parameters.get("tag")
        layer = parameters.get("layer")
        limit = _safe_int(parameters.get("limit"), DEFAULT_SEARCH_LIMIT)
        offset = _safe_int(parameters.get("offset"), 0)
        catalog = ctx.turn_capabilities.catalog
        extra_roots = _plugin_skill_roots(catalog.plugin_skill_roots)
        disabled_keys = catalog.skill_disabled_keys
        preloaded_skills = catalog.user_skill_summaries

        if preloaded_skills is not None:
            skills = list(preloaded_skills)
        else:
            from core.skills.loader import load_skills

            skills = await asyncio.to_thread(
                load_skills,
                ctx.storage_root,
                ctx.workspace_scope,
                user_id=ctx.user_id,
                disabled_keys=disabled_keys,
                extra_roots=extra_roots,
            )

        result = search_skills(
            skills,
            query=query,
            tag=str(tag) if tag is not None else None,
            layer=str(layer) if layer is not None else None,
            limit=limit,
            offset=offset,
        )
        rows: list[dict] = []
        for skill in result.items:
            raw_layer = str(getattr(skill, "layer", "") or "")
            row: dict = {
                "source": "skill",
                "skill_id": skill.skill_id,
                "name": skill.name,
                "title": skill.name,
                "layer": layer_display_label(raw_layer) or raw_layer,
                "tags": list(skill.tags or ()),
                "content": skill.description,
            }
            author = str(getattr(skill, "author", "") or "")
            if author:
                row["author"] = author
            rows.append(row)
        payload = json.dumps(rows, ensure_ascii=False, indent=2)
        if result.items:
            start = result.offset + 1
            end = result.offset + len(result.items)
            summary = f"showing {start}-{end} of {result.total} skill(s)"
        else:
            summary = f"0 of {result.total} skill(s)"
        if result.available_tags and (
            not query.strip() or query.strip() == "*" or result.total > len(result.items)
        ):
            tag_list = ", ".join(f"{name}({cnt})" for name, cnt in result.available_tags[:10])
            summary = f"{summary}; tags: {tag_list}"
        yield ToolOutput(
            summary=summary,
            details=payload,
            details_format="json",
        )


def _safe_int(value: object, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _plugin_skill_roots(source: object) -> list[Path]:
    raw_items = source.get("plugin_skill_roots") if isinstance(source, dict) else source
    roots: list[Path] = []
    for item in raw_items or ():
        path = Path(item)
        if path.is_dir():
            roots.append(path)
    return roots
