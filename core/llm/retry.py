"""同模型重试策略：指数退避 + 全抖动，服从 ``Retry-After``。

只覆盖"首个 token 之前"的失败。一旦已经有可见输出，透明重试会让前端出现重复
文本并重复消耗上游 Token，业界一致做法是此时放弃自动重试、把错误暴露给上层（后续里程碑
再补 mid-stream 可恢复续写）。
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass

from core.config.models import LlmRetryConfig
from core.llm.errors import LlmApiError, LlmErrorClass, classify, retry_after_seconds

_RETRYABLE: frozenset[str] = frozenset({"transient", "rate_limited"})

Jitter = Callable[[float, float], float]


@dataclass(frozen=True)
class RetryDecision:
    """是否重试及等待多久；``reason`` 直接进日志，用于事后归因。"""

    retry: bool
    delay_seconds: float
    reason: str
    error_class: LlmErrorClass


class RetryPolicy:
    def __init__(self, config: LlmRetryConfig, *, jitter: Jitter | None = None) -> None:
        self._config = config
        self._jitter = jitter or random.uniform

    def max_attempts(self, error_class: LlmErrorClass) -> int:
        if self._config.max_attempts <= 1:
            return 1
        if error_class == "rate_limited":
            return max(1, self._config.rate_limit_max_attempts)
        return self._config.max_attempts

    def decide(
        self,
        *,
        attempt: int,
        exc: BaseException,
        elapsed_ms: float,
        has_output: bool,
    ) -> RetryDecision:
        """``attempt`` 是刚失败的这次尝试的 0-based 序号。"""
        error_class = classify(exc)
        if has_output:
            return RetryDecision(False, 0.0, "output_already_emitted", error_class)
        if error_class not in _RETRYABLE:
            return RetryDecision(False, 0.0, f"not_retryable:{error_class}", error_class)
        if isinstance(exc, LlmApiError) and exc.retryable is False:
            return RetryDecision(False, 0.0, "not_retryable:server_header", error_class)
        if attempt + 1 >= self.max_attempts(error_class):
            return RetryDecision(False, 0.0, "attempts_exhausted", error_class)

        is_rate_limit = error_class == "rate_limited"
        budget_ms = (
            self._config.rate_limit_total_budget_ms
            if is_rate_limit
            else self._config.total_budget_ms
        )
        server_delay = retry_after_seconds(exc) if self._config.respect_retry_after else None
        if server_delay is not None:
            # 服务端给的下界不能被压缩；超出我们的容忍上限就直接放弃，而不是提前重试。
            if server_delay * 1000 > self._config.max_retry_after_ms:
                return RetryDecision(False, 0.0, "retry_after_too_long", error_class)
            # 正向小抖动避免共享 key 下的并发请求在 Retry-After 到点时同一毫秒惊群。
            spread = min(1.0, server_delay * 0.2) if server_delay > 0 else 0.0
            extra = max(0.0, self._jitter(0.0, spread)) if spread > 0 else 0.0
            delay, reason = max(0.0, server_delay) + extra, "retry_after"
        else:
            delay, reason = self._backoff_seconds(attempt, is_rate_limit=is_rate_limit), "backoff"

        if elapsed_ms + delay * 1000 > budget_ms:
            return RetryDecision(False, 0.0, "budget_exhausted", error_class)
        return RetryDecision(True, delay, reason, error_class)

    def _backoff_seconds(self, attempt: int, *, is_rate_limit: bool) -> float:
        """``transient`` 用全抖动；``rate_limited`` 用等抖动 ``[w/2, w]`` 保留下界。"""
        base_ms = (
            self._config.rate_limit_base_delay_ms if is_rate_limit else self._config.base_delay_ms
        )
        cap_ms = (
            self._config.rate_limit_max_delay_ms if is_rate_limit else self._config.max_delay_ms
        )
        window = min(cap_ms / 1000.0, (base_ms / 1000.0) * (2**attempt))
        low = window / 2.0 if is_rate_limit else 0.0
        return max(0.0, self._jitter(low, window))
