"""Deferred tool discovery and invocation builtins (tool_search / tool_call).

These two static meta-tools expose the session's ``DeferredToolPool`` without
mutating the top-level LLM ``tools[]`` array, preserving prompt-cache prefixes
across all model providers while supporting scalable on-demand discovery.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from core.tools.base import (
    ToolExecutionContext,
    ToolMetadata,
    ToolOutput,
    resolve_tool_metadata,
)
from core.tools.deferred_pool import (
    DeferredGroupInfo,
    DeferredToolEntry,
    DeferredToolPool,
    compact_tool_spec,
    validate_tool_arguments,
)
from core.tools.remark import REMARK_PROPERTY, apply_remark

DEFERRED_POOL_PORT = "deferred_tool_pool"
_MAX_SEARCH_RETURN = 10
_DEFAULT_SEARCH_LIMIT = 5
_DEFAULT_LIST_LIMIT = 30
_MAX_LIST_LIMIT = 50


def deferred_pool_from_ports(ports: dict[str, Any] | None) -> DeferredToolPool | None:
    if not isinstance(ports, dict):
        return None
    pool = ports.get(DEFERRED_POOL_PORT)
    return pool if isinstance(pool, DeferredToolPool) else None


def resolve_deferred_target(
    parameters: dict[str, Any] | None,
    pool: DeferredToolPool | None,
) -> tuple[DeferredToolEntry | None, dict[str, Any], str | None]:
    """Resolve ``tool_call`` parameters against *pool* (SSOT for policy/hook/call)."""
    if pool is None or pool.is_empty:
        return None, {}, "No deferred tools are available in this session."
    params = parameters if isinstance(parameters, dict) else {}
    raw_name = str(params.get("name") or "").strip()
    if not raw_name:
        return None, {}, "Parameter 'name' is required."
    entry, err = pool.resolve(raw_name)
    if err is not None or entry is None:
        return None, {}, err or f"Unknown deferred tool: {raw_name}"
    raw_args = params.get("arguments")
    if raw_args is None:
        args: dict[str, Any] = {}
    elif isinstance(raw_args, dict):
        args = raw_args
    else:
        return entry, {}, "Parameter 'arguments' must be a JSON object."
    return entry, args, None


def evaluate_deferred_policy(
    policy: Any,
    entry: DeferredToolEntry,
    args: dict[str, Any] | None = None,
) -> str:
    """Evaluate PolicyEvaluator across tool + mcp domains for a deferred entry (SSOT)."""
    if policy is None or not hasattr(policy, "evaluate"):
        return "default"
    entry_meta = resolve_tool_metadata(entry.tool, args)
    try:
        outcomes: list[str] = [
            str(policy.evaluate("tool", entry.tool.name, params=args, metadata=entry_meta))
        ]
    except TypeError:
        outcomes = [str(policy.evaluate("tool", entry.tool.name))]
    if entry.canonical_name and entry.canonical_name != entry.tool.name:
        try:
            outcomes.append(
                str(policy.evaluate("tool", entry.canonical_name, params=args, metadata=entry_meta))
            )
        except TypeError:
            outcomes.append(str(policy.evaluate("tool", entry.canonical_name)))
    if entry.source == "mcp" or entry.tool.name.startswith("mcp__"):
        mcp_target = f"{entry.group}:{entry.short_name}"
        side_effect = not entry_meta.read_only
        if hasattr(policy, "is_mcp_binding_allowed") and not policy.is_mcp_binding_allowed(
            mcp_target, side_effect=side_effect
        ):
            return "deny"
        outcomes.append(str(policy.evaluate("mcp", mcp_target)))
        if entry.tool.name != mcp_target:
            outcomes.append(str(policy.evaluate("mcp", entry.tool.name)))
    if "deny" in outcomes:
        return "deny"
    if "ask" in outcomes:
        return "ask"
    if "allow" in outcomes:
        return "allow"
    return "default"


def filter_deferred_pool_for_policy(
    pool: DeferredToolPool | None,
    policy: Any,
) -> DeferredToolPool | None:
    """Return *pool* pruned to entries permitted by *policy* (no-op when policy is None)."""
    if pool is None or policy is None or not hasattr(policy, "evaluate"):
        return pool

    def _group_visible(info: DeferredGroupInfo) -> bool:
        if info.source == "mcp":
            if policy.evaluate("mcp", f"{info.group}:*") == "deny":
                return False
            if policy.evaluate("tool", f"mcp__{info.group}__*") == "deny":
                return False
        return True

    return pool.filter(
        lambda entry: evaluate_deferred_policy(policy, entry) != "deny",
        group_predicate=_group_visible,
    )


def _clamp_int(raw: Any, default: int, *, low: int, high: int) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, val))


class ToolSearchTool:
    """Discover deferred connector/extended tools and inspect compact schemas."""

    name = "tool_search"
    description = (
        "Discover deferred tools/schemas (read-only). "
        "Omit action: names->get, query->search, group->list, else groups."
    )
    metadata = ToolMetadata(
        read_only=True,
        concurrency_safe=True,
        permission_tier="auto",
        timeout_seconds=30.0,
    )

    def get_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["groups", "list", "search", "get"],
                    "description": (
                        "groups: slugs; list: summaries; search: match+schemas; get: schemas"
                    ),
                },
                "group": {
                    "type": "string",
                    "description": "Connector/group slug",
                },
                "query": {"type": "string"},
                "names": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 10,
                    "description": "Exact tool names",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": _MAX_LIST_LIMIT,
                    "description": "Default 5 (search), 30 (list)",
                },
            },
        }

    async def needs_permission(self, parameters: dict[str, Any]) -> bool:
        del parameters
        return False

    async def call(
        self,
        parameters: dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> AsyncIterator[ToolOutput]:
        pool = filter_deferred_pool_for_policy(
            ctx.turn_capabilities.deferred_pool,
            ctx.turn_capabilities.policy_evaluator,
        )
        if pool is None or pool.is_empty:
            payload = {
                "groups": [],
                "message": "No deferred tools are currently available in this session.",
            }
            yield ToolOutput(
                summary="0 deferred tool groups",
                details=json.dumps(payload, ensure_ascii=False),
                details_format="json",
            )
            return

        group = str(parameters.get("group") or "").strip() or None
        query = str(parameters.get("query") or "").strip()
        raw_names = parameters.get("names")
        names = (
            [str(n).strip() for n in raw_names if str(n).strip()]
            if isinstance(raw_names, list)
            else []
        )
        action = str(parameters.get("action") or "").strip().lower()
        if not action:
            if names:
                action = "get"
            elif query:
                action = "search"
            elif group:
                action = "list"
            else:
                action = "groups"

        if action == "groups":
            groups = pool.groups()
            yield ToolOutput(
                summary=f"{len(groups)} tool group(s), {len(pool)} tool(s)",
                details=json.dumps(
                    {"groups": groups, "total_tools": len(pool)}, ensure_ascii=False
                ),
                details_format="json",
            )
            return

        if action == "list":
            available = pool.group_names()
            target_group = group
            if target_group is None:
                if len(available) == 1:
                    target_group = available[0]
                else:
                    yield ToolOutput(
                        summary=f"{len(available)} groups — specify group",
                        details=json.dumps(
                            {
                                "groups": pool.groups(),
                                "hint": "Specify group='<slug>' to list compact tool names.",
                            },
                            ensure_ascii=False,
                        ),
                        details_format="json",
                    )
                    return
            if target_group not in available:
                yield ToolOutput(
                    summary=f"unknown group: {target_group}",
                    details=json.dumps(
                        {
                            "error": f"Unknown tool group '{target_group}'.",
                            "available_groups": available,
                        },
                        ensure_ascii=False,
                    ),
                    details_format="json",
                    is_error=True,
                )
                return
            limit = _clamp_int(
                parameters.get("limit"), _DEFAULT_LIST_LIMIT, low=1, high=_MAX_LIST_LIMIT
            )
            items, total = pool.list_group(target_group, limit=limit)
            yield ToolOutput(
                summary=f"{target_group}: {len(items)}/{total} tools",
                details=json.dumps(
                    {
                        "group": target_group,
                        "total": total,
                        "returned": len(items),
                        "tools": items,
                    },
                    ensure_ascii=False,
                ),
                details_format="json",
            )
            return

        if action == "get":
            if not names:
                yield ToolOutput(
                    summary="names required for get",
                    details="Provide names=[...] with one or more tool names.",
                    details_format="text",
                    is_error=True,
                )
                return
            specs, errors = pool.get(names[:10], group=group)
            payload: dict[str, Any] = {"tools": specs}
            if errors:
                payload["errors"] = errors
            yield ToolOutput(
                summary=f"loaded {len(specs)} tool schema(s)",
                details=json.dumps(payload, ensure_ascii=False),
                details_format="json",
                is_error=not specs and bool(errors),
            )
            return

        if action == "search":
            if group is not None and group not in pool.group_names():
                yield ToolOutput(
                    summary=f"unknown group: {group}",
                    details=json.dumps(
                        {
                            "error": f"Unknown tool group '{group}'.",
                            "available_groups": pool.group_names(),
                        },
                        ensure_ascii=False,
                    ),
                    details_format="json",
                    is_error=True,
                )
                return
            limit = _clamp_int(
                parameters.get("limit"), _DEFAULT_SEARCH_LIMIT, low=1, high=_MAX_SEARCH_RETURN
            )
            specs, total = pool.search(query, group=group, limit=limit)
            payload = {
                "query": query,
                "total_matches": total,
                "returned": len(specs),
                "tools": specs,
            }
            if group:
                payload["group"] = group
            if not specs:
                payload["available_groups"] = pool.group_names()
            yield ToolOutput(
                summary=f"{len(specs)}/{total} match(es) for '{query or '*'}'",
                details=json.dumps(payload, ensure_ascii=False),
                details_format="json",
            )
            return

        yield ToolOutput(
            summary=f"unsupported action: {action}",
            details="action must be one of: groups, list, search, get.",
            details_format="text",
            is_error=True,
        )


class ToolCallTool:
    """Invoke a deferred tool from the session's ``DeferredToolPool``."""

    name = "tool_call"
    description = "Invoke a deferred tool after checking its schema via tool_search."
    # Fail-closed baseline; ToolPolicy, PermissionHook, and ToolExecutor resolve
    # the real target entry's ToolMetadata for concurrency, RBAC, and timeouts.
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="confirm",
        timeout_seconds=None,
        ui_role="meta_proxy",
    )

    def get_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Exact name (group:tool_name)",
                },
                "arguments": {
                    "type": "object",
                    "description": "Schema-matching object (default {})",
                },
                **REMARK_PROPERTY,
            },
            "required": ["name", "remark"],
        }

    async def needs_permission(self, parameters: dict[str, Any]) -> bool:
        del parameters
        return True

    async def call(
        self,
        parameters: dict[str, Any],
        ctx: ToolExecutionContext,
    ) -> AsyncIterator[ToolOutput]:
        pool = ctx.turn_capabilities.deferred_pool
        entry, args, err = resolve_deferred_target(parameters, pool)
        if err is not None or entry is None:
            raw_name = (
                str(parameters.get("name") or "").strip() if isinstance(parameters, dict) else ""
            )
            extra: dict[str, Any] = {}
            if entry is not None:
                extra["deferred_tool"] = entry.canonical_name
                extra["deferred_group"] = entry.group
            elif raw_name:
                extra["deferred_tool"] = raw_name
            yield apply_remark(
                ToolOutput(
                    summary="deferred tool rejected",
                    details=err or "Unknown deferred tool.",
                    details_format="text",
                    is_error=True,
                    extra_data=extra or None,
                ),
                parameters,
            )
            return

        validation_err = validate_tool_arguments(entry, args)
        if validation_err is not None:
            spec = compact_tool_spec(entry, detailed=True)
            details = (
                f"Invalid arguments for '{entry.canonical_name}':\n"
                f"{validation_err}\n\n"
                f"Expected parameters schema:\n"
                f"{json.dumps(spec['parameters'], ensure_ascii=False)}"
            )
            yield apply_remark(
                ToolOutput(
                    summary=f"invalid arguments for {entry.canonical_name}",
                    details=details,
                    details_format="text",
                    is_error=True,
                    extra_data={
                        "deferred_tool": entry.canonical_name,
                        "deferred_group": entry.group,
                        "code": "invalid_arguments",
                    },
                ),
                parameters,
            )
            return

        produced = False
        async for out in entry.tool.call(args, ctx):
            produced = True
            extra = dict(out.extra_data) if isinstance(out.extra_data, dict) else {}
            extra.setdefault("deferred_tool", entry.canonical_name)
            extra.setdefault("deferred_group", entry.group)
            out.extra_data = extra
            yield apply_remark(out, parameters)

        if not produced:
            yield apply_remark(
                ToolOutput(
                    summary=f"{entry.canonical_name} produced no output",
                    details=f"Deferred tool '{entry.canonical_name}' produced no output.",
                    details_format="text",
                    is_error=True,
                    extra_data={
                        "deferred_tool": entry.canonical_name,
                        "deferred_group": entry.group,
                    },
                ),
                parameters,
            )
