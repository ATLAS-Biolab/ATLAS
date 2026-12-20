"""Native Google Gemini API client (Google AI Studio & Vertex AI).

Speaks Google's native ``:generateContent`` / ``:streamGenerateContent?alt=sse``
protocol directly — eliminating Google OpenAI-compat shim quirks (missing/colliding
tool call indices, ``<thought>`` tag splits, ``extra_body`` conflicts).

Auth & dialect differences handled cleanly at the boundary:
- Google AI Studio (``vertex=False``): ``x-goog-api-key`` header, ``v1beta/models``,
  preserves ``functionCall.id`` / ``functionResponse.id``.
- Vertex AI Gemini (``vertex=True``): ``Authorization: Bearer`` header,
  ``publishers/google/models``, omits ``id`` on ``functionCall`` / ``functionResponse``
  (Vertex v1 rejects unknown field ``id`` and pairs parallel tool responses by
  name + positional order).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

from core.llm.credentials import ProviderCredentials
from core.llm.errors import LlmApiError
from core.messages.protocol.images import to_gemini_parts
from core.messages.protocol.tool_args import parse_function_arguments
from core.providers.llm_clients.google_compat import SKIP_THOUGHT_SIGNATURE
from core.providers.llm_clients.http_errors import stream_event_error
from core.providers.llm_clients.http_transport import LlmHttpTransport
from core.providers.llm_clients.tool_ids import ToolCallIdNormalizer
from core.providers.llm_clients.tool_schema import sanitize_parameters_schema
from core.usage.normalization import merge_usage_dicts, opt_nonneg_int

_PROVIDER_LABEL = "Google Gemini"
_AI_STUDIO_LEGACY_SUFFIX = "/v1beta/openai"
_AI_STUDIO_NATIVE_SUFFIX = "/v1beta/models"
_VERTEX_LEGACY_SUFFIX = "/endpoints/openapi"
_VERTEX_NATIVE_SUFFIX = "/publishers/google/models"

_SAFETY_FINISH_REASONS = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY"}
)


class GoogleClient:
    def __init__(
        self,
        *,
        credentials: ProviderCredentials,
        default_base_url: str,
        vertex: bool = False,
        egress_proxy: str = "",
    ) -> None:
        self._credentials = credentials
        raw_base = (credentials.base_url or default_base_url).rstrip("/")
        self._base_url = _normalize_native_base_url(raw_base, vertex=vertex)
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

    def _request(self, model: str, *, stream: bool) -> tuple[str, dict[str, str]]:
        clean_model = model.removeprefix("google/").removeprefix("models/")
        method = "streamGenerateContent?alt=sse" if stream else "generateContent"
        url = f"{self._base_url}/{quote(clean_model, safe='')}:{method}"
        if self._vertex:
            headers = {
                "Authorization": f"Bearer {self._credentials.api_key}",
                "Content-Type": "application/json",
            }
        else:
            headers = {
                "x-goog-api-key": self._credentials.api_key,
                "Content-Type": "application/json",
            }
        return url, headers

    async def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        body = _request_body(
            messages,
            tools,
            max_output=kwargs.get("max_output_tokens"),
            thinking=kwargs.get("thinking"),
            reasoning_effort=kwargs.get("reasoning_effort"),
            include_call_ids=not self._vertex,
        )
        url, headers = self._request(model, stream=True)
        tool_calls: list[dict[str, Any]] = []
        last_finish: str | None = None
        last_usage: dict[str, int] | None = None
        pending_thought_sig: str | None = None
        async with self._transport.stream_sse_json(url, json_body=body, headers=headers) as chunks:
            async for chunk in chunks:
                if chunk.get("error"):
                    raise stream_event_error(
                        chunk["error"],
                        provider_label=_PROVIDER_LABEL,
                        default_message="Google Gemini stream failed",
                    )
                usage = _normalize_usage(chunk.get("usageMetadata"))
                if usage is not None:
                    last_usage = merge_usage_dicts(last_usage, usage)
                candidates = chunk.get("candidates")
                if not isinstance(candidates, list) or not candidates:
                    if usage is not None:
                        yield {"usage": usage}
                    continue
                candidate = candidates[0] if isinstance(candidates[0], dict) else {}
                content = candidate.get("content")
                parts = content.get("parts") if isinstance(content, dict) else None
                reasoning_chunks: list[str] = []
                text_chunks: list[str] = []
                new_tool_names: list[str] = []
                if isinstance(parts, list):
                    for part in parts:
                        if not isinstance(part, dict):
                            continue
                        sig = _part_thought_signature(part)
                        if part.get("thought") is True:
                            if part.get("text"):
                                reasoning_chunks.append(str(part["text"]))
                            if sig:
                                pending_thought_sig = sig
                            continue
                        fc = part.get("functionCall")
                        if isinstance(fc, dict):
                            effective_sig = sig or pending_thought_sig
                            pending_thought_sig = None
                            tool_calls.append(
                                _wire_tool_call(
                                    fc,
                                    index=len(tool_calls),
                                    thought_signature=effective_sig,
                                )
                            )
                            fn_name = str(fc.get("name") or "").strip()
                            if fn_name:
                                new_tool_names.append(fn_name)
                            continue
                        if part.get("text"):
                            text_chunks.append(str(part["text"]))
                        elif sig:
                            pending_thought_sig = sig
                raw_finish = candidate.get("finishReason")
                if raw_finish and str(raw_finish).upper() != "FINISH_REASON_UNSPECIFIED":
                    last_finish = _map_finish_reason(str(raw_finish), has_calls=bool(tool_calls))
                payload: dict[str, Any] = {}
                if reasoning_chunks:
                    payload["delta_reasoning"] = "".join(reasoning_chunks)
                if text_chunks:
                    payload["delta_content"] = "".join(text_chunks)
                if new_tool_names:
                    payload["delta_tool_names"] = new_tool_names
                if usage is not None:
                    payload["usage"] = usage
                if payload:
                    yield payload

        if last_finish is None:
            raise LlmApiError(
                "Google Gemini stream ended before completion",
                error_class="transient",
            )
        final_finish = "tool_calls" if tool_calls else last_finish
        final_payload: dict[str, Any] = {"delta_content": "", "finish_reason": final_finish}
        if tool_calls:
            final_payload["tool_calls"] = tool_calls
        if last_usage is not None:
            final_payload["usage"] = last_usage
        yield final_payload

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        body = _request_body(
            messages,
            tools,
            max_output=kwargs.get("max_output_tokens"),
            thinking=kwargs.get("thinking"),
            reasoning_effort=kwargs.get("reasoning_effort"),
            include_call_ids=not self._vertex,
        )
        url, headers = self._request(model, stream=False)
        data = await self._transport.post_json(url, json_body=body, headers=headers)
        if isinstance(data, dict) and data.get("error"):
            raise stream_event_error(
                data["error"],
                provider_label=_PROVIDER_LABEL,
                default_message="Google Gemini request failed",
            )
        candidates = data.get("candidates") if isinstance(data, dict) else None
        candidate = candidates[0] if isinstance(candidates, list) and candidates else {}
        content = candidate.get("content") if isinstance(candidate, dict) else None
        parts = content.get("parts") if isinstance(content, dict) else []
        reasoning_parts: list[str] = []
        text_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        pending_thought_sig: str | None = None
        for part in parts if isinstance(parts, list) else []:
            if not isinstance(part, dict):
                continue
            sig = _part_thought_signature(part)
            if part.get("thought") is True:
                if part.get("text"):
                    reasoning_parts.append(str(part["text"]))
                if sig:
                    pending_thought_sig = sig
                continue
            fc = part.get("functionCall")
            if isinstance(fc, dict):
                effective_sig = sig or pending_thought_sig
                pending_thought_sig = None
                tool_calls.append(
                    _wire_tool_call(fc, index=len(tool_calls), thought_signature=effective_sig)
                )
                continue
            if part.get("text"):
                text_parts.append(str(part["text"]))
            elif sig:
                pending_thought_sig = sig
        result: dict[str, Any] = {
            "content": "".join(text_parts),
            "tool_calls": tool_calls or None,
            "finish_reason": _map_finish_reason(
                str(candidate.get("finishReason") or ""), has_calls=bool(tool_calls)
            ),
        }
        if reasoning_parts:
            result["reasoning_content"] = "".join(reasoning_parts)
        usage = _normalize_usage(data.get("usageMetadata") if isinstance(data, dict) else None)
        if usage is not None:
            result["usage"] = usage
        return result


def _normalize_native_base_url(base_url: str, *, vertex: bool) -> str:
    """Translate legacy OpenAI-compat Google URLs saved in BYOK DB rows to native endpoints."""
    clean = base_url.rstrip("/")
    if vertex and clean.endswith(_VERTEX_LEGACY_SUFFIX):
        return clean.removesuffix(_VERTEX_LEGACY_SUFFIX) + _VERTEX_NATIVE_SUFFIX
    if not vertex and clean.endswith(_AI_STUDIO_LEGACY_SUFFIX):
        return clean.removesuffix(_AI_STUDIO_LEGACY_SUFFIX) + _AI_STUDIO_NATIVE_SUFFIX
    return clean


def _request_body(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    *,
    max_output: int | None,
    thinking: Any = None,
    reasoning_effort: Any = None,
    include_call_ids: bool = True,
) -> dict[str, Any]:
    id_normalizer = ToolCallIdNormalizer(max_length=64)
    system_parts: list[str] = []
    contents: list[dict[str, Any]] = []
    call_name_by_id: dict[str, str] = {}

    for message in messages:
        role = message.get("role")
        content = message.get("content")
        calls = message.get("tool_calls") or []
        if role in {"system", "developer"}:
            sys_text = str(content or "")
            if sys_text.strip():
                if contents:
                    _append_content(contents, "user", [{"text": sys_text}])
                else:
                    system_parts.append(sys_text)
            continue
        if role == "tool":
            raw_call_id = str(message.get("tool_call_id") or "")
            norm_id = id_normalizer.normalize(raw_call_id) if raw_call_id else ""
            tool_name = (
                str(message.get("name") or "")
                or call_name_by_id.get(norm_id)
                or call_name_by_id.get(raw_call_id)
                or "tool"
            )
            fn_resp: dict[str, Any] = {
                "name": tool_name,
                "response": {
                    "output": content if isinstance(content, str) else json.dumps(content)
                },
            }
            if include_call_ids and norm_id:
                fn_resp["id"] = norm_id
            _append_content(contents, "user", [{"functionResponse": fn_resp}])
            continue

        gemini_role = "model" if role == "assistant" else "user"
        parts = to_gemini_parts(content) if content else []
        if role == "assistant" and calls:
            has_any_sig = any(_extract_call_signature(call) for call in calls)
            for idx, call in enumerate(calls):
                fn = call.get("function") or {}
                fn_name = str(fn.get("name") or "")
                raw_id = str(call.get("id") or "")
                norm_id = id_normalizer.normalize(raw_id) if raw_id else ""
                if norm_id:
                    call_name_by_id[norm_id] = fn_name
                if raw_id:
                    call_name_by_id[raw_id] = fn_name
                args = _safe_args_dict(fn.get("arguments"))
                fc_obj: dict[str, Any] = {"name": fn_name, "args": args}
                if include_call_ids and norm_id:
                    fc_obj["id"] = norm_id
                part: dict[str, Any] = {"functionCall": fc_obj}
                sig = _extract_call_signature(call)
                if sig:
                    part["thoughtSignature"] = sig
                elif idx == 0 and not has_any_sig:
                    part["thoughtSignature"] = SKIP_THOUGHT_SIGNATURE
                parts.append(part)
        if parts:
            _append_content(contents, gemini_role, parts)

    body: dict[str, Any] = {"contents": contents}
    if system_parts:
        body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
    if tools:
        declarations = _function_declarations(tools)
        if declarations:
            body["tools"] = [{"functionDeclarations": declarations}]
    gen_config = _generation_config(
        max_output=max_output,
        thinking=thinking,
        reasoning_effort=reasoning_effort,
    )
    if gen_config:
        body["generationConfig"] = gen_config
    return body


def _append_content(contents: list[dict[str, Any]], role: str, parts: list[dict[str, Any]]) -> None:
    if contents and contents[-1]["role"] == role:
        contents[-1]["parts"].extend(parts)
    else:
        contents.append({"role": role, "parts": list(parts)})


def _function_declarations(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    declarations: list[dict[str, Any]] = []
    for entry in tools:
        if not isinstance(entry, dict) or entry.get("type") != "function":
            continue
        fn = entry.get("function")
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        declarations.append(
            {
                "name": str(fn["name"]),
                "description": str(fn.get("description") or ""),
                # Native AI Studio v1beta & Vertex AI v1 both support standard JSON Schema via
                # `parametersJsonSchema`, which handles zero-arg tools (`properties: {}`) and
                # nested free-form object fields (`hpc_submit.input`, `tool_call.arguments`) cleanly.
                "parametersJsonSchema": sanitize_parameters_schema(
                    fn.get("parameters"), gemini=False
                ),
            }
        )
    return declarations


def _generation_config(
    *,
    max_output: int | None,
    thinking: Any,
    reasoning_effort: Any,
) -> dict[str, Any]:
    config: dict[str, Any] = {}
    if isinstance(max_output, int) and max_output > 0:
        config["maxOutputTokens"] = max_output
    if thinking in {"enabled", "disabled"}:
        clean_effort = (
            reasoning_effort.strip().upper()
            if isinstance(reasoning_effort, str) and reasoning_effort.strip()
            else None
        )
        level = (clean_effort or "HIGH") if thinking == "enabled" else "LOW"
        config["thinkingConfig"] = {
            "thinkingLevel": level,
            "includeThoughts": thinking == "enabled",
        }
    return config


def _safe_args_dict(raw_args: Any) -> dict[str, Any]:
    parsed, incomplete, raw = parse_function_arguments(raw_args if raw_args is not None else {})
    if not incomplete:
        return parsed
    return {"_raw_invalid_arguments": raw if raw is not None else str(raw_args or "")}


def _extract_call_signature(call: dict[str, Any]) -> str | None:
    extra = call.get("extra_content")
    google = extra.get("google") if isinstance(extra, dict) else None
    sig = google.get("thought_signature") if isinstance(google, dict) else None
    return sig if isinstance(sig, str) and sig else None


def _part_thought_signature(part: dict[str, Any]) -> str | None:
    sig = part.get("thoughtSignature") or part.get("thought_signature")
    return sig if isinstance(sig, str) and sig else None


def _wire_tool_call(
    fc: dict[str, Any],
    *,
    index: int,
    thought_signature: str | None,
) -> dict[str, Any]:
    call_id = str(fc.get("id") or f"call_gemini_{index}")
    args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
    call: dict[str, Any] = {
        "id": call_id,
        "type": "function",
        "function": {
            "name": str(fc.get("name") or ""),
            "arguments": json.dumps(args, ensure_ascii=False),
        },
    }
    if thought_signature:
        call["extra_content"] = {"google": {"thought_signature": thought_signature}}
    return call


def _map_finish_reason(reason: str, *, has_calls: bool) -> str:
    if has_calls:
        return "tool_calls"
    upper = reason.upper()
    if upper == "MAX_TOKENS":
        return "length"
    if upper in _SAFETY_FINISH_REASONS:
        return "content_filter"
    return "stop"


def _normalize_usage(usage: Any) -> dict[str, int] | None:
    if not isinstance(usage, dict):
        return None
    prompt = opt_nonneg_int(usage, "promptTokenCount", allow_numeric_str=True)
    candidates = opt_nonneg_int(usage, "candidatesTokenCount", allow_numeric_str=True)
    thoughts = opt_nonneg_int(usage, "thoughtsTokenCount", allow_numeric_str=True)
    raw_total = opt_nonneg_int(usage, "totalTokenCount", allow_numeric_str=True)
    cached = opt_nonneg_int(usage, "cachedContentTokenCount", allow_numeric_str=True)
    completion = (
        (candidates or 0) + (thoughts or 0)
        if (candidates is not None or thoughts is not None)
        else None
    )
    if (
        (prompt or 0) == 0
        and (completion or 0) == 0
        and (raw_total or 0) == 0
        and (cached or 0) == 0
    ):
        return None
    result: dict[str, int] = {}
    if prompt is not None:
        result["prompt_tokens"] = prompt
    if completion is not None:
        result["completion_tokens"] = completion
    if raw_total is not None:
        result["total_tokens"] = raw_total
    if cached is not None:
        result["cached_tokens"] = cached
    if thoughts is not None and thoughts > 0:
        result["reasoning_tokens"] = thoughts
    return result
