"""Main orchestration loop."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from typing import Any
from uuid import uuid4

from core.auth.permissions import ALWAYS_CONFIRM_TOOLS, USER_SKIPPED, TurnAuthRevokedError
from core.config.models import OrchestrationConfig
from core.llm.errors import (
    ModelInputModalityUnsupportedError,
    is_context_overflow,
    is_image_budget_exceeded,
    is_image_unsupported,
)
from core.messages.compaction.overflow import select_compactable_range
from core.messages.context import MessageContext
from core.messages.models import (
    SUBAGENT_RESULT_META,
    SUBAGENT_WAIT_META,
    DisplayMessage,
    MessageType,
    UnifiedMessage,
)
from core.messages.ownership import SessionFencedMessageStore
from core.messages.parsed import ParsedOutput
from core.messages.store import MessageStore
from core.orchestration.context_assembler import BuiltContext, ContextAssembler
from core.orchestration.llm_caller import LlmCaller
from core.orchestration.prompts import (
    max_iterations_directive,
    max_iterations_notice,
    wrap_system_reminder,
)
from core.orchestration.query_context import QueryContext
from core.orchestration.response_parser import ResponseParser
from core.orchestration.stream_events import StreamRoundComplete, StreamToolStarted
from core.orchestration.tool_executor import ToolExecutor
from core.orchestration.truncation_repair import TruncationRepair
from core.orchestration.vision_analyzer import VisionAnalyzer
from core.tools.metadata_index import tool_ui_role

OverflowRecover = Callable[[QueryContext], AsyncIterator[DisplayMessage]]

REACTIVE_SHRINK_FACTOR = 0.8
MIN_REACTIVE_SHRINK = 0.4


class IterationLoop:
    def __init__(
        self,
        *,
        assembler: ContextAssembler,
        caller: LlmCaller,
        parser: ResponseParser,
        repair: TruncationRepair,
        executor: ToolExecutor,
        store: MessageStore,
        context: MessageContext,
        config: OrchestrationConfig,
        overflow_recover: OverflowRecover | None = None,
        vision: VisionAnalyzer | None = None,
    ) -> None:
        self._vision = vision
        self._assembler = assembler
        self._caller = caller
        self._parser = parser
        self._repair = repair
        self._executor = executor
        self._store = store
        self._context = context
        self._config = config
        self._overflow_recover = overflow_recover

    def _ui_role(self, tool_name: str) -> str:
        if hasattr(self._executor, "ui_role"):
            return self._executor.ui_role(tool_name)
        return tool_ui_role(tool_name)

    async def run(self, ctx: QueryContext) -> AsyncIterator[DisplayMessage]:
        final_replied = False
        while not self._should_stop(ctx):
            # Deliver any async sub-agent completions that settled before building the next turn.
            tracker = _subagent_tracker(ctx)
            if tracker is not None and tracker.has_completed():
                settled = tracker.drain_completed()
                if settled:
                    await self._inject_subagent_completions(ctx, tracker, settled)
            # 预算最后一轮保留原 tools 前缀保住 KV 缓存，同时在末尾追加 user 收尾指令要求
            # 仅文字总结，且强行忽略模型可能误发的 tool_calls。
            final = self._is_final_iteration(ctx)
            if self._overflow_recover is not None:
                async for message in self._overflow_recover(ctx):
                    yield message
            built = await self._build(ctx, final=final)
            # 辅助视觉在 LlmCaller 之前：它会追加一条 canonical 分析消息，所以之后
            # 必须重建请求，否则这轮送出去的上下文里没有那段描述。
            if self._vision is not None and self._vision.should_run(ctx, built):
                await self._emit_query_status(ctx, phase="vision")
                async for message in self._vision.run(ctx, built):
                    yield message
                if ctx.cancelled:
                    return
                built = await self._build(ctx, final=final)
            await self._emit_query_status(ctx, phase="llm")
            ctx.round_message_id = f"msg_{uuid4().hex[:12]}"
            if ctx.round_started_callback is not None:
                await ctx.round_started_callback(ctx.round_message_id)
            raw = None
            try:
                async with contextlib.aclosing(self._caller.call_streaming(ctx, built)) as events:
                    async for event in events:
                        if ctx.cancelled:
                            return
                        if isinstance(event, StreamToolStarted):
                            if self._ui_role(event.tool_name) == "standard":
                                await self._emit_query_status(
                                    ctx, phase="tools", tool_name=event.tool_name
                                )
                            continue
                        if isinstance(event, StreamRoundComplete):
                            raw = event.response
            except Exception as exc:
                # Reactive overflow: the provider rejected the prompt as too long
                # (estimation under-counted). Shrink the window and retry once so a
                # tighter reduction runs at the top of the next iteration.
                if is_context_overflow(exc) and ctx.reactive_attempts_left > 0:
                    ctx.reactive_attempts_left -= 1
                    ctx.reactive_shrink = max(
                        MIN_REACTIVE_SHRINK, ctx.reactive_shrink * REACTIVE_SHRINK_FACTOR
                    )
                    ctx.semantic_active_override = None
                    continue
                # Upstream/gateway 413 or image-count rejection: compact prior turns
                # with images (stripping pixels during summarization) so historical
                # pictures cannot permanently brick the session.
                if (
                    is_image_budget_exceeded(exc)
                    and ctx.reactive_image_attempts_left > 0
                    and self._overflow_recover is not None
                    and _active_prefix_has_compactable_images(
                        self._context.get_for_llm(ctx.session_id, active_only=True)
                    )
                ):
                    ctx.reactive_image_attempts_left -= 1
                    ctx.reactive_image_compact = True
                    ctx.semantic_active_override = None
                    continue
                # 目录标成"未知"时图片会被直接送上去。上游回 400 "does not
                # support image" 之后，改走辅助视觉再调主模型，而不是把
                # 接口错误甩给用户（用户选的主模型仍不换）。
                if (
                    is_image_unsupported(exc)
                    and not ctx.images_rejected_by_provider
                    and self._vision is not None
                ):
                    ctx.images_rejected_by_provider = True
                    continue
                if is_image_unsupported(exc):
                    if isinstance(exc, ModelInputModalityUnsupportedError):
                        raise
                    resolved = ctx.resolved_model
                    raise ModelInputModalityUnsupportedError(
                        str(exc),
                        model_id=resolved.model_id if resolved is not None else "",
                        image_count=0,
                    ) from exc
                raise
            if raw is None or ctx.cancelled:
                break
            if isinstance(self._store, SessionFencedMessageStore):
                await self._store.assert_active(ctx.session_id)
            # 本轮请求已消费上轮排队的续写提示，先清空再决定是否由本轮重新排队，
            # 否则 length → stop 或预算耗尽时会残留旧 repair_prompt 导致死循环。
            ctx.repair_prompt = None
            if final:
                raw = replace(raw, tool_calls=None)
            parsed = self._parser.parse(ctx, raw)
            if final:
                parsed = _without_tool_calls(parsed)
                final_replied = final_replied or _has_reply(parsed)
            else:
                parsed = self._repair.handle(ctx, parsed)
                # Tag intermediate waiting narration emitted while async sub-agents are
                # still running so it folds into「已处理」once the final synthesis lands.
                tracker = _subagent_tracker(ctx)
                if (
                    not parsed.tool_calls
                    and not ctx.repair_prompt
                    and tracker is not None
                    and (tracker.has_active() or tracker.has_completed())
                ):
                    parsed = _mark_subagent_wait(parsed)
            async for display in self._persist_and_stream(ctx, parsed):
                if ctx.cancelled:
                    return
                yield display
            ctx.round_message_id = None
            if not parsed.tool_calls:
                if ctx.repair_prompt:
                    continue
                if not final and not ctx.cancelled:
                    tracker = _subagent_tracker(ctx)
                    if tracker is not None:
                        settled = tracker.drain_completed()
                        if settled:
                            await self._inject_subagent_completions(ctx, tracker, settled)
                            ctx.advance_iteration()
                            continue
                        if tracker.has_active():
                            await self._emit_query_status(ctx, phase="waiting_subagents")
                            settled = await tracker.wait_next(ctx.cancel_signal)
                            if ctx.cancelled:
                                return
                            if settled:
                                await self._inject_subagent_completions(ctx, tracker, settled)
                                ctx.advance_iteration()
                                continue
                    # Drain pending steer/followup messages before exiting (RunInbox).
                    run_inbox = (ctx.user_context.get("_ports") or {}).get("run_inbox")
                    drained_msgs: list[tuple[str, Any]] = []
                    if run_inbox is not None:
                        if hasattr(run_inbox, "drain_steer"):
                            drained_msgs.extend(("steer", m) for m in run_inbox.drain_steer())
                        if hasattr(run_inbox, "drain_followup"):
                            drained_msgs.extend(("followup", m) for m in run_inbox.drain_followup())
                    if drained_msgs:
                        for mode, inbox_msg in drained_msgs:
                            tag = "Follow-up" if mode == "followup" else "Steering"
                            text = f"[{tag} from {inbox_msg.sender}]: {inbox_msg.content}"
                            queued = UnifiedMessage(
                                session_id=ctx.session_id,
                                message_type=MessageType.USER_INPUT,
                                content=text,
                                display_content=text,
                                metadata={
                                    "source": "run_inbox",
                                    "sender": inbox_msg.sender,
                                    "mode": mode,
                                },
                                message_index=await self._store.next_index(ctx.session_id),
                            )
                            await self._store.append(queued)
                            self._context.append(queued)
                        ctx.advance_iteration()
                        continue
                if final and not final_replied:
                    async for display in self._persist_and_stream(ctx, self._limit_notice(ctx)):
                        yield display
                break
            if ctx.stream_callback is not None and any(
                self._ui_role(call.tool_name) == "standard" for call in parsed.tool_calls
            ):
                await self._emit_query_status(ctx, phase="tools")
            # Drain tool results even when cancelled — ToolExecutor synthesizes
            # cancelled / incomplete tool_results so the next turn never sees
            # orphan assistant.tool_calls.
            skipped: dict[str, None] = {}
            has_other_results = False
            async for display in self._executor.execute(ctx, parsed.tool_calls):
                if (
                    display.tool_name in ALWAYS_CONFIRM_TOOLS
                    and display.data.get("code") == USER_SKIPPED
                ):
                    skipped[display.display_content] = None
                elif display.message_type == MessageType.TOOL_RESULT:
                    has_other_results = True
                yield display
            if ctx.cancelled:
                return
            if ctx.auth_revoked_reason:
                raise TurnAuthRevokedError(ctx.auth_revoked_reason)
            if skipped and not has_other_results:
                acknowledgement = UnifiedMessage(
                    session_id=ctx.session_id,
                    message_type=MessageType.ASSISTANT_RESPONSE,
                    content="\n\n".join(skipped),
                    metadata={"data": {"code": USER_SKIPPED}},
                )
                async for display in self._persist_and_stream(
                    ctx, ParsedOutput(persist=[acknowledgement])
                ):
                    yield display
                break
            # HITL clarification (stop_iteration): an interactive HITL tool (ask_user) asked
            # the user a question — end the turn and hand control back. The user's
            # reply arrives as the next query and resumes with full history.
            if ctx.await_user_input:
                break
            # Deliver any in-turn sub-agents that already settled while this tool round ran.
            tracker = _subagent_tracker(ctx)
            if tracker is not None and tracker.has_completed():
                settled = tracker.drain_completed()
                if settled:
                    await self._inject_subagent_completions(ctx, tracker, settled)
            # Drain mid-run steering messages from RunInbox.
            run_inbox = (ctx.user_context.get("_ports") or {}).get("run_inbox")
            if run_inbox is not None and hasattr(run_inbox, "drain_steer"):
                for steer in run_inbox.drain_steer():
                    steer_text = f"[Steering from {steer.sender}]: {steer.content}"
                    steer_msg = UnifiedMessage(
                        session_id=ctx.session_id,
                        message_type=MessageType.USER_INPUT,
                        content=steer_text,
                        display_content=steer_text,
                        metadata={"source": "run_inbox", "sender": steer.sender},
                        message_index=await self._store.next_index(ctx.session_id),
                    )
                    await self._store.append(steer_msg)
                    self._context.append(steer_msg)
            # length-without-tools queues a continue prompt; keep it across
            # advance_iteration if this batch also executed tools.
            repair = ctx.repair_prompt
            ctx.advance_iteration()
            if repair:
                ctx.queue_repair_prompt(repair)

    def _should_stop(self, ctx: QueryContext) -> bool:
        if ctx.cancelled:
            return True
        limit = self._config.max_iterations
        return limit > 0 and ctx.total_iter >= limit

    def _is_final_iteration(self, ctx: QueryContext) -> bool:
        limit = self._config.max_iterations
        return limit > 0 and ctx.total_iter >= limit - 1

    async def _build(self, ctx: QueryContext, *, final: bool) -> BuiltContext:
        built = await self._assembler.build(ctx)
        if not final:
            return built
        # Keep ``built.tools`` intact so the accumulated [system, tools, history]
        # KV prefix cache stays warm on the wrap-up call; send the stop notice as
        # a ``user`` message (universally accepted without mid-history system hacks).
        directive = {
            "role": "user",
            "content": wrap_system_reminder(max_iterations_directive(self._config.max_iterations)),
        }
        return BuiltContext(
            messages=[*built.messages, directive],
            tools=built.tools,
            diagnostics=built.diagnostics,
            # Wrap-up directive is ephemeral (not persisted in history), so skip anchoring.
            prompt_snapshot=None,
        )

    def _limit_notice(self, ctx: QueryContext) -> ParsedOutput:
        text = max_iterations_notice(ctx.language, self._config.max_iterations)
        notice = UnifiedMessage(
            session_id=ctx.session_id,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content=text,
            display_content=text,
        )
        return ParsedOutput(persist=[notice])

    async def _emit_query_status(
        self,
        ctx: QueryContext,
        *,
        phase: str,
        tool_name: str | None = None,
    ) -> None:
        callback = ctx.status_callback
        if callback is not None:
            await callback(phase=phase, iteration=ctx.total_iter, tool_name=tool_name)

    async def _inject_subagent_completions(
        self,
        ctx: QueryContext,
        tracker: Any,
        completions: list[Any],
    ) -> None:
        """Persist completed sub-agent outputs as model-only context (never a user bubble)."""
        for item in completions:
            if item.auth_revoked_reason:
                await tracker.cancel_all()
                raise TurnAuthRevokedError(
                    item.auth_revoked_reason,
                    item.auth_revoked_message or item.error or item.auth_revoked_reason,
                )
        notice = tracker.format_completion_notice(completions)
        injected = UnifiedMessage(
            session_id=ctx.session_id,
            message_type=MessageType.USER_INPUT,
            content=notice,
            display_content="",
            metadata={
                SUBAGENT_RESULT_META: True,
                "subagent_runs": [item.to_ref() for item in completions],
            },
            message_index=await self._store.next_index(ctx.session_id),
        )
        await self._store.append(injected)
        self._context.append(injected)

    async def _persist_and_stream(
        self,
        ctx: QueryContext,
        parsed: ParsedOutput,
    ) -> AsyncIterator[DisplayMessage]:
        for ephemeral in parsed.ephemeral:
            yield ephemeral
        for message in parsed.persist:
            if message.message_index == 0:
                message = message.model_copy(
                    update={"message_index": await self._store.next_index(ctx.session_id)}
                )
            await self._store.append(message)
            self._context.append(message)
            yield DisplayMessage.from_unified(message)


def _subagent_tracker(ctx: QueryContext) -> Any:
    return (ctx.user_context.get("_ports") or {}).get("subagent_tracker")


def _mark_subagent_wait(parsed: ParsedOutput) -> ParsedOutput:
    """Mark intermediate waiting text emitted before async sub-agents settle."""
    if not parsed.persist:
        return parsed
    tagged: list[UnifiedMessage] = []
    for message in parsed.persist:
        if message.message_type == MessageType.ASSISTANT_RESPONSE and not message.tool_calls:
            metadata = {**message.metadata, SUBAGENT_WAIT_META: True}
            tagged.append(message.model_copy(update={"metadata": metadata}))
        else:
            tagged.append(message)
    return replace(parsed, persist=tagged)


def _without_tool_calls(parsed: ParsedOutput) -> ParsedOutput:
    """Generic 协议可能在正文里照历史格式写出工具调用；最后一轮一律不执行、不落 tool_calls。"""
    if not parsed.tool_calls:
        return parsed
    return replace(
        parsed,
        persist=[message for message in parsed.persist if not message.tool_calls],
        tool_calls=[],
    )


def _has_reply(parsed: ParsedOutput) -> bool:
    return any(
        message.message_type == MessageType.ASSISTANT_RESPONSE and message.content.strip()
        for message in parsed.persist
    )


def _active_prefix_has_compactable_images(active: list[UnifiedMessage]) -> bool:
    """True when compacting prior turns (retain_tokens=0) actually removes images."""
    keep_from = select_compactable_range(active, 0)
    if keep_from is None or keep_from <= 0 or keep_from >= len(active):
        return False
    return any(
        msg.images()
        and not (msg.message_type == MessageType.TOOL_RESULT and msg.tool_name == "generate_image")
        for msg in active[:keep_from]
    )
