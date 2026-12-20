"""OpenAI-compatible chat completions client (httpx)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import urlsplit

from core.llm.credentials import ProviderCredentials
from core.llm.errors import LlmApiError
from core.providers.llm_clients.google_compat import (
    google_thinking_extra_body,
    has_google_signature,
    is_gemini_model,
    is_google_endpoint,
    is_google_thought_delta,
    sanitize_google_tool_call,
    with_skip_thought_signature,
)
from core.providers.llm_clients.http_errors import (
    base_resp_error,
    stream_event_error,
)
from core.providers.llm_clients.http_transport import LlmHttpTransport, drain_sse_eof
from core.providers.llm_clients.openai_compat_stream import (
    ThoughtTagSplitter,
    ToolCallAccumulator,
    finalize_stream_payload,
    normalize_usage,
)
from core.providers.llm_clients.tool_ids import ToolCallIdNormalizer
from core.providers.llm_clients.tool_schema import sanitize_openai_tools
from core.usage import merge_usage_dicts

_PROVIDER_LABEL = "OpenAI-compatible"
# 各家 OpenAI 兼容网关对内容安全拦截的 finish_reason 命名不统一，统一归一化为
# canonical "content_filter"，与 Anthropic ("refusal") / Google ("SAFETY") 对齐。
_CONTENT_FILTER_FINISH_REASONS = frozenset(
    {
        "content_filter",
        "content_filtered",
        "sensitive",
        "safety",
        "refusal",
        "moderation",
        "recitation",
        "prohibited_content",
        "blocklist",
        "spii",
        "image_safety",
    }
)


def _normalize_finish_reason(reason: Any) -> str:
    text = str(reason or "").strip()
    if not text:
        return "stop"
    if text.lower() in _CONTENT_FILTER_FINISH_REASONS:
        return "content_filter"
    return text


_normalize_usage = normalize_usage

# LlmApiError 的规范定义在 core.llm.errors；这里保留导出名以兼容既有 import 点。
__all__ = ["LlmApiError", "OpenAiCompatClient"]


class OpenAiCompatClient:
    def __init__(
        self,
        *,
        credentials: ProviderCredentials,
        default_base_url: str,
        vertex: bool = False,
        public_endpoint: bool = False,
        egress_proxy: str = "",
    ) -> None:
        self._credentials = credentials
        base = credentials.base_url or default_base_url
        self._base_url = base.rstrip("/")
        self._vertex = vertex
        self._public_endpoint = public_endpoint
        self._egress_proxy = egress_proxy
        self._transport = LlmHttpTransport(
            base_url=self._base_url,
            provider_label=_PROVIDER_LABEL,
            egress_proxy=egress_proxy,
            trust_env=not credentials.personal,
            public_endpoint=public_endpoint,
        )

    def _is_google_endpoint(self) -> bool:
        return is_google_endpoint(
            base_url=self._base_url,
            vertex=self._vertex,
            public_endpoint=self._public_endpoint,
        )

    def _tool_id_max_length(self) -> int | None:
        """Only enforce strict OpenAI/Azure 40-char tool_call_id cap.

        Chinese OpenAI-compat providers (notably Kimi's ``functions.<name>:<idx>``
        format with ``.`` and ``:``) rely on their own native tool_call_id shape;
        leaving non-OpenAI endpoints untouched guarantees zero regression.
        """
        host = (urlsplit(self._base_url).hostname or "").lower()
        if host == "api.openai.com" or host.endswith(".openai.azure.com"):
            return 40
        return None

    def _http(self) -> Any:
        return self._transport.get_client()

    async def retire(self) -> None:
        await self._transport.retire()

    async def aclose(self) -> None:
        await self._transport.aclose()

    def _messages(self, model: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Vertex AI Gemini (google/gemini-*), Google AI Studio (gemini-*), and OpenAI-compat
        # Gemini relays all rely on extra_content.google.thought_signature and valid JSON object
        # tool_calls[].function.arguments. Official Google endpoints also reject DeepSeek-style
        # assistant.reasoning_content and require Google's skip_thought_signature_validator
        # sentinel when replaying signature-less tool calls originated by another model.
        is_gemini = is_gemini_model(model)
        google_endpoint = self._is_google_endpoint()
        id_limit = self._tool_id_max_length()
        id_normalizer = ToolCallIdNormalizer(max_length=id_limit) if id_limit is not None else None
        seen_non_system = False
        cleaned: list[dict[str, Any]] = []
        for message in messages:
            item = message
            role = item.get("role")
            if role in {"system", "developer"}:
                if seen_non_system and (google_endpoint or is_gemini):
                    item = {**item, "role": "user"}
            else:
                seen_non_system = True
            if google_endpoint and "reasoning_content" in item:
                item = {key: value for key, value in item.items() if key != "reasoning_content"}
            if id_normalizer is not None and role == "tool" and item.get("tool_call_id"):
                norm_id = id_normalizer.normalize(str(item["tool_call_id"]))
                if norm_id != item["tool_call_id"]:
                    item = {**item, "tool_call_id": norm_id}
            if item.get("tool_calls"):
                calls = []
                for call in item["tool_calls"]:
                    updated = call
                    if not is_gemini and has_google_signature(updated):
                        updated = {
                            key: value for key, value in updated.items() if key != "extra_content"
                        }
                    if id_normalizer is not None and updated.get("id"):
                        norm_id = id_normalizer.normalize(str(updated["id"]))
                        if norm_id != updated["id"]:
                            updated = {**updated, "id": norm_id}
                    if google_endpoint or is_gemini:
                        updated = sanitize_google_tool_call(updated)
                    calls.append(updated)
                if (
                    google_endpoint
                    and is_gemini
                    and calls
                    and not any(has_google_signature(c) for c in calls)
                ):
                    calls = [with_skip_thought_signature(calls[0]), *calls[1:]]
                item = {**item, "tool_calls": calls}
            cleaned.append(item)
        return cleaned

    def _prepare_tools(self, model: str, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        gemini = self._is_google_endpoint() or is_gemini_model(model)
        return sanitize_openai_tools(tools, gemini=gemini)

    async def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        body: dict[str, Any] = {
            "model": model,
            "messages": self._messages(model, messages),
            "stream": True,
        }
        if not self._vertex:
            body["stream_options"] = {"include_usage": True}
        _apply_request_extras(body, kwargs, google_endpoint=self._is_google_endpoint())
        if tools:
            body["tools"] = self._prepare_tools(model, tools)
            body["tool_choice"] = "auto"
        headers = {
            "Authorization": f"Bearer {self._credentials.api_key}",
            "Content-Type": "application/json",
        }
        tool_call_acc = ToolCallAccumulator()
        last_usage: dict[str, Any] | None = None
        emitted_usage: dict[str, Any] | None = None
        last_finish: str | None = None
        saw_done = False
        thought_splitter = ThoughtTagSplitter()
        async with self._transport.stream_sse_data(
            f"{self._base_url}/chat/completions",
            json_body=body,
            headers=headers,
        ) as data_stream:
            async for data in data_stream:
                if data == "[DONE]":
                    saw_done = True
                    rem_reasoning, rem_content = thought_splitter.flush()
                    if rem_reasoning or rem_content:
                        flushed: dict[str, Any] = {}
                        if rem_reasoning:
                            flushed["delta_reasoning"] = rem_reasoning
                        if rem_content:
                            flushed["delta_content"] = rem_content
                        yield flushed
                    # Keep the last choice finish_reason. Hardcoding "stop" here
                    # hid finish_reason=length, so TruncationRepair never ran and
                    # the loop treated a cap-hit as a successful empty stop.
                    emitted_usage = last_usage
                    yield finalize_stream_payload(
                        tool_call_acc,
                        finish_reason=last_finish or "stop",
                        usage=last_usage,
                    )
                    await drain_sse_eof(data_stream)
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    raise stream_event_error(
                        chunk["error"],
                        provider_label=_PROVIDER_LABEL,
                        default_message="OpenAI-compatible stream failed",
                    )
                if (resp_err := base_resp_error(chunk, provider_label=_PROVIDER_LABEL)) is not None:
                    raise resp_err
                payload: dict[str, Any] = {}
                chunk_usage = chunk.get("usage")
                if isinstance(chunk_usage, dict):
                    normalized_usage = normalize_usage(chunk_usage)
                    if normalized_usage is not None:
                        last_usage = merge_usage_dicts(last_usage, normalized_usage)
                        payload["usage"] = normalized_usage
                        emitted_usage = last_usage
                choice = (chunk.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                finish = choice.get("finish_reason")
                # DeepSeek / Qwen / Doubao / Kimi / MiMo / Tencent / MiniMax emit structured
                # reasoning_content (or OpenRouter `reasoning`) as a separate field —
                # never route it through `<thought>` tag state, so reasoning starting
                # with `<` can never leak into or swallow visible `content`.
                reasoning_parts: list[str] = []
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(reasoning, str) and reasoning:
                    reasoning_parts.append(reasoning)
                delta_text = delta.get("content") or ""
                if delta_text:
                    if is_google_thought_delta(delta):
                        cleaned_thought = thought_splitter.feed_thought(delta_text)
                        if cleaned_thought:
                            reasoning_parts.append(cleaned_thought)
                    else:
                        tag_reasoning, visible_text = thought_splitter.feed(delta_text)
                        if tag_reasoning:
                            reasoning_parts.append(tag_reasoning)
                        if visible_text:
                            payload["delta_content"] = visible_text
                delta_tools = delta.get("tool_calls")
                if isinstance(delta_tools, list):
                    new_tool_names = tool_call_acc.merge(delta_tools)
                    if new_tool_names and not finish:
                        payload["delta_tool_names"] = new_tool_names
                if finish:
                    rem_reasoning, rem_content = thought_splitter.flush()
                    if rem_reasoning:
                        reasoning_parts.append(rem_reasoning)
                    if rem_content:
                        payload["delta_content"] = payload.get("delta_content", "") + rem_content
                    last_finish = _normalize_finish_reason(finish)
                    payload["finish_reason"] = last_finish
                    merged = tool_call_acc.as_list()
                    if merged is not None:
                        payload["tool_calls"] = merged
                if reasoning_parts:
                    payload["delta_reasoning"] = "".join(reasoning_parts)
                if payload:
                    yield payload
        if not saw_done:
            if last_finish is None:
                raise LlmApiError(
                    "OpenAI-compatible stream ended before completion",
                    error_class="transient",
                )
            rem_reasoning, rem_content = thought_splitter.flush()
            if rem_reasoning or rem_content:
                flushed = {}
                if rem_reasoning:
                    flushed["delta_reasoning"] = rem_reasoning
                if rem_content:
                    flushed["delta_content"] = rem_content
                yield flushed
            if last_usage is not None and last_usage is not emitted_usage:
                yield finalize_stream_payload(
                    tool_call_acc,
                    finish_reason=last_finish,
                    usage=last_usage,
                )

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"model": model, "messages": self._messages(model, messages)}
        _apply_request_extras(body, kwargs, google_endpoint=self._is_google_endpoint())
        if tools:
            body["tools"] = self._prepare_tools(model, tools)
            body["tool_choice"] = "auto"
        headers = {
            "Authorization": f"Bearer {self._credentials.api_key}",
            "Content-Type": "application/json",
        }
        data = await self._transport.post_json(
            f"{self._base_url}/chat/completions",
            json_body=body,
            headers=headers,
        )
        if isinstance(data, dict):
            if data.get("error"):
                raise stream_event_error(
                    data["error"],
                    provider_label=_PROVIDER_LABEL,
                    default_message="OpenAI-compatible request failed",
                )
            if (resp_err := base_resp_error(data, provider_label=_PROVIDER_LABEL)) is not None:
                raise resp_err
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        finish_reason = _normalize_finish_reason(choice.get("finish_reason"))
        raw_content = message.get("content") or ""
        reasoning = message.get("reasoning_content") or message.get("reasoning")
        splitter = ThoughtTagSplitter()
        explicit_reasoning = reasoning if isinstance(reasoning, str) else ""
        if is_google_thought_delta(message):
            tag_reasoning = splitter.feed_thought(raw_content)
            clean_content = ""
        else:
            tag_reasoning, clean_content = splitter.feed(raw_content)
        rem_reasoning, rem_content = splitter.flush()
        result: dict[str, Any] = {
            "content": clean_content + rem_content,
            "tool_calls": message.get("tool_calls"),
            "finish_reason": finish_reason,
        }
        combined_reasoning = "".join(
            part for part in (explicit_reasoning, tag_reasoning, rem_reasoning) if part
        )
        if combined_reasoning:
            result["reasoning_content"] = combined_reasoning
        usage_raw = data.get("usage")
        if isinstance(usage_raw, dict):
            result["usage"] = normalize_usage(usage_raw)
        return result


def _apply_request_extras(
    body: dict[str, Any],
    kwargs: dict[str, Any],
    *,
    google_endpoint: bool = False,
) -> None:
    """Merge catalog-driven extras into the OpenAI-compatible request body.

    Supports:
    - DeepSeek/Doubao/MiMo/Tencent: ``thinking: {"type": "enabled"|"disabled"}``
    - DashScope (``thinking_param=enable_thinking``): ``enable_thinking: true|false``
    - Google AI Studio / Vertex AI official endpoints (``thinking_param=reasoning_effort``):
      ``extra_body.google.thinking_config`` with ``thinking_level`` and ``include_thoughts``
      (never sent together with top-level ``reasoning_effort`` to avoid 400 conflict).
    - MiniMax / custom OpenAI-compat relays (``thinking_param=reasoning_effort``):
      standard top-level ``reasoning_effort`` only (maps ``disabled`` to ``low`` since
      Gemini 4 / 3.8 and MiniMax M4 / M3.1-Flash reject ``none``/``minimal`` or
      ``thinking.type="disabled"``).
    Unknown keys are ignored so callers can pass through router kwargs cleanly.
    """
    thinking = kwargs.get("thinking")
    thinking_param = kwargs.get("thinking_param")
    effort = kwargs.get("reasoning_effort")
    clean_effort = effort.strip().lower() if isinstance(effort, str) and effort.strip() else None
    if thinking in {"enabled", "disabled"}:
        if thinking_param == "enable_thinking":
            body["enable_thinking"] = thinking == "enabled"
        elif thinking_param == "reasoning_effort":
            level = (clean_effort or "high") if thinking == "enabled" else "low"
            if google_endpoint:
                body["extra_body"] = google_thinking_extra_body(
                    level=level,
                    include_thoughts=thinking == "enabled",
                )
            else:
                body["reasoning_effort"] = level
        else:
            body["thinking"] = {"type": thinking}
    if thinking == "enabled" and clean_effort and thinking_param != "reasoning_effort":
        body["reasoning_effort"] = clean_effort
    max_output = kwargs.get("max_output_tokens")
    if isinstance(max_output, int) and max_output > 0:
        # MiMo / MiniMax Chat Completions 使用 max_completion_tokens（MiniMax 已弃用 max_tokens）。
        field = (
            "max_completion_tokens"
            if kwargs.get("output_token_param") == "max_completion_tokens"
            else "max_tokens"
        )
        body[field] = max_output
