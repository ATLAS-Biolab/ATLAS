"""按「模型 × 凭证作用域」的熔断器。

键含 ``model_id`` 而非只有 ``provider_id``：生产实测同一时段 ``deepseek-v4-flash``
异常而 ``deepseek-v4-pro`` 正常，上游容量池是按模型分的，按 provider 熔断会误杀
健康的兄弟模型。provider 整体故障无需单独状态机——其名下模型会逐个熔断，降级链
自然跨出该 provider。

键还必须含**凭证作用域**：429 是按 key 计的，某个 BYOK 用户把自己的配额跑满，
绝不能让平台和其他用户的同名模型跟着熔断。平台 key 下的失败仍然共享一份状态，
因为那本来就是同一个上游账号。

决策路径是**同步**的（``ModelRouter.resolve()`` 被编排层多处同步调用），所以本地
状态机不做任何 IO。多实例共享由 ``core/llm/circuit_sync.py`` 的后台 worker 负责：
它把 ``local_open_keys()`` 推到 Redis，并把其他实例熔断的键通过
``set_remote_blocked()`` 灌回来参与 ``allow()`` / ``blocked_keys()`` 判断。
未接同步器时退化为纯进程内行为。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum

from core.config.models import LlmCircuitConfig
from core.monitoring import observe_llm_circuit_open

# 只有这几类错误说明"这个模型现在不好用"；permanent / context_overflow 是请求
# 本身的问题，计入熔断会把健康模型误判为故障。
COUNTED_ERROR_CLASSES: frozenset[str] = frozenset({"transient", "rate_limited", "quota_exhausted"})
# 一次就足以定性的错误：余额/配额耗尽在冷却窗口内不会自己恢复。
IMMEDIATE_OPEN_ERROR_CLASSES: frozenset[str] = frozenset({"quota_exhausted"})


def circuit_key(model_id: str, scope: str) -> str:
    """熔断状态的隔离键：同一模型在不同 key 下互不影响。"""
    return f"{model_id}@{scope}"


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class _KeyState:
    failures: deque[float] = field(default_factory=deque)
    state: CircuitState = CircuitState.CLOSED
    opened_at: float = 0.0
    half_open_at: float = 0.0
    probes_in_flight: int = 0


class ModelCircuitBreaker:
    def __init__(
        self,
        config: LlmCircuitConfig,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config = config
        if clock is not None:
            self._clock = clock
        else:
            import time

            self._clock = time.monotonic
        self._states: dict[str, _KeyState] = {}
        # 其他实例判定为熔断的键（由 CircuitSyncWorker 定期整体替换）。
        self._remote_blocked: frozenset[str] = frozenset()

    def allow(self, key: str) -> bool:
        """该键此刻是否可用；调用它可能推进 OPEN → HALF_OPEN。"""
        if not self._config.enabled:
            return True
        # 先看远端：别的实例还认为它坏着时不要浪费本地探针额度。
        if key in self._remote_blocked:
            return False
        entry = self._states.get(key)
        if entry is None or entry.state is CircuitState.CLOSED:
            return True
        now = self._clock()
        if entry.state is CircuitState.OPEN:
            if now - entry.opened_at < self._config.cooldown_seconds:
                return False
            entry.state = CircuitState.HALF_OPEN
            entry.half_open_at = now
            entry.probes_in_flight = 1
            return True
        # HALF_OPEN：限制并发探针，避免恢复瞬间被排队请求打垮。
        if entry.probes_in_flight < max(1, self._config.half_open_probes):
            entry.probes_in_flight += 1
            return True
        # 探针既没成功也没失败（如请求被取消）时的自愈：超过一个冷却周期就再放一个，
        # 否则计数泄漏会让该模型永远回不来。
        if now - entry.half_open_at >= self._config.cooldown_seconds:
            entry.half_open_at = now
            entry.probes_in_flight = 1
            return True
        return False

    def record_success(self, key: str) -> None:
        self._states.pop(key, None)

    def record_failure(self, key: str, *, error_class: str) -> None:
        if not self._config.enabled or error_class not in COUNTED_ERROR_CLASSES:
            return
        now = self._clock()
        entry = self._states.setdefault(key, _KeyState())
        if entry.state is CircuitState.HALF_OPEN:
            # 探针失败：立刻回到 OPEN 并重新计时，不给它第二次机会。
            self._open(key, entry, now, error_class)
            return
        if error_class in IMMEDIATE_OPEN_ERROR_CLASSES:
            # 配额/余额耗尽不需要攒够 allowed_fails：结论已经确定，多试几次只是
            # 白白让用户多等几轮退避。
            self._open(key, entry, now, error_class)
            return
        entry.failures.append(now)
        self._prune(entry, now)
        if len(entry.failures) >= max(1, self._config.allowed_fails):
            self._open(key, entry, now, error_class)

    def state_of(self, key: str) -> CircuitState:
        entry = self._states.get(key)
        if entry is None:
            return CircuitState.CLOSED
        if (
            entry.state is CircuitState.OPEN
            and self._clock() - entry.opened_at >= self._config.cooldown_seconds
        ):
            return CircuitState.HALF_OPEN
        return entry.state

    def blocked_keys(self) -> frozenset[str]:
        """当前完全不可用的键（本地 OPEN ∪ 已满额 HALF_OPEN ∪ 远端）；供路由从候选池剔除。

        只读：不会像 ``allow`` 那样推进状态机，因此可安全用于 ``preview``。
        """
        if not self._config.enabled:
            return frozenset()
        return (
            frozenset(self.local_open_keys())
            | self._local_saturated_half_open_keys()
            | self._remote_blocked
        )

    def _local_saturated_half_open_keys(self) -> frozenset[str]:
        now = self._clock()
        limit = max(1, self._config.half_open_probes)
        return frozenset(
            key
            for key, entry in self._states.items()
            if entry.state is CircuitState.HALF_OPEN
            and entry.probes_in_flight >= limit
            and now - entry.half_open_at < self._config.cooldown_seconds
        )

    def local_open_keys(self) -> dict[str, float]:
        """本地熔断中的键 → 剩余冷却秒数，供 ``CircuitSyncWorker`` 推给其他实例。

        只含本实例自己学到的故障：远端快照不再转发，否则一个键会在实例间被反复
        续期，永远回不到 CLOSED。
        """
        if not self._config.enabled:
            return {}
        now = self._clock()
        return {
            key: self._config.cooldown_seconds - (now - entry.opened_at)
            for key, entry in self._states.items()
            if entry.state is CircuitState.OPEN
            and now - entry.opened_at < self._config.cooldown_seconds
        }

    def set_remote_blocked(self, keys: frozenset[str]) -> None:
        """整体替换远端快照。整体替换而非增量合并，才能让远端恢复及时生效。"""
        self._remote_blocked = keys

    def _open(self, key: str, entry: _KeyState, now: float, error_class: str) -> None:
        entry.state = CircuitState.OPEN
        entry.opened_at = now
        entry.probes_in_flight = 0
        entry.failures.clear()
        # 指标只带 model 部分：作用域含 user:<id>，进标签会把用户 id 变成无界维度。
        observe_llm_circuit_open(model=key.split("@", 1)[0], error_class=error_class)

    def _prune(self, entry: _KeyState, now: float) -> None:
        window = self._config.window_seconds
        while entry.failures and now - entry.failures[0] > window:
            entry.failures.popleft()
