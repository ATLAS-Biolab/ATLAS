"""Tool catalog — single source of truth from registry instances."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from core.tools.base import InvalidToolRequiresError, parse_tool_requires
from core.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolCatalogEntry:
    name: str
    description: str
    parameters: dict[str, Any]


class ToolCatalog:
    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry

    def build(self) -> list[ToolCatalogEntry]:
        entries: list[ToolCatalogEntry] = []
        for tool in self._registry.list():
            try:
                parse_tool_requires(tool)
            except InvalidToolRequiresError as exc:
                logger.warning(
                    "tool_catalog.tool_requires_invalid tool=%s error=%s",
                    tool.name,
                    exc,
                )
                continue
            entries.append(
                ToolCatalogEntry(
                    name=tool.name,
                    description=tool.description,
                    parameters=tool.get_schema(),
                )
            )
        return entries

    def validate_consistency(self) -> list[str]:
        errors: list[str] = []
        for entry in self.build():
            tool = self._registry.get(entry.name)
            if tool is None:
                errors.append(f"missing tool instance for catalog entry {entry.name}")
                continue
            schema = tool.get_schema()
            if schema != entry.parameters:
                errors.append(f"schema drift for tool {entry.name}")
        return errors
