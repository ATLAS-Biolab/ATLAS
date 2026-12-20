"""Autonomous read-only Dream agent running on the shared ``QuerySession`` harness.

Mounts only the 5 read-only cross-project tools plus ``DreamFinishTool`` inside
an ephemeral ``InMemoryMessageStore`` session so Dream inherits the exact same
orchestration reliability as main chat and subagents (L1 retry, L2 circuit
breaker, L3 fallback, traffic metering, semantic multi-compaction, truncation
repair, concurrent read-only tool execution, timeouts, and doom-loop protection)
without ever writing intermediate steps into the user's conversation tables.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from core.assistant.access import ASSISTANT_ACCESS_PORT, AssistantProjectAccess
from core.config.models import OrchestrationConfig
from core.dream.models import (
    DreamInsightProposal,
    DreamLoopOp,
    DreamMemoryOp,
    DreamPlan,
    EvidenceLink,
    SourceRef,
)
from core.memory.models import MEMORY_CATEGORY_DESCRIPTION, MEMORY_CONTENT_DESCRIPTION
from core.messages.context import InMemoryMessageContext
from core.messages.models import MessageType
from core.messages.store import InMemoryMessageStore
from core.orchestration.query_session import QuerySession
from core.providers.llm import LlmClient
from core.tools.base import CancelSignal, Tool, ToolExecutionContext, ToolMetadata, ToolOutput
from core.tools.builtin.assistant_tools import (
    ProjectFilesTool,
    ProjectListTool,
    ProjectOverviewTool,
    SessionTurnsTool,
    TurnReadTool,
)
from core.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from core.usage import UsageMeterService

logger = logging.getLogger(__name__)

DREAM_FINISH_TOOL_NAME = "dream_finish"
_DREAM_PLAN_SINK_PORT = "dream_plan_sink"
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)
_VALID_LOOP_KINDS = frozenset({"hesitation", "awaiting_project", "cross_project_thread"})
_VALID_INSIGHT_CATEGORIES = frozenset({"pitfall_overlap", "conflict_detected", "loop_ready"})

_DREAM_FINISH_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "memory_ops": {
            "type": "array",
            "description": (
                "Optional personal memory edits (default []; usually empty). "
                "Prefer removing stale/contradicted lines and tightening verbose ones; "
                "add only when strictly required."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["add", "replace", "remove"]},
                    "category": {
                        "type": "string",
                        "enum": ["profile", "notes"],
                        "description": MEMORY_CATEGORY_DESCRIPTION,
                    },
                    "old_text": {"type": "string"},
                    "content": {
                        "type": "string",
                        "description": MEMORY_CONTENT_DESCRIPTION,
                    },
                },
                "required": ["op", "category"],
            },
        },
        "loop_ops": {
            "type": "array",
            "description": (
                "Optional internal watch-note updates (14-day TTL, invisible to user) "
                "used to connect multi-day context for future proactive reminders."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["open", "resolve"]},
                    "loop_id": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": [
                            "hesitation",
                            "awaiting_project",
                            "cross_project_thread",
                        ],
                    },
                    "summary": {"type": "string"},
                    "watch_hint": {"type": "string"},
                    "source_refs": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "project_id": {"type": ["string", "null"]},
                                "session_id": {"type": "string"},
                                "turn_id": {"type": "string"},
                            },
                        },
                    },
                },
                "required": ["op"],
            },
        },
        "insight": {
            "type": ["object", "null"],
            "description": (
                "Optional single proactive message posted directly by ATLAS into the "
                "user's personal assistant chat thread (default null). Emit ONLY after "
                "verifying concrete evidence in actual turns or project files."
            ),
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["pitfall_overlap", "conflict_detected", "loop_ready"],
                },
                "title": {
                    "type": "string",
                    "description": "Short internal subject (<=30 chars)",
                },
                "body": {
                    "type": "string",
                    "description": (
                        "Natural first-person Markdown message FROM ATLAS directly to the "
                        "user in their assistant chat (address them naturally if known, "
                        "weave clickable links [Name](/agent?project=...&session=...) "
                        "into the prose, cite verified numbers, end with a light open "
                        "question; never prefix with 'Title:')."
                    ),
                },
                "loop_id": {"type": ["string", "null"]},
                "evidence_links": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "label": {"type": "string"},
                            "href": {"type": "string"},
                        },
                        "required": ["label", "href"],
                    },
                },
            },
            "required": ["category", "title", "body", "evidence_links"],
        },
    },
}

DreamSessionFactory = Callable[
    [str, int, ToolRegistry, InMemoryMessageStore, dict[str, Any]],
    QuerySession,
]


class DreamFinishTool:
    """Terminal tool submitting a structured ``DreamPlan`` and stopping the loop."""

    name = DREAM_FINISH_TOOL_NAME
    description = (
        "Finish this Dream run and submit optional memory updates, internal watch notes, "
        "and at most one proactive reminder for the user's next visit. Every field is "
        "optional and defaults to empty/null — call with no arguments when nothing needs "
        "updating."
    )
    # Non-concurrent metadata guarantees sibling read-only inspection calls in the same batch
    # finish first before dream_finish closes the turn.
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="auto",
        timeout_seconds=30.0,
        ui_role="hidden",
    )

    def get_schema(self) -> dict[str, Any]:
        return _DREAM_FINISH_PARAMETERS

    async def call(
        self, parameters: dict[str, Any], ctx: ToolExecutionContext
    ) -> AsyncIterator[ToolOutput]:
        plan = parse_dream_plan_dict(parameters or {})
        sink = ctx.ports.get(_DREAM_PLAN_SINK_PORT)
        if isinstance(sink, dict):
            sink["plan"] = plan
        yield ToolOutput(
            summary="Dream plan submitted.",
            details="Dream plan submitted.",
            await_input=True,
        )


@dataclass(frozen=True)
class DreamAgentResult:
    plan: DreamPlan
    iterations: int
    tool_calls: int


def parse_dream_plan_dict(data: dict[str, Any]) -> DreamPlan:
    """Convert a raw JSON object (from ``dream_finish`` args or text) into ``DreamPlan``."""
    memory_ops: list[DreamMemoryOp] = []
    for item in data.get("memory_ops") or []:
        if not isinstance(item, dict):
            continue
        op = str(item.get("op") or "").strip().lower()
        category = str(item.get("category") or "").strip().lower()
        if op not in {"add", "replace", "remove"} or category not in {"profile", "notes"}:
            continue
        memory_ops.append(
            DreamMemoryOp(
                op=op,  # type: ignore[arg-type]
                category=category,  # type: ignore[arg-type]
                content=str(item.get("content") or "").strip(),
                old_text=str(item.get("old_text") or "").strip(),
            )
        )

    loop_ops: list[DreamLoopOp] = []
    for item in data.get("loop_ops") or []:
        if not isinstance(item, dict):
            continue
        op = str(item.get("op") or "").strip().lower()
        if op == "resolve":
            lid = str(item.get("loop_id") or "").strip()
            if lid:
                loop_ops.append(DreamLoopOp(op="resolve", loop_id=lid))
        elif op == "open":
            kind = str(item.get("kind") or "hesitation").strip()
            if kind not in _VALID_LOOP_KINDS:
                kind = "hesitation"
            summary = str(item.get("summary") or "").strip()
            if not summary:
                continue
            refs = [
                SourceRef.from_dict(ref)
                for ref in (item.get("source_refs") or [])
                if isinstance(ref, dict) and ref.get("session_id")
            ]
            loop_ops.append(
                DreamLoopOp(
                    op="open",
                    kind=kind,  # type: ignore[arg-type]
                    summary=summary,
                    watch_hint=str(item.get("watch_hint") or "").strip(),
                    source_refs=refs,
                    loop_id=str(item.get("loop_id") or "").strip(),
                )
            )

    insight: DreamInsightProposal | None = None
    raw_insight = data.get("insight")
    if isinstance(raw_insight, dict):
        category = str(raw_insight.get("category") or "").strip()
        if category in _VALID_INSIGHT_CATEGORIES:
            links = [
                EvidenceLink(
                    label=str(link.get("label") or "").strip(),
                    href=str(link.get("href") or "").strip(),
                )
                for link in (raw_insight.get("evidence_links") or [])
                if isinstance(link, dict) and link.get("label") and link.get("href")
            ]
            loop_id = str(raw_insight.get("loop_id") or "").strip() or None
            insight = DreamInsightProposal(
                category=category,  # type: ignore[arg-type]
                title=str(raw_insight.get("title") or "").strip(),
                body=str(raw_insight.get("body") or "").strip(),
                evidence_links=links,
                loop_id=loop_id,
            )

    return DreamPlan(memory_ops=memory_ops, loop_ops=loop_ops, insight=insight)


def parse_dream_plan(raw_content: str) -> DreamPlan:
    """Parse strict JSON plan from LLM output; raises ValueError on malformed JSON."""
    text = raw_content.strip()
    fence = _JSON_FENCE_RE.search(text)
    if fence is not None:
        text = fence.group(1)
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("dream plan must be a JSON object")
    return parse_dream_plan_dict(data)


def _dream_tools() -> list[Tool]:
    return [
        ProjectListTool(),
        ProjectOverviewTool(),
        SessionTurnsTool(),
        TurnReadTool(),
        ProjectFilesTool(),
        DreamFinishTool(),
    ]


def _build_dream_registry(tools: list[Tool]) -> ToolRegistry:
    registry = ToolRegistry()
    for tool in tools:
        registry.register(tool)
    return registry


async def run_dream_agent_loop(
    *,
    llm: LlmClient,
    model: str | None,
    system_prompt: str,
    user_prompt: str,
    user_id: str,
    assistant_session_id: str,
    storage_root: str,
    access: AssistantProjectAccess,
    max_iterations: int,
    username: str = "",
    language: str | None = None,
    cancel_signal: CancelSignal | None = None,
    session_factory: DreamSessionFactory | None = None,
    usage_meter: UsageMeterService | None = None,
) -> DreamAgentResult:
    """Run the read-only Dream agent on the shared ephemeral ``QuerySession`` harness."""
    del assistant_session_id  # Dream runs in an isolated ephemeral session_id (never DB-persisted)
    if cancel_signal is not None and cancel_signal.cancelled:
        raise asyncio.CancelledError(cancel_signal.reason or "dream_cancelled")
    limit = max(1, int(max_iterations))
    tools = _dream_tools()
    registry = _build_dream_registry(tools)
    store = InMemoryMessageStore()
    plan_sink: dict[str, Any] = {"plan": None}
    ports: dict[str, Any] = {
        ASSISTANT_ACCESS_PORT: access,
        _DREAM_PLAN_SINK_PORT: plan_sink,
    }
    if session_factory is not None:
        session = session_factory(system_prompt, limit, registry, store, ports)
    else:
        session = QuerySession(
            llm=llm,
            model=model or "dream-model",
            tool_registry=registry,
            store=store,
            context=InMemoryMessageContext(),
            system_prompt=system_prompt,
            config=OrchestrationConfig(max_iterations=limit, tool_calling_mode="openai"),
            storage_root=storage_root,
            permission_hook=None,
            usage_meter=usage_meter,
            must_get_skills=False,
            ports=ports,
        )

    # Reuse the runtime-configured ExpandToolResultTool auto-registered by QuerySession.__init__
    # (honoring DI/admin compression window settings) while preserving Dream's strict allowlist.
    effective_tools = list(tools)
    expand_tool = registry.get("expand_tool_result")
    if expand_tool is not None and all(t.name != "expand_tool_result" for t in effective_tools):
        effective_tools.append(expand_tool)

    if model:
        session.set_query_model_override(model)
    dream_session_id = f"dream_{user_id}_{uuid4().hex[:12]}"
    resolved_username = username or user_id
    user_context: dict[str, Any] = {
        "user_id": user_id,
        "username": resolved_username,
        "_ports": ports,
    }
    iterations = 0

    async def _on_status(*, phase: str, iteration: int = 0, tool_name: str | None = None) -> None:
        nonlocal iterations
        del tool_name
        if phase == "llm":
            iterations = max(iterations, iteration + 1)

    async for _message in session.process_query(
        session_id=dream_session_id,
        user_input=user_prompt,
        tools=effective_tools,
        language=language,
        user_context=user_context,
        username=username or user_id,
        cancel_signal=cancel_signal,
        status_callback=_on_status,
    ):
        pass

    if cancel_signal is not None and cancel_signal.cancelled:
        raise asyncio.CancelledError(cancel_signal.reason or "dream_cancelled")

    persisted = await store.list_for_session(dream_session_id)
    tool_calls = sum(
        1
        for msg in persisted
        if msg.message_type == MessageType.TOOL_RESULT and msg.tool_name != DREAM_FINISH_TOOL_NAME
    )

    plan: DreamPlan | None = plan_sink.get("plan")
    if plan is None:
        assistant_texts = [
            msg.content.strip()
            for msg in persisted
            if msg.message_type == MessageType.ASSISTANT_RESPONSE and msg.content.strip()
        ]
        last_text = assistant_texts[-1] if assistant_texts else ""
        if not last_text:
            plan = DreamPlan()
        elif iterations >= limit:
            try:
                plan = parse_dream_plan(last_text)
            except ValueError:
                logger.warning("dream.max_iterations_non_json_wrapup iterations=%d", iterations)
                plan = DreamPlan()
        else:
            plan = parse_dream_plan(last_text)

    return DreamAgentResult(plan=plan, iterations=iterations, tool_calls=tool_calls)
