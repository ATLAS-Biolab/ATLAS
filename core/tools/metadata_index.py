"""Single-exit SSOT index mapping built-in tool names to ToolMetadata.

Every tool class declares ``metadata = ToolMetadata(...)`` (and optionally a
``@staticmethod def metadata_for(parameters) -> ToolMetadata`` for dual-mode
tools such as ``ssh_job``, ``dream_loops``, and ``memory_remember``).

All scheduling (``core/orchestration/tool_policy.py``), RBAC defaults
(``core/auth/permissions.py``), and executor timeouts consume this single index
instead of maintaining parallel hardcoded tool-name lists.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from functools import lru_cache
from typing import Any

from core.tools.base import ToolMetadata, ToolUiRole, resolve_tool_metadata


def _scan_module_tool_classes(module: Any) -> dict[str, type[Any]]:
    found: dict[str, type[Any]] = {}
    for _cls_name, cls in inspect.getmembers(module, inspect.isclass):
        if cls.__module__ != module.__name__:
            continue
        if not (hasattr(cls, "get_schema") and hasattr(cls, "call")):
            continue
        name = getattr(cls, "name", None)
        if not isinstance(name, str) or not name.strip():
            continue
        found[name] = cls
    return found


@lru_cache(maxsize=1)
def builtin_tool_classes() -> dict[str, type[Any]]:
    """Return ``{tool_name: ToolClass}`` for all built-in tools."""
    import core.tools.builtin as builtin_pkg

    classes: dict[str, type[Any]] = {}
    for modinfo in sorted(pkgutil.iter_modules(builtin_pkg.__path__), key=lambda m: m.name):
        module = importlib.import_module(f"core.tools.builtin.{modinfo.name}")
        classes.update(_scan_module_tool_classes(module))
    return classes


@lru_cache(maxsize=1)
def builtin_tool_metadata_index() -> dict[str, ToolMetadata]:
    """Return ``{tool_name: baseline ToolMetadata}`` derived purely from tool classes."""
    return {name: resolve_tool_metadata(cls, None) for name, cls in builtin_tool_classes().items()}


def lookup_builtin_tool_metadata(
    tool_name: str,
    parameters: dict[str, Any] | None = None,
) -> ToolMetadata | None:
    """Resolve parameter-aware ``ToolMetadata`` for *tool_name*, or ``None`` if unknown."""
    cls = builtin_tool_classes().get(tool_name)
    if cls is None:
        return None
    if parameters is not None:
        return resolve_tool_metadata(cls, parameters)
    meta = getattr(cls, "metadata", None)
    if isinstance(meta, ToolMetadata):
        return meta
    return resolve_tool_metadata(cls, None)


def tool_ui_role(
    tool_name: str,
    *,
    tool: Any | None = None,
    parameters: dict[str, Any] | None = None,
) -> ToolUiRole:
    """Return canonical ``ToolMetadata.ui_role`` for *tool_name* (single SSOT)."""
    if tool is not None:
        return resolve_tool_metadata(tool, parameters).ui_role
    meta = lookup_builtin_tool_metadata(tool_name, parameters)
    if meta is not None:
        return meta.ui_role
    if tool_name in {"call_agent", "call_subagent"}:
        return "delegation"
    return "standard"
