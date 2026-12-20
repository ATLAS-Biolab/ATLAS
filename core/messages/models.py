"""Canonical and display message models."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from core.messages.continue_rail import extract_continue_rail
from core.messages.parts import (
    ImagePart,
    MessagePart,
    TextPart,
    image_parts,
    parts_to_text,
)


class MessageType(StrEnum):
    USER_INPUT = "user_input"
    ASSISTANT_RESPONSE = "assistant_response"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    SYSTEM = "system"
    COMPACTION_SUMMARY = "compaction_summary"
    # 辅助视觉模型对本轮图片的自由文本分析。之所以是独立消息而不是
    # 宿主消息的 metadata：token 预算只统计 canonical 字段，藏在 metadata 里的几千
    # token 分析文本会完全不计入预算，压缩也无从处置。
    VISION_ANALYSIS = "vision_analysis"


class DisplayStyle(StrEnum):
    DEFAULT = "default"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    ERROR = "error"
    THINKING = "thinking"
    COMPACTION = "compaction"


# Compact 后写入的技能提醒：进模型上下文，不进用户气泡。
SKILL_RESTORE_META = "skill_restore"
# Compact 后写入的未完成 Todo 快照：进模型上下文，不进用户气泡。
TODO_RESTORE_META = "todo_restore"
# 作业完成通知：content 只给模型，不进对话气泡 / 「已处理」。
JOB_CALLBACK_SOURCE = "job_callback"
# 个人助手后台 Dream 主动发出的助手消息：直接落在助手对话流里，带来源轻提示。
ASSISTANT_DREAM_SOURCE = "assistant_dream"
# 个人记忆快照：只给模型，任何展示/标题/编辑/分享出口都不可见。
PERSONAL_MEMORY_META = "personal_memory"
# 会话中途插件变更增量通告：保持 messages[0] 前缀不变，仅追加尾端 <system-reminder>。
PLUGIN_CONTEXT_META = "plugin_context_update"
# 同轮异步子代理完成回传：只给模型上下文，不进用户气泡。
SUBAGENT_RESULT_META = "subagent_result"
# 等待同轮异步子代理期间主代理输出的过渡进度句：最终回复落盘后自动折进「已处理」。
SUBAGENT_WAIT_META = "subagent_wait"
FORK_CONTEXT_META = "fork_context"
FORK_SOURCE_META = "fork_source_message_id"
# Agent 后台自理的工具：调用与结果照常进模型上下文，用户看不到轨迹。
BACKGROUND_TOOL_NAMES = frozenset({"memory_remember"})


def _new_id(prefix: str) -> str:
    return f"{prefix}{uuid4().hex[:12]}"


class UnifiedMessage(BaseModel):
    id: str = Field(default_factory=lambda: _new_id("msg_"))
    session_id: str
    message_type: MessageType
    content: str
    # 权威多模态内容；为空时 ``content`` 即全部内容（等价于单个 TextPart）。
    # 非空时 ``content`` 是它的文本投影，由 ``with_parts`` 保证二者一致。
    content_parts: list[MessagePart] = Field(default_factory=list)
    display_content: str = ""
    tool_name: str | None = None
    tool_params: str | None = None
    tool_result: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    display_style: str = DisplayStyle.DEFAULT.value
    is_error: bool = False
    llm_mode: str | None = None
    original_role: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    message_index: int = 0
    llm_call_seq: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    model_config = {"extra": "forbid"}

    @classmethod
    def with_parts(
        cls,
        *,
        parts: list[MessagePart],
        **fields: Any,
    ) -> UnifiedMessage:
        """Build a message whose ``content`` is derived from ``parts``.

        Callers must not assemble the projection themselves: two call sites doing
        it independently is how ``content`` and ``content_parts`` start
        disagreeing about what the user actually said.
        """
        projection = parts_to_text(parts)
        fields.setdefault("display_content", projection)
        return cls(content=projection, content_parts=parts, **fields)

    def effective_parts(self) -> list[MessagePart]:
        """Parts view of any message, including legacy text-only rows."""
        if self.content_parts:
            return list(self.content_parts)
        return [TextPart(text=self.content)] if self.content else []

    def images(self) -> list[ImagePart]:
        return image_parts(self.content_parts)

    def has_images(self) -> bool:
        return bool(self.images())


class DisplayMessage(BaseModel):
    id: str
    session_id: str
    message_type: MessageType
    display_content: str
    display_style: str = DisplayStyle.DEFAULT.value
    is_error: bool = False
    message_index: int = 0
    data: dict[str, Any] = Field(default_factory=dict)
    tool_call_id: str | None = None
    tool_name: str | None = None
    created_at: str | None = None
    # Sub-agent stream / history injection (WS agent_container + restore merge).
    agent_id: str | None = None
    run_id: str | None = None

    model_config = {"extra": "forbid"}

    @classmethod
    def from_unified(cls, message: UnifiedMessage) -> DisplayMessage:
        data: dict[str, Any] = {}
        nested = message.metadata.get("data")
        if isinstance(nested, dict):
            data.update(nested)
        for key in (
            "ui",
            "display",
            "tool_summary",
            "source",
            "job_id",
            "state",
            "kind",
            "reasoning_omitted",
            "superseded",
            FORK_SOURCE_META,
            FORK_CONTEXT_META,
        ):
            if key in message.metadata:
                data[key] = message.metadata[key]
        if message.metadata.get(SKILL_RESTORE_META):
            data[SKILL_RESTORE_META] = True
        if message.metadata.get(TODO_RESTORE_META):
            data[TODO_RESTORE_META] = True
        if message.metadata.get(PERSONAL_MEMORY_META):
            data[PERSONAL_MEMORY_META] = True
        if message.metadata.get(PLUGIN_CONTEXT_META):
            data[PLUGIN_CONTEXT_META] = True
        if message.metadata.get(SUBAGENT_RESULT_META):
            data[SUBAGENT_RESULT_META] = True
        if message.metadata.get(SUBAGENT_WAIT_META):
            data[SUBAGENT_WAIT_META] = True
        if message.message_type != MessageType.USER_INPUT:
            # 附件展示卡片只属于用户提问；工具结果与系统行不透传 attachments。
            data.pop("attachments", None)
        # skill_restore / job_callback 只进模型上下文；禁止回退到模型正文。
        # 旧库里的回调曾把英文指令写入 display_content，投影时一律抹掉。
        if (
            _is_job_callback(message)
            or is_personal_memory(message)
            or is_plugin_context_update(message)
            or is_subagent_result(message)
            or message.metadata.get(FORK_CONTEXT_META)
        ):
            display = ""
        elif _is_skill_restore(message) or preserves_empty_display(
            message.message_type, message.metadata
        ):
            # 纯附件 / 纯 @ 引用提问允许空正文，禁止回退到给模型看的合成 prompt。
            display = message.display_content
        else:
            display = message.display_content or message.content
        if (
            message.message_type == MessageType.TOOL_RESULT
            and "details" not in data
            and message.content
        ):
            # Live projection: full body stays in data.details. Persistence no
            # longer duplicates that body inside metadata (see ToolExecutor).
            data["details"] = message.content
        if message.message_type == MessageType.ASSISTANT_RESPONSE:
            rail = extract_continue_rail(message.content or display).rail
            if rail is not None:
                data["continue_rail"] = rail.to_dict()
            display = extract_continue_rail(display).visible
            reasoning = message.metadata.get("reasoning_content")
            if isinstance(reasoning, str) and reasoning.strip():
                data["reasoning_content"] = reasoning
        return cls(
            id=message.id,
            session_id=message.session_id,
            message_type=message.message_type,
            display_content=display,
            display_style=message.display_style,
            is_error=message.is_error,
            message_index=message.message_index,
            data=data,
            tool_call_id=message.tool_call_id,
            tool_name=message.tool_name,
            created_at=message.created_at.isoformat(),
        )


# 进 canonical / 预算 / 主模型上下文，但不推到用户对话气泡。
INTERNAL_MESSAGE_TYPES = frozenset({MessageType.VISION_ANALYSIS})


def _is_skill_restore(message: UnifiedMessage | DisplayMessage) -> bool:
    if isinstance(message, UnifiedMessage):
        return bool(message.metadata.get(SKILL_RESTORE_META))
    return bool(message.data.get(SKILL_RESTORE_META))


def _is_todo_restore(message: UnifiedMessage | DisplayMessage) -> bool:
    if isinstance(message, UnifiedMessage):
        return bool(message.metadata.get(TODO_RESTORE_META))
    return bool(message.data.get(TODO_RESTORE_META))


def _is_job_callback(message: UnifiedMessage | DisplayMessage) -> bool:
    if isinstance(message, UnifiedMessage):
        return message.metadata.get("source") == JOB_CALLBACK_SOURCE
    return message.data.get("source") == JOB_CALLBACK_SOURCE


def is_personal_memory(message: UnifiedMessage | DisplayMessage) -> bool:
    meta = message.metadata if isinstance(message, UnifiedMessage) else message.data
    return bool(meta.get(PERSONAL_MEMORY_META))


def is_plugin_context_update(message: UnifiedMessage | DisplayMessage) -> bool:
    meta = message.metadata if isinstance(message, UnifiedMessage) else message.data
    return bool(meta.get(PLUGIN_CONTEXT_META))


def is_subagent_result(message: UnifiedMessage | DisplayMessage) -> bool:
    meta = message.metadata if isinstance(message, UnifiedMessage) else message.data
    return bool(meta.get(SUBAGENT_RESULT_META))


def model_only_kind(metadata: dict[str, Any]) -> str | None:
    """Return the canonical kind key for a model-only row, or ``None`` for user-visible rows."""
    for key in (
        FORK_CONTEXT_META,
        SKILL_RESTORE_META,
        TODO_RESTORE_META,
        PERSONAL_MEMORY_META,
        PLUGIN_CONTEXT_META,
        SUBAGENT_RESULT_META,
    ):
        if metadata.get(key):
            return key
    if metadata.get("source") == JOB_CALLBACK_SOURCE:
        return JOB_CALLBACK_SOURCE
    return None


def is_model_only_metadata(metadata: dict[str, Any]) -> bool:
    """Rows whose body feeds the model only; display must never fall back to it."""
    return model_only_kind(metadata) is not None


def preserves_empty_display(message_type: MessageType, metadata: dict[str, Any]) -> bool:
    """True when empty ``display_content`` is intentional and must not fall back to ``content``."""
    if is_model_only_metadata(metadata):
        return True
    if message_type != MessageType.USER_INPUT:
        return False
    nested = metadata.get("data")
    if not isinstance(nested, dict):
        return False
    return bool(nested.get("attachments") or nested.get("composer_mentions"))


def is_superseded(message: UnifiedMessage | DisplayMessage) -> bool:
    """True once a turn replace has retired this row.

    The row stays in the database so a late job callback can see it was
    replaced. User history and model context both skip it.
    """
    raw = (
        message.metadata.get("superseded")
        if isinstance(message, UnifiedMessage)
        else message.data.get("superseded")
    )
    return isinstance(raw, dict)


def without_superseded(messages: list[UnifiedMessage]) -> list[UnifiedMessage]:
    return [item for item in messages if not is_superseded(item)]


def turn_generation(message: UnifiedMessage) -> int:
    raw = message.metadata.get("turn_generation")
    if isinstance(raw, bool) or not isinstance(raw, int):
        return 1
    return raw


AWAITING_USER_INPUT_CODE = "awaiting_user_input"


def is_background_tool_trace(message: UnifiedMessage | DisplayMessage) -> bool:
    return (
        message.message_type in {MessageType.TOOL_CALL, MessageType.TOOL_RESULT}
        and message.tool_name in BACKGROUND_TOOL_NAMES
    )


def is_awaiting_user_input_skip(message: UnifiedMessage | DisplayMessage) -> bool:
    """Protocol-pairing placeholder for tool calls skipped behind an HITL pause."""
    if message.message_type != MessageType.TOOL_RESULT:
        return False
    if isinstance(message, UnifiedMessage):
        data = (message.metadata or {}).get("data")
    else:
        data = message.data
    return isinstance(data, dict) and data.get("code") == AWAITING_USER_INPUT_CODE


def is_user_visible(message: UnifiedMessage | DisplayMessage) -> bool:
    """False for rows the chat payload must omit (not a turn-boundary marker)."""
    metadata = message.metadata if isinstance(message, UnifiedMessage) else message.data
    if metadata.get(FORK_CONTEXT_META) or is_superseded(message):
        return False
    if message.message_type in INTERNAL_MESSAGE_TYPES:
        return False
    return not (
        _is_skill_restore(message)
        or _is_todo_restore(message)
        or is_personal_memory(message)
        or is_plugin_context_update(message)
        or is_subagent_result(message)
        or is_background_tool_trace(message)
        or is_awaiting_user_input_skip(message)
    )


_DELEGATION_TOOLS = frozenset({"delegate", "call_agent", "call_subagent"})
DELEGATION_TOOLS = _DELEGATION_TOOLS


def to_history_display(message: UnifiedMessage) -> DisplayMessage:
    """Slim projection for session restore / history pages.

    Tool stdout lives in ``data.details`` on the live ``message`` event. Putting
    that field on every historical row is what made ``sync_messages`` multi-MB.
    The folded card only needs the summary; expand fetches the full row.
    ``call_agent`` / ``call_subagent`` keep slim ``subagent_runs`` pointers so
    the UI can open ``web_sub_{run_id}`` without the worker output JSON.
    Thinking text and full ``tool_params`` stay off the page; expand hydrates.
    """
    display = DisplayMessage.from_unified(message)
    data = dict(display.data)
    details = data.pop("details", None)
    data.pop("tool_params", None)
    reasoning = data.pop("reasoning_content", None)
    omitted = isinstance(details, str) and bool(details.strip())
    if message.message_type == MessageType.TOOL_RESULT:
        omitted = True
    if omitted:
        data["details_omitted"] = True
    if (isinstance(reasoning, str) and reasoning.strip()) or message.metadata.get(
        "reasoning_omitted"
    ):
        data["reasoning_omitted"] = True
    if message.tool_name in _DELEGATION_TOOLS and not message.metadata.get(FORK_SOURCE_META):
        refs = _slim_delegation_refs(data, details, message.content)
        if refs:
            data["subagent_runs"] = refs
    return display.model_copy(update={"data": data})


def _slim_delegation_refs(data: dict[str, Any], details: Any, content: str) -> list[dict[str, str]]:
    existing = data.get("subagent_runs")
    if isinstance(existing, list):
        refs = [_delegation_ref(item) for item in existing]
        kept = [item for item in refs if item is not None]
        if kept:
            return kept
    for raw in (details, content):
        refs = _run_refs_from_json(raw)
        if refs:
            return refs
    return []


slim_delegation_refs = _slim_delegation_refs


def _delegation_ref(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    run_id = str(item.get("run_id") or "").strip()
    if not run_id:
        return None
    ref = {
        "run_id": run_id,
        "agent_id": str(item.get("agent_id") or ""),
        "status": str(item.get("status") or ""),
    }
    session_id = str(item.get("session_id") or "").strip()
    if session_id and session_id != f"web_sub_{run_id}":
        ref["session_id"] = session_id
    return ref


def _run_refs_from_json(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, str):
        return []
    text = raw.strip()
    if not (text.startswith("[") or text.startswith("{")):
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return []
    items = [parsed] if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        return []
    refs: list[dict[str, str]] = []
    for item in items:
        ref = _delegation_ref(item)
        if ref is not None:
            refs.append(ref)
    return refs
