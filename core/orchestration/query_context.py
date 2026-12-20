"""Per-query orchestration state."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from core.media.attachments import WorkspaceAttachment
from core.messages.compression.usage_anchor import has_ephemeral_thinking_replay
from core.messages.models import MessageType
from core.orchestration.loop_guard import ToolLoopGuard
from core.orchestration.tool_policy import ToolPolicy, ToolPolicyState
from core.tools.base import CancelSignal, Tool

if TYPE_CHECKING:
    from core.llm.router import ResolvedModel
    from core.messages.models import UnifiedMessage
    from core.prompts.compiler import CompiledPrompt


@dataclass
class QueryContext:
    session_id: str
    user_input: str
    system_prompt: str
    # Structured compiled prompt from PromptCompiler (None for direct QueryContext callers).
    compiled_prompt: CompiledPrompt | None = None
    # Per-session metadata (session_id / project_id / project_name) sent as a
    # leading model-only user message after [system, tools] so cross-session
    # KV prefix caches stay intact across new chats.
    session_context_prompt: str = ""
    # UI projection of what the user typed/attached (excludes LLM injection fragments).
    # ``""`` means intentional empty text (e.g. attachment-only or mention-only turn);
    # ``None`` means fall back to ``user_input``.
    display_user_input: str | None = None
    composer_mentions: list[dict[str, Any]] = field(default_factory=list)
    tools: list[Tool] = field(default_factory=list)
    # 本轮经 Composer 上传到 /workspace/attachments/ 的统一附件列表（图片与普通文件同轨）。
    attachments: list[WorkspaceAttachment] = field(default_factory=list)
    user_context: dict[str, Any] = field(default_factory=dict)
    language: str | None = None
    iter_in_round: int = 0
    total_iter: int = 0
    llm_call_seq: int = 0
    model_override: str | None = None
    # Active-history model id for Auto session stickiness (preserves Prompt Cache across turns).
    sticky_model_id: str | None = None
    resolved_model: ResolvedModel | None = None
    anthropic_turn_blocks: dict[str, dict[str, list[dict[str, Any]]]] = field(
        default_factory=dict, repr=False
    )
    responses_turn_items: dict[str, dict[str, list[dict[str, Any]]]] = field(
        default_factory=dict, repr=False
    )
    repair_attempts_left: int = 0
    repair_prompt: str | None = None
    cancel_signal: CancelSignal = field(default_factory=CancelSignal)
    stream_callback: Callable[[str, bool], Awaitable[None]] | None = None
    # 思考通道与正文分流，避免改 stream_callback 签名拖垮现有测例。
    reasoning_callback: Callable[[str, bool], Awaitable[None]] | None = None
    # 每轮 LLM 调用前预分配权威消息 ID，让流式增量与落库消息共享同一 id（零假气泡）。
    round_message_id: str | None = None
    round_started_callback: Callable[[str], Awaitable[None]] | None = None
    status_callback: Callable[..., Awaitable[None]] | None = None
    # 运行期换模通告：(降级前模型, 降级后模型, route_reason)。
    # 降级必须可见，否则用户会基于降质输出做判断。
    route_callback: Callable[[ResolvedModel, ResolvedModel, str], Awaitable[None]] | None = None
    tool_policy: ToolPolicy = field(default_factory=ToolPolicy)
    policy_state: ToolPolicyState = field(default_factory=ToolPolicyState)
    tool_loop_guard: ToolLoopGuard = field(default_factory=ToolLoopGuard)

    semantic_active_override: list[UnifiedMessage] | None = None
    overflow_recovery_steps: list[str] = field(default_factory=list)
    auxiliary_prompt_tokens: int = 0
    # Earliest ctx.total_iter at which auto-summarize is allowed again.
    # Pre-turn and iteration 0 share total_iter == 0 so they never double-summarize;
    # later tool iterations advance total_iter and may compact N times across a long turn.
    next_auto_summarize_iter: int = 0

    # Reactive overflow handling: when the provider rejects a request as
    # prompt_too_long (token estimation under-counted), the loop shrinks the
    # effective window and retries once, forcing more aggressive reduction.
    reactive_shrink: float = 1.0
    reactive_attempts_left: int = 1
    # Reactive image-budget recovery: when an upstream/gateway rejects with
    # HTTP 413 / too-many-images, compact prior turns (stripping images during
    # summarization) once so historical pictures cannot brick the session.
    reactive_image_attempts_left: int = 1
    reactive_image_compact: bool = False

    # 主模型能否收像素及单请求图片上限。未声明按放行 / 不限张数；明确 text-only 则为 False。
    accepts_images: bool = True
    max_images_per_request: int | None = None

    # Provider 明确拒图（目录标成"未知"时会发生）。置位后不再把同一张图打回同一个模型；
    # 辅助视觉若关闭则走 model_input_modality_unsupported。
    images_rejected_by_provider: bool = False

    # HITL clarification: set when an interactive HITL tool (e.g. ask_user) asks the user a
    # question. The loop ends the turn (stop_iteration) and control returns to the
    # user; their next message starts a fresh QueryContext that resumes with history.
    await_user_input: bool = False

    # Set by ToolExecutor when account or project write access is revoked mid-turn;
    # IterationLoop raises TurnAuthRevokedError after paired tool_results are persisted.
    auth_revoked_reason: str | None = None

    # Token usage attribution (for traffic meter recording)
    username: str = ""
    project_id: str | None = None
    preset_user_message_id: str = ""
    replace_metadata: dict[str, Any] = field(default_factory=dict)
    # composer: typed in the input box. ui: submitted from an ask_user / feedback card.
    input_origin: str = ""
    # True when this turn was triggered by a background job wake (persist_user_message=False).
    is_job_wake: bool = False
    # Effective monotonic personal-memory ceiling ("none" | "read_only" | "read_write").
    memory_access: str = "read_write"
    origin_message_id: str = ""
    origin_generation: int = 0

    def advance_iteration(self) -> None:
        self.iter_in_round += 1
        self.total_iter += 1
        self.policy_state.reset_iteration()
        self.repair_prompt = None
        self.await_user_input = False
        # Tool results from this iteration invalidate a prior view-only trim.
        self.semantic_active_override = None
        # A successful LLM call proved this iteration fit; restore reactive overflow
        # budget for future iterations of a long turn.
        self.reactive_attempts_left = 1
        self.reactive_image_attempts_left = 1
        self.reactive_image_compact = False

    def next_llm_call_seq(self) -> int:
        self.llm_call_seq += 1
        return self.llm_call_seq

    def repair_budget_left(self) -> bool:
        return self.repair_attempts_left > 0

    def consume_repair_budget(self) -> None:
        if self.repair_attempts_left > 0:
            self.repair_attempts_left -= 1

    def queue_repair_prompt(self, prompt: str) -> None:
        self.repair_prompt = prompt

    def has_replay_blocks(self, selection_id: str | None = None) -> bool:
        """True when ephemeral per-turn reasoning blocks are active for ``selection_id``."""
        key = selection_id or (self.resolved_model.selection_id if self.resolved_model else "")
        return has_ephemeral_thinking_replay(
            key, self.anthropic_turn_blocks, self.responses_turn_items
        )

    @property
    def cancelled(self) -> bool:
        return self.cancel_signal.cancelled


def latest_assistant_model_id(messages: Sequence[UnifiedMessage]) -> str | None:
    """Return the latest active-history model id for Auto stickiness (survives compaction)."""
    for message in reversed(messages):
        if message.message_type not in {
            MessageType.ASSISTANT_RESPONSE,
            MessageType.TOOL_CALL,
            MessageType.COMPACTION_SUMMARY,
        }:
            continue
        model_id = message.metadata.get("model_id")
        if isinstance(model_id, str) and model_id:
            return model_id
    return None
