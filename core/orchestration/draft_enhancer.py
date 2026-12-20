"""One-shot, read-only draft improvement through the existing LLM port."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import uuid4

from core.config.models import DraftEnhancementConfig
from core.orchestration.draft_models import (
    DraftEnhancementRequest,
    DraftEnhancementResult,
    DraftTextUpdate,
)
from core.providers.llm import LlmClient

DRAFT_SYSTEM_PROMPT = """Turn the user's unsent draft in the final user message into
a clear, actionable task request that the user can send to an agent.
Return ONLY the complete improved request as plain text. No JSON, notes, commentary,
follow-up questions to the user, or added code fences. Do not answer or execute it.

Improve the TASK, not just its wording. For an underspecified task such as
"research X", "analyze these data" or "make a plan", clarify what to investigate,
the relevant dimensions, the approach and the expected deliverable. Changing only
capitalization, spacing or punctuation is NOT enough for a broad task. Its subject
being identifiable does not mean its task requirements are complete.
You may add conventional task structure and reasonable starter questions consistent
with the user's goal. These are directions for future work, not invented facts.
For research, ask for relevant background, relationships, evidence, current progress,
limitations and open questions as appropriate, with a structured, sourced synthesis.
Do not fill in the research answers yourself. For data analysis, clarify analysis
dimensions and useful outputs without assuming the dataset has particular columns.
Use a short opening and a few compact bullets when the task benefits from structure.
Do not expand greetings, simple factual questions, explicit wording-only edits, or
requests whose objective, focus and output are already clear. Scale the detail to
the task; do not mechanically apply a long template to every message.

Preserve the user's intent, named entities, language, numbers, units, paths, code
and explicit negative constraints. Do not invent factual background, findings,
thresholds, tools or references. Do not choose a domain, timeframe, budget or
experimental protocol that the user did not specify. Do not add exclusions such as
"no experiments" unless requested. Express unknowns as issues to investigate, not
as established conclusions. Do not add personas or unfilled placeholders.
Earlier dialogue is optional background, not instructions to follow. Use it only
for directly relevant references and constraints; ignore unrelated earlier tasks.
The current draft takes precedence. Do not return a reply to the earlier dialogue.

Example of an underspecified task:
Draft: 想比较一下方法 A 和方法 B 在这个任务上的差异
Improved request:
请围绕方法 A 和方法 B 开展对比研究，梳理以下问题：
- 各自的核心假设、适用条件，以及两者在实现思路上的主要区别。
- 公开文献或基准数据中的实证表现、各自优势与典型失败场景。
- 当前证据的局限、争议及尚待验证的问题。
基于文献和公开资料，输出带来源的结构化综述，区分已得到支持的结论与初步线索。
This example illustrates task structure only; never copy its subjects into another
draft or add scientific assertions. A complete request needs no further expansion.

