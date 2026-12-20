from typing import Any

from core.messages.ownership import ExecutionOwnership, ExecutionOwnershipLostError
from core.runtime.active import ActiveQuery, ActiveQueryRegistry, SessionBusyError
from core.runtime.activity_seen import publish_activity_seen
from core.runtime.actor import AccessGuard, ActorContext
from core.runtime.bus import (
    AUTH_TOPIC_PREFIX,
    USER_TOPIC_PREFIX,
    EventStreamBus,
    EventSubscription,
    SendFn,
    StreamDelivery,
    auth_topic,
    user_topic,
)
from core.runtime.event_log import EventLog
from core.runtime.events import (
    SUPPORTED_LANGUAGES,
    StreamEvent,
    StreamEventBuilder,
    StreamEventType,
    StreamPublisher,
    new_event_id,
)
from core.runtime.inbox import InboxMessage, InMemoryRunInbox, RunInbox
from core.runtime.models import AgentRunResult, AgentRunState, Run, RunEvent, RunSpec, RunState
from core.runtime.permissions import PermissionBridge, PermissionBroker, RuntimeToolAllowlist
from core.runtime.port import AgentOrchestratorPort, RunHandle, RuntimePort, SharedStatePort
from core.runtime.presence import (
    InstanceSnapshot,
    PresenceAggregate,
    RunningRun,
    RuntimePresence,
)
from core.runtime.runs import AgentRun, AgentRunRepository, RunFinalization, RunStartError
from core.runtime.stream_sink import EmitFn, TurnEventEmitter, resolved_model_payload

_LAZY_EXPORTS = {
    "CompiledSessionBlueprint": ("core.runtime.composition", "CompiledSessionBlueprint"),
    "DefaultTurnJobController": ("core.orchestration.turn_replace", "DefaultTurnJobController"),
    "HeadlessRuntime": ("core.runtime.headless", "HeadlessRuntime"),
    "InvalidPreferenceError": ("core.runtime.service", "InvalidPreferenceError"),
    "JobSupervisor": ("core.runtime.job_supervisor", "JobSupervisor"),
    "ReplaceTurnPreview": ("core.runtime.service", "ReplaceTurnPreview"),
    "ResolvedProviderBundle": ("core.runtime.composition", "ResolvedProviderBundle"),
    "SessionRuntime": ("core.runtime.service", "SessionRuntime"),
    "SessionSnapshotBuilder": ("core.runtime.snapshot", "SessionSnapshotBuilder"),
    "SessionTurnRunner": ("core.runtime.turn_runner", "SessionTurnRunner"),
    "ToolPoolConfig": ("core.runtime.composition", "ToolPoolConfig"),
    "TurnDecision": ("core.runtime.turn_outcome", "TurnDecision"),
    "TurnExecutor": ("core.runtime.turn_executor", "TurnExecutor"),
    "TurnHandle": ("core.runtime.service", "TurnHandle"),
    "TurnJobController": ("core.orchestration.turn_replace", "TurnJobController"),
    "TurnOutcomeProjector": ("core.runtime.turn_outcome", "TurnOutcomeProjector"),
    "UserContextFactory": ("core.runtime.turn_runner", "UserContextFactory"),
    "bind_provider_extensions": ("core.runtime.composition", "bind_provider_extensions"),
    "build_tool_pool": ("core.runtime.composition", "build_tool_pool"),
    "compile_agent_session": ("core.runtime.composition", "compile_agent_session"),
    "create_headless_runtime": ("core.runtime.headless", "create_headless_runtime"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    module = importlib.import_module(target[0])
    value = getattr(module, target[1])
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "AUTH_TOPIC_PREFIX",
    "SUPPORTED_LANGUAGES",
    "USER_TOPIC_PREFIX",
    "AccessGuard",
    "ActiveQuery",
    "ActiveQueryRegistry",
    "ActorContext",
    "AgentOrchestratorPort",
    "AgentRun",
    "AgentRunRepository",
    "AgentRunResult",
    "AgentRunState",
    "CompiledSessionBlueprint",
    "DefaultTurnJobController",
    "EmitFn",
    "EventLog",
    "EventStreamBus",
    "EventSubscription",
    "ExecutionOwnership",
    "ExecutionOwnershipLostError",
    "HeadlessRuntime",
    "InMemoryRunInbox",
    "InboxMessage",
    "InstanceSnapshot",
    "InvalidPreferenceError",
    "JobSupervisor",
    "PermissionBridge",
    "PermissionBroker",
    "PresenceAggregate",
    "ReplaceTurnPreview",
    "ResolvedProviderBundle",
    "Run",
    "RunEvent",
    "RunFinalization",
    "RunHandle",
    "RunInbox",
    "RunSpec",
    "RunStartError",
    "RunState",
    "RunningRun",
    "RuntimePort",
    "RuntimePresence",
    "RuntimeToolAllowlist",
    "SendFn",
    "SessionBusyError",
    "SessionRuntime",
    "SessionSnapshotBuilder",
    "SessionTurnRunner",
    "SharedStatePort",
    "StreamDelivery",
    "StreamEvent",
    "StreamEventBuilder",
    "StreamEventType",
    "StreamPublisher",
    "ToolPoolConfig",
    "TurnDecision",
    "TurnEventEmitter",
    "TurnExecutor",
    "TurnHandle",
    "TurnJobController",
    "TurnOutcomeProjector",
    "UserContextFactory",
    "auth_topic",
    "bind_provider_extensions",
    "build_tool_pool",
    "compile_agent_session",
    "create_headless_runtime",
    "new_event_id",
    "publish_activity_seen",
    "resolved_model_payload",
    "user_topic",
]
