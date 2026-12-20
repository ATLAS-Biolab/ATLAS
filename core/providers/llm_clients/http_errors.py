"""把 httpx 传输层失败归一化成 ``LlmApiError``，供各 OpenAI/Anthropic 客户端共用。

httpx 的异常类型只在这一层出现；编排层一律通过 ``core.llm.errors.classify``
判断错误类别，不感知具体 HTTP 库。
"""

from __future__ import annotations

import json
import math
from typing import Any

import httpx

from core.llm.errors import LlmApiError, extract_error_detail, parse_retry_after

_STREAM_RATE_LIMIT_CODES = frozenset(
    {"rate_limit_exceeded", "rate_limit_error", "too_many_requests"}
)
_STREAM_TRANSIENT_CODES = frozenset(
    {
        "server_error",
        "overloaded",
        "overloaded_error",
        "api_error",
        "timeout",
        "internal_error",
        "service_unavailable",
        "unavailable",
    }
)
_STREAM_QUOTA_CODES = frozenset({"insufficient_quota", "quota_exceeded"})
# MiniMax OpenAI-compat 响应体中的 base_resp.status_code 映射：部分错误以 HTTP 200 返回，
# 必须转为对应 HTTP 状态码才能触发 L1 重试 / L2 熔断 / L3 降级及 BYOK 401 提示。
_BASE_RESP_AUTH_CODES = frozenset({1004, 2049})
_BASE_RESP_QUOTA_CODES = frozenset({1008, 2053, 2067})
_BASE_RESP_RATE_LIMIT_CODES = frozenset({1002, 1041, 1045, 2045, 2046, 2047, 2056, 2062})
_BASE_RESP_TRANSIENT_CODES = frozenset({1000, 1001, 1024, 1033, 2064, 2066})


def raise_for_status(response: httpx.Response, *, provider_label: str) -> None:
    if response.is_success:
        return
    raise error_from_response(response, response.text, provider_label=provider_label)


async def raise_for_status_stream(response: httpx.Response, *, provider_label: str) -> None:
    if response.is_success:
        return
    body_bytes = await response.aread()
    body = body_bytes.decode("utf-8", errors="replace")
    raise error_from_response(response, body, provider_label=provider_label)


def _retry_after_from_headers(headers: httpx.Headers) -> float | None:
    """解析 ``retry-after`` 与 ``retry-after-ms``；并存时取较大值，避免 ``0`` 覆盖更长等待。"""
    candidates: list[float] = []
    seconds = parse_retry_after(headers.get("retry-after"))
    if seconds is not None:
        candidates.append(seconds)
    raw_ms = headers.get("retry-after-ms")
    if raw_ms:
        try:
            ms = float(raw_ms.strip())
        except ValueError:
            ms = math.nan
        if math.isfinite(ms):
            candidates.append(max(0.0, ms / 1000.0))
    return max(candidates) if candidates else None


def error_from_response(
    response: httpx.Response,
    body: str,
    *,
    provider_label: str,
) -> LlmApiError:
    should_retry = response.headers.get("x-should-retry")
    retryable = False if should_retry and should_retry.strip().lower() == "false" else None
    return LlmApiError(
        f"{provider_label} API error {response.status_code}: {extract_error_detail(body)}",
        status_code=response.status_code,
        body=body,
        retry_after=_retry_after_from_headers(response.headers),
        retryable=retryable,
    )


def transport_error(exc: httpx.TransportError, *, provider_label: str) -> LlmApiError:
    """超时/连接失败/读写中断：无状态码，显式标记为 transient 以便退避重试。"""
    return LlmApiError(
        f"{provider_label} transport error: {type(exc).__name__}: {exc}",
        error_class="transient",
    )


def stream_event_error(
    err: Any,
    *,
    provider_label: str,
    default_message: str,
) -> LlmApiError:
    """Normalize an in-stream SSE error event using core.llm.errors classification."""
    if isinstance(err, dict):
        raw_body = json.dumps(err, ensure_ascii=False)
        message = str(err.get("message") or "").strip() or default_message
        raw_code = err.get("code")
        raw_status = err.get("status")
        status_code: int | None = None
        for candidate in (raw_status, raw_code):
            if isinstance(candidate, int) and 100 <= candidate < 600:
                status_code = candidate
                break
        if status_code is None:
            code = str(raw_code or err.get("type") or "").strip().lower()
            if code in _STREAM_RATE_LIMIT_CODES:
                status_code = 429
            elif code in _STREAM_TRANSIENT_CODES:
                status_code = 503
            elif code in _STREAM_QUOTA_CODES:
                status_code = 402
            else:
                status_code = 400
    else:
        raw_body = str(err or "")
        message = raw_body.strip() or default_message
        status_code = 400
    return LlmApiError(
        f"{provider_label} stream error: {message}",
        status_code=status_code,
        body=raw_body,
    )


def base_resp_error(
    payload: dict[str, Any],
    *,
    provider_label: str,
) -> LlmApiError | None:
    """Detect MiniMax-style non-zero ``base_resp.status_code`` inside an HTTP 200 body/chunk."""
    base_resp = payload.get("base_resp")
    if not isinstance(base_resp, dict):
        return None
    raw_code = base_resp.get("status_code")
    if isinstance(raw_code, bool) or not isinstance(raw_code, int) or raw_code == 0:
        return None
    message = str(base_resp.get("status_msg") or "").strip() or f"status_code {raw_code}"
    if raw_code in _BASE_RESP_AUTH_CODES:
        status_code = 401
    elif raw_code in _BASE_RESP_QUOTA_CODES:
        status_code = 402
    elif raw_code in _BASE_RESP_RATE_LIMIT_CODES:
        status_code = 429
    elif raw_code in _BASE_RESP_TRANSIENT_CODES:
        status_code = 503
    else:
        status_code = 400
    return LlmApiError(
        f"{provider_label} API error {raw_code}: {message}",
        status_code=status_code,
        body=json.dumps(base_resp, ensure_ascii=False),
    )
