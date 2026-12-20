"""Anthropic Messages API client."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

from core.llm.credentials import ProviderCredentials
from core.llm.errors import LlmApiError
from core.messages.protocol.images import to_anthropic_content
from core.messages.protocol.tool_args import parse_function_arguments
from core.providers.llm_clients.http_errors import stream_event_error
from core.providers.llm_clients.http_transport import LlmHttpTransport, drain_sse_eof
from core.providers.llm_clients.tool_ids import ToolCallIdNormalizer
from core.providers.llm_clients.tool_schema import sanitize_anthropic_tools
from core.usage.normalization import opt_nonneg_int

_PROVIDER_LABEL = "Anthropic"
# Anthropic rejects large non-streaming max_tokens ("Streaming is required for
# operations that may take longer than 10 minutes"); stream() stays uncapped.
_NON_STREAMING_MAX_TOKENS = 16384
_CACHE_CONTROL_EPHEMERAL = {"type": "ephemeral"}
_CACHEABLE_BLOCK_TYPES = frozenset({"text", "image", "document", "tool_result"})


class AnthropicClient:
    def __init__(
        self,
        *,
        credentials: ProviderCredentials,
        default_base_url: str,
        vertex: bool = False,
        egress_proxy: str = "",
    ) -> None:
        self._credentials = credentials
        base = credentials.base_url or default_base_url
        self._base_url = base.rstrip("/")
        self._vertex = vertex
        self._egress_proxy = egress_proxy
        self._transport = LlmHttpTransport(
            base_url=self._base_url,
            provider_label=_PROVIDER_LABEL,
            egress_proxy=egress_proxy,
            trust_env=not credentials.personal,
        )

    def _http(self) -> Any:
        return self._transport.get_client()

    async def retire(self) -> None:
        await self._transport.retire()

    async def aclose(self) -> None:
        await self._transport.aclose()

    def _request(
        self,
        model: str,
        body: dict[str, Any],
        *,
        stream: bool = False,
    ) -> tuple[str, dict[str, str]]:
        if self._vertex:
            body.pop("model")
            body["anthropic_version"] = "vertex-2023-10-16"
            method = "streamRawPredict" if stream else "rawPredict"
            return (
                f"{self._base_url}/{quote(model, safe='@')}:{method}",
                {"Authorization": f"Bearer {self._credentials.api_key}"},
            )
        return f"{self._base_url}/v1/messages", {
            "x-api-key": self._credentials.api_key,
            "anthropic-version": "2023-06-01",
        }

    async def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        body = _request_body(
            model,
            messages,
            tools,
            kwargs.get("max_output_tokens"),
            turn_blocks=kwargs.get("anthropic_turn_blocks"),
            thinking=kwargs.get("thinking"),
            reasoning_effort=kwargs.get("reasoning_effort"),
            static_system_prefix=kwargs.get("static_system_prefix"),
        )
        body["stream"] = True
        url, headers = self._request(model, body, stream=True)
        blocks: dict[int, dict[str, Any]] = {}
        partial_input: dict[int, str] = {}
        usage: dict[str, Any] = {}
        finish = "stop"
        completed = False
        async with self._transport.stream_sse_json(url, json_body=body, headers=headers) as events:
            async for event in events:
                kind = event.get("type")
                if kind == "message_start":
                    usage.update((event.get("message") or {}).get("usage") or {})
                    if (snap_usage := _normalize_usage(usage)) is not None:
                        yield {"usage": snap_usage}
                elif kind == "content_block_start":
                    block = event.get("content_block")
                    if not isinstance(block, dict):
                        continue
                    blocks[int(event.get("index", len(blocks)))] = block
                    if block.get("type") == "text" and block.get("text"):
                        yield {"delta_content": block["text"]}
                    elif block.get("type") == "thinking" and block.get("thinking"):
                        yield {"delta_reasoning": block["thinking"]}
                    elif block.get("type") == "tool_use" and block.get("name"):
                        yield {"delta_tool_names": [str(block["name"])]}
                elif kind == "content_block_delta":
                    delta = event.get("delta") or {}
                    index = int(event.get("index", -1))
                    block = blocks.get(index)
                    if block is None or not isinstance(delta, dict):
                        continue
                    delta_type = delta.get("type")
                    if delta_type == "text_delta":
                        text = str(delta.get("text") or "")
                        block["text"] = block.get("text", "") + text
                        if text:
                            yield {"delta_content": text}
                    elif delta_type == "thinking_delta":
                        thought = str(delta.get("thinking") or "")
                        block["thinking"] = block.get("thinking", "") + thought
                        if thought:
                            yield {"delta_reasoning": thought}
                    elif delta_type == "signature_delta":
                        block["signature"] = block.get("signature", "") + str(
                            delta.get("signature") or ""
                        )
                    elif delta_type == "input_json_delta":
                        partial_input[index] = partial_input.get(index, "") + str(
                            delta.get("partial_json") or ""
                        )
                elif kind == "message_delta":
                    for key, value in (event.get("usage") or {}).items():
                        if value is not None and (value != 0 or key not in usage):
                            usage[key] = value
                    if (snap_usage := _normalize_usage(usage)) is not None:
                        yield {"usage": snap_usage}
                    finish = _finish_reason((event.get("delta") or {}).get("stop_reason"))
                elif kind == "message_stop":
                    completed = True
                    yield _stream_result(blocks, partial_input, finish, usage)
                    await drain_sse_eof(events)
                    break
                elif kind == "error":
                    raise _stream_error(event)
        if not completed:
            raise LlmApiError(
                "Anthropic Messages stream ended before completion", error_class="transient"
            )

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        raw_max = kwargs.get("max_output_tokens")
        capped_max = (
            min(raw_max, _NON_STREAMING_MAX_TOKENS)
            if isinstance(raw_max, int) and raw_max > 0
            else raw_max
        )
        body = _request_body(
            model,
            messages,
            tools,
            capped_max,
            thinking=kwargs.get("thinking"),
            reasoning_effort=kwargs.get("reasoning_effort"),
            static_system_prefix=kwargs.get("static_system_prefix"),
        )
        url, headers = self._request(model, body)
        data = await self._transport.post_json(url, json_body=body, headers=headers)
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(str(block.get("text", "")))
            elif block.get("type") == "thinking" and block.get("thinking"):
                reasoning_parts.append(str(block["thinking"]))
            elif block.get("type") == "tool_use":
                tool_calls.append(_tool_call(block, arguments=block.get("input")))
        result: dict[str, Any] = {
            "content": "".join(text_parts),
            "tool_calls": tool_calls or None,
            "finish_reason": _finish_reason(data.get("stop_reason")),
            "usage": _normalize_usage(data.get("usage") or {}),
        }
        if reasoning_parts:
            result["reasoning_content"] = "".join(reasoning_parts)
        return result


def _stream_error(event: dict[str, Any]) -> LlmApiError:
    err = event.get("error") if isinstance(event.get("error"), dict) else event
    return stream_event_error(
        err,
        provider_label=_PROVIDER_LABEL,
        default_message="Anthropic Messages stream failed",
    )


def _request_body(
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    max_output: int | None,
    *,
    turn_blocks: dict[str, list[dict[str, Any]]] | None = None,
    thinking: Any = None,
    reasoning_effort: Any = None,
    static_system_prefix: str | None = None,
) -> dict[str, Any]:
    id_normalizer = ToolCallIdNormalizer()
    system_parts: list[str] = []
    converted: list[dict[str, Any]] = []
    for message in messages:
        role = message["role"]
        content = message.get("content")
        calls = message.get("tool_calls") or []
        if (
            role == "assistant"
            and calls
            and turn_blocks
            and (native := turn_blocks.get(calls[0]["id"]))
        ):
            replayed = _sanitize_replay_blocks(native, id_normalizer)
            if replayed:
                _append_message(converted, "assistant", replayed)
                continue
        if role in {"system", "developer"}:
            sys_text = str(content or "")
            if sys_text.strip():
                if converted:
                    # Keep mid-conversation system notices (e.g. orphan tool results)
                    # in chronological order as user text so top-level system prompt
                    # caching stays stable across turns.
                    _append_message(converted, "user", [{"type": "text", "text": sys_text}])
                else:
                    system_parts.append(sys_text)
            continue
        blocks: list[dict[str, Any]] = []
        if role == "tool":
            blocks.append(
                {
                    "type": "tool_result",
                    "tool_use_id": id_normalizer.normalize(message["tool_call_id"]),
                    "content": str(content or ""),
                }
            )
        else:
            parts = to_anthropic_content(content)
            if isinstance(parts, list):
                blocks.extend(
                    part
                    for part in parts
                    if not (part.get("type") == "text" and not part.get("text"))
                )
            elif parts:
                blocks.append({"type": "text", "text": parts})
            for call in calls:
                function = call["function"]
                arguments = function.get("arguments") or {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": id_normalizer.normalize(call["id"]),
                        "name": function["name"],
                        "input": parse_function_arguments(arguments)[0],
                    }
                )
        if blocks:
            _append_message(converted, "assistant" if role == "assistant" else "user", blocks)
    _apply_user_cache_breakpoint(converted)
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": max_output if isinstance(max_output, int) and max_output > 0 else 4096,
        "messages": converted,
    }
    if system_parts:
        joined_system = "\n\n".join(system_parts)
        static_prefix = (
            static_system_prefix.strip()
            if isinstance(static_system_prefix, str) and static_system_prefix.strip()
            else ""
        )
        remainder = (
            joined_system[len(static_prefix) :]
            if static_prefix and joined_system.startswith(static_prefix)
            else None
        )
        if remainder is not None and (not remainder or remainder.startswith("\n")):
            dynamic_tail = remainder.strip()
            if dynamic_tail:
                body["system"] = [
                    {
                        "type": "text",
                        "text": static_prefix,
                        "cache_control": dict(_CACHE_CONTROL_EPHEMERAL),
                    },
                    {
                        "type": "text",
                        "text": dynamic_tail,
                    },
                ]
            else:
                body["system"] = [
                    {
                        "type": "text",
                        "text": static_prefix,
                        "cache_control": dict(_CACHE_CONTROL_EPHEMERAL),
                    }
                ]
        else:
            body["system"] = [
                {
                    "type": "text",
                    "text": joined_system,
                    "cache_control": dict(_CACHE_CONTROL_EPHEMERAL),
                }
            ]
    if thinking in {"enabled", "disabled"}:
        # Claude 5.5 / Fable 5.2 use Adaptive Thinking + output_config.effort;
        # display defaults to "omitted", so set "summarized" when thinking is on.
        # thinking.type="disabled" is rejected with 400, so map disabled -> effort="low".
        body["thinking"] = {
            "type": "adaptive",
            "display": "summarized" if thinking == "enabled" else "omitted",
        }
        effort = (
            reasoning_effort.strip().lower()
            if thinking == "enabled"
            and isinstance(reasoning_effort, str)
            and reasoning_effort.strip()
            else ("high" if thinking == "enabled" else "low")
        )
        body["output_config"] = {"effort": effort}
    if tools:
        sanitized_tools = sanitize_anthropic_tools(tools)
        if sanitized_tools:
            sanitized_tools[-1] = {
                **sanitized_tools[-1],
                "cache_control": dict(_CACHE_CONTROL_EPHEMERAL),
            }
            body["tools"] = sanitized_tools
    return body


def _apply_user_cache_breakpoint(
    converted: list[dict[str, Any]], *, max_breakpoints: int = 2
) -> None:
    """Mark up to the last two user turns for Anthropic prompt caching (system + tools + 2 user = 4)."""
    marked = 0
    for message in reversed(converted):
        if message.get("role") != "user":
            continue
        blocks = message.get("content")
        if not isinstance(blocks, list):
            continue
        for idx in range(len(blocks) - 1, -1, -1):
            block = blocks[idx]
            if isinstance(block, dict) and block.get("type") in _CACHEABLE_BLOCK_TYPES:
                blocks[idx] = {**block, "cache_control": dict(_CACHE_CONTROL_EPHEMERAL)}
                marked += 1
                break
        if marked >= max_breakpoints:
            return


def _sanitize_replay_blocks(
    native: list[dict[str, Any]],
    id_normalizer: ToolCallIdNormalizer,
) -> list[dict[str, Any]]:
    """Strip empty text blocks and unsigned thinking blocks before Anthropic replay."""
    cleaned: list[dict[str, Any]] = []
    for block in native:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text" and not block.get("text"):
            continue
        if kind == "thinking" and not block.get("signature"):
            continue
        if kind == "tool_use" and "id" in block:
            cleaned.append({**block, "id": id_normalizer.normalize(str(block["id"]))})
            continue
        cleaned.append(block)
    return cleaned


def _append_message(
    converted: list[dict[str, Any]], role: str, blocks: list[dict[str, Any]]
) -> None:
    # Anthropic Messages API requires all tool_result blocks for an assistant
    # tool_use turn to live in the immediately following single user message.
    if converted and converted[-1]["role"] == role:
        converted[-1]["content"].extend(blocks)
    else:
        converted.append({"role": role, "content": blocks})


def _tool_call(block: dict[str, Any], *, arguments: Any) -> dict[str, Any]:
    return {
        "id": block["id"],
        "type": "function",
        "function": {"name": block["name"], "arguments": arguments},
    }


def _stream_result(
    blocks: dict[int, dict[str, Any]],
    partial_input: dict[int, str],
    finish: str,
    usage: dict[str, Any],
) -> dict[str, Any]:
    calls = []
    malformed_input = False
    ordered: list[dict[str, Any]] = []
    for index in sorted(blocks):
        block = blocks[index]
        kind = block.get("type")
        if kind == "text" and not block.get("text"):
            continue
        if kind == "thinking" and not block.get("signature"):
            continue
        if kind == "tool_use":
            # Anthropic streams `partial_json: ""` for zero-argument tools on `stop_reason=tool_use`;
            # falling back to `{}` only when not truncated (`finish == "tool_calls"`) keeps
            # zero-arg tools valid while still letting `max_tokens` truncation trigger repair.
            raw_partial = partial_input.get(index, "")
            default_input = block.get("input") if isinstance(block.get("input"), dict) else {}
            if raw_partial.strip():
                arguments: Any = raw_partial
            elif finish == "tool_calls":
                arguments = json.dumps(default_input, ensure_ascii=False)
            else:
                arguments = raw_partial
            block["input"], incomplete, _ = parse_function_arguments(arguments)
            malformed_input |= incomplete
            calls.append(_tool_call(block, arguments=arguments))
        ordered.append(block)
    result = {
        "tool_calls": calls or None,
        "finish_reason": finish,
        "usage": _normalize_usage(usage),
    }
    if any(b.get("type") in {"thinking", "redacted_thinking"} for b in blocks.values()):
        result["has_thinking"] = True
    if calls and not malformed_input and finish == "tool_calls":
        result["anthropic_content"] = ordered
    return result


def _finish_reason(reason: str | None) -> str:
    return {
        "tool_use": "tool_calls",
        "max_tokens": "length",
        "refusal": "content_filter",
    }.get(reason or "", "stop")


def _normalize_usage(usage: dict[str, Any]) -> dict[str, int] | None:
    if not isinstance(usage, dict):
        return None
    inp = opt_nonneg_int(usage, "input_tokens", allow_numeric_str=True)
    cache_read = opt_nonneg_int(usage, "cache_read_input_tokens", allow_numeric_str=True)
    cache_create = opt_nonneg_int(usage, "cache_creation_input_tokens", allow_numeric_str=True)
    output = opt_nonneg_int(usage, "output_tokens", allow_numeric_str=True)
    prompt = (
        (inp or 0) + (cache_read or 0) + (cache_create or 0)
        if (inp is not None or cache_read is not None or cache_create is not None)
        else None
    )
    if (prompt or 0) == 0 and (output or 0) == 0:
        return None
    result: dict[str, int] = {}
    if prompt is not None:
        result["prompt_tokens"] = prompt
    if output is not None:
        result["completion_tokens"] = output
    if cache_read is not None:
        result["cached_tokens"] = cache_read
    return result
