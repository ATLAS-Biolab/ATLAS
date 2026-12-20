"""Tool execution policy — batching and concurrency.

Readonly tools in a consecutive run may execute concurrently (semaphore-
capped). Side-effect / unclassified tools each form their own serial batch
and always execute — never skipped for policy limits.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Generic, Literal, TypeVar

from core.tools.base import ToolMetadata, resolve_tool_metadata
from core.tools.builtin.deferred_tools import resolve_deferred_target
from core.tools.deferred_pool import DeferredToolPool
from core.tools.metadata_index import lookup_builtin_tool_metadata

T = TypeVar("T")


class ToolExecClass(StrEnum):
    """How a tool participates in same-iteration scheduling."""

    READONLY = "readonly"
    SIDE_EFFECT = "side_effect"


@dataclass(frozen=True)
class ToolPolicy:
    readonly_tools: frozenset[str] = frozenset()
    side_effect_tools: frozenset[str] = frozenset()
    # Semaphore for concurrent readonly tools within one batch (not a skip limit).
    max_readonly_per_iteration: int = 8


@dataclass
class ToolPolicyState:
    """Per-iteration counters (observability / future quotas)."""

    readonly_used: int = 0
    side_effect_used: int = 0

    def reset_iteration(self) -> None:
        self.readonly_used = 0
        self.side_effect_used = 0


@dataclass(frozen=True)
class ToolCallBatch(Generic[T]):
    """One scheduling unit: concurrent readonly group, or a single serial call."""

    mode: Literal["concurrent", "serial"]
    calls: tuple[T, ...]

    @property
    def concurrent(self) -> bool:
        return self.mode == "concurrent"


def classify_tool(
    tool_name: str,
    policy: ToolPolicy,
    *,
    tool: Any | None = None,
    params: dict[str, Any] | None = None,
    deferred_pool: DeferredToolPool | None = None,
) -> ToolExecClass:
    """Classify a tool for same-iteration concurrency scheduling.

    Precedence (fail-closed):
    1. If ``tool_call`` targets an entry in *deferred_pool*, classify that target tool & args.
    2. Explicit runtime overrides: ``policy.side_effect_tools`` (force serial) or
       ``policy.readonly_tools`` (force concurrent).
    3. Declarative ``ToolMetadata`` on *tool* (supports parameter-aware ``metadata_for``).
    4. Builtin SSOT ``ToolMetadata`` index lookup by *tool_name* (and *params*).
    5. Fail-closed ``SIDE_EFFECT``.
    """
    effective_params = params
    if tool_name == "tool_call" and deferred_pool is not None:
        entry, target_args, err = resolve_deferred_target(params, deferred_pool)
        if err is not None or entry is None:
            return ToolExecClass.SIDE_EFFECT
        tool = entry.tool
        tool_name = entry.tool.name
        effective_params = target_args

    if tool_name in policy.side_effect_tools:
        return ToolExecClass.SIDE_EFFECT
    if tool_name in policy.readonly_tools:
        return ToolExecClass.READONLY

    if tool is not None and (
        isinstance(getattr(tool, "metadata", None), ToolMetadata)
        or callable(getattr(tool, "metadata_for", None))
    ):
        meta = resolve_tool_metadata(tool, effective_params)
        return ToolExecClass.READONLY if meta.concurrency_safe else ToolExecClass.SIDE_EFFECT

    indexed = lookup_builtin_tool_metadata(tool_name, effective_params)
    if indexed is not None:
        return ToolExecClass.READONLY if indexed.concurrency_safe else ToolExecClass.SIDE_EFFECT

    return ToolExecClass.SIDE_EFFECT


def record_tool_classification(
    tool_name: str,
    policy: ToolPolicy,
    state: ToolPolicyState,
    *,
    kind: ToolExecClass | None = None,
) -> ToolExecClass:
    """Classify and bump per-iteration counters (never rejects)."""
    resolved = kind if kind is not None else classify_tool(tool_name, policy)
    if resolved is ToolExecClass.READONLY:
        state.readonly_used += 1
    else:
        state.side_effect_used += 1
    return resolved


def partition_tool_calls(
    calls: Sequence[T],
    policy: ToolPolicy,
    *,
    name_of: Callable[[T], str] | None = None,
    classifier: Callable[[T], ToolExecClass] | None = None,
) -> list[ToolCallBatch[T]]:
    """Group calls by execution mode without reordering them.

    - Consecutive readonly tools → one ``concurrent`` batch.
    - Each side-effect (or unknown) tool → its own ``serial`` batch.
    """
    if not calls:
        return []

    def _name(call: T) -> str:
        if name_of is not None:
            return name_of(call)
        tool_name = getattr(call, "tool_name", None)
        if tool_name is None:
            raise TypeError(f"call {call!r} has no tool_name; pass name_of=")
        return str(tool_name)

    batches: list[ToolCallBatch[T]] = []
    readonly_buf: list[T] = []

    def flush_readonly() -> None:
        nonlocal readonly_buf
        if readonly_buf:
            batches.append(ToolCallBatch(mode="concurrent", calls=tuple(readonly_buf)))
            readonly_buf = []

    for call in calls:
        exec_class = (
            classifier(call) if classifier is not None else classify_tool(_name(call), policy)
        )
        if exec_class is ToolExecClass.READONLY:
            readonly_buf.append(call)
        else:
            flush_readonly()
            batches.append(ToolCallBatch(mode="serial", calls=(call,)))
    flush_readonly()
    return batches


def evaluate_tool_execution(
    tool_name: str,
    policy: ToolPolicy,
    state: ToolPolicyState,
) -> str | None:
    """Record classification; always returns None (tools are never skipped)."""
    record_tool_classification(tool_name, policy, state)
    return None
