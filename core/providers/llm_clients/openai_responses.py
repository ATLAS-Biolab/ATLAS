"""OpenAI Responses API client with stateless conversation input."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from core.llm.credentials import ProviderCredentials
from core.llm.errors import LlmApiError
from core.providers.llm_clients.http_errors import stream_event_error
from core.providers.llm_clients.http_transport import LlmHttpTransport, drain_sse_eof
from core.providers.llm_clients.openai_compat_stream import normalize_usage
from core.providers.llm_clients.tool_ids import ToolCallIdNormalizer
from core.providers.llm_clients.tool_schema import sanitize_responses_tools

_PROVIDER_LABEL = "OpenAI Responses"


class OpenAiResponsesClient:
    def __init__(
        self,
        *,
        credentials: ProviderCredentials,
        default_base_url: str,
        egress_proxy: str = "",
    ) -> None:
        self._credentials = credentials
        self._url = f"{(credentials.base_url or default_base_url).rstrip('/')}/responses"
        self._egress_proxy = egress_proxy
        self._transport = LlmHttpTransport(
            base_url=self._url,
            provider_label=_PROVIDER_LABEL,
            egress_proxy=egress_proxy,
            trust_env=not credentials.personal,
            default_headers={"Authorization": f"Bearer {credentials.api_key}"},
        )

    def _http(self) -> Any:
        return self._transport.get_client()

    async def retire(self) -> None:
        await self._transport.retire()

    async def aclose(self) -> None:
        await self._transport.aclose()

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        body = _request_body(
            model,
            messages,
            tools,
            kwargs.get("max_output_tokens"),
            turn_items=kwargs.get("responses_turn_items"),
            thinking=kwargs.get("thinking"),
            reasoning_effort=kwargs.get("reasoning_effort"),
            prompt_cache_key=kwargs.get("prompt_cache_key"),
        )
        return _normalize_response(await self._transport.post_json(self._url, json_body=body))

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
            turn_items=kwargs.get("responses_turn_items"),
            thinking=kwargs.get("thinking"),
            reasoning_effort=kwargs.get("reasoning_effort"),
            prompt_cache_key=kwargs.get("prompt_cache_key"),
        )
        body["stream"] = True
        emitted_text = False
        saw_output_text_delta = False
        saw_refusal_delta = False
        emitted_reasoning = False
        pending_calls: dict[str, dict[str, Any]] = {}
        pending_by_index: dict[int, str] = {}
        done_calls: list[dict[str, Any]] = []
        done_call_ids: set[str] = set()
        done_raw_items: list[dict[str, Any]] = []
        completed = False
        async with self._transport.stream_sse_json(self._url, json_body=body) as events:
            async for event in events:
                kind = event.get("type")
                if kind in {"response.output_text.delta", "response.refusal.delta"}:
                    if delta := event.get("delta"):
                        if kind == "response.refusal.delta":
                            saw_refusal_delta = True
                        else:
                            saw_output_text_delta = True
                        emitted_text = True
                        yield {"delta_content": delta}
                elif kind == "response.reasoning_summary_part.added":
                    if emitted_reasoning:
                        yield {"delta_reasoning": "\n\n"}
                elif kind == "response.reasoning_summary_text.delta":
                    if delta := event.get("delta"):
                        emitted_reasoning = True
                        yield {"delta_reasoning": delta}
                elif kind == "response.output_item.added":
                    item = event.get("item")
                    if isinstance(item, dict) and item.get("type") == "function_call":
                        item_key = str(
                            item.get("id")
                            or item.get("call_id")
                            or event.get("output_index", len(pending_calls))
                        )
                        pending_calls[item_key] = {
                            "call_id": str(item.get("call_id") or item.get("id") or ""),
                            "name": str(item.get("name") or ""),
                            "arguments": str(item.get("arguments") or ""),
                        }
                        if isinstance(event.get("output_index"), int):
                            pending_by_index[event["output_index"]] = item_key
                        fn_name = str(item.get("name") or "").strip()
                        if fn_name:
                            yield {"delta_tool_names": [fn_name]}
                elif kind == "response.function_call_arguments.delta":
                    entry = _lookup_pending(pending_calls, pending_by_index, event)
                    if entry is not None and isinstance(event.get("delta"), str):
                        entry["arguments"] += event["delta"]
                elif kind == "response.function_call_arguments.done":
                    entry = _lookup_pending(pending_calls, pending_by_index, event)
                    if entry is not None and isinstance(event.get("arguments"), str):
                        entry["arguments"] = event["arguments"]
                elif kind == "response.output_item.done":
                    item = event.get("item")
                    if isinstance(item, dict) and item.get("status") != "incomplete":
                        if item.get("type") in {"reasoning", "message"}:
                            done_raw_items.append(item)
                        elif item.get("type") == "function_call":
                            pending = _pop_pending(pending_calls, pending_by_index, event, item)
                            call_id = str(
                                item.get("call_id")
                                or (pending["call_id"] if pending else "")
                                or item.get("id")
                                or ""
                            )
                            name = str(item.get("name") or (pending["name"] if pending else ""))
                            args = str(
                                item.get("arguments")
                                or (pending["arguments"] if pending else "")
                                or "{}"
                            )
                            if call_id and call_id not in done_call_ids:
                                done_call_ids.add(call_id)
                                done_calls.append(
                                    {
                                        "id": call_id,
                                        "type": "function",
                                        "function": {"name": name, "arguments": args},
                                    }
                                )
                                done_raw_items.append(
                                    {
                                        **item,
                                        "call_id": call_id,
                                        "name": name,
                                        "arguments": args,
                                    }
                                )
                elif kind in {"response.completed", "response.incomplete"}:
                    response_obj = event.get("response") or {}
                    result = _normalize_response(response_obj)
                    fallback_calls = done_calls
                    if not fallback_calls and kind == "response.completed":
                        fallback_calls = [
                            {
                                "id": p["call_id"],
                                "type": "function",
                                "function": {
                                    "name": p["name"],
                                    "arguments": p["arguments"] or "{}",
                                },
                            }
                            for p in pending_calls.values()
                            if p["call_id"] and p["name"]
                        ]
                    if not result.get("tool_calls") and fallback_calls:
                        result["tool_calls"] = fallback_calls
                        if result.get("finish_reason") == "stop":
                            result["finish_reason"] = "tool_calls"
                    if result.get("tool_calls") and result.get("finish_reason") == "tool_calls":
                        raw_output = response_obj.get("output") or done_raw_items
                        replay_items = _extract_replay_items(raw_output)
                        if replay_items:
                            result["responses_output_items"] = replay_items
                    if (
                        result.get("finish_reason") == "stop"
                        and saw_refusal_delta
                        and not saw_output_text_delta
                        and not result.get("tool_calls")
                    ):
                        result["finish_reason"] = "content_filter"
                    if emitted_text:
                        result.pop("content", None)
                    if emitted_reasoning:
                        result.pop("reasoning_content", None)
                    completed = True
                    yield result
                    await drain_sse_eof(events)
                    break
                elif kind in {"response.failed", "error"}:
                    resp = event.get("response")
                    raw_usage = resp.get("usage") if isinstance(resp, dict) else None
                    if isinstance(raw_usage, dict):
                        norm_usage = normalize_usage(raw_usage)
                        if norm_usage is not None:
                            yield {"usage": norm_usage}
                    raise _stream_error(event)
        if not completed:
            raise LlmApiError(
                "OpenAI Responses stream ended before completion", error_class="transient"
            )


def _lookup_pending(
    pending_calls: dict[str, dict[str, Any]],
    pending_by_index: dict[int, str],
    event: dict[str, Any],
) -> dict[str, Any] | None:
    item_id = event.get("item_id")
    if item_id is not None and str(item_id) in pending_calls:
        return pending_calls[str(item_id)]
    out_idx = event.get("output_index")
    if isinstance(out_idx, int) and (key := pending_by_index.get(out_idx)):
        return pending_calls.get(key)
    return None


def _pop_pending(
    pending_calls: dict[str, dict[str, Any]],
    pending_by_index: dict[int, str],
    event: dict[str, Any],
    item: dict[str, Any],
) -> dict[str, Any] | None:
    for candidate in (item.get("id"), item.get("call_id")):
        if candidate is not None and str(candidate) in pending_calls:
            return pending_calls.pop(str(candidate))
    out_idx = event.get("output_index")
    if isinstance(out_idx, int) and (key := pending_by_index.pop(out_idx, None)):
        return pending_calls.pop(key, None)
    return None


def _stream_error(event: dict[str, Any]) -> LlmApiError:
    err = event.get("error")
    if not isinstance(err, dict):
        resp = event.get("response")
        err = resp.get("error") if isinstance(resp, dict) else None
    return stream_event_error(
        err,
        provider_label=_PROVIDER_LABEL,
        default_message="OpenAI Responses stream failed",
    )


def _request_body(
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    max_output: int | None,
    *,
    turn_items: dict[str, list[dict[str, Any]]] | None = None,
    thinking: Any = None,
    reasoning_effort: Any = None,
    prompt_cache_key: Any = None,
) -> dict[str, Any]:
    id_normalizer = ToolCallIdNormalizer()
    items: list[dict[str, Any]] = []
    for message in messages:
        role = message["role"]
        content = message.get("content")
        calls = message.get("tool_calls") or []
        if (
            role == "assistant"
            and calls
            and turn_items
            and (native := turn_items.get(calls[0]["id"]))
        ):
            replayed = _sanitize_replay_items(native, id_normalizer)
            if replayed:
                items.extend(replayed)
                continue
        if role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": id_normalizer.normalize(message["tool_call_id"]),
                    "output": content if isinstance(content, str) else json.dumps(content),
                }
            )
            continue
        if content:
            converted = _convert_content(content, role=role)
            if converted:
                items.append({"role": role, "content": converted})
        for call in calls:
            arguments = call["function"].get("arguments") or "{}"
            items.append(
                {
                    "type": "function_call",
                    "call_id": id_normalizer.normalize(call["id"]),
                    "name": call["function"]["name"],
                    "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments),
                }
            )
    body: dict[str, Any] = {"model": model, "input": items, "store": False}
    if isinstance(prompt_cache_key, str) and prompt_cache_key.strip():
        # Session-scoped shard key for OpenAI prompt-cache replica affinity.
        body["prompt_cache_key"] = prompt_cache_key.strip()[:64]
    if tools:
        sanitized_tools = sanitize_responses_tools(tools)
        if sanitized_tools:
            body["tools"] = sanitized_tools
    if isinstance(max_output, int) and max_output > 0:
        body["max_output_tokens"] = max_output
    if thinking == "enabled":
        effort = (
            reasoning_effort.strip().lower()
            if isinstance(reasoning_effort, str) and reasoning_effort.strip()
            else "high"
        )
        body["reasoning"] = {"effort": effort, "summary": "auto"}
        # Required with store=False so OpenAI returns encrypted reasoning tokens
        # that can be replayed across tool-calling iterations.
        body["include"] = ["reasoning.encrypted_content"]
    elif thinking == "disabled":
        body["reasoning"] = {"effort": "none"}
    return body


def _extract_replay_items(output: Any) -> list[dict[str, Any]]:
    """Capture stateless encrypted reasoning + tool items for same-model replay."""
    if not isinstance(output, list):
        return []
    items: list[dict[str, Any]] = []
    has_encrypted_reasoning = False
    for item in output:
        if not isinstance(item, dict) or item.get("status") == "incomplete":
            continue
        kind = item.get("type")
        if kind == "reasoning" and item.get("encrypted_content"):
            has_encrypted_reasoning = True
            kept: dict[str, Any] = {
                "type": "reasoning",
                "summary": item.get("summary") if isinstance(item.get("summary"), list) else [],
                "encrypted_content": item["encrypted_content"],
            }
            if item.get("id"):
                kept["id"] = item["id"]
            items.append(kept)
        elif kind == "message":
            content = [
                part
                for part in (item.get("content") or [])
                if isinstance(part, dict) and part.get("type") == "output_text" and part.get("text")
            ]
            if content:
                items.append({"role": "assistant", "content": content})
        elif kind == "function_call":
            call_id = str(item.get("call_id") or item.get("id") or "")
            name = str(item.get("name") or "")
            if call_id and name:
                fc: dict[str, Any] = {
                    "type": "function_call",
                    "call_id": call_id,
                    "name": name,
                    "arguments": str(item.get("arguments") or "{}"),
                }
                if isinstance(item.get("id"), str) and item["id"].startswith("fc_"):
                    fc["id"] = item["id"]
                items.append(fc)
    return items if has_encrypted_reasoning else []


def _sanitize_replay_items(
    native: list[dict[str, Any]],
    id_normalizer: ToolCallIdNormalizer,
) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for item in native:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "reasoning":
            if item.get("encrypted_content"):
                cleaned.append(dict(item))
        elif kind == "function_call" and item.get("call_id"):
            cleaned.append({**item, "call_id": id_normalizer.normalize(str(item["call_id"]))})
        elif item.get("role") == "assistant" and item.get("content"):
            cleaned.append(dict(item))
    return cleaned


def _convert_content(content: Any, *, role: str = "user") -> Any:
    if not isinstance(content, list):
        return content
    converted = []
    text_kind = "output_text" if role == "assistant" else "input_text"
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text":
            text = str(part.get("text") or "")
            if text:
                converted.append({"type": text_kind, "text": text})
        elif part.get("type") == "image_url" and role != "assistant":
            image = part["image_url"]
            converted.append(
                {
                    "type": "input_image",
                    "image_url": image["url"],
                    "detail": image.get("detail") or "auto",
                }
            )
    return converted


def _normalize_response(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("status") in {"failed", "cancelled"}:
        raise _stream_error({"response": data})
    text_parts = []
    reasoning_parts = []
    calls = []
    saw_output_text = False
    saw_refusal = False
    for item in data.get("output") or []:
        if item.get("type") == "message":
            for part in item.get("content") or []:
                if part.get("type") == "output_text":
                    text = part.get("text") or ""
                    text_parts.append(text)
                    if text:
                        saw_output_text = True
                if part.get("type") == "refusal":
                    text_parts.append(part.get("refusal") or "")
                    saw_refusal = True
        elif item.get("type") == "reasoning":
            for part in item.get("summary") or []:
                if (
                    isinstance(part, dict)
                    and part.get("type") == "summary_text"
                    and part.get("text")
                ):
                    reasoning_parts.append(str(part["text"]))
        elif item.get("type") == "function_call" and item.get("status") != "incomplete":
            call_id = str(item.get("call_id") or item.get("id") or "")
            name = str(item.get("name") or "")
            if call_id and name:
                calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": str(item.get("arguments") or "{}")},
                    }
                )
    finish = (
        "tool_calls"
        if calls
        else ("content_filter" if saw_refusal and not saw_output_text else "stop")
    )
    if data.get("status") == "incomplete":
        reason = (data.get("incomplete_details") or {}).get("reason")
        finish = "length" if reason == "max_output_tokens" else "content_filter"
    result: dict[str, Any] = {
        "content": "".join(text_parts),
        "tool_calls": calls or None,
        "finish_reason": finish,
    }
    if reasoning_parts:
        result["reasoning_content"] = "\n\n".join(reasoning_parts)
    usage = data.get("usage")
    if isinstance(usage, dict):
        result["usage"] = normalize_usage(usage)
    return result
