"""Dynamic runtime directives and small prompt helpers (Zone 2 + utility prompts).

All text here is pure deterministic string formatting with zero I/O.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Protocol


class _CatalogAgent(Protocol):
    agent_id: str
    name: str
    description: str
    instructions: str
    category: str
    is_active: bool


# Appended in STATIC Zone whenever tool_search + tool_call are bound.
DEFERRED_TOOLS_DIRECTIVE = (
    "Extended and connector tools are loaded on demand: for those domains, search and "
    "inspect exact parameter schemas via `tool_search` first, then invoke via `tool_call` — "
    "never guess parameters or substitute generic shell/web tools without searching."
)

# Appended at the very end of DYNAMIC Zone ONLY for vision-capable models with file_read.
# Kept out of static rules so text-only models never see it and L3 model switches
# re-project only the dynamic tail.
VISION_CAPABILITY_NOTE = (
    "## Vision Input\n"
    "This model accepts image input. `file_read` returns workspace images "
    "(PNG/JPEG/WebP/GIF) as pixels — whenever the user attaches or references an "
    "image file (e.g. under `/workspace/attachments/`) and asks about its visual content, "
    "you MUST call `file_read` and inspect the image before answering; never guess from "
    "the filename. If an earlier turn said the model could not view "
    "images, that applied only to the previous model."
)


def apply_vision_capability_note(system_prompt: str, accepts_images: bool) -> str:
    """Idempotent fallback helper for raw/direct QueryContext callers without CompiledPrompt."""
    base = system_prompt.rstrip()
    while base.endswith(VISION_CAPABILITY_NOTE):
        base = base[: -len(VISION_CAPABILITY_NOTE)].rstrip()
    if not accepts_images:
        return base
    return f"{base}\n\n{VISION_CAPABILITY_NOTE}"


# Appended in STATIC Zone only when must_get_skills is explicitly enabled on an agent,
# skill_get is bound, and skills are not already preloaded into the prompt.
MUST_GET_SKILLS_DIRECTIVE = (
    "When a catalog or bound skill matches the user's task, you must call "
    "skill_get for that skill_id before improvising its procedure."
)


def _summarize_blurb(text: str, limit: int = 160) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1] + "…"


# UI locale → Agent 输出语言。UI 文案由前端字典负责，这里只约束模型回复语言。
_LANGUAGE_NAMES = {"zh-CN": "Chinese (Simplified)", "en-US": "English"}
DEFAULT_LANGUAGE = "zh-CN"


def language_directive(language: str | None, *, include_session_titles: bool = True) -> str:
    """回复语言指令。未知 / 缺省 locale 回落 `zh-CN`。"""
    name = _LANGUAGE_NAMES.get((language or "").strip(), _LANGUAGE_NAMES[DEFAULT_LANGUAGE])
    if not include_session_titles:
        return f"Answer in {name} by default unless requested otherwise."
    return (
        f"Answer in {name} by default unless the user asks for another language. "
        "This applies to prose, headings and session titles you generate."
    )


_SYSTEM_REMINDER_OPEN = "<system-reminder>"
_SYSTEM_REMINDER_CLOSE = "</system-reminder>"
_SYSTEM_REMINDER_TAG_RE = re.compile(r"<(/?)system-reminder([^>]*)>", re.IGNORECASE)


def sanitize_system_reminder_tags(text: str) -> str:
    """Neutralize embedded ``<system-reminder>`` tags in untrusted/inner text."""
    if not text:
        return text
    return _SYSTEM_REMINDER_TAG_RE.sub(r"&lt;\1system-reminder\2&gt;", text)


def wrap_system_reminder(body: str) -> str:
    """Wrap a platform-injected model-only user block in the single harness envelope."""
    cleaned = body.strip()
    if not cleaned:
        return ""
    if cleaned.startswith(_SYSTEM_REMINDER_OPEN) and cleaned.endswith(_SYSTEM_REMINDER_CLOSE):
        inner = cleaned[len(_SYSTEM_REMINDER_OPEN) : -len(_SYSTEM_REMINDER_CLOSE)]
        if not _SYSTEM_REMINDER_TAG_RE.search(inner):
            return cleaned
    safe = sanitize_system_reminder_tags(cleaned)
    return f"{_SYSTEM_REMINDER_OPEN}\n{safe}\n{_SYSTEM_REMINDER_CLOSE}"


def session_context_directive(
    *, session_id: str, project_id: str | None, project_name: str | None
) -> str:
    """当前会话标识（经 <system-reminder> 作为首条 model-only user 消息下发以保护缓存）。"""
    lines = [f"- session_id: {session_id}"]
    pid = (project_id or "").strip()
    name = (project_name or "").strip()
    if pid:
        lines.append(f"- project_id: {pid}")
    if name:
        lines.append(f"- project_name: {name}")
    return "## Session Context\n" + "\n".join(lines)


def time_directive(*, current_date: str, weekday: str) -> str:
    """当前日期（到天，不含时刻）。到天粒度一整天不变，对前缀缓存友好。"""
    return f"Current date: {current_date} ({weekday})."


def render_runtime_context(
    *,
    language: str | None,
    include_session_titles: bool = True,
    current_date: str = "",
    weekday: str = "",
) -> str:
    """Render Zone 2 ``## Runtime Context`` keeping strict language -> date stability order."""
    lines: list[str] = []
    if language is not None:
        lang_line = language_directive(language, include_session_titles=include_session_titles)
        lines.append(f"- {lang_line}")
    if current_date and weekday:
        lines.append(f"- {time_directive(current_date=current_date, weekday=weekday)}")
    if not lines:
        return ""
    return "\n".join(["## Runtime Context", *lines])


