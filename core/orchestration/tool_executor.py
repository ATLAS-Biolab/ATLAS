"""Tool execution and persistence.

Tool scheduling rules:
- consecutive readonly tools run concurrently (semaphore-capped);
- side-effect tools run one-at-a-time, in order;
- policy never skips a call (no side_effect_limit / readonly_limit).

On cancel, every tool_call_id from the current batch gets a persisted
cancelled/error tool_result so the next LLM turn never sees orphan
assistant.tool_calls (OpenAI protocol). Incomplete/truncated calls use the
same pairing: keep the tool_call, persist a synthetic error result, do not
execute.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from time import monotonic
from typing import Any

from core.auth.permissions import (
    USER_SKIPPED,
    AuthRevokedDecision,
    PermissionTimeoutDecision,
    PolicyDeniedDecision,
    TurnAuthRevokedError,
    UserDeclinedDecision,
)
from core.config.models import CompressionConfig, MultimodalConfig
from core.media.normalize import VisionImageCache
from core.messages.context import MessageContext
from core.messages.models import (
    AWAITING_USER_INPUT_CODE,
    DisplayMessage,
    MessageType,
    UnifiedMessage,
    is_awaiting_user_input_skip,
)
from core.messages.ownership import ExecutionOwnershipLostError
from core.messages.parsed import ToolCall
from core.messages.parts import MessagePart, TextPart
from core.messages.protocol.tool_args import argument_parse_failure
from core.messages.sanitize import strip_null_bytes
from core.messages.store import MessageStore
from core.monitoring.metrics import observe_tool_call
from core.orchestration.loop_guard import tool_call_signature
from core.orchestration.permission_hook import PermissionHook
from core.orchestration.query_context import QueryContext
from core.orchestration.tool_policy import (
    ToolExecClass,
    classify_tool,
    partition_tool_calls,
    record_tool_classification,
)
from core.providers.memory import MemoryPort, ReadOnlyMemoryPort
from core.skills.session_tracker import SkillSessionTracker
from core.tools.base import (
    PORT_MEMORY,
    CancelToken,
    InvalidToolRequiresError,
    Tool,
    ToolExecutionContext,
    ToolResult,
    ToolServices,
    TurnCapabilities,
    TurnIdentity,
    extract_extensions,
    parse_tool_requires,
    resolve_tool_metadata,
)
from core.tools.builtin.deferred_tools import (
    deferred_pool_from_ports,
    evaluate_deferred_policy,
    resolve_deferred_target,
)
from core.tools.deferred_pool import DeferredToolEntry, validate_schema_arguments
from core.tools.metadata_index import tool_ui_role
from core.tools.output_budget import (
    DEFAULT_TOOL_RESULT_PREVIEW_CHARS,
    DEFAULT_TOOL_RESULT_PREVIEW_TOKENS,
    EXEMPT_TOOL_NAMES,
    BudgetedOutput,
    ExistingSpill,
    apply_single_output_budget,
    effective_tool_budgets,
    parse_existing_spills,
    strip_ansi,
)
from core.tools.paths import WorkspaceScope, redact_host_paths, user_scope
from core.tools.registry import ToolRegistry
from core.tools.remark import pending_display_params, pending_tool_details, pending_tool_summary

logger = logging.getLogger(__name__)

# 回调签名：(skill_id, user_id, success) → None。由组合根注入 SkillUsageRepository.record_use。
SkillUsageHook = Callable[[str, str, bool], Awaitable[None]]

_CANCELLED_CONTENT = "Tool execution cancelled"
_CANCELLED_SUMMARY = "Tool cancelled"
# Keep the incomplete call for transcript consistency,
# do not execute truncated arguments, pair a tool_result. This hint is only
# for a cut-off payload. A finished payload that fails JSON parsing returns
# the decoder error instead (see argument_parse_failure).
_INCOMPLETE_CONTENT = (
    "Error: this tool call was not executed because its arguments were "
    "incomplete (output truncated or arguments could not be used). "
    "Resume mid-thought: retry with a smaller payload — one file_write per "
    "file; for a large file, write a first slice then file_edit to append "
    "(do not file_write the same path again). For skills, write files under "
    "/workspace/skills/<slug>/ and call skill_publish once. Do not recap."
)
_INCOMPLETE_SUMMARY = "工具调用未完成，未执行"
_PARSE_FAILURE_SUMMARY = "工具参数无法解析，未执行"


def _incomplete_result(call: ToolCall) -> ToolResult:
    """Pair an unusable call. Truncation keeps the write hint; other failures do not."""
    failure = argument_parse_failure(call.raw)
    if failure is None:
        content, summary = _INCOMPLETE_CONTENT, _INCOMPLETE_SUMMARY
    else:
        content, summary = f"JSON parse failed: {failure}", _PARSE_FAILURE_SUMMARY
    return ToolResult(
        tool_call_id=call.tool_call_id,
        content=content,
        summary=summary,
        is_error=True,
    )


def _auth_revoked_summary(reason: str, language: str | None) -> str:
    if reason == "project_access_revoked":
        return (
            "Project write access revoked — turn aborted"
            if language == "en-US"
            else "项目写权限已撤销，任务已中止"
        )
    return (
        "Account access revoked — turn aborted"
        if language == "en-US"
        else "账号权限已失效，任务已中止"
    )


def _auth_revoked_result(
    call: ToolCall,
    reason: str,
    language: str | None,
    *,
    extra_data: dict[str, object] | None = None,
) -> ToolResult:
    extra: dict[str, object] = dict(extra_data or {})
    extra["code"] = reason
    return ToolResult(
        tool_call_id=call.tool_call_id,
        content=f"Tool execution aborted: {reason}",
        summary=_auth_revoked_summary(reason, language),
        is_error=True,
        extra_data=extra,
    )


_SPILL_READER_TOOLS = ("file_read", "grep", "bash", "python")


def _available_spill_readers(ctx: QueryContext) -> tuple[str, ...]:
    """Return workspace-reading tools the current agent is actually allowed to call."""
    ports = ctx.user_context.get("_ports") or {}
    if ports.get("review_readonly"):
        return ()
    present = {tool.name for tool in ctx.tools}
    return tuple(name for name in _SPILL_READER_TOOLS if name in present)


def _resolve_workspace_resolver(
    user_context: dict, *, registry: ToolRegistry | None = None
) -> Any | None:
    ports = user_context.get("_ports")
    if isinstance(ports, dict):
        resolver = ports.get("workspace_resolver")
        if resolver is not None:
            return resolver
    resolver = user_context.get("workspace_resolver")
    if resolver is not None:
        return resolver
    if registry is not None:
        for tool in registry.list():
            tool_resolver = getattr(tool, "_workspace_resolver", None)
            if tool_resolver is not None:
                return tool_resolver
    return None


def _resolve_scope(user_context: dict) -> WorkspaceScope:
    """Prefer the scope enriched by QuerySession (session scope for daily chat).

    Falls back to user scope so ephemeral callers that don't enrich the context
    keep working. Project callers must pass the member scope explicitly.
    """
    scope = user_context.get("workspace_scope")
    if isinstance(scope, WorkspaceScope):
        return scope
    if user_context.get("project_id"):
        raise ValueError("project sessions require an explicit member workspace_scope")
    return user_scope(str(user_context.get("user_id", "user")))


@dataclass(slots=True)
class _PreparedCall:
    """Validated and permission-approved tool call ready for execution."""

    call: ToolCall
    tool: Tool | None
    deferred_entry: DeferredToolEntry | None
    deferred_args: dict[str, Any]


@dataclass(slots=True)
class _RoundBudgetState:
    """Per-round token caps and cumulative token counter across batches."""

    single_cap: int
    round_cap: int
    used_tokens: int = 0


@dataclass(slots=True)
class _PendingPersist:
    """Completed tool call waiting for unified budget check and persistence."""

    call: ToolCall
    intermediate: list[ToolResult]
    final: ToolResult
    nudge: str | None
    label: str
    sanitized: str
    existing_spills: tuple[ExistingSpill, ...]
    budgeted: BudgetedOutput


class ToolExecutor:
    def __init__(
        self,
        *,
        registry: ToolRegistry,
        store: MessageStore,
        context: MessageContext,
        storage_root: str = "/tmp/atlas",
        permission_hook: PermissionHook | None = None,
        skill_usage_hook: SkillUsageHook | None = None,
        skill_tracker: SkillSessionTracker | None = None,
        multimodal_config: MultimodalConfig | None = None,
        image_cache: VisionImageCache | None = None,
        compression_config: CompressionConfig | None = None,
    ) -> None:
        self._registry = registry
        self._store = store
        self._context = context
        self._storage_root = storage_root
        self._permission_hook = permission_hook
        self._skill_usage_hook = skill_usage_hook
        self._skill_tracker = skill_tracker
        self._multimodal_config = multimodal_config
        self._image_cache = image_cache
        self._compression = compression_config or CompressionConfig()

    def ui_role(self, tool_name: str, parameters: dict[str, Any] | None = None) -> str:
        """Resolve canonical ToolMetadata.ui_role using this executor's registry."""
        return tool_ui_role(tool_name, tool=self._registry.get(tool_name), parameters=parameters)

    def _new_round_budget(self, ctx: QueryContext) -> _RoundBudgetState:
        raw_window = ctx.resolved_model.context_window if ctx.resolved_model is not None else None
        shrink = getattr(ctx, "reactive_shrink", 1.0)
        ctx_window = (
            max(1, int(raw_window * shrink))
            if raw_window and raw_window > 0 and isinstance(shrink, (int, float)) and shrink > 0
            else raw_window
        )
        single_cap, round_cap = effective_tool_budgets(
            max_tokens=self._compression.tool_result_max_tokens,
            round_max_tokens=self._compression.tool_result_round_max_tokens,
            context_window=ctx_window,
        )
        return _RoundBudgetState(single_cap=single_cap, round_cap=round_cap)

    async def execute(
        self,
        ctx: QueryContext,
        tool_calls: list[ToolCall],
    ) -> AsyncIterator[DisplayMessage]:
        if not tool_calls:
            return

        done_ids: set[str] = set()
        round_budget = self._new_round_budget(ctx)
        try:
            pool = deferred_pool_from_ports(ctx.user_context.get("_ports"))

            def _classify(call: ToolCall) -> ToolExecClass:
                return classify_tool(
                    call.tool_name,
                    ctx.tool_policy,
                    tool=self._registry.get(call.tool_name),
                    params=call.parameters,
                    deferred_pool=pool,
                )

            batches = partition_tool_calls(tool_calls, ctx.tool_policy, classifier=_classify)
            for batch in batches:
                if ctx.cancelled or ctx.auth_revoked_reason or ctx.await_user_input:
                    break
                if batch.concurrent and len(batch.calls) > 1:
                    for call in batch.calls:
                        if ctx.cancelled or ctx.auth_revoked_reason or ctx.await_user_input:
                            break
                        if self._should_emit_pending_tool(call):
                            yield self._pending_tool_display(ctx, call)
                    if ctx.cancelled or ctx.auth_revoked_reason or ctx.await_user_input:
                        break
                    async for message in self._execute_concurrent(
                        ctx, list(batch.calls), done_ids, round_budget
                    ):
                        yield message
                else:
                    for call in batch.calls:
                        if ctx.cancelled or ctx.auth_revoked_reason or ctx.await_user_input:
                            break
                        if self._should_emit_pending_tool(call):
                            yield self._pending_tool_display(ctx, call)
                        async for message in self._execute_one(ctx, call, done_ids, round_budget):
                            yield message
        except ExecutionOwnershipLostError:
            # 失权后不得补写合成 cancelled tool_result，避免污染已由恢复或新执行者接管的历史。
            raise
        except asyncio.CancelledError:
            async for message in self._finalize_cancelled(ctx, tool_calls, done_ids):
                yield message
            raise

        if ctx.cancelled:
            async for message in self._finalize_cancelled(ctx, tool_calls, done_ids):
                yield message
        elif ctx.auth_revoked_reason:
            async for message in self._finalize_auth_revoked(ctx, tool_calls, done_ids):
                yield message
        elif ctx.await_user_input:
            await self._finalize_await_user_input(ctx, tool_calls, done_ids)

    async def _finalize_cancelled(
        self,
        ctx: QueryContext,
        tool_calls: list[ToolCall],
        done_ids: set[str],
    ) -> AsyncIterator[DisplayMessage]:
        """Persist a cancelled tool_result for every unfinished tool_call_id atomically.

        Persists every unfinished call before yielding so an early break or second
        cancel on the consumer side can never leave orphan assistant.tool_calls.
        """
        pending = [call for call in tool_calls if call.tool_call_id not in done_ids]
        if not pending:
            return

        async def _persist_all() -> list[DisplayMessage]:
            persisted: list[DisplayMessage] = []
            for call in pending:
                if call.tool_call_id in done_ids:
                    continue
                done_ids.add(call.tool_call_id)
                persisted.append(
                    await self._persist_tool_result(
                        ctx,
                        call,
                        content=_CANCELLED_CONTENT,
                        summary=_CANCELLED_SUMMARY,
                        is_error=True,
                    )
                )
            return persisted

        persisted = await asyncio.shield(_persist_all())
        for display in persisted:
            yield display

    async def _finalize_auth_revoked(
        self,
        ctx: QueryContext,
        tool_calls: list[ToolCall],
        done_ids: set[str],
    ) -> AsyncIterator[DisplayMessage]:
        """Persist paired aborted tool_results so next LLM turn never sees orphan tool_calls."""
        pending = [call for call in tool_calls if call.tool_call_id not in done_ids]
        if not pending:
            return
        reason = ctx.auth_revoked_reason or "account_disabled"

        async def _persist_all() -> list[DisplayMessage]:
            persisted: list[DisplayMessage] = []
            for call in pending:
                if call.tool_call_id in done_ids:
                    continue
                done_ids.add(call.tool_call_id)
                aborted = _auth_revoked_result(call, reason, ctx.language)
                persisted.append(
                    await self._persist_tool_result(
                        ctx,
                        call,
                        content=aborted.content,
                        summary=aborted.summary,
                        is_error=True,
                        extra_data=aborted.extra_data,
                    )
                )
            return persisted

        persisted = await asyncio.shield(_persist_all())
        for display in persisted:
            yield display

    async def _finalize_await_user_input(
        self,
        ctx: QueryContext,
        tool_calls: list[ToolCall],
        done_ids: set[str],
    ) -> None:
        """Persist model-only paired tool_results for calls queued behind an HITL pause.

        Not yielded to the user stream (and hidden by ``is_user_visible``) so
        skipped tools never appear as executed actions in the chat transcript.
        """
        pending = [call for call in tool_calls if call.tool_call_id not in done_ids]
        if not pending:
            return

        async def _persist_all() -> None:
            for call in pending:
                if call.tool_call_id in done_ids:
                    continue
                done_ids.add(call.tool_call_id)
                await self._persist_tool_result(
                    ctx,
                    call,
                    content="Skipped: waiting for user input before running further tools.",
                    summary="skipped: awaiting user input",
                    is_error=False,
                    extra_data={"code": AWAITING_USER_INPUT_CODE},
                )

        await asyncio.shield(_persist_all())

    async def _execute_concurrent(
        self,
        ctx: QueryContext,
        calls: list[ToolCall],
        done_ids: set[str],
        round_budget: _RoundBudgetState,
    ) -> AsyncIterator[DisplayMessage]:
        """Preflight sequentially (no stacked permission dialogs), then execute concurrently."""
        # Phase 1: sequential preflight (policy, validation, permission confirmation).
        # Checking permissions sequentially guarantees concurrent batches (e.g. multiple
        # url_fetch calls) never stack overlapping permission bubbles and immediately
        # honour a session/global "always allow" granted on the first call.
        outcomes: list[list[ToolResult] | None] = [None] * len(calls)
        prepared_slots: list[tuple[int, _PreparedCall]] = []
        for idx, call in enumerate(calls):
            if ctx.cancelled:
                outcomes[idx] = [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content=_CANCELLED_CONTENT,
                        summary=_CANCELLED_SUMMARY,
                        is_error=True,
                    )
                ]
                continue
            if ctx.auth_revoked_reason:
                outcomes[idx] = [_auth_revoked_result(call, ctx.auth_revoked_reason, ctx.language)]
                continue
            if ctx.await_user_input:
                outcomes[idx] = [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content="Skipped: waiting for user input before running further tools.",
                        summary="skipped: awaiting user input",
                        is_error=False,
                        extra_data={"code": AWAITING_USER_INPUT_CODE},
                    )
                ]
                continue
            short_circuit, prepared = await self._preflight_call(ctx, call)
            if short_circuit is not None:
                outcomes[idx] = short_circuit
            elif prepared is not None:
                prepared_slots.append((idx, prepared))

        # Phase 2: concurrent execution under semaphore for every approved call.
        cancelled_in_flight = False
        if prepared_slots:
            limit = max(1, ctx.tool_policy.max_readonly_per_iteration)
            semaphore = asyncio.Semaphore(limit)

            async def _run_prepared(prepared: _PreparedCall) -> list[ToolResult]:
                call = prepared.call
                async with semaphore:
                    if ctx.cancelled:
                        return [
                            ToolResult(
                                tool_call_id=call.tool_call_id,
                                content=_CANCELLED_CONTENT,
                                summary=_CANCELLED_SUMMARY,
                                is_error=True,
                            )
                        ]
                    if ctx.auth_revoked_reason:
                        return [_auth_revoked_result(call, ctx.auth_revoked_reason, ctx.language)]
                    if ctx.await_user_input:
                        return [
                            ToolResult(
                                tool_call_id=call.tool_call_id,
                                content=(
                                    "Skipped: waiting for user input before running further tools."
                                ),
                                summary="skipped: awaiting user input",
                                is_error=False,
                                extra_data={"code": AWAITING_USER_INPUT_CODE},
                            )
                        ]
                    try:
                        return await self._invoke_prepared(ctx, prepared)
                    except TurnAuthRevokedError as exc:
                        ctx.auth_revoked_reason = ctx.auth_revoked_reason or exc.reason
                        return [
                            _auth_revoked_result(
                                call, exc.reason, ctx.language, extra_data=exc.extra_data
                            )
                        ]
                    except Exception as exc:
                        logger.warning(
                            "concurrent tool execution failed tool=%s",
                            call.tool_name,
                            exc_info=True,
                        )
                        return [
                            ToolResult(
                                tool_call_id=call.tool_call_id,
                                content=(
                                    f"Tool '{call.tool_name}' failed with "
                                    f"{type(exc).__name__}: {exc}"
                                ),
                                summary=f"{call.tool_name} failed",
                                is_error=True,
                                extra_data={
                                    "code": "tool_exception",
                                    "error_type": type(exc).__name__,
                                },
                            )
                        ]

            tasks = [asyncio.create_task(_run_prepared(p)) for _, p in prepared_slots]
            try:
                executed = await asyncio.gather(*tasks)
                for (idx, _), results in zip(prepared_slots, executed, strict=True):
                    outcomes[idx] = results
            except asyncio.CancelledError:
                cancelled_in_flight = True
                for task_obj in tasks:
                    if not task_obj.done():
                        task_obj.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(asyncio.wait(tasks, timeout=2.0))
                for (idx, prepared), task_obj in zip(prepared_slots, tasks, strict=True):
                    if (
                        task_obj.done()
                        and not task_obj.cancelled()
                        and task_obj.exception() is None
                    ):
                        outcomes[idx] = task_obj.result()
                    else:
                        outcomes[idx] = [
                            ToolResult(
                                tool_call_id=prepared.call.tool_call_id,
                                content=_CANCELLED_CONTENT,
                                summary=_CANCELLED_SUMMARY,
                                is_error=True,
                            )
                        ]

        # Apply unified single + round-level largest-first budget, then persist all batch
        # outcomes atomically before yielding so an early break or cancel can neither drop
        # already-completed sibling work nor leave orphan ids.
        pairs = [(call, results) for call, results in zip(calls, outcomes, strict=True) if results]
        displays = await self._persist_budgeted_batch(
            ctx, pairs, done_ids, round_budget, shield=True
        )
        if cancelled_in_flight:
            # Propagate immediately before yielding so execute()'s _finalize_cancelled
            # persists every remaining batch atomically even if the consumer breaks on
            # the very first yielded cancelled message.
            raise asyncio.CancelledError()
        for message in displays:
            if not is_awaiting_user_input_skip(message):
                yield message

    async def _execute_one(
        self,
        ctx: QueryContext,
        call: ToolCall,
        done_ids: set[str],
        round_budget: _RoundBudgetState,
    ) -> AsyncIterator[DisplayMessage]:
        results = await self._collect_results(ctx, call)
        if not results:
            return
        displays = await self._persist_budgeted_batch(
            ctx, [(call, results)], done_ids, round_budget, shield=False
        )
        for message in displays:
            if not is_awaiting_user_input_skip(message):
                yield message

    async def _collect_results(
        self,
        ctx: QueryContext,
        call: ToolCall,
    ) -> list[ToolResult]:
        short_circuit, prepared = await self._preflight_call(ctx, call)
        if short_circuit is not None or prepared is None:
            return short_circuit or []
        return await self._invoke_prepared(ctx, prepared)

    async def _preflight_call(
        self,
        ctx: QueryContext,
        call: ToolCall,
    ) -> tuple[list[ToolResult] | None, _PreparedCall | None]:
        ports = ctx.user_context.get("_ports") or {}
        pool = deferred_pool_from_ports(ports)
        tool = self._registry.get(call.tool_name)
        deferred_entry: DeferredToolEntry | None = None
        deferred_args: dict[str, Any] = {}
        if call.tool_name == "tool_call" and pool is not None:
            deferred_entry, deferred_args, _err = resolve_deferred_target(call.parameters, pool)

        exec_kind = classify_tool(
            call.tool_name,
            ctx.tool_policy,
            tool=tool,
            params=call.parameters,
            deferred_pool=pool,
        )
        record_tool_classification(
            call.tool_name, ctx.tool_policy, ctx.policy_state, kind=exec_kind
        )

        if call.is_incomplete:
            return [_incomplete_result(call)], None

        label = deferred_entry.canonical_name if deferred_entry is not None else call.tool_name
        sig_params = deferred_args if deferred_entry is not None else call.parameters
        target_tool = deferred_entry.tool if deferred_entry is not None else tool
        if target_tool is not None:
            try:
                required_caps = parse_tool_requires(target_tool)
            except InvalidToolRequiresError as exc:
                summary = (
                    "Tool capability contract invalid"
                    if ctx.language == "en-US"
                    else "工具能力声明无效"
                )
                return [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content=f"Tool '{label}' has an invalid requires declaration: {exc}",
                        summary=summary,
                        is_error=True,
                        extra_data={"code": "capability_unavailable"},
                    )
                ], None
            if "memory" in required_caps:
                mem_service = ports.get(PORT_MEMORY)
                if ctx.memory_access == "none" or not isinstance(mem_service, MemoryPort):
                    summary = (
                        "Personal memory is unavailable for this turn"
                        if ctx.language == "en-US"
                        else "当前轮次不可用个人记忆能力"
                    )
                    return [
                        ToolResult(
                            tool_call_id=call.tool_call_id,
                            content=(
                                f"Tool '{label}' requires capability 'memory', "
                                "which is unavailable for this turn"
                            ),
                            summary=summary,
                            is_error=True,
                            extra_data={
                                "code": "capability_unavailable",
                                "missing_capability": "memory",
                            },
                        )
                    ], None
        if ctx.tool_loop_guard.should_block(tool_call_signature(label, sig_params)):
            return [
                ctx.tool_loop_guard.blocked_result(
                    tool_call_id=call.tool_call_id,
                    tool_name=label,
                    language=ctx.language,
                )
            ], None

        # When no permission_hook is installed (e.g. pure ToolExecutor unit tests), still
        # enforce PolicyEvaluator directly so policy_evaluator is never bypassed.
        if self._permission_hook is None:
            policy = ports.get("policy_evaluator")
            if policy is not None:
                from core.agents.policy import resolve_policy_metadata

                tool_meta = resolve_policy_metadata(tool, call.parameters)
                try:
                    denied = (
                        policy.evaluate(
                            "tool", call.tool_name, params=call.parameters, metadata=tool_meta
                        )
                        == "deny"
                    )
                except TypeError:
                    denied = policy.evaluate("tool", call.tool_name) == "deny"
                if not denied and deferred_entry is not None:
                    denied = (
                        evaluate_deferred_policy(policy, deferred_entry, deferred_args) == "deny"
                    )
                if not denied and call.tool_name.startswith("mcp__"):
                    binding = getattr(tool, "_binding", None)
                    meta = getattr(binding, "metadata", None) or {}
                    slug = str(meta.get("slug") or "").strip()
                    remote = str(meta.get("remote_tool") or call.tool_name).strip()
                    mcp_target = f"{slug}:{remote}" if slug else remote
                    side_effect = bool(getattr(binding, "side_effect", False))
                    if hasattr(policy, "is_mcp_binding_allowed"):
                        denied = not policy.is_mcp_binding_allowed(
                            mcp_target, side_effect=side_effect
                        )
                    else:
                        denied = policy.evaluate("mcp", mcp_target) == "deny"
                    if not denied:
                        denied = policy.evaluate("mcp", call.tool_name) == "deny"
                if denied:
                    denied_name = (
                        deferred_entry.canonical_name
                        if deferred_entry is not None
                        else call.tool_name
                    )
                    summary = "Denied by agent policy" if ctx.language == "en-US" else "策略已禁止"
                    return [
                        ToolResult(
                            tool_call_id=call.tool_call_id,
                            content=f"Tool '{denied_name}' is denied by agent policy",
                            summary=summary,
                            is_error=True,
                            extra_data={"code": "policy_denied"},
                        )
                    ], None

        schema_err: str | None = None
        if (
            tool is not None
            and call.tool_name != "tool_call"
            and not call.tool_name.startswith("mcp__")
        ):
            normalized_params, schema_err = validate_schema_arguments(
                tool.get_schema(),
                call.parameters,
                ignore_required=frozenset({"remark"}),
                coerce_primitives=True,
            )
            if normalized_params is not call.parameters:
                call = replace(call, parameters=normalized_params)

        validator = getattr(tool, "validate_before_confirm", None)
        if callable(validator):
            blocked = await validator(call.parameters, self._build_exec_ctx(ctx))
            if blocked is not None:
                return [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content=blocked.details,
                        summary=blocked.summary,
                        details_format=blocked.details_format,
                        metrics=blocked.metrics,
                        artifacts=blocked.artifacts,
                        is_error=blocked.is_error,
                        extra_data=blocked.extra_data,
                        await_input=blocked.await_input,
                        content_parts=list(blocked.content_parts),
                    )
                ], None

        if schema_err is not None:
            summary = (
                f"Invalid arguments for {call.tool_name}"
                if ctx.language == "en-US"
                else f"{call.tool_name} 参数格式无效"
            )
            return [
                ToolResult(
                    tool_call_id=call.tool_call_id,
                    content=f"Invalid arguments for tool '{call.tool_name}':\n{schema_err}",
                    summary=summary,
                    is_error=True,
                    extra_data={"code": "invalid_tool_arguments"},
                )
            ], None

        if self._permission_hook is not None:
            ports_with_lookup = dict(ctx.user_context.get("_ports") or {})
            ports_with_lookup["_active_tool_lookup"] = self._registry.get
            hook_ctx = {**ctx.user_context, "_ports": ports_with_lookup}
            if self._storage_root:
                hook_ctx.setdefault("storage_root", self._storage_root)
            decision = await self._permission_hook.allow_execution(
                tool_name=call.tool_name,
                params=call.parameters,
                user_context=hook_ctx,
            )
            if isinstance(decision, AuthRevokedDecision):
                ctx.auth_revoked_reason = ctx.auth_revoked_reason or decision.reason
                return [_auth_revoked_result(call, decision.reason, ctx.language)], None
            if isinstance(decision, PolicyDeniedDecision):
                denied_name = decision.tool_name or (
                    deferred_entry.canonical_name if deferred_entry is not None else call.tool_name
                )
                summary = "Denied by agent policy" if ctx.language == "en-US" else "策略已禁止"
                return [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content=f"Tool '{denied_name}' is denied by agent policy",
                        summary=summary,
                        is_error=True,
                        extra_data={"code": "policy_denied"},
                    )
                ], None
            if decision == USER_SKIPPED:
                skip_extra: dict[str, object] = {"code": USER_SKIPPED}
                if call.tool_name == "project_dispatch":
                    summary = (
                        "Dispatch skipped. The task was not sent."
                        if ctx.language == "en-US"
                        else "已跳过派发，任务未发出。"
                    )
                    project_name = str(call.parameters.get("project_name") or "").strip()
                    if project_name:
                        skip_extra["project_name"] = project_name
                else:
                    summary = (
                        "Project creation skipped."
                        if ctx.language == "en-US"
                        else "已跳过，未创建项目。"
                    )
                    project_name = str(call.parameters.get("name") or "").strip()
                    if project_name:
                        skip_extra["name"] = project_name
                return [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content=summary,
                        summary=summary,
                        extra_data=skip_extra,
                    )
                ], None
            if isinstance(decision, UserDeclinedDecision):
                summary = "Declined by user" if ctx.language == "en-US" else "用户已拒绝"
                return [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content=(
                            "Tool execution was declined by the user. Do not retry this "
                            "action or bypass it via another tool or subagent unless the "
                            "user explicitly asks."
                        ),
                        summary=summary,
                        is_error=True,
                        extra_data={"code": "user_declined"},
                    )
                ], None
            if isinstance(decision, PermissionTimeoutDecision):
                summary = "Permission timed out" if ctx.language == "en-US" else "授权超时"
                return [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content=(
                            "Tool execution was not approved before the permission prompt "
                            "timed out. Ask the user before retrying."
                        ),
                        summary=summary,
                        is_error=True,
                        extra_data={"code": "permission_timeout"},
                    )
                ], None
            if not decision:
                summary = (
                    "Denied by permission policy" if ctx.language == "en-US" else "权限策略已拒绝"
                )
                return [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content="Tool execution denied by permission policy",
                        summary=summary,
                        is_error=True,
                        extra_data={"code": "permission_denied"},
                    )
                ], None

        return None, _PreparedCall(
            call=call,
            tool=tool,
            deferred_entry=deferred_entry,
            deferred_args=deferred_args,
        )

    async def _invoke_prepared(
        self,
        ctx: QueryContext,
        prepared: _PreparedCall,
    ) -> list[ToolResult]:
        call = prepared.call
        tool = prepared.tool
        deferred_entry = prepared.deferred_entry
        deferred_args = prepared.deferred_args
        exec_ctx = self._build_exec_ctx(ctx)
        started = monotonic()
        results: list[ToolResult] = []
        effective_tool = deferred_entry.tool if deferred_entry is not None else tool
        effective_params = deferred_args if deferred_entry is not None else call.parameters
        timeout_s = (
            resolve_tool_metadata(effective_tool, effective_params).timeout_seconds
            if effective_tool is not None
            else None
        )
        label = deferred_entry.canonical_name if deferred_entry is not None else call.tool_name
        timeout_cm: asyncio.Timeout | None = None
        try:
            if timeout_s is not None and timeout_s > 0:
                async with asyncio.timeout(timeout_s) as timeout_cm:
                    async for result in self._registry.execute_each(call, exec_ctx):
                        results.append(result)
            else:
                async for result in self._registry.execute_each(call, exec_ctx):
                    results.append(result)
        except TurnAuthRevokedError as exc:
            ctx.auth_revoked_reason = ctx.auth_revoked_reason or exc.reason
            return [_auth_revoked_result(call, exc.reason, ctx.language, extra_data=exc.extra_data)]
        except TimeoutError as exc:
            if timeout_cm is not None and timeout_cm.expired() and timeout_s is not None:
                logger.warning("tool execution timed out tool=%s timeout=%ss", label, timeout_s)
                summary = f"{label} timed out" if ctx.language == "en-US" else f"{label} 执行超时"
                results = [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content=f"Tool '{label}' timed out after {timeout_s:g}s.",
                        summary=summary,
                        is_error=True,
                        extra_data={"code": "tool_timeout", "timeout_seconds": timeout_s},
                    )
                ]
            else:
                logger.warning(
                    "tool execution raised inner TimeoutError tool=%s", label, exc_info=True
                )
                detail = str(exc) or "operation timed out"
                results = [
                    ToolResult(
                        tool_call_id=call.tool_call_id,
                        content=f"Tool '{label}' failed with TimeoutError: {detail}",
                        summary=f"{label} failed",
                        is_error=True,
                        extra_data={"code": "tool_exception", "error_type": "TimeoutError"},
                    )
                ]
        except Exception as exc:
            logger.warning("tool execution raised unexpected error tool=%s", label, exc_info=True)
            results = [
                ToolResult(
                    tool_call_id=call.tool_call_id,
                    content=f"Tool '{label}' failed with {type(exc).__name__}: {exc}",
                    summary=f"{label} failed",
                    is_error=True,
                    extra_data={"code": "tool_exception", "error_type": type(exc).__name__},
                )
            ]
        # HITL clarification: an interactive tool asked the user a question — signal
        # the loop to end the turn after this batch and return control to the user.
        if any(result.await_input for result in results):
            ctx.await_user_input = True
        # Propagate refreshed turn-scoped skill ports (e.g. after skill_publish)
        # back to ctx.user_context["_ports"] so subsequent skill_get / skill_search /
        # sandbox mounts in this SAME turn immediately see newly published skills.
        orig_ports = ctx.user_context.get("_ports")
        if isinstance(orig_ports, dict):
            for port_key in ("user_skill_summaries", "skill_visibility_scope"):
                if port_key in exec_ctx.ports and exec_ctx.ports[port_key] is not orig_ports.get(
                    port_key
                ):
                    orig_ports[port_key] = exec_ctx.ports[port_key]
        last_error = bool(results) and results[-1].is_error
        duration_s = monotonic() - started
        observe_tool_call(
            tool=call.tool_name,
            outcome="error" if last_error else "ok",
            duration=duration_s,
        )
        if results:
            duration_ms = max(0, int(duration_s * 1000))
            results[-1].metrics = {**(results[-1].metrics or {}), "duration_ms": duration_ms}
        # skill_get 记录使用统计（跳过 not_found / ambiguous / 无效请求，避免污染 skill_usage 表）。
        if call.tool_name == "skill_get":
            extra = results[-1].extra_data if results else None
            skip_usage = bool(extra.get("skip_usage")) if isinstance(extra, dict) else False
            resolved_skill_id = str(extra.get("skill_id") or "") if isinstance(extra, dict) else ""
            raw_skill_id = str(call.parameters.get("skill_id") or "")
            canonical_skill_id = "" if skip_usage else (resolved_skill_id or raw_skill_id)
            if self._skill_usage_hook is not None and canonical_skill_id:
                try:
                    await self._skill_usage_hook(
                        canonical_skill_id, exec_ctx.user_id, success=not last_error
                    )
                except Exception:
                    logger.warning("skill usage hook failed", exc_info=True)
            if self._skill_tracker is not None and not last_error and canonical_skill_id:
                version = str(extra.get("skill_version") or "") if isinstance(extra, dict) else ""
                self._skill_tracker.record(
                    ctx.session_id,
                    canonical_skill_id,
                    source="get",
                    version=version,
                )
        return results

    def _build_exec_ctx(self, ctx: QueryContext) -> ToolExecutionContext:
        ports = dict(ctx.user_context.get("_ports") or {})
        if ctx.memory_access == "none":
            ports.pop(PORT_MEMORY, None)
        elif ctx.memory_access == "read_only":
            raw_mem = ports.get(PORT_MEMORY)
            if raw_mem is not None and not isinstance(raw_mem, ReadOnlyMemoryPort):
                ports[PORT_MEMORY] = ReadOnlyMemoryPort(raw_mem)
        if ctx.memory_access is not None:
            ports["memory_access"] = ctx.memory_access
        if ctx.resolved_model is not None:
            if ctx.resolved_model.personal_access is not None:
                ports["personal_model_selection"] = ctx.resolved_model.selection_id
                ports.pop("parent_model_selection", None)
            elif ctx.resolved_model.model_id:
                ports["parent_model_selection"] = ctx.resolved_model.model_id
                ports.pop("personal_model_selection", None)
        # So delegate children can inherit language, parent tool pool
        # (tools=["*"]), and project ACL scope.
        ports["accepts_images"] = ctx.accepts_images and not ctx.images_rejected_by_provider
        if ctx.language:
            ports["language"] = ctx.language
        elif lang := ctx.user_context.get("language"):
            ports["language"] = str(lang)
        ports["parent_tools"] = list(ctx.tools)
        ports["parent_can_read_workspace"] = self._registry.get("file_read") is not None
        ports["spill_readers"] = list(_available_spill_readers(ctx))
        # Derive parent MCP bindings dynamically from the live deferred pool so mid-turn
        # skill_get mounts and nested (depth 1 -> depth 2) delegations inherit accurately,
        # while restricted subagents with an empty pool cannot leak parent bindings.
        pool = deferred_pool_from_ports(ports)
        if pool is not None:
            dynamic_mcp: list[Any] = []
            seen_mcp: set[str] = set()
            for entry in pool.entries():
                binding = getattr(entry.tool, "_binding", None)
                if binding is not None and getattr(binding, "kind", None) == "mcp_server":
                    bname = str(getattr(binding, "name", "") or "")
                    if bname and bname not in seen_mcp:
                        dynamic_mcp.append(binding)
                        seen_mcp.add(bname)
            ports["parent_mcp_bindings"] = dynamic_mcp
            ports["parent_deferred_group_names"] = {
                str(g["group"]): str(g["name"]) for g in pool.groups()
            }
            ports["parent_deferred_group_descriptions"] = {
                str(g["group"]): str(g.get("description") or "") for g in pool.groups()
            }
        ports.setdefault(
            "root_session_id",
            ctx.user_context.get("root_session_id") or ctx.session_id,
        )
        if "approval_policy" in ctx.user_context:
            ports["parent_approval_policy"] = ctx.user_context["approval_policy"]
        if self._multimodal_config is not None:
            ports["multimodal_config"] = self._multimodal_config
        if self._image_cache is not None:
            ports["image_cache"] = self._image_cache
        if project_id := ctx.project_id or ctx.user_context.get("project_id"):
            ports["project_id"] = str(project_id)
        user_id = str(ctx.user_context.get("user_id", "user"))
        username = str(ctx.username or ctx.user_context.get("username") or "user")
        connection_id = ctx.user_context.get("connection_id")
        return ToolExecutionContext(
            user_id=user_id,
            username=username,
            session_id=ctx.session_id,
            storage_root=self._storage_root,
            workspace_scope=_resolve_scope(ctx.user_context),
            connection_id=connection_id,
            container_name=ctx.user_context.get("container_name"),
            registry=self._registry,
            ports=ports,
            cancel=CancelToken(signal=ctx.cancel_signal),
            origin_message_id=ctx.origin_message_id,
            origin_generation=ctx.origin_generation,
            identity=TurnIdentity.from_context(
                user_id=user_id,
                username=username,
                session_id=ctx.session_id,
                connection_id=connection_id,
                ports=ports,
            ),
            capabilities=TurnCapabilities.from_ports(ports),
            services=ToolServices.from_ports(ports),
            extensions=extract_extensions(ports),
        )

    def _effective_tool_label(self, ctx: QueryContext, call: ToolCall) -> str:
        if call.tool_name != "tool_call":
            return call.tool_name
        pool = deferred_pool_from_ports(ctx.user_context.get("_ports"))
        if pool is None:
            return call.tool_name
        entry, _resolved_args, _err = resolve_deferred_target(call.parameters, pool)
        return entry.canonical_name if entry is not None else call.tool_name

    def _compute_loop_nudge(
        self,
        ctx: QueryContext,
        call: ToolCall,
        result: ToolResult,
    ) -> str | None:
        """Track completed tool outcome and return a soft nudge on repeated stalls."""
        if call.is_incomplete or ctx.cancelled or ctx.auth_revoked_reason:
            return None
        code = result.extra_data.get("code") if isinstance(result.extra_data, dict) else None
        if code in {"tool_loop_blocked", USER_SKIPPED}:
            return None
        label = call.tool_name
        sig_params = call.parameters
        if call.tool_name == "tool_call":
            pool = deferred_pool_from_ports(ctx.user_context.get("_ports"))
            if pool is not None:
                entry, resolved_args, _err = resolve_deferred_target(call.parameters, pool)
                if entry is not None:
                    label = entry.canonical_name
                    sig_params = resolved_args
        sig = tool_call_signature(label, sig_params)
        return ctx.tool_loop_guard.record_and_nudge(
            sig,
            tool_name=label,
            is_error=result.is_error,
            content=result.content,
        )

    def _sanitize_content(
        self,
        scope: WorkspaceScope,
        content: str,
        *,
        user_id: str | None = None,
        workspace_resolver: Any | None = None,
    ) -> str:
        redacted = redact_host_paths(
            content,
            self._storage_root,
            scope,
            user_id=user_id,
            workspace_resolver=workspace_resolver,
        )
        return strip_ansi(strip_null_bytes(redacted))

    def _apply_batch_budget(
        self,
        scope: WorkspaceScope,
        readers: tuple[str, ...],
        entries: list[_PendingPersist],
        round_budget: _RoundBudgetState,
        *,
        workspace_resolver: Any | None = None,
    ) -> None:
        """Enforce round-level largest-first spill fuse across the batch."""
        if not readers:
            return
        max_chars = self._compression.tool_result_max_chars
        batch_tokens = sum(entry.budgeted.tokens for entry in entries)
        while round_budget.used_tokens + batch_tokens > round_budget.round_cap:
            candidate = max(
                (
                    entry
                    for entry in entries
                    if not entry.budgeted.spilled
                    and entry.label not in EXEMPT_TOOL_NAMES
                    and entry.budgeted.tokens > DEFAULT_TOOL_RESULT_PREVIEW_TOKENS
                ),
                key=lambda entry: entry.budgeted.tokens,
                default=None,
            )
            if candidate is None:
                break
            re_budgeted = apply_single_output_budget(
                candidate.sanitized,
                tool_name=candidate.label,
                ref_id=candidate.call.tool_call_id,
                single_cap=round_budget.single_cap,
                max_chars=max_chars,
                preview_chars=DEFAULT_TOOL_RESULT_PREVIEW_CHARS,
                can_spill=True,
                storage_root=self._storage_root,
                scope=scope,
                inspect_tools=readers,
                existing_spills=candidate.existing_spills,
                force_spill=True,
                workspace_resolver=workspace_resolver,
            )
            if re_budgeted.tokens >= candidate.budgeted.tokens:
                break
            batch_tokens += re_budgeted.tokens - candidate.budgeted.tokens
            candidate.budgeted = re_budgeted

    async def _persist_budgeted_batch(
        self,
        ctx: QueryContext,
        pairs: list[tuple[ToolCall, list[ToolResult]]],
        done_ids: set[str],
        round_budget: _RoundBudgetState,
        *,
        shield: bool,
    ) -> list[DisplayMessage]:
        if not pairs:
            return []
        scope = _resolve_scope(ctx.user_context)
        workspace_resolver = _resolve_workspace_resolver(ctx.user_context, registry=self._registry)
        user_id = str(ctx.user_context.get("user_id") or "") or None
        readers = _available_spill_readers(ctx)
        can_spill = bool(readers)
        max_chars = self._compression.tool_result_max_chars
        prepared: list[
            tuple[ToolCall, list[ToolResult], str | None, str, tuple[ExistingSpill, ...]]
        ] = []
        total_chars = 0
        for call, results in pairs:
            final = results[-1]
            total_chars += len(final.content)
            nudge = self._compute_loop_nudge(ctx, call, final)
            label = self._effective_tool_label(ctx, call)
            existing_spills = parse_existing_spills(final.extra_data)
            prepared.append((call, results, nudge, label, existing_spills))

        def _budget_pass() -> list[_PendingPersist]:
            out: list[_PendingPersist] = []
            for call, results, nudge, label, existing_spills in prepared:
                final = results[-1]
                sanitized = self._sanitize_content(
                    scope,
                    final.content,
                    user_id=user_id,
                    workspace_resolver=workspace_resolver,
                )
                budgeted = apply_single_output_budget(
                    sanitized,
                    tool_name=label,
                    ref_id=call.tool_call_id,
                    single_cap=round_budget.single_cap,
                    max_chars=max_chars,
                    preview_chars=DEFAULT_TOOL_RESULT_PREVIEW_CHARS,
                    can_spill=can_spill,
                    storage_root=self._storage_root,
                    scope=scope,
                    inspect_tools=readers,
                    existing_spills=existing_spills,
                    force_spill=False,
                    workspace_resolver=workspace_resolver,
                )
                out.append(
                    _PendingPersist(
                        call=call,
                        intermediate=results[:-1],
                        final=final,
                        nudge=nudge,
                        label=label,
                        sanitized=sanitized,
                        existing_spills=existing_spills,
                        budgeted=budgeted,
                    )
                )
            self._apply_batch_budget(
                scope,
                readers,
                out,
                round_budget,
                workspace_resolver=workspace_resolver,
            )
            return out

        entries = await asyncio.to_thread(_budget_pass) if total_chars >= 16_384 else _budget_pass()
        displays: list[DisplayMessage] = []
        for entry in entries:
            for item in entry.intermediate:
                displays.append(self._ephemeral_tool_display(ctx, entry.call, item))
            done_ids.add(entry.call.tool_call_id)
            content = (
                f"{entry.budgeted.content}{entry.nudge}" if entry.nudge else entry.budgeted.content
            )
            persist_coro = self._persist_tool_result(
                ctx,
                entry.call,
                content=content,
                summary=entry.final.summary,
                details_format=entry.final.details_format,
                metrics=entry.final.metrics,
                artifacts=entry.final.artifacts,
                is_error=entry.final.is_error,
                extra_data=entry.final.extra_data,
                content_parts=entry.final.content_parts,
                pre_sanitized=True,
            )
            displays.append(await (asyncio.shield(persist_coro) if shield else persist_coro))
            round_budget.used_tokens += entry.budgeted.tokens
        return displays

    def _should_emit_pending_tool(self, call: ToolCall) -> bool:
        """Suppress ephemeral tool_call loading cards for silent/UI-surface/delegation tools."""
        tool = self._registry.get(call.tool_name)
        role = tool_ui_role(call.tool_name, tool=tool, parameters=call.parameters)
        return role in {"standard", "meta_proxy"}

    def _pending_tool_display(self, ctx: QueryContext, call: ToolCall) -> DisplayMessage:
        """UI-only loading card before the tool returns — not persisted."""
        preview = pending_tool_summary(call.parameters)
        slim = pending_display_params(call.parameters)
        details = pending_tool_details(call.parameters)
        data: dict = {}
        if preview:
            data["summary"] = preview
        if details:
            data["details"] = details
            data.setdefault("prompt", details)
        if slim:
            data["tool_params"] = slim
        if call.tool_name == "tool_call":
            pool = deferred_pool_from_ports(ctx.user_context.get("_ports"))
            entry, _args, _err = resolve_deferred_target(call.parameters, pool)
            deferred_name = (
                entry.canonical_name
                if entry is not None
                else str(call.parameters.get("name") or "").strip()
            )
            if deferred_name:
                data["deferred_tool"] = deferred_name
                if entry is not None:
                    data["deferred_group"] = entry.group
        metadata: dict = {"ephemeral": True}
        if data:
            metadata["data"] = data
        message = UnifiedMessage(
            session_id=ctx.session_id,
            message_type=MessageType.TOOL_CALL,
            content=preview,
            display_content=preview,
            tool_name=call.tool_name,
            tool_params=json.dumps(slim) if slim else None,
            tool_call_id=call.tool_call_id,
            display_style="tool_call",
            message_index=-1,
            metadata=metadata,
        )
        return DisplayMessage.from_unified(message)

    def _ephemeral_tool_display(
        self,
        ctx: QueryContext,
        call: ToolCall,
        result: ToolResult,
    ) -> DisplayMessage:
        """UI-only progress chunk — not persisted into the LLM transcript."""
        metadata: dict = {"ephemeral": True}
        if result.extra_data:
            metadata["data"] = result.extra_data
            if "ui" in result.extra_data:
                metadata["ui"] = result.extra_data["ui"]
        if result.artifacts:
            metadata["artifacts"] = list(result.artifacts)
        message = UnifiedMessage(
            session_id=ctx.session_id,
            message_type=MessageType.TOOL_RESULT,
            content=result.content,
            display_content=result.summary or result.content,
            tool_name=call.tool_name,
            tool_params=json.dumps(call.parameters),
            tool_result=result.content,
            tool_call_id=call.tool_call_id,
            display_style="tool_result",
            is_error=result.is_error,
            message_index=-1,
            metadata=metadata,
        )
        return DisplayMessage.from_unified(message)

    async def _persist_tool_result(
        self,
        ctx: QueryContext,
        call: ToolCall,
        *,
        content: str,
        summary: str = "",
        details_format: str = "markdown",
        metrics: dict | None = None,
        artifacts: list[str] | None = None,
        is_error: bool = False,
        extra_data: dict | None = None,
        content_parts: list[MessagePart] | None = None,
        pre_sanitized: bool = False,
    ) -> DisplayMessage:
        scope = _resolve_scope(ctx.user_context)
        workspace_resolver = _resolve_workspace_resolver(ctx.user_context, registry=self._registry)
        user_id = str(ctx.user_context.get("user_id") or "") or None
        if not pre_sanitized:
            content = self._sanitize_content(
                scope,
                content,
                user_id=user_id,
                workspace_resolver=workspace_resolver,
            )
        else:
            content = strip_null_bytes(content)
        summary = redact_host_paths(
            summary,
            self._storage_root,
            scope,
            user_id=user_id,
            workspace_resolver=workspace_resolver,
        )
        # PostgreSQL text/json reject NUL bytes — strip leaks from tool I/O.
        summary = strip_null_bytes(summary)
        params = strip_null_bytes(call.parameters)
        extra_data = strip_null_bytes(extra_data) if extra_data else None
        artifacts = strip_null_bytes(artifacts) if artifacts else None
        metadata: dict = {}
        raw_duration = metrics.get("duration_ms") if isinstance(metrics, dict) else None
        if (
            not isinstance(raw_duration, bool)
            and isinstance(raw_duration, (int, float))
            and math.isfinite(raw_duration)
        ):
            metadata["duration_ms"] = max(0, int(raw_duration))
        data: dict = dict(extra_data or {})
        data.pop("_exec_spills", None)
        # Short summary stays in display_content (fold title). Do not persist a
        # second copy of ``content`` as data.details — restore slim-loads history
        # and the live DisplayMessage fills details from content at projection.
        if summary:
            data.setdefault("summary", summary)
        if details_format:
            data.setdefault("details_format", details_format)
        if params:
            data.setdefault("tool_params", params)
        if call.tool_name == "tool_call" and "deferred_tool" not in data:
            pool = deferred_pool_from_ports(ctx.user_context.get("_ports"))
            entry, _args, _err = resolve_deferred_target(call.parameters, pool)
            deferred_name = (
                entry.canonical_name
                if entry is not None
                else str(call.parameters.get("name") or "").strip()
            )
            if deferred_name:
                data["deferred_tool"] = deferred_name
                if entry is not None:
                    data.setdefault("deferred_group", entry.group)
        if data:
            metadata["data"] = data
            if "ui" in data:
                metadata["ui"] = data["ui"]
        if artifacts:
            metadata["artifacts"] = list(artifacts)
        index = await self._store.next_index(ctx.session_id)
        message = UnifiedMessage(
            session_id=ctx.session_id,
            message_type=MessageType.TOOL_RESULT,
            content=content,
            display_content=summary or content,
            tool_name=call.tool_name,
            tool_params=json.dumps(params),
            tool_result=content,
            tool_call_id=call.tool_call_id,
            display_style="tool_result",
            is_error=is_error,
            message_index=index,
            metadata=metadata,
            # 文本仍在 ``content``（tool 角色必须是字符串）；图片作为独立 part 供
            # 渲染层挪到相邻 user 消息，两者都不丢。
            content_parts=[TextPart(text=content), *content_parts] if content_parts else [],
        )
        await self._store.append(message)
        self._context.append(message)
        return DisplayMessage.from_unified(message)
