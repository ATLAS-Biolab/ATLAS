"""LLM 调用错误的归一化与分类 —— 重试/降级决策的唯一真相源。

Provider 客户端（``core/providers/llm_clients/*``）负责把各自的传输层异常
（httpx 超时、连接失败、HTTP 状态码）包装成 ``LlmApiError``；编排层只依赖这里
的分类结果决定是否重试，不再直接识别 httpx 异常类型。
"""

from __future__ import annotations

import email.utils
import json
import math
from datetime import UTC, datetime
from typing import Literal

LlmErrorClass = Literal[
    "transient",
    "rate_limited",
    "quota_exhausted",
    "permanent",
    "context_overflow",
    "unknown",
]

# 上游容量/网络抖动：同模型重试通常即可恢复。529 是 Anthropic 的 overloaded_error，
# 52x 来自 Cloudflare 系网关（DeepSeek/Kimi 等国内厂商前置常见）。
_TRANSIENT_STATUS = frozenset({408, 425, 500, 502, 503, 504, 520, 521, 522, 523, 524})
# 请求本身有问题：重试和换模都不会让它变好，必须直接暴露给用户。
_PERMANENT_STATUS = frozenset({400, 401, 403, 404, 405, 413, 415, 422})

# Provider 对"prompt 超长"没有统一状态码（多为 400），只能按文案识别。
# IterationLoop 的 reactive overflow 收缩逻辑依赖这一类，与重试互斥。
_CONTEXT_OVERFLOW_MARKERS = (
    "context_length_exceeded",
    "maximum context length",
    "context length",
    "context window",
    "exceeds the context window",
    "exceed context limit",
    "exceeds the maximum number of tokens",
    "input token count",
    "prompt is too long",
    "too many tokens",
    "reduce the length",
    "input is too long",
    "string too long",
)

# 402 Payment Required：DeepSeek/Moonshot 的余额耗尽走这个码。
_QUOTA_STATUS = frozenset({402})
# 429 有两种完全不同的成因，必须分开：
#   - 限速（RPM/TPM/并发）→ rate_limited，退避重试有用
#   - 配额/余额耗尽 → quota_exhausted，重试无用，只能换 key 或换 provider
# 只能按文案区分，各家 code 命名不统一。匹配串刻意避开 "rate_limit"。
_QUOTA_MARKERS = (
    "insufficient_quota",
    "insufficient_user_quota",
    "insufficient balance",
    "insufficient_balance",
    "exceeded_current_quota",
    "quota_exceeded",
    "exceeded your current quota",
    "out of credit",
    "no available credit",
    "billing_hard_limit_reached",
    "usage_limit_reached",
    "arrearage",
    "余额不足",
    "配额不足",
    "欠费",
    "积分不足",
    "套餐额度已用完",
)


class NoModelAvailableError(Exception):
    """没有任何可用模型可以承接本次调用。

    绝不静默降级到 ``ScriptedLlmClient``——那会给用户一段看似正常的编造内容。
    ``attempted`` 记录试过哪些模型及各自失败原因，让用户一眼分清是上游全挂还是
    配置问题。
    """

    def __init__(
        self,
        message: str,
        *,
        attempted: tuple[tuple[str, str], ...] = (),
        code: str = "no_model_available",
    ) -> None:
        super().__init__(message)
        self.attempted = attempted
        self.code = code


class ModelInputModalityUnsupportedError(Exception):
    """本轮带图，但主模型明确不支持图片输入且降级不可用。

    不能删掉附件继续：那会让模型基于"用户什么都没发"作答，而用户以为它看过图。
    """

    code = "model_input_modality_unsupported"

    def __init__(self, message: str, *, model_id: str, image_count: int) -> None:
        super().__init__(message)
        self.model_id = model_id
        self.image_count = image_count