def title_prompt(language: str | None) -> str:
    """会话标题生成 prompt：语言随会话 locale，不硬编码中文。"""
    name = _LANGUAGE_NAMES.get((language or "").strip(), _LANGUAGE_NAMES[DEFAULT_LANGUAGE])
    return (
        f"Generate a concise chat session title in {name}. "
        "Output only the title itself — no quotes, numbering, explanation or wrapping "
        "punctuation — and keep it under 20 characters."
    )


def max_iterations_directive(limit: int) -> str:
    """迭代预算最后一轮的收尾指令：工具已禁用，只能用文字交代进度。"""
    return (
        f"You have reached the step limit for this request ({limit} steps). "
        "Tools are disabled for this final response: do not call or write out any tool call. "
        "Reply with text only and summarize for the requester what has been completed, "
        "what remains unfinished, and the concrete next steps you would take if asked "
        "to continue."
    )


_MAX_ITERATIONS_NOTICES = {
    "zh-CN": (
        "已达到本次请求的最大执行步数（{limit} 步），任务可能尚未完成。回复“继续”即可接着执行。"
    ),
    "en-US": (
        "Reached the step limit for this request ({limit} steps); the task may be "
        'unfinished. Reply "continue" to resume.'
    ),
}


def max_iterations_notice(language: str | None, limit: int) -> str:
    """模型在最后一轮仍未给出文字总结时的兜底说明，保证用户不会面对一次无声中止。"""
    template = _MAX_ITERATIONS_NOTICES.get(
        (language or "").strip(), _MAX_ITERATIONS_NOTICES[DEFAULT_LANGUAGE]
    )
    return template.format(limit=limit)


_COMPACTION_DISPLAY_NOTICES = {
    "zh-CN": "上下文已压缩（语义摘要）。后续回合将从此摘要继续。",
    "en-US": (
        "Context compacted (semantic summary). Subsequent turns will continue from this summary."
    ),
}


def compaction_display_notice(language: str | None) -> str:
    """Localized display banner persisted on COMPACTION_SUMMARY messages."""
    return _COMPACTION_DISPLAY_NOTICES.get(
        (language or "").strip(), _COMPACTION_DISPLAY_NOTICES[DEFAULT_LANGUAGE]
    )


def format_worker_agent_catalog(agents: Sequence[_CatalogAgent] | Iterable[_CatalogAgent]) -> str:
    """Render directly delegatable specialist & generic sub-agents as a prompt appendix."""
    workers = sorted(
        (
            agent
            for agent in agents
            if (
                bool(getattr(agent, "is_directly_delegatable", False))
                if hasattr(agent, "is_directly_delegatable")
                else (
                    getattr(agent, "category", "worker") == "worker"
                    and bool(getattr(agent, "is_active", True))
                )
            )
        ),
        key=lambda item: item.agent_id,
    )
    if not workers:
        return ""

    lines = [
        "## Available Sub-Agents",
        "Call `delegate(agent_id=..., task=...)` using these exact `agent_id`s "
        "(emit multiple calls in parallel when needed):",
    ]
    for agent in workers:
        description = (agent.description or "").strip()
        if not description:
            description = _summarize_blurb(agent.instructions or "")
        if not description:
            description = "(no description)"
        lines.append(f"- `{agent.agent_id}` — {agent.name}: {description}")
    return "\n".join(lines)
