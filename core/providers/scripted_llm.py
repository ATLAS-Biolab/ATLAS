"""Scripted LLM client for deterministic demos and tests."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from core.messages.parsed import RawResponse


@dataclass
class LlmScriptStep:
    content: str = ""
    tool_calls: list[dict[str, Any]] | None = None
    finish_reason: str | None = None
    usage: dict[str, int] | None = None


@dataclass
class ScriptedLlmClient:
    steps: list[LlmScriptStep] = field(default_factory=list)
    _index: int = 0

    async def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        del model, messages, kwargs
        step = self._next_step()
        if tools or step.tool_calls:
            payload: dict[str, Any] = {
                "content": step.content,
                "tool_calls": step.tool_calls,
                "finish_reason": step.finish_reason or "tool_calls",
            }
            if step.usage is not None:
                payload["usage"] = dict(step.usage)
            yield payload
            return
        text = step.content
        if not text:
            payload = {"delta_content": "", "finish_reason": step.finish_reason or "stop"}
            if step.usage is not None:
                payload["usage"] = dict(step.usage)
            yield payload
            return
        chunk_size = 8
        for index in range(0, len(text), chunk_size):
            yield {
                "delta_content": text[index : index + chunk_size],
                "finish_reason": None,
            }
        final_payload: dict[str, Any] = {
            "delta_content": "",
            "finish_reason": step.finish_reason or "stop",
        }
        if step.usage is not None:
            final_payload["usage"] = dict(step.usage)
        yield final_payload

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del model, messages, tools, kwargs
        step = self._next_step()
        payload: dict[str, Any] = {
            "content": step.content,
            "tool_calls": step.tool_calls,
            "finish_reason": step.finish_reason,
        }
        if step.usage is not None:
            payload["usage"] = dict(step.usage)
        return payload

    def _next_step(self) -> LlmScriptStep:
        if self._index >= len(self.steps):
            return LlmScriptStep(content="", finish_reason="stop")
        step = self.steps[self._index]
        self._index += 1
        return step

    def to_raw(self, payload: dict[str, Any], *, llm_call_seq: int = 0) -> RawResponse:
        return RawResponse(
            content=str(payload.get("content", "")),
            tool_calls=payload.get("tool_calls"),
            finish_reason=payload.get("finish_reason"),
            llm_call_seq=llm_call_seq,
        )