class VisionModelUnavailableError(Exception):
    """没有可用的辅助视觉模型。原始消息与附件必须保留。"""

    code = "vision_model_unavailable"

    def __init__(self, message: str, *, attempted: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.attempted = attempted


class VisionAnalysisFailedError(Exception):
    """有候选模型但调用全部失败。

    与 ``VisionModelUnavailableError`` 分开是为了让用户能分清"没配视觉模型"和
    "配了但上游此刻不通"——两者的处置动作完全不同。超时用 ``timed_out`` 区分而
    非再开一个类：调用方对两者的处理一致，只有错误码与文案不同。
    """

    code = "vision_analysis_failed"
    timeout_code = "vision_analysis_timeout"

    def __init__(
        self,
        message: str,
        *,
        model_id: str = "",
        attempted: tuple[str, ...] = (),
        timed_out: bool = False,
    ) -> None:
        super().__init__(message)
        self.model_id = model_id
        self.attempted = attempted
        self.timed_out = timed_out

    @property
    def error_code(self) -> str:
        return self.timeout_code if self.timed_out else self.code


class LlmApiError(Exception):
    """LLM HTTP/传输层失败，尽可能携带 provider 原始响应体。

    ``error_class`` 由客户端在 raise 时显式给出（例如超时 → ``transient``）；
    未给出时按 ``status_code`` 与响应文案推导。
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        body: str = "",
        retry_after: float | None = None,
        error_class: LlmErrorClass | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body
        self.retry_after = retry_after
        self._error_class = error_class
        self.retryable = retryable

    @property
    def error_class(self) -> LlmErrorClass:
        if self._error_class is not None:
            return self._error_class
        return classify_status(self.status_code, text=f"{self} {self.body}")


def classify(exc: BaseException) -> LlmErrorClass:
    """归一化任意异常为重试决策所需的错误类别。

    非 ``LlmApiError`` 的异常一律回落到 ``unknown``（不重试），因为我们无法判断
    请求是否已经在服务端产生副作用。
    """
    if isinstance(exc, LlmApiError):
        return exc.error_class
    if _has_context_overflow_marker(f"{exc} {getattr(exc, 'body', '')}"):
        return "context_overflow"
    return "unknown"


def classify_status(status_code: int | None, *, text: str = "") -> LlmErrorClass:
    if _has_context_overflow_marker(text):
        return "context_overflow"
    if _has_quota_marker(text):
        return "quota_exhausted"
    if status_code is None:
        return "unknown"
    if status_code in _QUOTA_STATUS:
        return "quota_exhausted"
    if status_code == 429:
        return "rate_limited"
    if status_code in _TRANSIENT_STATUS:
        return "transient"
    if status_code in _PERMANENT_STATUS:
        return "permanent"
    if 500 <= status_code < 600:
        return "transient"
    if 400 <= status_code < 500:
        return "permanent"
    return "unknown"


def is_context_overflow(exc: BaseException) -> bool:
    """prompt 超长：由 IterationLoop 的窗口收缩逻辑处理，不走重试。"""
    return classify(exc) == "context_overflow"


# Provider 对"不支持图片"没有统一错误码（多为 400），只能按文案识别。
# 目录把模型标成"未知"时会把图直接送上去；这条是编排层的第二道闸，避免用户
# 只看到一句"模型接口报错"，而辅助视觉其实能兜住。
_IMAGE_UNSUPPORTED_MARKERS = (
    "does not support image",
    "does not support images",
    "image input is not supported",
    "images are not supported",
    "vision is not supported",
    "multimodal is not supported",
    "不支持图片",
    "不支持图像",
    "不支持多模态",
)


def is_image_unsupported(exc: BaseException) -> bool:
    """上游拒绝了本轮图片：编排层应改走辅助视觉，而不是把 400 原样甩给用户。"""
    if isinstance(exc, ModelInputModalityUnsupportedError):
        return True
    text = f"{exc} {getattr(exc, 'body', '')}".lower()
    return any(marker in text for marker in _IMAGE_UNSUPPORTED_MARKERS)


# 上游或中间网关对单次请求的图片数量/总载荷体积超限没有统一错误码（413 或 400）。
# 平时严格 append-only 保 KV Cache；真撞到上游硬墙时编排层触发一次剥图压缩自救，
# 避免旧图留在历史里导致后续轮次和 /compact 连续 413 锁死会话。
_IMAGE_BUDGET_MARKERS = (
    "too many images",
    "too much media",
    "exceeded maximum number of images",
    "maximum number of images",
    "media_budget_exceeded",
    "image limit exceeded",
    "request_too_large",
    "request too large",
    "payload too large",
    "entity too large",
    "图片数量超限",
    "图片过多",
    "请求体过大",
)


def is_image_budget_exceeded(exc: BaseException) -> bool:
    """上游因图片张数或请求体体积拒收（413 / too many images），可经剥图压缩自救。"""
    if is_context_overflow(exc) or is_image_unsupported(exc):
        return False
    if getattr(exc, "status_code", None) == 413:
        return True
    text = f"{exc} {getattr(exc, 'body', '')}".lower()
    return any(marker in text for marker in _IMAGE_BUDGET_MARKERS)


def retry_after_seconds(exc: BaseException) -> float | None:
    """服务端明确要求的等待时长（``Retry-After``），没有则 None。"""
    if isinstance(exc, LlmApiError):
        return exc.retry_after
    return None


def parse_retry_after(raw: str | None) -> float | None:
    """解析 ``Retry-After``：既支持秒数，也支持 HTTP-date 形式。"""
    if not raw:
        return None
    value = raw.strip()
    try:
        seconds = float(value)
    except ValueError:
        pass
    else:
        return max(0.0, seconds) if math.isfinite(seconds) else None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0.0, (parsed - datetime.now(UTC)).total_seconds())


def extract_error_detail(body: str) -> str:
    """从 provider 错误响应体里取出可读文案，取不到就原样返回。"""
    try:
        parsed = json.loads(body)
    except (TypeError, ValueError):
        return body
    if isinstance(parsed, dict):
        if "error" in parsed:
            detail = parsed["error"]
            if isinstance(detail, dict):
                return str(detail.get("message") or json.dumps(detail, ensure_ascii=False))
            return str(detail)
        base_resp = parsed.get("base_resp")
        if isinstance(base_resp, dict) and base_resp.get("status_msg"):
            return str(base_resp["status_msg"])
        if parsed.get("message"):
            return str(parsed["message"])
        return json.dumps(parsed, ensure_ascii=False)
    return str(parsed)


def _has_context_overflow_marker(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _CONTEXT_OVERFLOW_MARKERS)


def _has_quota_marker(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _QUOTA_MARKERS)
