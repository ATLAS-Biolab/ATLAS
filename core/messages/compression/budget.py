"""Context token budget model (整包占用对比 A × ratio)。

窗口 `a_in` 是**输入压力预算**：模型尚未写出的输出不占用它。
`total_*_budget` 是权威口径——固定提示 + 历史与 `a_in × ratio` 直接比较，
公式里不出现固定开销。`trigger_tokens` / `target_tokens` 是给「只统计 history」的
调用点用的投影，两者等价：

    history > trigger_tokens  ⟺  fixed_prompt_tokens + history > a_in × trigger_ratio
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContextBudget:
    a_in: int
    b_system_prompt: int
    b_auxiliary_prompt: int = 0
    trigger_ratio: float = 0.85
    target_ratio: float = 0.70

    @property
    def fixed_prompt_tokens(self) -> int:
        return max(0, self.b_system_prompt) + max(0, self.b_auxiliary_prompt)

    @property
    def total_trigger_budget(self) -> int:
        """开始压缩的整包水位。"""
        return int(self.a_in * self.trigger_ratio)

    @property
    def total_target_budget(self) -> int:
        """压缩必须落到的整包水位（留出回弹空间，避免下一轮立即再触发）。"""
        return int(self.a_in * self.target_ratio)

    @property
    def total_input_budget(self) -> int:
        """整包天花板：再超就没有可用输入预算了。"""
        return self.a_in

    @property
    def trigger_tokens(self) -> int:
        return max(0, self.total_trigger_budget - self.fixed_prompt_tokens)

    @property
    def target_tokens(self) -> int:
        return max(0, self.total_target_budget - self.fixed_prompt_tokens)

    @property
    def c_available(self) -> int:
        return max(0, self.total_input_budget - self.fixed_prompt_tokens)