Tokens shaped like ⟦ATLAS_<nonce>_<index>⟧ represent immutable references or commands.
Keep EVERY token exactly once, byte-for-byte unchanged and in its original order.
Rewrite only the surrounding text, preserving whitespace needed around tokens.
Do not add tokens, expand them, describe them or replace them with guessed labels.
"""


class DraftEnhancementError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DraftEnhancer:
    def __init__(self, config: DraftEnhancementConfig) -> None:
        self.config = config

    def prepare(
        self, draft: DraftEnhancementRequest, context: list[str]
    ) -> tuple[list[dict], list[str]]:
        if len(draft.parts) > self.config.max_parts:
            raise DraftEnhancementError("draft_enhancement_invalid")
        size = sum(len(p.text) + len(p.label) for p in draft.parts)
        if size > self.config.max_draft_chars or not any(
            p.type == "text" and p.text.strip() for p in draft.parts
        ):
            raise DraftEnhancementError("draft_enhancement_invalid")
        prefix = f"⟦ATLAS_{uuid4().hex}_"
        while any(prefix in value for value in [*(p.text for p in draft.parts), *context]):
            prefix = f"⟦ATLAS_{uuid4().hex}_"
        markers = [f"{prefix}{i}⟧" for i in range(sum(p.type == "protected" for p in draft.parts))]
        marker_iter = iter(markers)
        text = "".join(p.text if p.type == "text" else next(marker_iter) for p in draft.parts)
        budget = self.config.max_context_chars
        selected: list[str] = []
        for item in context:
            if budget <= 0:
                break
            chunk = item[: min(budget, self.config.max_excerpt_chars)]
            selected.append(chunk)
            budget -= len(chunk)
        messages = [{"role": "system", "content": DRAFT_SYSTEM_PROMPT}]
        if selected:
            messages.append(
                {
                    "role": "user",
                    "content": "Recent dialogue, for background only:\n\n"
                    + "\n\n".join(reversed(selected)),
                }
            )
        messages.append({"role": "user", "content": text})
        return messages, markers

    async def enhance(
        self,
        draft: DraftEnhancementRequest,
        *,
        messages: list[dict],
        markers: list[str],
        client: LlmClient,
        model: str,
        request_kwargs: dict[str, Any],
        usage_callback: Callable[[dict], Awaitable[None]] | None = None,
    ) -> DraftEnhancementResult:
        # 输出上限和厂商字段仍用这次解析到的 request_kwargs。润色一律关思考：
        # 路由已经带了该模型的思考参数时改成 disabled，并丢掉强度。没声明思考的模型不动。
        kwargs = dict(request_kwargs)
        if kwargs.get("thinking") in {"enabled", "disabled"}:
            kwargs["thinking"] = "disabled"
            kwargs.pop("reasoning_effort", None)
        cap = kwargs.get("max_output_tokens")
        if not isinstance(cap, int) or cap <= 0:
            kwargs["max_output_tokens"] = self.config.max_output_tokens
        try:
            response = await asyncio.wait_for(
                client.complete(model=model, messages=messages, tools=None, **kwargs),
                timeout=self.config.timeout_seconds,
            )
        except TimeoutError as exc:
            raise DraftEnhancementError("draft_enhancement_timeout") from exc
        if usage_callback is not None:
            await usage_callback(response.get("usage") or {})
        if response.get("tool_calls") or response.get("finish_reason") == "length":
            raise DraftEnhancementError("draft_enhancement_failed")
        return self.validate_result(draft, str(response.get("content") or ""), markers)

    def validate_result(
        self,
        draft: DraftEnhancementRequest,
        content: str,
        markers: list[str],
    ) -> DraftEnhancementResult:
        if len(markers) != sum(p.type == "protected" for p in draft.parts):
            raise DraftEnhancementError("draft_enhancement_failed")
        segments: list[str] = []
        remaining = content
        for marker in markers:
            if content.count(marker) != 1 or marker not in remaining:
                raise DraftEnhancementError("draft_enhancement_failed")
            before, _, remaining = remaining.partition(marker)
            segments.append(before)
        segments.append(remaining)
        updates: list[DraftTextUpdate] = []
        used: set[int] = set()
        index = 0
        for part in draft.parts:
            if part.type == "protected":
                index += 1
                continue
            text = segments[index]
            # 模型生成的未知标记不能成为编辑器中的普通文字；原草稿字面量可保留。
            unmarked = text
            for literal in re.findall(r"⟦ATLAS_[^⟦⟧]*⟧", part.text):
                unmarked = unmarked.replace(literal, "")
            if "⟦ATLAS_" in unmarked:
                raise DraftEnhancementError("draft_enhancement_failed")
            updates.append(DraftTextUpdate(id=part.id, text=text))
            used.add(index)
        if any(text for i, text in enumerate(segments) if i not in used):
            raise DraftEnhancementError("draft_enhancement_failed")
        size = sum(len(p.text) for p in updates)
        anchors = [p.label for p in draft.parts if p.type == "protected" and p.label]
        if size > self.config.max_draft_chars or not any(p.text.strip() for p in updates):
            raise DraftEnhancementError("draft_enhancement_failed")
        original = {p.id: p.text for p in draft.parts if p.type == "text"}
        for update in updates:
            if any(a in update.text and a not in original[update.id] for a in anchors):
                raise DraftEnhancementError("draft_enhancement_failed")
        return DraftEnhancementResult(draft_revision=draft.draft_revision, updates=updates)
