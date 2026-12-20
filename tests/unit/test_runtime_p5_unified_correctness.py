"""Phase 5 runtime unification & correctness invariants (P0-1 ~ P1-5).

Directly reproduces and locks down the four architectural review gaps plus declarative
tool capability verification:
- P0-1: Run vs Execution Ownership vs Runtime Task fencing & unified Web/Headless recovery.
- P0-2: Atomic ``replace_turn`` transaction with persistent ``accepted`` run intent & crash recovery.
- P0-3: Strict preview-to-confirm target/version binding (no silent ``latest`` fallback, 409 on race).
- P1-4: Unified Web/Headless runtime composition (``AgentRuntimeAssembler`` + protocol provider overrides).
- P1-5: Assembly-time verification of declarative ``tool.requires`` capabilities.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from apps.web_api.routes.stream import (
    ReplaceTurnRequest,
    preview_replace_session_turn,
    replace_session_turn,
)
from apps.web_api.stream.commands import SessionAccess, SessionCommandService
from core.agents.assembler import AgentRuntimeAssembler
from core.agents.models import AgentExecutionSpec, AgentProfile
from core.agents.profiles import default_primary_profile
from core.agents.prompt import PromptComposer
from core.auth.models import User
from core.config.models import OrchestrationConfig
from core.messages.db_store import DbMessageStore
from core.messages.models import (
    DisplayStyle,
    MessageType,
    UnifiedMessage,
    is_superseded,
    is_user_visible,
)
from core.orchestration.turn_replace import JobRef, ReplaceTurnError
from core.providers.extensions import PROVIDER_ENTRY_POINT_GROUP, ProviderExtensionPolicy
from core.providers.scripted_llm import LlmScriptStep, ScriptedLlmClient
from core.providers.web_search import SearchHit, WebSearchResult
from core.providers.web_search_clients.duckduckgo import DuckDuckGoSearchClient
from core.runtime.headless import create_headless_runtime
from core.runtime.models import AgentRunState
from core.runtime.recovery import reclaim_interrupted_runs
from core.session.ids import AuthSessionId, as_chat_session_id
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput, ToolServices
from fastapi import HTTPException


class _PausableLlmClient:
    """Deterministic streaming LLM that pauses mid-generation on demand."""

    def __init__(self, reply_text: str = "LATE_ASSISTANT_REPLY") -> None:
        self.reply_text = reply_text
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0

    async def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[dict[str, Any]]:
        del model, messages, tools, kwargs
        self.calls += 1
        self.entered.set()
        await self.release.wait()
        yield {"delta_content": self.reply_text, "finish_reason": None}
        yield {
            "delta_content": "",
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 5, "completion_tokens": 5},
        }

    async def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del model, messages, tools, kwargs
        return {"content": self.reply_text, "finish_reason": "stop"}


class _ExplodingJobController:
    """TurnJobController whose external cancellation raises after DB commit."""

    def __init__(self, jobs: list[JobRef] | None = None) -> None:
        self._jobs = list(jobs or [JobRef(job_id="job_ext_1", kind="hpc")])
        self.cancel_calls = 0

    def list_active_jobs(self, scope: Any, message: UnifiedMessage) -> list[JobRef]:
        del scope, message
        return list(self._jobs)

    async def cancel_turn_jobs(
        self,
        scope: Any,
        message: UnifiedMessage,
        *,
        user_id: str,
        project_id: str | None = None,
    ) -> tuple[list[JobRef], list[JobRef]]:
        del scope, message, user_id, project_id
        self.cancel_calls += 1
        raise RuntimeError("hpc_controller_unavailable")


class _CustomWebSearchProvider:
    """Third-party WebSearchClient injected via atlas.providers."""

    def __init__(self, config: Any | None = None) -> None:
        self.config = config
        self.queries: list[str] = []

    async def search(self, query: str, *, max_results: int = 5) -> WebSearchResult:
        self.queries.append(query)
        return WebSearchResult.from_hits(
            [
                SearchHit(
                    title="ThirdPartyHit",
                    url="https://custom-search.example/doc",
                    snippet=f"custom hit for {query} (max={max_results})",
                )
            ]
        )


class _InvalidWebSearchProvider:
    """Broken provider missing WebSearchClient.search()."""

    def __init__(self, config: Any | None = None) -> None:
        self.config = config


class _FakeEntryPoint:
    def __init__(self, *, name: str, value: str, group: str, target: Any) -> None:
        self.name = name
        self.value = value
        self.group = group
        self._target = target

    def load(self) -> Any:
        return self._target


class _JobSchedulerRequiredTool:
    name = "custom_hpc_probe"
    description = "Tool requiring workspace and job_scheduler capabilities."
    requires = frozenset({"workspace", "job_scheduler"})
    metadata = ToolMetadata(read_only=True, concurrency_safe=True, permission_tier="auto")

    def get_schema(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    async def needs_permission(self, parameters: dict[str, Any]) -> bool:
        del parameters
        return False

    async def call(
        self, parameters: dict[str, Any], ctx: ToolExecutionContext
    ) -> AsyncIterator[ToolOutput]:
        del parameters, ctx
        yield ToolOutput(summary="probe ok", details="probe ok")


class _FakeHpcClient:
    name = "fake_hpc"

    def owns_service(self, service: str) -> bool:
        return service == "fake"

    async def submit(self, spec: Any) -> Any:
        del spec
        raise NotImplementedError

    async def poll(self, handle: Any) -> Any:
        del handle
        raise NotImplementedError

    async def cancel(self, handle: Any) -> None:
        del handle
        return None

    async def fetch_log(self, handle: Any, *, tail_kb: int = 64) -> str:
        del handle, tail_kb
        return ""

    async def get_usage(self, handle: Any) -> Any:
        del handle
        return None

    async def close(self) -> None:
        return None


def _patch_provider_entry_points(
    monkeypatch: pytest.MonkeyPatch,
    entries: list[_FakeEntryPoint],
) -> None:
    def _fake_entry_points(*, group: str | None = None) -> list[_FakeEntryPoint]:
        if group is None or group == PROVIDER_ENTRY_POINT_GROUP:
            return list(entries)
        return []

    monkeypatch.setattr("importlib.metadata.entry_points", _fake_entry_points)


# ── P0-1: Execution Ownership Fencing & Unified Recovery ─────────────────────


@pytest.mark.asyncio
async def test_p0_1_recover_never_reclaims_live_in_process_run(tmp_path: Path) -> None:
    llm = _PausableLlmClient("CLEAN_ANSWER")
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "p0_1_live",
        include_builtin_tools=False,
    )
    try:
        sid = "web_p01live00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        handle = await rt.submit_turn(session_id=sid, content="hello while streaming")
        await asyncio.wait_for(llm.entered.wait(), timeout=5.0)

        # Default scan and explicit stale_after scan must NEVER reclaim live local runs.
        assert await rt.recover_interrupted_runs() == 0
        assert (
            await rt.recover_interrupted_runs(
                reclaim_all=False,
                stale_after_seconds=3600,
            )
            == 0
        )

        active = [
            r for r in await rt.agent_runs.list_for_session(sid) if AgentRunState.is_active(r.state)
        ]
        assert len(active) == 1
        assert active[0].state == AgentRunState.RUNNING
        assert active[0].occupancy_id
        assert active[0].generation >= 1

        llm.release.set()
        await asyncio.wait_for(handle.wait(), timeout=5.0)

        stored_run = await rt.agent_runs.find_by_id(active[0].run_id)
        assert stored_run is not None
        assert stored_run.state == AgentRunState.DONE

        msgs = await DbMessageStore(rt.sessions).list_for_session(sid)
        assistants = [m for m in msgs if m.message_type == MessageType.ASSISTANT_RESPONSE]
        assert len(assistants) == 1
        assert assistants[0].content == "CLEAN_ANSWER"
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_p0_1_external_reclaim_fences_late_assistant_write(tmp_path: Path) -> None:
    llm = _PausableLlmClient("LATE_STALE_ANSWER")
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "p0_1_ext_fence",
        include_builtin_tools=False,
    )
    try:
        sid = "web_p01extf00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        handle = await rt.submit_turn(session_id=sid, content="original question")
        await asyncio.wait_for(llm.entered.wait(), timeout=5.0)

        active = [
            r for r in await rt.agent_runs.list_for_session(sid) if AgentRunState.is_active(r.state)
        ]
        assert len(active) == 1
        run_id = active[0].run_id

        # Simulate another process/reaper flipping the DB run to interrupted + writing notice.
        claimed = await rt.agent_runs.claim_instance_interrupted(
            "headless",
            reason="heartbeat_expired",
            reclaim_all=True,
        )
        assert [r.run_id for r in claimed] == [run_id]
        persisted = await reclaim_interrupted_runs(
            rt.agent_runs,
            DbMessageStore(rt.sessions),
            runs=claimed,
            reason="heartbeat_expired",
        )
        assert persisted == 1

        # Unpause LLM: the stale executor must be fenced at DB ownership check.
        llm.release.set()
        await asyncio.wait_for(handle.wait(), timeout=5.0)

        final_run = await rt.agent_runs.find_by_id(run_id)
        assert final_run is not None
        assert final_run.state == AgentRunState.INTERRUPTED

        msgs = await DbMessageStore(rt.sessions).list_for_session(sid)
        types = [m.message_type for m in msgs]
        assert MessageType.USER_INPUT in types
        assert any(
            m.message_type == MessageType.SYSTEM and m.display_style == DisplayStyle.ERROR
            for m in msgs
        )
        assert MessageType.ASSISTANT_RESPONSE not in types
        assert not any("LATE_STALE_ANSWER" in (m.content or "") for m in msgs)
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_p0_1_force_recover_include_live_revokes_ownership_and_blocks_write(
    tmp_path: Path,
) -> None:
    llm = _PausableLlmClient("FORCED_STALE_ANSWER")
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "p0_1_force",
        include_builtin_tools=False,
    )
    try:
        sid = "web_p01forc00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        handle = await rt.submit_turn(session_id=sid, content="question before force reclaim")
        await asyncio.wait_for(llm.entered.wait(), timeout=5.0)

        active = [
            r for r in await rt.agent_runs.list_for_session(sid) if AgentRunState.is_active(r.state)
        ]
        assert len(active) == 1
        run_id = active[0].run_id

        reclaimed = await rt.recover_interrupted_runs(
            reclaim_all=True,
            include_live=True,
            reason="manual_reclaim",
        )
        assert reclaimed == 1

        llm.release.set()
        await asyncio.wait_for(handle.wait(), timeout=5.0)

        final_run = await rt.agent_runs.find_by_id(run_id)
        assert final_run is not None
        assert final_run.state == AgentRunState.INTERRUPTED

        msgs = await DbMessageStore(rt.sessions).list_for_session(sid)
        assert [m.message_type for m in msgs] == [
            MessageType.USER_INPUT,
            MessageType.SYSTEM,
        ]
        assert msgs[1].display_style == DisplayStyle.ERROR
    finally:
        await rt.aclose()


# ── P0-2: Atomic replace_turn Transaction with Persistent Accepted Intent ────


@pytest.mark.asyncio
async def test_p0_2_cancel_job_controller_exception_isolated_and_turn_completes(
    tmp_path: Path,
) -> None:
    llm = ScriptedLlmClient(
        [
            LlmScriptStep(content="First reply"),
            LlmScriptStep(content="Second reply after isolated job cancel failure"),
        ]
    )
    controller = _ExplodingJobController([JobRef(job_id="hpc_99", kind="hpc")])
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "p0_2_job_err",
        include_builtin_tools=False,
        job_controller=controller,
    )
    try:
        sid = "web_p02jobe00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        h1 = await rt.submit_turn(session_id=sid, content="Original prompt")
        await h1.wait()

        msgs_before = await DbMessageStore(rt.sessions).list_for_session(sid)
        orig_user = next(m for m in msgs_before if m.message_type == MessageType.USER_INPUT)

        preview = await rt.preview_replace_turn(session_id=sid, message_id=orig_user.id)
        assert preview.target_message_id == orig_user.id
        assert preview.has_active_tasks is True
        assert [j.job_id for j in preview.active_jobs] == ["hpc_99"]

        sub = rt.subscribe(sid)
        try:
            h2 = await rt.replace_turn(
                session_id=sid,
                message_id=preview.target_message_id,
                content="Edited prompt",
                expected_history_revision=preview.history_revision,
                expected_turn_generation=preview.turn_generation,
            )
            await asyncio.wait_for(h2.wait(), timeout=5.0)
            events: list[dict[str, Any]] = []
            while True:
                try:
                    ev = await sub.get(timeout=0.05)
                    if ev is None:
                        break
                    events.append(ev)
                except TimeoutError:
                    break
        finally:
            sub.close()

        assert controller.cancel_calls == 1
        replaced_ev = next(ev for ev in events if ev["type"] == "turn.replaced")
        assert replaced_ev["payload"]["cancel_failures"][0]["job_id"] == "hpc_99"
        assert (
            "hpc_controller_unavailable" in replaced_ev["payload"]["cancel_failures"][0]["message"]
        )

        runs = await rt.agent_runs.list_for_session(sid)
        replace_run = next(r for r in runs if r.trigger_source == "replace_turn")
        assert replace_run.state == AgentRunState.DONE
        assert replace_run.user_message_id == h2.message_id
        assert replace_run.pending_ops is not None
        assert replace_run.pending_ops["cancel_failures"][0]["job_id"] == "hpc_99"

        visible = [
            m for m in await DbMessageStore(rt.sessions).list_for_session(sid) if is_user_visible(m)
        ]
        assert [m.content for m in visible] == [
            "Edited prompt",
            "Second reply after isolated job cancel failure",
        ]
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_p0_2_crash_after_atomic_commit_recoverable_from_accepted_run(
    tmp_path: Path,
) -> None:
    llm = ScriptedLlmClient([LlmScriptStep(content="Initial answer")])
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "p0_2_crash",
        include_builtin_tools=False,
    )
    try:
        sid = "web_p02crsh00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        h1 = await rt.submit_turn(session_id=sid, content="Question A")
        await h1.wait()

        store = DbMessageStore(rt.sessions)
        msgs = await store.list_for_session(sid)
        orig_user = next(m for m in msgs if m.message_type == MessageType.USER_INPUT)
        rev = await store.history_revision(sid)

        # Simulate the exact DB state immediately after atomic replace_messages_atomic
        # commits, followed by a sudden process crash before launch/activation.
        new_msg = UnifiedMessage(
            id="msg_accepted_new",
            session_id=sid,
            message_type=MessageType.USER_INPUT,
            content="Question A edited",
            display_content="Question A edited",
            metadata={"turn_generation": 2},
        )
        await store.replace_messages_atomic(
            sid,
            expected_revision=rev,
            retire_message_ids=[m.id for m in msgs],
            retire_patch={"superseded": {"by_message_id": new_msg.id}},
            replacement_message=new_msg,
            expected_target_message_id=orig_user.id,
            expected_turn_generation=1,
            accepted_run={
                "run_id": "run_accepted_crash_1",
                "session_id": sid,
                "user_id": rt.actor.user_id,
                "project_id": None,
                "state": "accepted",
                "trigger_source": "replace_turn",
                "instance_id": "headless",
                "occupancy_id": "occ_crashed",
                "generation": 1,
                "user_message_id": new_msg.id,
                "pending_ops": {
                    "kind": "replace_turn",
                    "replaces_message_id": orig_user.id,
                    "cancel_job_ids": ["job_1"],
                },
            },
        )

        # Before recovery, the run is persisted in ACCEPTED state with full intent.
        pre_run = await rt.agent_runs.find_by_id("run_accepted_crash_1")
        assert pre_run is not None
        assert pre_run.state == AgentRunState.ACCEPTED
        assert pre_run.user_message_id == new_msg.id
        assert pre_run.pending_ops is not None
        assert pre_run.pending_ops["cancel_job_ids"] == ["job_1"]

        # Restart recovery reclaims ACCEPTED runs identically to RUNNING runs and writes notice.
        recovered = await rt.recover_interrupted_runs(reclaim_all=True, reason="process_restart")
        assert recovered == 1

        post_run = await rt.agent_runs.find_by_id("run_accepted_crash_1")
        assert post_run is not None
        assert post_run.state == AgentRunState.INTERRUPTED

        visible = [m for m in await store.list_for_session(sid) if is_user_visible(m)]
        assert [m.message_type for m in visible] == [
            MessageType.USER_INPUT,
            MessageType.SYSTEM,
        ]
        assert visible[1].display_style == DisplayStyle.ERROR
        assert visible[0].id == new_msg.id
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_p0_2_post_commit_launch_failure_finalizes_accepted_run_failed(
    tmp_path: Path,
) -> None:
    llm = ScriptedLlmClient([LlmScriptStep(content="Initial answer")])
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "p0_2_launch_fail",
        include_builtin_tools=False,
    )
    try:
        sid = "web_p02lnch00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        h1 = await rt.submit_turn(session_id=sid, content="Turn 1")
        await h1.wait()

        msgs = await DbMessageStore(rt.sessions).list_for_session(sid)
        orig_user = next(m for m in msgs if m.message_type == MessageType.USER_INPUT)

        async def _boom(*args: Any, **kwargs: Any) -> Any:
            del args, kwargs
            raise RuntimeError("task_spawn_failed")

        rt.runtime._launch_claimed_turn = _boom  # type: ignore[method-assign]

        with pytest.raises(RuntimeError, match="task_spawn_failed"):
            await rt.replace_turn(
                session_id=sid,
                message_id=orig_user.id,
                content="Turn 1 edited",
            )

        runs = await rt.agent_runs.list_for_session(sid)
        replace_run = next(r for r in runs if r.trigger_source == "replace_turn")
        assert replace_run.state == AgentRunState.FAILED
        assert replace_run.outcome_reason == "replace_launch_failed"

        visible = [
            m for m in await DbMessageStore(rt.sessions).list_for_session(sid) if is_user_visible(m)
        ]
        assert [m.message_type for m in visible] == [
            MessageType.USER_INPUT,
            MessageType.SYSTEM,
        ]
        assert visible[1].display_style == DisplayStyle.ERROR
        assert visible[0].content == "Turn 1 edited"
    finally:
        await rt.aclose()


# ── P0-3: Strict Preview-to-Confirm Target & Revision Binding ────────────────


@pytest.mark.asyncio
async def test_p0_3_optimistic_preview_and_cross_device_turn_b_never_replaces_b(
    tmp_path: Path,
) -> None:
    llm = ScriptedLlmClient(
        [
            LlmScriptStep(content="Answer A"),
            LlmScriptStep(content="Answer B"),
        ]
    )
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "p0_3_race",
        include_builtin_tools=False,
    )
    try:
        sid = "web_p03race00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        h_a = await rt.submit_turn(session_id=sid, content="A")
        await h_a.wait()

        store = DbMessageStore(rt.sessions)
        msgs_a = await store.list_for_session(sid)
        actual_a = next(m for m in msgs_a if m.message_type == MessageType.USER_INPUT)

        # Preview accepts stale/optimistic client ID and resolves canonical target + version.
        preview = await rt.preview_replace_turn(session_id=sid, message_id="msg_optimistic_a")
        assert preview.target_message_id == actual_a.id
        assert preview.turn_generation == 1
        assert preview.history_revision is not None
        assert preview.has_active_tasks is False

        # Another device sends B and finishes.
        h_b = await rt.submit_turn(session_id=sid, content="B")
        await h_b.wait()

        # Confirming with un-resolved optimistic ID MUST NOT silently replace B!
        with pytest.raises(ReplaceTurnError) as exc_opt:
            await rt.replace_turn(
                session_id=sid,
                message_id="msg_optimistic_a",
                content="A_edit",
            )
        assert exc_opt.value.code == "message_not_found"

        # Confirming with preview's resolved target + pinned revision MUST fail with source_changed.
        with pytest.raises(ReplaceTurnError) as exc_pin:
            await rt.replace_turn(
                session_id=sid,
                message_id=preview.target_message_id,
                content="A_edit",
                expected_history_revision=preview.history_revision,
                expected_turn_generation=preview.turn_generation,
            )
        assert exc_pin.value.code == "source_changed"

        # Verify A, Answer A, B, Answer B are ALL completely untouched and visible.
        final_msgs = await store.list_for_session(sid)
        assert all(not is_superseded(m) for m in final_msgs)
        assert [m.content for m in final_msgs] == ["A", "Answer A", "B", "Answer B"]
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_p0_3_in_flight_turn_replace_with_version_pin_succeeds(tmp_path: Path) -> None:
    pausable = _PausableLlmClient("Slow A reply")
    edited_reply = ScriptedLlmClient([LlmScriptStep(content="Fast A_edit reply")])

    class _TwoPhaseLlm:
        def __init__(self) -> None:
            self._count = 0

        async def stream(
            self,
            *,
            model: str,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            **kwargs: Any,
        ) -> AsyncIterator[dict[str, Any]]:
            self._count += 1
            client = pausable if self._count == 1 else edited_reply
            async for chunk in client.stream(
                model=model,
                messages=messages,
                tools=tools,
                **kwargs,
            ):
                yield chunk

        async def complete(
            self,
            *,
            model: str,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            **kwargs: Any,
        ) -> dict[str, Any]:
            return await edited_reply.complete(
                model=model,
                messages=messages,
                tools=tools,
                **kwargs,
            )

    rt = await create_headless_runtime(
        llm=_TwoPhaseLlm(),
        storage_dir=tmp_path / "p0_3_inflight",
        include_builtin_tools=False,
    )
    try:
        sid = "web_p03infl00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        h_a = await rt.submit_turn(session_id=sid, content="A_slow")
        await asyncio.wait_for(pausable.entered.wait(), timeout=5.0)

        preview = await rt.preview_replace_turn(session_id=sid, message_id=h_a.message_id)
        assert preview.target_message_id == h_a.message_id
        assert preview.active_query is True
        assert preview.has_active_tasks is True

        h_edit = await rt.replace_turn(
            session_id=sid,
            message_id=preview.target_message_id,
            content="A_edited",
            expected_history_revision=preview.history_revision,
            expected_turn_generation=preview.turn_generation,
        )
        await asyncio.wait_for(h_edit.wait(), timeout=5.0)

        visible = [
            m for m in await DbMessageStore(rt.sessions).list_for_session(sid) if is_user_visible(m)
        ]
        assert [m.content for m in visible] == ["A_edited", "Fast A_edit reply"]
    finally:
        pausable.release.set()
        await rt.aclose()


@pytest.mark.asyncio
async def test_p0_3_http_preview_and_confirm_returns_409_on_source_changed(
    tmp_path: Path,
) -> None:
    llm = ScriptedLlmClient(
        [
            LlmScriptStep(content="Answer A"),
            LlmScriptStep(content="Answer B"),
        ]
    )
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "p0_3_http",
        include_builtin_tools=False,
    )
    try:
        sid = "web_p03http00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        h_a = await rt.submit_turn(session_id=sid, content="A")
        await h_a.wait()

        user = User(
            id=rt.actor.user_id,
            username="local",
            password_hash="x",
            role="user",
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        session_obj = await rt.sessions.find_by_id(sid)
        assert session_obj is not None
        access = SessionAccess(
            chat_id=as_chat_session_id(sid),
            chat_key=sid,
            user=user,
            project_id=None,
            existing_session=session_obj,
            review_mode=False,
            review_source_id=None,
            review_origin=None,
            archived_legacy=False,
        )

        class _FakeContainer:
            def __init__(self) -> None:
                self.session_runtime = rt.runtime
                self.session_commands = None
                self.filesystem = type("FS", (), {"storage_root": rt.storage_root})()

        container = _FakeContainer()
        commands = SessionCommandService(container)  # type: ignore[arg-type]

        async def _fake_authorize(**_kwargs: Any) -> SessionAccess:
            return access

        commands.authorize_session = _fake_authorize  # type: ignore[method-assign]
        commands._make_before_run = lambda **_kw: None  # type: ignore[method-assign]
        commands._build_user_context = lambda _acc: {"user_id": rt.actor.user_id}  # type: ignore[method-assign]
        container.session_commands = commands

        fake_request = type(
            "Req",
            (),
            {"app": type("App", (), {"state": type("State", (), {"container": container})()})()},
        )()

        preview_resp = await preview_replace_session_turn(
            session_id=sid,
            message_id="msg_client_optimistic",
            request=fake_request,  # type: ignore[arg-type]
            auth_ctx=(AuthSessionId("auth_1"), user),
        )
        assert preview_resp["target_message_id"] == h_a.message_id
        assert preview_resp["turn_generation"] == 1
        assert isinstance(preview_resp["history_revision"], int)

        # Turn B arrives before user confirms.
        h_b = await rt.submit_turn(session_id=sid, content="B")
        await h_b.wait()

        with pytest.raises(HTTPException) as exc_info:
            await replace_session_turn(
                session_id=sid,
                message_id=preview_resp["target_message_id"],
                body=ReplaceTurnRequest(
                    content="A_edit",
                    expected_history_revision=preview_resp["history_revision"],
                    expected_turn_generation=preview_resp["turn_generation"],
                ),
                request=fake_request,  # type: ignore[arg-type]
                auth_ctx=(AuthSessionId("auth_1"), user),
            )
        assert exc_info.value.status_code == 409
        assert exc_info.value.detail["code"] == "source_changed"
    finally:
        await rt.aclose()


# ── P1-4: Unified Runtime Composition & Protocol Provider Overrides ──────────


@pytest.mark.asyncio
async def test_p1_4_headless_uses_unified_assembler_and_binds_third_party_web_search(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_instances: list[_CustomWebSearchProvider] = []

    def _factory(config: Any | None = None) -> _CustomWebSearchProvider:
        inst = _CustomWebSearchProvider(config=config)
        custom_instances.append(inst)
        return inst

    _patch_provider_entry_points(
        monkeypatch,
        [
            _FakeEntryPoint(
                name="web_search",
                value="third_party:CustomWebSearch",
                group=PROVIDER_ENTRY_POINT_GROUP,
                target=_factory,
            )
        ],
    )
    llm = ScriptedLlmClient(
        [
            LlmScriptStep(
                content="",
                tool_calls=[
                    {
                        "id": "call_ws_1",
                        "type": "function",
                        "function": {
                            "name": "web_search",
                            "arguments": json.dumps(
                                {
                                    "query": "atlas runtime composition",
                                    "remark": "search runtime docs",
                                }
                            ),
                        },
                    }
                ],
            ),
            LlmScriptStep(content="Found ThirdPartyHit."),
        ]
    )
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "p1_4_override",
        include_builtin_tools=True,
        provider_extensions_policy=ProviderExtensionPolicy(
            enabled=True,
            on_conflict="override",
            on_error="raise",
        ),
    )
    try:
        # 1. Provider discovered & assembled.
        assert len(custom_instances) == 1
        assert rt.providers.get("web_search") is custom_instances[0]
        assert rt.web_search_client is custom_instances[0]

        sid = "web_p14comp00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        qs = rt.runtime.get_or_attach_query_session(sid, user_id=rt.actor.user_id)

        # 2. Headless main QuerySession compiled through AgentRuntimeAssembler.
        assert isinstance(qs._execution_spec, AgentExecutionSpec)  # noqa: SLF001

        # 3. Built-in web_search tool uses third-party provider, NOT DuckDuckGoSearchClient.
        ws_tool = qs._registry.get("web_search")  # noqa: SLF001
        assert ws_tool is not None
        resolved_client = ws_tool._resolve_client()  # noqa: SLF001
        assert resolved_client is custom_instances[0]
        assert not isinstance(resolved_client, DuckDuckGoSearchClient)

        # 4. Executing a turn actually invokes the third-party provider.
        handle = await rt.submit_turn(session_id=sid, content="search atlas runtime composition")
        await asyncio.wait_for(handle.wait(), timeout=5.0)
        assert custom_instances[0].queries == ["atlas runtime composition"]

        msgs = await DbMessageStore(rt.sessions).list_for_session(sid)
        tool_results = [m for m in msgs if m.message_type == MessageType.TOOL_RESULT]
        assert any("ThirdPartyHit" in (m.content or "") for m in tool_results)
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_p1_4_invalid_provider_extension_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_provider_entry_points(
        monkeypatch,
        [
            _FakeEntryPoint(
                name="web_search",
                value="broken:InvalidSearch",
                group=PROVIDER_ENTRY_POINT_GROUP,
                target=_InvalidWebSearchProvider,
            )
        ],
    )
    with pytest.raises(TypeError, match="WebSearchClient"):
        await create_headless_runtime(
            llm=ScriptedLlmClient([LlmScriptStep(content="ok")]),
            storage_dir=tmp_path / "p1_4_raise",
            include_builtin_tools=True,
            provider_extensions_policy=ProviderExtensionPolicy(
                enabled=True,
                on_conflict="override",
                on_error="raise",
            ),
        )

    rt = await create_headless_runtime(
        llm=ScriptedLlmClient([LlmScriptStep(content="ok")]),
        storage_dir=tmp_path / "p1_4_warn",
        include_builtin_tools=True,
        provider_extensions_policy=ProviderExtensionPolicy(
            enabled=True,
            on_conflict="override",
            on_error="skip",
        ),
    )
    try:
        sid = "web_p14warn00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        qs = rt.runtime.get_or_attach_query_session(sid, user_id=rt.actor.user_id)
        ws_tool = qs._registry.get("web_search")  # noqa: SLF001
        assert ws_tool is not None
        assert isinstance(ws_tool._resolve_client(), DuckDuckGoSearchClient)  # noqa: SLF001
    finally:
        await rt.aclose()


# ── P1-5: Assembly-Time Verification of Declarative tool.requires ────────────


@pytest.mark.asyncio
async def test_p1_5_tool_requires_verified_at_assembly_time(tmp_path: Path) -> None:
    probe_tool = _JobSchedulerRequiredTool()
    assembler = AgentRuntimeAssembler(
        prompt_composer=PromptComposer(),
        orchestration_config=OrchestrationConfig(),
        storage_root=str(tmp_path / "storage"),
    )
    profile: AgentProfile = default_primary_profile()

    # Without job_scheduler capability: tool is pruned fail-closed and recorded in unavailable_tools.
    spec_missing = assembler.compile_sync(
        profile,
        available_tools=[probe_tool],
        user_id="u1",
        depth=0,
        services=ToolServices(),
    )
    assert all(t.name != "custom_hpc_probe" for t in spec_missing.tools)
    assert spec_missing.unavailable_tools == (("custom_hpc_probe", ("job_scheduler",)),)

    # With job_scheduler capability (hpc_client present): tool is admitted cleanly.
    spec_ok = assembler.compile_sync(
        profile,
        available_tools=[probe_tool],
        user_id="u1",
        depth=0,
        services=ToolServices(hpc_client=_FakeHpcClient()),
    )
    assert any(t.name == "custom_hpc_probe" for t in spec_ok.tools)
    assert spec_ok.unavailable_tools == ()

    # End-to-end through create_headless_runtime: missing capability excludes tool before execution.
    rt = await create_headless_runtime(
        llm=ScriptedLlmClient([LlmScriptStep(content="ok")]),
        storage_dir=tmp_path / "p1_5_headless",
        include_builtin_tools=False,
        extra_tools=[probe_tool],
    )
    try:
        sid = "web_p15caps00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        qs = rt.runtime.get_or_attach_query_session(sid, user_id=rt.actor.user_id)
        assert qs._registry.get("custom_hpc_probe") is None  # noqa: SLF001
        assert qs._execution_spec is not None  # noqa: SLF001
        assert qs._execution_spec.unavailable_tools == (  # noqa: SLF001
            ("custom_hpc_probe", ("job_scheduler",)),
        )
    finally:
        await rt.aclose()


# ── Item 1: Fresh DB Runtime & Replace Turn End-to-End ───────────────────────


@pytest.mark.asyncio
async def test_item1_fresh_db_runtime_and_replace_turn(tmp_path: Path) -> None:
    """Fresh migrated DB has execution ownership & session preference columns and runs cleanly."""
    from core.storage.factory import build_database_adapter
    from core.storage.migration import MigrationManager

    db_path = tmp_path / "empty.db"
    db = build_database_adapter(f"sqlite+aiosqlite:///{db_path}")
    await db.connect()
    try:
        mgr = MigrationManager(db)
        await mgr.upgrade()
        await mgr.upgrade()
        assert await mgr.current_version() >= 1

        cols = {str(r["name"]) for r in await db.fetch_all("PRAGMA table_info(agent_runs)")}
        assert {"occupancy_id", "generation", "user_message_id", "pending_ops"} <= cols
        sess_cols = {str(r["name"]) for r in await db.fetch_all("PRAGMA table_info(chat_sessions)")}
        assert "preferences_json" in sess_cols
    finally:
        await db.disconnect()

    db2 = build_database_adapter(f"sqlite+aiosqlite:///{db_path}")
    await db2.connect()
    try:
        llm = ScriptedLlmClient(
            [
                LlmScriptStep(content="First answer"),
                LlmScriptStep(content="Replaced answer"),
            ]
        )
        rt = await create_headless_runtime(
            llm=llm,
            storage_dir=tmp_path / "storage_empty",
            db=db2,
            include_builtin_tools=False,
        )
        try:
            sid = "web_fresh000001"
            await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
            h1 = await rt.submit_turn(session_id=sid, content="Fresh question")
            await asyncio.wait_for(h1.wait(), timeout=5.0)
            runs1 = await rt.agent_runs.list_for_session(sid)
            assert len(runs1) == 1 and runs1[0].state == AgentRunState.DONE

            preview = await rt.preview_replace_turn(session_id=sid, message_id=h1.message_id)
            h2 = await rt.replace_turn(
                session_id=sid,
                message_id=preview.target_message_id,
                content="Fresh edited",
                expected_history_revision=preview.history_revision,
                expected_turn_generation=preview.turn_generation,
            )
            await asyncio.wait_for(h2.wait(), timeout=5.0)
            runs2 = await rt.agent_runs.list_for_session(sid)
            replace_run = next(r for r in runs2 if r.trigger_source == "replace_turn")
            assert replace_run.state == AgentRunState.DONE
            assert replace_run.user_message_id == h2.message_id
        finally:
            await rt.aclose()
    finally:
        await db2.disconnect()


# ── Item 2: Fail-Closed Fencing, Lock Ordering, & Reclaim Heartbeat Race ─────


@pytest.mark.asyncio
async def test_item2_assert_run_ownership_fail_closed_and_store_contract(tmp_path: Path) -> None:
    """Fencing fails closed on missing/mismatched/accepted runs, DB errors, and non-fenced stores."""
    from core.messages.ownership import (
        ExecutionOwnership,
        ExecutionOwnershipLostError,
        SessionFencedMessageStore,
    )
    from core.session.repository import SessionRepository
    from core.storage.factory import build_database_adapter
    from core.storage.migration import MigrationManager

    db = build_database_adapter(f"sqlite+aiosqlite:///{tmp_path / 'item2_fence.db'}")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC).isoformat()
        await db.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            {
                "id": "u1",
                "username": "u1",
                "password_hash": "x",
                "role": "user",
                "created_at": now,
                "updated_at": now,
            },
        )
        sessions = SessionRepository(db)
        from core.runtime.runs import AgentRunRepository

        runs = AgentRunRepository(db)
        sid_a = "web_item2a00001"
        sid_b = "web_item2b00001"
        await sessions.get_or_create(as_chat_session_id(sid_a), user_id="u1")
        await sessions.get_or_create(as_chat_session_id(sid_b), user_id="u1")
        store = DbMessageStore(sessions)

        # Seed one baseline message for update/merge tests.
        base_msg = UnifiedMessage(
            id="msg_base_1",
            session_id=sid_a,
            message_type=MessageType.USER_INPUT,
            content="hello",
            display_content="hello",
            message_index=0,
        )
        await store.append(base_msg)
        rev0 = await store.history_revision(sid_a)

        # 1. Missing run_id row must fail closed.
        missing_tok = ExecutionOwnership(
            session_id=sid_a, run_id="arun_nonexistent", occupancy_id="occ_1", generation=1
        )
        with pytest.raises(ExecutionOwnershipLostError):
            await store.append(
                UnifiedMessage(
                    id="msg_fail_missing",
                    session_id=sid_a,
                    message_type=MessageType.ASSISTANT_RESPONSE,
                    content="bad",
                    message_index=1,
                ),
                expected_ownership=missing_tok,
            )
        assert await store.history_revision(sid_a) == rev0

        # 2. Run in state='accepted' MUST NOT permit ordinary execution writes.
        accepted_run = await runs.start(
            session_id=sid_a,
            user_id="u1",
            project_id=None,
            instance_id="node-1",
            state=AgentRunState.ACCEPTED,
            occupancy_id="occ_acc",
            generation=1,
        )
        acc_tok = ExecutionOwnership(
            session_id=sid_a,
            run_id=accepted_run.run_id,
            occupancy_id="occ_acc",
            generation=1,
        )
        with pytest.raises(ExecutionOwnershipLostError):
            await store.append(
                UnifiedMessage(
                    id="msg_fail_acc",
                    session_id=sid_a,
                    message_type=MessageType.ASSISTANT_RESPONSE,
                    content="should not write while accepted",
                    message_index=1,
                ),
                expected_ownership=acc_tok,
            )
        with pytest.raises(ExecutionOwnershipLostError):
            await store.update_content(sid_a, "msg_base_1", "mutated", expected_ownership=acc_tok)
        with pytest.raises(ExecutionOwnershipLostError):
            await store.merge_metadata(sid_a, "msg_base_1", {"k": "v"}, expected_ownership=acc_tok)
        with pytest.raises(ExecutionOwnershipLostError):
            await store.merge_metadata_many(
                sid_a, ["msg_base_1"], {"k": "v"}, expected_ownership=acc_tok
            )
        assert await store.history_revision(sid_a) == rev0

        # 3. Active running run with wrong session_id / wrong occupancy / wrong generation rejected.
        running_run = await runs.start(
            session_id=sid_a,
            user_id="u1",
            project_id=None,
            instance_id="node-1",
            state=AgentRunState.RUNNING,
            occupancy_id="occ_run",
            generation=2,
        )
        for bad_tok in (
            ExecutionOwnership(
                session_id=sid_b, run_id=running_run.run_id, occupancy_id="occ_run", generation=2
            ),
            ExecutionOwnership(
                session_id=sid_a, run_id=running_run.run_id, occupancy_id="occ_other", generation=2
            ),
            ExecutionOwnership(
                session_id=sid_a, run_id=running_run.run_id, occupancy_id="occ_run", generation=1
            ),
            ExecutionOwnership(
                session_id=sid_a, run_id=running_run.run_id, occupancy_id="", generation=2
            ),
            ExecutionOwnership(
                session_id=sid_a, run_id=running_run.run_id, occupancy_id="occ_run", generation=0
            ),
        ):
            with pytest.raises(ExecutionOwnershipLostError):
                await store.append(
                    UnifiedMessage(
                        id=f"msg_bad_{bad_tok.generation}_{bad_tok.occupancy_id}_{bad_tok.session_id}",
                        session_id=sid_a,
                        message_type=MessageType.ASSISTANT_RESPONSE,
                        content="bad",
                        message_index=1,
                    ),
                    expected_ownership=bad_tok,
                )
        assert await store.history_revision(sid_a) == rev0

        # 4. Matching running token succeeds on all 4 write operations and advances history_revision.
        good_tok = ExecutionOwnership(
            session_id=sid_a, run_id=running_run.run_id, occupancy_id="occ_run", generation=2
        )
        await store.append(
            UnifiedMessage(
                id="msg_good_1",
                session_id=sid_a,
                message_type=MessageType.ASSISTANT_RESPONSE,
                content="ok",
                message_index=1,
            ),
            expected_ownership=good_tok,
        )
        rev1 = await store.history_revision(sid_a)
        assert rev1 == (rev0 or 0) + 1
        assert await store.update_content(
            sid_a, "msg_good_1", "ok updated", expected_ownership=good_tok
        )
        rev2 = await store.history_revision(sid_a)
        assert rev2 == rev1 + 1
        assert await store.merge_metadata(
            sid_a, "msg_good_1", {"a": 1}, expected_ownership=good_tok
        )
        rev3 = await store.history_revision(sid_a)
        assert rev3 == rev2 + 1
        await store.merge_metadata_many(
            sid_a, ["msg_good_1"], {"b": 2}, expected_ownership=good_tok
        )
        rev4 = await store.history_revision(sid_a)
        assert rev4 == rev3 + 1

        # 5. SessionFencedMessageStore must NEVER silently downgrade a store lacking expected_ownership.
        class _LegacyUnfencedStore:
            async def append(self, message: UnifiedMessage) -> None:
                del message

            async def list_for_session(self, session_id: str, *, limit: int | None = None) -> list:
                del session_id, limit
                return []

            async def get_by_id(self, session_id: str, message_id: str) -> None:
                del session_id, message_id
                return None

            async def next_index(self, session_id: str) -> int:
                del session_id
                return 0

            async def merge_metadata(self, session_id: str, message_id: str, patch: dict) -> bool:
                del session_id, message_id, patch
                return True

            async def merge_metadata_many(
                self, session_id: str, message_ids: list[str], patch: dict
            ) -> None:
                del session_id, message_ids, patch

        fenced_legacy = SessionFencedMessageStore(
            _LegacyUnfencedStore(),
            {sid_a: (good_tok, None)},
        )
        with pytest.raises(TypeError, match="expected_ownership"):
            await fenced_legacy.append(
                UnifiedMessage(
                    id="msg_unfenced",
                    session_id=sid_a,
                    message_type=MessageType.ASSISTANT_RESPONSE,
                    content="should fail",
                    message_index=2,
                )
            )

        # 6. Missing agent_runs table MUST raise DB error (never silently allow fenced write).
        await db.execute("DROP TABLE agent_runs")
        with pytest.raises(Exception) as db_exc:
            await store.append(
                UnifiedMessage(
                    id="msg_drop_table",
                    session_id=sid_a,
                    message_type=MessageType.ASSISTANT_RESPONSE,
                    content="should error",
                    message_index=3,
                ),
                expected_ownership=good_tok,
            )
        assert not isinstance(db_exc.value, ExecutionOwnershipLostError)
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_item2_claim_stale_interrupted_skips_run_refreshed_between_select_and_update(
    tmp_path: Path,
) -> None:
    """claim_stale_interrupted must re-check staleness atomically inside UPDATE."""
    from datetime import timedelta

    from core.runtime.runs import AgentRunRepository
    from core.session.repository import SessionRepository
    from core.storage.factory import build_database_adapter
    from core.storage.migration import MigrationManager

    db = build_database_adapter(f"sqlite+aiosqlite:///{tmp_path / 'item2_hb_race.db'}")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC)
        await db.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            {
                "id": "u1",
                "username": "u1",
                "password_hash": "x",
                "role": "user",
                "created_at": now.isoformat(),
                "updated_at": now.isoformat(),
            },
        )
        sessions = SessionRepository(db)
        runs = AgentRunRepository(db)
        sid = "web_hb_race0001"
        await sessions.get_or_create(as_chat_session_id(sid), user_id="u1")
        run = await runs.start(
            session_id=sid,
            user_id="u1",
            project_id=None,
            instance_id="node-a",
            occupancy_id="occ_hb",
            generation=1,
        )
        stale_ts = (now - timedelta(seconds=120)).isoformat()
        await db.execute(
            "UPDATE agent_runs SET heartbeat_at = ? WHERE run_id = ?",
            {"heartbeat_at": stale_ts, "run_id": run.run_id},
        )

        # Intercept right after candidate SELECT in claim_stale_interrupted and refresh heartbeat!
        orig_fetch_all = db.fetch_all

        async def _fetch_all_and_refresh(sql: str, params: dict[str, Any] | None = None):
            rows = await orig_fetch_all(sql, params)
            if "FROM agent_runs" in sql and rows:
                await runs.heartbeat([run.run_id])
            return rows

        db.fetch_all = _fetch_all_and_refresh  # type: ignore[method-assign]
        try:
            claimed = await runs.claim_stale_interrupted(
                instance_id="node-b",
                stale_after_seconds=60,
                reason="heartbeat_expired",
                heartbeat_only=True,
            )
        finally:
            db.fetch_all = orig_fetch_all  # type: ignore[method-assign]

        assert claimed == []
        still_live = await runs.find_by_id(run.run_id)
        assert still_live is not None
        assert still_live.state == AgentRunState.RUNNING
    finally:
        await db.disconnect()


# ── Item 3: Isolated Subagent Execution Ownership Fencing ────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["spawn", "run_subagent", "resume"])
async def test_item3_subagent_reclaim_fences_late_child_write_and_context(
    tmp_path: Path, mode: str
) -> None:
    """Sync, async, and resumed subagents carry isolated ownership and cannot write after reclaim."""
    from core.agents.manager import AgentManager
    from core.agents.models import AgentConfig, SpawnRequest
    from core.agents.registry import RoleProfileRegistry
    from core.agents.runner import QuerySessionSubagentRunner
    from core.messages.context import InMemoryMessageContext
    from core.orchestration.query_session import QuerySession
    from core.runtime.runs import AgentRunRepository
    from core.session.ids import ChatSessionId
    from core.session.repository import SessionRepository
    from core.storage.factory import build_database_adapter
    from core.storage.migration import MigrationManager
    from core.tools.paths import session_scope
    from core.tools.registry import ToolRegistry

    db = build_database_adapter(f"sqlite+aiosqlite:///{tmp_path / f'item3_{mode}.db'}")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC).isoformat()
        await db.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            {
                "id": "u_sub",
                "username": "sub_user",
                "password_hash": "x",
                "role": "user",
                "created_at": now,
                "updated_at": now,
            },
        )
        sessions = SessionRepository(db)
        runs = AgentRunRepository(db)
        parent_sid = "web_subpar00001"
        await sessions.get_or_create(ChatSessionId(parent_sid), user_id="u_sub")

        first_reply = ScriptedLlmClient([LlmScriptStep(content="FIRST_CHILD_DONE")])
        pausable = _PausableLlmClient("LATE_CHILD_ANSWER")
        use_pausable = False

        class _SwitchingLlm:
            async def stream(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
                client = pausable if use_pausable else first_reply
                async for chunk in client.stream(**kwargs):
                    yield chunk

            async def complete(self, **kwargs: Any) -> dict[str, Any]:
                client = pausable if use_pausable else first_reply
                return await client.complete(**kwargs)

        switch_llm = _SwitchingLlm()
        registry = RoleProfileRegistry(
            [
                AgentConfig(
                    agent_id="worker",
                    name="Worker",
                    role="worker",
                    instructions="Do work.",
                    tools=[],
                )
            ]
        )

        def _create_child_session(_agent: Any, _uid: str) -> QuerySession:
            return QuerySession(
                llm=switch_llm,
                model="scripted",
                tool_registry=ToolRegistry(),
                store=DbMessageStore(sessions),
                context=InMemoryMessageContext(),
                config=OrchestrationConfig(),
                storage_root=str(tmp_path / "storage"),
            )

        runner = QuerySessionSubagentRunner(
            registry=registry,
            session_factory=_create_child_session,
            prompt_composer=PromptComposer(),
            storage_root=str(tmp_path / "storage"),
            orchestration_config=OrchestrationConfig(),
        )

        async def _ensure_sub_session(sub_sid: str, req: SpawnRequest) -> None:
            await sessions.get_or_create(
                ChatSessionId(sub_sid),
                user_id=req.user_id,
                project_id=req.project_id,
                parent_session_id=req.parent_session_id,
            )

        manager = AgentManager(
            registry=registry,
            storage_root=str(tmp_path / "storage"),
            runner=runner,
            max_concurrency=2,
            agent_runs=runs,
            session_ensurer=_ensure_sub_session,
            instance_id="inst-sub",
        )
        scope = session_scope("u_sub", parent_sid)

        resume_run_id: str | None = None
        if mode == "resume":
            init_handle = await manager.spawn(
                SpawnRequest(
                    agent_id="worker",
                    task="initial child turn",
                    user_id="u_sub",
                    username="sub_user",
                    parent_session_id=parent_sid,
                    workspace_scope=scope,
                    depth=1,
                )
            )
            init_res = await asyncio.wait_for(init_handle.await_result(), timeout=5.0)
            assert init_res.status == "succeeded"
            assert init_res.summary == "FIRST_CHILD_DONE"
            resume_run_id = init_res.run_id

        use_pausable = True
        events: list[dict[str, Any]] = []

        async def _on_event(ev: dict[str, Any]) -> None:
            events.append(ev)

        if mode in {"spawn", "resume"}:
            handle = await manager.spawn(
                SpawnRequest(
                    agent_id="worker",
                    task="second child turn",
                    user_id="u_sub",
                    username="sub_user",
                    parent_session_id=parent_sid,
                    workspace_scope=scope,
                    depth=1,
                    context_mode="resume" if resume_run_id else "fresh",
                    resume_run_id=resume_run_id,
                ),
                ctx_ports={"on_agent_message": _on_event},
            )
            target_run_id = handle.run_id
            target_session_id = handle.session_id
            wait_coro = handle.await_result()
        else:
            sync_ctx: dict[str, Any] = {
                "user_id": "u_sub",
                "username": "sub_user",
                "session_id": parent_sid,
                "on_agent_message": _on_event,
                "_ports": {"on_agent_message": _on_event},
            }
            wait_task = asyncio.create_task(
                manager.run_subagent(
                    agent_id="worker",
                    task="sync child turn",
                    scope=scope,
                    depth=1,
                    context=sync_ctx,
                )
            )
            await asyncio.wait_for(pausable.entered.wait(), timeout=5.0)
            target_run_id = str(sync_ctx["subagent_run_id"])
            stored_mid = await runs.find_by_id(target_run_id)
            assert stored_mid is not None
            target_session_id = stored_mid.session_id
            wait_coro = wait_task

        await asyncio.wait_for(pausable.entered.wait(), timeout=5.0)

        # Verify child run persisted non-empty isolated occupancy & generation.
        mid_run = await runs.find_by_id(target_run_id)
        assert mid_run is not None
        assert mid_run.occupancy_id
        assert mid_run.generation >= (2 if mode == "resume" else 1)

        # Concurrent second writer targeting the SAME persistent child session must be rejected.
        with pytest.raises((ValueError, RuntimeError)):
            await manager.spawn(
                SpawnRequest(
                    agent_id="worker",
                    task="concurrent clash",
                    user_id="u_sub",
                    username="sub_user",
                    parent_session_id=parent_sid,
                    workspace_scope=scope,
                    depth=1,
                    persistent_session_id=target_session_id,
                )
            )

        # Externally reclaim the subagent run to interrupted + write interruption notice.
        claimed = await runs.claim_instance_interrupted(
            "inst-sub", reason="heartbeat_expired", reclaim_all=True
        )
        assert any(c.run_id == target_run_id for c in claimed)
        await reclaim_interrupted_runs(
            runs,
            DbMessageStore(sessions),
            runs=[c for c in claimed if c.run_id == target_run_id],
            reason="heartbeat_expired",
        )

        # Unpause LLM: stale child executor MUST be fenced!
        pausable.release.set()
        outcome = await asyncio.wait_for(wait_coro, timeout=5.0)

        if mode in {"spawn", "resume"}:
            assert outcome.status == "interrupted"
            assert outcome.summary == ""
        else:
            assert outcome.run.state == AgentRunState.INTERRUPTED
            assert outcome.output == ""

        final_run = await runs.find_by_id(target_run_id)
        assert final_run is not None
        assert final_run.state == AgentRunState.INTERRUPTED

        end_events = [
            ev for ev in events if ev.get("action") == "end" and ev.get("run_id") == target_run_id
        ]
        assert len(end_events) == 1
        assert end_events[0]["status"] == "interrupted"

        # Persisted child transcript AND freshly hydrated QuerySession context must NOT contain
        # LATE_CHILD_ANSWER.
        child_msgs = await DbMessageStore(sessions).list_for_session(target_session_id)
        assert not any("LATE_CHILD_ANSWER" in (m.content or "") for m in child_msgs)
        rehydrated = _create_child_session(None, "u_sub")
        await rehydrated.restore_context_from_db(target_session_id)
        hydrated_msgs = rehydrated._context.get_all(target_session_id)  # noqa: SLF001
        assert not any("LATE_CHILD_ANSWER" in (m.content or "") for m in hydrated_msgs)
    finally:
        pausable.release.set()
        await db.disconnect()


# ── Item 4: Full Ownership of Accepted Runs From Commit Through Termination ──


@pytest.mark.asyncio
async def test_item4_accepted_immediate_cancel_and_direct_task_cancel(tmp_path: Path) -> None:
    """Immediate cancel_turn or direct task.cancel() before first step closes accepted cleanly."""
    second_calls = 0

    class _CountingLlm:
        def __init__(self) -> None:
            self.turn = 0

        async def stream(self, **_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
            nonlocal second_calls
            self.turn += 1
            if self.turn == 1:
                yield {"delta_content": "First answer", "finish_reason": None}
                yield {"delta_content": "", "finish_reason": "stop"}
                return
            second_calls += 1
            yield {"delta_content": "Should never run", "finish_reason": None}
            yield {"delta_content": "", "finish_reason": "stop"}

        async def complete(self, **_kwargs: Any) -> dict[str, Any]:
            return {"content": "First answer", "finish_reason": "stop"}

    # Sub-case A: cancel_turn right after replace_turn (before task's first step)
    rt = await create_headless_runtime(
        llm=_CountingLlm(),
        storage_dir=tmp_path / "item4_imm_cancel",
        include_builtin_tools=False,
    )
    try:
        sid = "web_it4canc0001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        h1 = await rt.submit_turn(session_id=sid, content="Prompt 1")
        await asyncio.wait_for(h1.wait(), timeout=5.0)

        sub = rt.subscribe(sid)
        try:
            h2 = await rt.replace_turn(session_id=sid, message_id=h1.message_id, content="Edited 1")
            # Cancel synchronously before yielding to event loop!
            assert await rt.cancel_turn(sid) is True
            await asyncio.wait_for(h2.wait(), timeout=5.0)
            events: list[dict[str, Any]] = []
            while True:
                try:
                    ev = await sub.get(timeout=0.05)
                    if ev is None:
                        break
                    events.append(ev)
                except TimeoutError:
                    break
        finally:
            sub.close()

        assert second_calls == 0
        runs = await rt.agent_runs.list_for_session(sid)
        rep = next(r for r in runs if r.trigger_source == "replace_turn")
        assert rep.state == AgentRunState.CANCELLED
        assert await rt.agent_runs.list_active() == []
        assert not rt.runtime._active.is_running(sid)  # noqa: SLF001
        cancel_evs = [
            ev
            for ev in events
            if ev["type"] == "run.state"
            and ev.get("run_id") == rep.run_id
            and ev["payload"].get("state") == "cancelled"
        ]
        assert len(cancel_evs) >= 1
    finally:
        await rt.aclose()

    # Sub-case B: direct external h2.task.cancel() before coroutine even enters line 1!
    second_calls = 0
    rt2 = await create_headless_runtime(
        llm=_CountingLlm(),
        storage_dir=tmp_path / "item4_task_cancel",
        include_builtin_tools=False,
    )
    try:
        sid = "web_it4tcnc0001"
        await rt2.sessions.get_or_create(as_chat_session_id(sid), user_id=rt2.actor.user_id)
        h1 = await rt2.submit_turn(session_id=sid, content="Prompt 1")
        await asyncio.wait_for(h1.wait(), timeout=5.0)

        h2 = await rt2.replace_turn(session_id=sid, message_id=h1.message_id, content="Edited 2")
        h2.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(h2.wait(), timeout=5.0)

        assert second_calls == 0
        runs = await rt2.agent_runs.list_for_session(sid)
        rep = next(r for r in runs if r.trigger_source == "replace_turn")
        assert rep.state == AgentRunState.CANCELLED
        assert await rt2.agent_runs.list_active() == []
        assert not rt2.runtime._active.is_running(sid)  # noqa: SLF001
    finally:
        await rt2.aclose()


@pytest.mark.asyncio
async def test_item4_accepted_before_run_reject_and_model_preview_error(tmp_path: Path) -> None:
    """before_run=False and preview_resolved_model errors close accepted run with its real run_id."""
    llm = ScriptedLlmClient([LlmScriptStep(content="Turn 1 done")])
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "item4_before_run",
        include_builtin_tools=False,
    )
    try:
        sid = "web_it4bfr00001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        h1 = await rt.submit_turn(session_id=sid, content="Original")
        await asyncio.wait_for(h1.wait(), timeout=5.0)

        # Sub-case A: before_run returns False (without cancel) -> failed + real accepted_run_id.
        async def _reject_before_run(_ctx: dict[str, Any]) -> bool:
            return False

        sub = rt.subscribe(sid)
        try:
            h2 = await rt.runtime.replace_turn(
                actor=rt.actor,
                session_id=sid,
                message_id=h1.message_id,
                content="Rejected edit",
                before_run=_reject_before_run,
            )
            await asyncio.wait_for(h2.wait(), timeout=5.0)
            events: list[dict[str, Any]] = []
            while True:
                try:
                    ev = await sub.get(timeout=0.05)
                    if ev is None:
                        break
                    events.append(ev)
                except TimeoutError:
                    break
        finally:
            sub.close()

        runs = await rt.agent_runs.list_for_session(sid)
        rep = next(r for r in runs if r.trigger_source == "replace_turn")
        assert rep.state == AgentRunState.FAILED
        assert "before_run" in (rep.outcome_reason or "")
        assert await rt.agent_runs.list_active() == []
        failed_evs = [
            ev
            for ev in events
            if ev["type"] == "run.state"
            and ev.get("run_id") == rep.run_id
            and ev["payload"].get("state") == "failed"
        ]
        assert len(failed_evs) == 1

        # Sub-case B: preview_resolved_model raises -> failed with real accepted_run_id.
        qs = rt.runtime.get_or_attach_query_session(sid, user_id=rt.actor.user_id)
        orig_preview = qs.preview_resolved_model

        async def _boom_preview(**_kwargs: Any) -> Any:
            from core.llm.errors import NoModelAvailableError

            raise NoModelAvailableError("no platform model configured")

        qs.preview_resolved_model = _boom_preview  # type: ignore[method-assign]
        sub2 = rt.subscribe(sid)
        try:
            h3 = await rt.replace_turn(
                session_id=sid,
                message_id=h2.message_id,
                content="Preview error edit",
            )
            await asyncio.wait_for(h3.wait(), timeout=5.0)
            events2: list[dict[str, Any]] = []
            while True:
                try:
                    ev = await sub2.get(timeout=0.05)
                    if ev is None:
                        break
                    events2.append(ev)
                except TimeoutError:
                    break
        finally:
            qs.preview_resolved_model = orig_preview  # type: ignore[method-assign]
            sub2.close()

        runs_after = await rt.agent_runs.list_for_session(sid)
        rep3 = next(r for r in runs_after if r.user_message_id == h3.message_id)
        assert rep3.state == AgentRunState.FAILED
        assert "no_model_available" in (rep3.outcome_reason or "")
        assert await rt.agent_runs.list_active() == []
        failed_evs3 = [
            ev
            for ev in events2
            if ev["type"] == "run.state"
            and ev.get("run_id") == rep3.run_id
            and ev["payload"].get("state") == "failed"
        ]
        assert len(failed_evs3) == 1
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_item4_accepted_owner_cas_reclaim_race_and_active_guards(tmp_path: Path) -> None:
    """Owner-only accepted CAS, fork/activity active checks, activation race, and DB unconfirmed."""
    from core.auth.repository import UserRepository
    from core.projects.repository import ProjectRepository
    from core.runtime.activity import resolve_session_activity
    from core.session.fork import SessionForkError, SessionForkRequest, SessionForkService

    llm = ScriptedLlmClient([LlmScriptStep(content="Initial reply")])
    rt = await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "item4_cas",
        include_builtin_tools=False,
    )
    try:
        from core.projects.models import Project, ProjectRole

        projects_repo = ProjectRepository(rt.db)
        proj = Project(
            id="proj_it4cas01",
            name="Fork Busy Check",
            slug="fork-busy-check",
            owner_id=rt.actor.user_id,
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        await projects_repo.create(proj)
        await projects_repo.add_member(proj.id, rt.actor.user_id, ProjectRole.OWNER)
        sid = "web_012345abcdef"
        await rt.sessions.get_or_create(
            as_chat_session_id(sid), user_id=rt.actor.user_id, project_id=proj.id
        )
        h1 = await rt.submit_turn(session_id=sid, content="Seed turn", project_id=proj.id)
        await asyncio.wait_for(h1.wait(), timeout=5.0)

        # 1. Start an accepted run owned by occ_owner / gen=5
        acc = await rt.agent_runs.start(
            session_id=sid,
            user_id=rt.actor.user_id,
            project_id=proj.id,
            instance_id="headless",
            state=AgentRunState.ACCEPTED,
            occupancy_id="occ_owner",
            generation=5,
        )

        # 2. Activity & fork MUST treat accepted as active!
        assert (
            resolve_session_activity(
                run_state=AgentRunState.ACCEPTED.value,
                pending_permission=False,
                pending_ui_kind=None,
            )
            == "running"
        )
        msgs = await DbMessageStore(rt.sessions).list_for_session(sid)
        assistant_msg = next(m for m in msgs if m.message_type == MessageType.ASSISTANT_RESPONSE)

        async def _not_busy(_sid: str) -> bool:
            return False

        fork_svc = SessionForkService(
            sessions=rt.sessions,
            users=UserRepository(rt.db),
            projects=ProjectRepository(rt.db),
            is_busy=_not_busy,
            runs=rt.agent_runs,
        )
        with pytest.raises(SessionForkError) as fork_exc:
            await fork_svc.fork(
                sid,
                rt.actor.user_id,
                SessionForkRequest(
                    through_message_id=assistant_msg.id,
                    new_session_id="web_fedcba543210",
                ),
            )
        assert fork_exc.value.code == "source_busy"

        # 3. Wrong owner CANNOT activate or finalize_accepted.
        assert (
            await rt.agent_runs.activate(
                acc.run_id,
                instance_id="headless",
                occupancy_id="occ_intruder",
                generation=5,
            )
            is None
        )
        wrong_fin = await rt.agent_runs.finalize_accepted(
            acc.run_id,
            occupancy_id="occ_intruder",
            generation=5,
            state=AgentRunState.CANCELLED,
            outcome_reason="wrong_owner",
        )
        assert wrong_fin is not None
        assert wrong_fin.transitioned is False
        assert wrong_fin.state == AgentRunState.ACCEPTED

        # 4. Right owner activates accepted -> running; subsequent finalize_accepted CANNOT touch it.
        activated = await rt.agent_runs.activate(
            acc.run_id,
            instance_id="headless",
            occupancy_id="occ_owner",
            generation=5,
        )
        assert activated is not None and activated.state == AgentRunState.RUNNING
        late_early_cleanup = await rt.agent_runs.finalize_accepted(
            acc.run_id,
            occupancy_id="occ_owner",
            generation=5,
            state=AgentRunState.FAILED,
            outcome_reason="stale_cleanup",
        )
        assert late_early_cleanup is not None
        assert late_early_cleanup.transitioned is False
        assert late_early_cleanup.state == AgentRunState.RUNNING
        still = await rt.agent_runs.find_by_id(acc.run_id)
        assert still is not None and still.state == AgentRunState.RUNNING
        await rt.agent_runs.finalize(acc.run_id, state=AgentRunState.DONE)

        # 5. Activation vs external reclaim race: reaper flips accepted -> interrupted before
        # executor activates; executor projects interrupted without overwriting DB or calling LLM.
        llm_calls_before = llm._index  # noqa: SLF001

        async def _reclaim_during_before_run(_ctx: dict[str, Any]) -> bool:
            claimed = await rt.agent_runs.claim_instance_interrupted(
                "headless", reason="heartbeat_expired", reclaim_all=True
            )
            assert len(claimed) == 1
            await reclaim_interrupted_runs(
                rt.agent_runs,
                DbMessageStore(rt.sessions),
                runs=claimed,
                reason="heartbeat_expired",
            )
            return True

        h_race = await rt.runtime.replace_turn(
            actor=rt.actor,
            session_id=sid,
            message_id=h1.message_id,
            content="Reclaim beat activation",
            before_run=_reclaim_during_before_run,
        )
        await asyncio.wait_for(h_race.wait(), timeout=5.0)
        assert llm._index == llm_calls_before  # noqa: SLF001
        runs_race = await rt.agent_runs.list_for_session(sid)
        raced_run = next(r for r in runs_race if r.user_message_id == h_race.message_id)
        assert raced_run.state == AgentRunState.INTERRUPTED
        # Interruption notice was written exactly once (not duplicated by executor).
        visible_race = [
            m for m in await DbMessageStore(rt.sessions).list_for_session(sid) if is_user_visible(m)
        ]
        err_notices = [
            m
            for m in visible_race
            if m.message_type == MessageType.SYSTEM and m.display_style == DisplayStyle.ERROR
        ]
        assert len(err_notices) == 1

        # 6. Unconfirmable DB during finalize_accepted emits runtime_unavailable.
        unconfirmed_events: list[Any] = []

        async def _collect(ev: Any) -> None:
            unconfirmed_events.append(ev)

        orig_fin_acc = rt.agent_runs.finalize_accepted

        async def _db_down(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("db offline")

        rt.agent_runs.finalize_accepted = _db_down  # type: ignore[method-assign]
        try:
            res_unconf = await rt.runtime._turn_executor.finalize_accepted_run(  # noqa: SLF001
                "arun_db_down",
                chat_id=sid,
                occupancy_id="occ_x",
                generation=1,
                state=AgentRunState.CANCELLED,
                outcome_reason="cancelled",
                send=_collect,
            )
            assert res_unconf is not None and res_unconf.persisted is False
            assert len(unconfirmed_events) == 1
            ev_dict = unconfirmed_events[0].model_dump(mode="json")
            assert ev_dict["payload"]["state"] == "failed"
            assert ev_dict["payload"]["error"]["code"] == "runtime_unavailable"
        finally:
            rt.agent_runs.finalize_accepted = orig_fin_acc  # type: ignore[method-assign]

        # 7. Cancellation raised inside cancel_turn_jobs AFTER DB commit cleans up accepted row!
        class _CancellingController:
            def list_active_jobs(self, scope: Any, message: UnifiedMessage) -> list[JobRef]:
                del scope, message
                return [JobRef(job_id="j1", kind="hpc")]

            async def cancel_turn_jobs(
                self,
                scope: Any,
                message: UnifiedMessage,
                *,
                user_id: str,
                project_id: str | None = None,
            ) -> tuple[list[JobRef], list[JobRef]]:
                del scope, message, user_id, project_id
                raise asyncio.CancelledError()

        rt.runtime._job_controller = _CancellingController()  # type: ignore[assignment]
        with pytest.raises(asyncio.CancelledError):
            await rt.replace_turn(
                session_id=sid,
                message_id=h_race.message_id,
                content="Cancelled mid apply",
            )
        assert await rt.agent_runs.list_active() == []
        runs_after = await rt.agent_runs.list_for_session(sid)
        cancelled_rep = next(
            r
            for r in runs_after
            if r.trigger_source == "replace_turn" and r.run_id != raced_run.run_id
        )
        assert cancelled_rep.state == AgentRunState.CANCELLED
        assert not rt.runtime._active.is_running(sid)  # noqa: SLF001
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_item3_persistent_subagent_concurrent_writer_rejected_and_fresh_token(
    tmp_path: Path,
) -> None:
    """Persistent child session rejects a second concurrent writer and allocates a fresh token on resume."""
    from core.agents import AgentConfig
    from core.agents.models import SpawnRequest
    from core.tools.paths import user_scope

    started = asyncio.Event()
    release = asyncio.Event()

    class _PausableChildLlm:
        def __init__(self) -> None:
            self.calls = 0

        async def stream(
            self,
            messages: Any,
            *,
            model: str,
            tools: Any = None,
            **kwargs: Any,
        ) -> AsyncIterator[Any]:
            del messages, model, tools, kwargs
            self.calls += 1
            if self.calls == 1:
                started.set()
                await release.wait()
                yield {"delta_content": "child turn 1", "finish_reason": None}
                yield {"delta_content": "", "finish_reason": "stop"}
            else:
                yield {"delta_content": "child turn 2", "finish_reason": None}
                yield {"delta_content": "", "finish_reason": "stop"}

    rt = await create_headless_runtime(
        llm=ScriptedLlmClient([LlmScriptStep(content="parent")]),
        subagent_llm=_PausableChildLlm(),
        storage_dir=tmp_path / "item3_concurrent_sub",
        include_builtin_tools=False,
        agents=[
            AgentConfig(
                agent_id="persist_worker",
                name="Persist Worker",
                role="worker",
                instructions="Reply concisely.",
                tools=[],
            )
        ],
    )
    try:
        parent_sid = "web_it3par00001"
        child_sid = "web_sub_persist_01"
        await rt.sessions.get_or_create(as_chat_session_id(parent_sid), user_id=rt.actor.user_id)

        h1 = await rt.agent_manager.spawn(
            SpawnRequest(
                agent_id="persist_worker",
                task="first pass",
                user_id=rt.actor.user_id,
                username=rt.actor.username,
                workspace_scope=user_scope(rt.actor.user_id),
                parent_session_id=parent_sid,
                persistent_session_id=child_sid,
            )
        )
        await asyncio.wait_for(started.wait(), timeout=5.0)

        # Second concurrent writer targeting the same persistent child session MUST be rejected.
        with pytest.raises(RuntimeError, match="already running|busy|active"):
            await rt.agent_manager.spawn(
                SpawnRequest(
                    agent_id="persist_worker",
                    task="conflicting concurrent pass",
                    user_id=rt.actor.user_id,
                    username=rt.actor.username,
                    workspace_scope=user_scope(rt.actor.user_id),
                    parent_session_id=parent_sid,
                    persistent_session_id=child_sid,
                )
            )

        release.set()
        res1 = await asyncio.wait_for(h1.await_result(), timeout=5.0)
        assert res1.status == "succeeded"

        # Resuming the persistent child session gets a fresh occupancy_id & higher generation.
        h2 = await rt.agent_manager.spawn(
            SpawnRequest(
                agent_id="persist_worker",
                task="second pass",
                user_id=rt.actor.user_id,
                username=rt.actor.username,
                workspace_scope=user_scope(rt.actor.user_id),
                parent_session_id=parent_sid,
                persistent_session_id=child_sid,
            )
        )
        res2 = await asyncio.wait_for(h2.await_result(), timeout=5.0)
        assert res2.status == "succeeded"

        run1 = await rt.agent_runs.find_by_id(h1.run_id)
        run2 = await rt.agent_runs.find_by_id(h2.run_id)
        assert run1 is not None and run2 is not None
        assert run1.occupancy_id and run2.occupancy_id
        assert run2.occupancy_id != run1.occupancy_id
        assert run2.generation > run1.generation >= 1
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_item4_duplicate_confirm_external_controller_error_and_unconfirmable_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover duplicate confirm, external cancel controller failure, and unconfirmable DB commit."""
    from core.orchestration.turn_replace import JobRef, ReplaceTurnError
    from core.runtime.events import StreamEventType

    class _ExplodingJobController:
        def list_active_jobs(self, scope: Any, message: Any) -> list[JobRef]:
            del scope, message
            return [JobRef(job_id="job_ext_1", kind="hpc")]

        async def cancel_turn_jobs(
            self, scope: Any, message: Any, *, user_id: str, project_id: str | None = None
        ) -> tuple[list[JobRef], list[JobRef]]:
            del scope, message, user_id, project_id
            raise RuntimeError("external hpc controller unavailable")

    rt = await create_headless_runtime(
        llm=ScriptedLlmClient(
            [
                LlmScriptStep(content="initial answer"),
                LlmScriptStep(content="replaced answer after controller error"),
                LlmScriptStep(content="should not be called on unconfirmable cancel"),
            ]
        ),
        storage_dir=tmp_path / "item4_extra_cases",
        include_builtin_tools=False,
        job_controller=_ExplodingJobController(),
    )
    try:
        sid = "web_it4extra001"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)
        h0 = await rt.submit_turn(session_id=sid, content="Original prompt")
        await asyncio.wait_for(h0.wait(), timeout=5.0)

        # 1. External controller exception preserves committed history, emits cancel_failures,
        # keeps pending_ops on agent_runs, and completes the replacement turn.
        preview = await rt.preview_replace_turn(session_id=sid, message_id=h0.message_id)
        sub = rt.subscribe(sid)
        try:
            h1 = await rt.replace_turn(
                session_id=sid,
                message_id=preview.target_message_id,
                content="Edited prompt with controller error",
                expected_history_revision=preview.history_revision,
                expected_turn_generation=preview.turn_generation,
            )
            await asyncio.wait_for(h1.wait(), timeout=5.0)
            drained: list[dict[str, Any]] = []
            while True:
                try:
                    ev = await sub.get(timeout=0.05)
                except TimeoutError:
                    break
                if ev is None:
                    break
                drained.append(ev)
        finally:
            sub.close()

        replaced_evs = [e for e in drained if e.get("type") == StreamEventType.TURN_REPLACED.value]
        assert len(replaced_evs) == 1
        assert replaced_evs[0]["payload"]["cancel_failures"][0]["job_id"] == "job_ext_1"

        runs = await rt.agent_runs.list_for_session(sid)
        rep1 = next(r for r in runs if r.trigger_source == "replace_turn")
        assert rep1.state == AgentRunState.DONE
        assert rep1.pending_ops is not None
        assert rep1.pending_ops["cancel_failures"][0]["job_id"] == "job_ext_1"

        # 2. Duplicate confirmation with the stale preview version MUST be rejected cleanly!
        with pytest.raises(ReplaceTurnError) as dup_exc:
            await rt.replace_turn(
                session_id=sid,
                message_id=preview.target_message_id,
                content="Duplicate confirmation",
                expected_history_revision=preview.history_revision,
                expected_turn_generation=preview.turn_generation,
            )
        assert dup_exc.value.code in {"source_changed", "not_latest_user_message"}

        # 3. Unconfirmable DB commit during accepted cancellation reports runtime_unavailable
        # and leaves accepted row recoverable with an explainable notice on restart!
        preview2 = await rt.preview_replace_turn(session_id=sid, message_id=h1.message_id)
        orig_finalize_accepted = rt.agent_runs.finalize_accepted

        async def _broken_finalize_accepted(*args: Any, **kwargs: Any) -> Any:
            del args, kwargs
            raise RuntimeError("simulated db outage during finalize_accepted")

        monkeypatch.setattr(rt.agent_runs, "finalize_accepted", _broken_finalize_accepted)
        sub2 = rt.subscribe(sid)
        try:
            h2 = await rt.replace_turn(
                session_id=sid,
                message_id=preview2.target_message_id,
                content="Edited then DB outage on cancel",
                expected_history_revision=preview2.history_revision,
                expected_turn_generation=preview2.turn_generation,
            )
            await rt.cancel_turn(sid, reason="user_cancelled", occupancy_id=h2.occupancy_id)
            await asyncio.wait_for(h2.wait(), timeout=5.0)
            drained2: list[dict[str, Any]] = []
            while True:
                try:
                    ev = await sub2.get(timeout=0.05)
                except TimeoutError:
                    break
                if ev is None:
                    break
                drained2.append(ev)
        finally:
            sub2.close()
            monkeypatch.setattr(rt.agent_runs, "finalize_accepted", orig_finalize_accepted)

        unavail_evs = [
            e
            for e in drained2
            if e.get("type") == StreamEventType.RUN_STATE.value
            and (e.get("payload") or {}).get("state") == "failed"
            and ((e.get("payload") or {}).get("error") or {}).get("code") == "runtime_unavailable"
        ]
        assert len(unavail_evs) == 1

        # DB still holds the unconfirmed accepted row; restart recovery marks it interrupted
        # with one explainable recovery notice.
        still_active = await rt.agent_runs.list_active()
        assert len(still_active) == 1
        assert still_active[0].state == AgentRunState.ACCEPTED
        reclaimed = await rt.recover_interrupted_runs(reclaim_all=True, reason="process_restart")
        assert reclaimed == 1
        recovered_row = await rt.agent_runs.find_by_id(still_active[0].run_id)
        assert recovered_row is not None and recovered_row.state == AgentRunState.INTERRUPTED
        msgs_final = await DbMessageStore(rt.sessions).list_for_session(sid)
        recovery_notices = [
            m
            for m in msgs_final
            if m.message_type == MessageType.SYSTEM
            and isinstance((m.metadata or {}).get("data"), dict)
            and (m.metadata["data"].get("run_id") == still_active[0].run_id)
            and (m.metadata["data"].get("error_code") == "run_interrupted")
        ]
        assert len(recovery_notices) == 1
    finally:
        await rt.aclose()


# ── Item 5: Capabilities Derived Strictly From Verified Providers ────────────


@pytest.mark.asyncio
async def test_item5_capabilities_derived_strictly_from_verified_providers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rejected providers & smuggled extra_ports must NEVER synthesize built-in capabilities."""

    class _InvalidHpcProvider:
        def __init__(self, config: Any | None = None) -> None:
            self.config = config
            self.closed = 0

        async def aclose(self) -> None:
            self.closed += 1

    class _ValidTaggedHpcProvider(_FakeHpcClient):
        def __init__(self, tag: str = "ext") -> None:
            self.tag = tag
            self.closed = 0
            self.calls: list[str] = []

        async def fetch_log(self, handle: Any, *, tail_kb: int = 64) -> str:
            del tail_kb
            self.calls.append(str(handle))
            return f"status:{self.tag}:{handle}"

        async def close(self) -> None:
            self.closed += 1

        async def aclose(self) -> None:
            self.closed += 1

    class _CustomMetricsProvider:
        def __init__(self, config: Any | None = None) -> None:
            self.config = config
            self.closed = 0

        async def aclose(self) -> None:
            self.closed += 1

    class _HpcInvokeProbeTool(_JobSchedulerRequiredTool):
        def __init__(self, services: ToolServices | None = None) -> None:
            self._services = services

        async def call(
            self, parameters: dict[str, Any], ctx: ToolExecutionContext
        ) -> AsyncIterator[ToolOutput]:
            del parameters
            client = (self._services.hpc_client if self._services else None) or (
                ctx.tool_services.hpc_client
            )
            assert client is not None
            res = await client.fetch_log("job_probe_1")
            yield ToolOutput(summary=str(res), details=str(res))

    invalid_instances: list[_InvalidHpcProvider] = []
    metrics_instances: list[_CustomMetricsProvider] = []

    def _bad_hpc_factory(config: Any | None = None) -> _InvalidHpcProvider:
        inst = _InvalidHpcProvider(config=config)
        invalid_instances.append(inst)
        return inst

    def _metrics_factory(config: Any | None = None) -> _CustomMetricsProvider:
        inst = _CustomMetricsProvider(config=config)
        metrics_instances.append(inst)
        return inst

    # Case 1: Invalid hpc extension (on_error="skip") + reserved capability-name extension
    # ("job_scheduler") with NO default hpc_client + smuggled extra_ports ->
    # custom_hpc_probe MUST be excluded on BOTH main agent and subagent!
    reserved_instances: list[_InvalidHpcProvider] = []

    def _reserved_cap_factory(config: Any | None = None) -> _InvalidHpcProvider:
        inst = _InvalidHpcProvider(config=config)
        reserved_instances.append(inst)
        return inst

    _patch_provider_entry_points(
        monkeypatch,
        [
            _FakeEntryPoint(
                name="hpc",
                value="broken:InvalidHpc",
                group=PROVIDER_ENTRY_POINT_GROUP,
                target=_bad_hpc_factory,
            ),
            _FakeEntryPoint(
                name="job_scheduler",
                value="broken:FakeCap",
                group=PROVIDER_ENTRY_POINT_GROUP,
                target=_reserved_cap_factory,
            ),
            _FakeEntryPoint(
                name="custom_metrics",
                value="good:CustomMetrics",
                group=PROVIDER_ENTRY_POINT_GROUP,
                target=_metrics_factory,
            ),
        ],
    )
    from core.agents import AgentConfig
    from core.agents.models import InvocationOverlay, SpawnRequest

    rt_bad = await create_headless_runtime(
        llm=ScriptedLlmClient([LlmScriptStep(content="ok")]),
        subagent_llm=ScriptedLlmClient([LlmScriptStep(content="sub done")]),
        storage_dir=tmp_path / "item5_bad_hpc",
        include_builtin_tools=False,
        extra_tools=[_HpcInvokeProbeTool()],
        extra_ports={
            "hpc": object(),
            "hpc_client": object(),
            "job_scheduler": object(),
            "custom_extra": "kept",
        },
        agents=[
            AgentConfig(
                agent_id="hpc_worker",
                name="HPC Worker",
                role="worker",
                instructions="Check HPC probe.",
                tools=["custom_hpc_probe"],
            )
        ],
        provider_extensions_policy=ProviderExtensionPolicy(
            enabled=True,
            on_conflict="override",
            on_error="skip",
        ),
    )
    try:
        sid = "web_it5bad00001"
        await rt_bad.sessions.get_or_create(as_chat_session_id(sid), user_id=rt_bad.actor.user_id)
        qs = rt_bad.runtime.get_or_attach_query_session(sid, user_id=rt_bad.actor.user_id)
        assert rt_bad.hpc_client is None
        assert qs._registry.get("custom_hpc_probe") is None  # noqa: SLF001
        assert qs._execution_spec is not None  # noqa: SLF001
        assert qs._execution_spec.unavailable_tools == (  # noqa: SLF001
            ("custom_hpc_probe", ("job_scheduler",)),
        )
        # Rejected built-in slots must NOT leak into session ports, while valid custom extensions do.
        assert "hpc" not in qs._ports  # noqa: SLF001
        assert "hpc_client" not in qs._ports  # noqa: SLF001
        assert "job_scheduler" not in qs._ports  # noqa: SLF001
        assert qs._ports.get("custom_metrics") is metrics_instances[-1]  # noqa: SLF001
        assert qs._ports.get("custom_extra") == "kept"  # noqa: SLF001
        assert "hpc" in rt_bad.bound_providers.rejected_slots
        assert "job_scheduler" in rt_bad.bound_providers.rejected_slots

        # Subagent parity: invalid hpc + smuggled overlay extra_ports also excludes custom_hpc_probe!
        captured_sub_spec: list[Any] = []
        orig_apply = __import__(
            "core.agents.runner", fromlist=["_apply_execution_spec"]
        )._apply_execution_spec
        import core.agents.runner as runner_mod

        def _spy_apply(session_obj: Any, spec: Any, **kw: Any) -> None:
            captured_sub_spec.append((session_obj, spec))
            orig_apply(session_obj, spec, **kw)

        monkeypatch.setattr(runner_mod, "_apply_execution_spec", _spy_apply)
        from core.tools.paths import user_scope

        handle_sub = await rt_bad.agent_manager.spawn(
            SpawnRequest(
                agent_id="hpc_worker",
                task="check tools",
                user_id=rt_bad.actor.user_id,
                username=rt_bad.actor.username,
                workspace_scope=user_scope(rt_bad.actor.user_id),
                parent_session_id=sid,
                overlay=InvocationOverlay(
                    extra_ports={"hpc": object(), "hpc_client": object(), "job_scheduler": object()}
                ),
            )
        )
        await asyncio.wait_for(handle_sub.await_result(), timeout=5.0)
        assert len(captured_sub_spec) == 1
        sub_session, sub_spec = captured_sub_spec[0]
        assert "hpc" not in sub_session._ports  # noqa: SLF001
        assert sub_session._ports.get("custom_metrics") is metrics_instances[-1]  # noqa: SLF001
        assert all(t.name != "custom_hpc_probe" for t in sub_spec.tools)
        assert sub_spec.unavailable_tools == (("custom_hpc_probe", ("job_scheduler",)),)
        monkeypatch.setattr(runner_mod, "_apply_execution_spec", orig_apply)
    finally:
        await rt_bad.aclose()
    # Even rejected constructed providers and valid custom provider are closed exactly ONCE.
    assert invalid_instances[-1].closed == 1
    assert reserved_instances[-1].closed == 1
    assert metrics_instances[-1].closed == 1

    # Case 2: Invalid hpc extension (on_error="skip") WITH valid default hpc_client ->
    # preserves default hpc_client, admits probe tool, and invokes default client.
    default_hpc = _ValidTaggedHpcProvider(tag="default")
    rt_keep = await create_headless_runtime(
        llm=ScriptedLlmClient(
            [
                LlmScriptStep(
                    content="",
                    tool_calls=[
                        {
                            "id": "call_probe_def",
                            "type": "function",
                            "function": {"name": "custom_hpc_probe", "arguments": "{}"},
                        }
                    ],
                ),
                LlmScriptStep(content="done default"),
            ]
        ),
        storage_dir=tmp_path / "item5_keep_default",
        include_builtin_tools=False,
        hpc_client=default_hpc,
        extra_tools=[_HpcInvokeProbeTool(services=ToolServices(hpc_client=default_hpc))],
        provider_extensions_policy=ProviderExtensionPolicy(
            enabled=True,
            on_conflict="override",
            on_error="skip",
        ),
    )
    try:
        sid = "web_it5def00001"
        await rt_keep.sessions.get_or_create(as_chat_session_id(sid), user_id=rt_keep.actor.user_id)
        assert rt_keep.hpc_client is default_hpc
        h = await rt_keep.submit_turn(session_id=sid, content="probe default hpc")
        await asyncio.wait_for(h.wait(), timeout=5.0)
        assert default_hpc.calls == ["job_probe_1"]
        msgs = await DbMessageStore(rt_keep.sessions).list_for_session(sid)
        assert any("status:default:job_probe_1" in (m.content or "") for m in msgs)
    finally:
        await rt_keep.aclose()
    assert invalid_instances[-1].closed == 1

    # Case 3: Invalid hpc extension with on_error="raise" -> fails closed with TypeError
    # AND closes the already-constructed invalid provider exactly ONCE!
    before_raise_count = len(invalid_instances)
    with pytest.raises(TypeError, match="HpcClient"):
        await create_headless_runtime(
            llm=ScriptedLlmClient([LlmScriptStep(content="ok")]),
            storage_dir=tmp_path / "item5_raise",
            include_builtin_tools=False,
            provider_extensions_policy=ProviderExtensionPolicy(
                enabled=True,
                on_conflict="override",
                on_error="raise",
            ),
        )
    assert len(invalid_instances) == before_raise_count + 1
    assert invalid_instances[-1].closed == 1

    # Case 4: Valid third-party hpc override -> replaces default, admitted, invoked, closed ONCE.
    valid_ext_instances: list[_ValidTaggedHpcProvider] = []

    def _good_hpc_factory(config: Any | None = None) -> _ValidTaggedHpcProvider:
        del config
        inst = _ValidTaggedHpcProvider(tag="third_party")
        valid_ext_instances.append(inst)
        return inst

    _patch_provider_entry_points(
        monkeypatch,
        [
            _FakeEntryPoint(
                name="hpc",
                value="good:ValidHpc",
                group=PROVIDER_ENTRY_POINT_GROUP,
                target=_good_hpc_factory,
            )
        ],
    )
    rt_override = await create_headless_runtime(
        llm=ScriptedLlmClient(
            [
                LlmScriptStep(
                    content="",
                    tool_calls=[
                        {
                            "id": "call_probe_ext",
                            "type": "function",
                            "function": {"name": "custom_hpc_probe", "arguments": "{}"},
                        }
                    ],
                ),
                LlmScriptStep(content="done ext"),
            ]
        ),
        subagent_llm=ScriptedLlmClient(
            [
                LlmScriptStep(
                    content="",
                    tool_calls=[
                        {
                            "id": "call_sub_probe_ext",
                            "type": "function",
                            "function": {"name": "custom_hpc_probe", "arguments": "{}"},
                        }
                    ],
                ),
                LlmScriptStep(content="sub done ext"),
            ]
        ),
        storage_dir=tmp_path / "item5_override",
        include_builtin_tools=False,
        hpc_client=_ValidTaggedHpcProvider(tag="replaced_default"),
        extra_tools=[_HpcInvokeProbeTool()],
        agents=[
            AgentConfig(
                agent_id="hpc_worker",
                name="HPC Worker",
                role="worker",
                instructions="Run HPC probe.",
                tools=["custom_hpc_probe"],
            )
        ],
        provider_extensions_policy=ProviderExtensionPolicy(
            enabled=True,
            on_conflict="override",
            on_error="raise",
        ),
    )
    try:
        sid = "web_it5ext00001"
        await rt_override.sessions.get_or_create(
            as_chat_session_id(sid), user_id=rt_override.actor.user_id
        )
        assert rt_override.hpc_client is valid_ext_instances[0]
        h = await rt_override.submit_turn(session_id=sid, content="probe ext hpc")
        await asyncio.wait_for(h.wait(), timeout=5.0)
        assert valid_ext_instances[0].calls == ["job_probe_1"]
        msgs = await DbMessageStore(rt_override.sessions).list_for_session(sid)
        assert any("status:third_party:job_probe_1" in (m.content or "") for m in msgs)

        # Subagent also invokes the exact same bound third-party HpcClient instance!
        sub_h = await rt_override.agent_manager.spawn(
            SpawnRequest(
                agent_id="hpc_worker",
                task="probe from subagent",
                user_id=rt_override.actor.user_id,
                username=rt_override.actor.username,
                workspace_scope=user_scope(rt_override.actor.user_id),
                parent_session_id=sid,
            )
        )
        sub_res = await asyncio.wait_for(sub_h.await_result(), timeout=5.0)
        assert sub_res.status == "succeeded"
        assert valid_ext_instances[0].calls == ["job_probe_1", "job_probe_1"]
    finally:
        await rt_override.aclose()
    assert valid_ext_instances[0].closed == 1

    # Case 5: Host explicitly disables hpc (hpc_enabled=False) in compile_agent_session ->
    # even with a valid hpc_client object, job_scheduler capability is NOT granted!
    from core.runtime.composition import ToolPoolConfig, compile_agent_session

    bp_disabled = compile_agent_session(
        pool_config=ToolPoolConfig(
            hpc_client=default_hpc,
            hpc_enabled=False,
            include_builtin_tools=False,
            services=ToolServices(hpc_client=default_hpc),
            extra_tools=(_HpcInvokeProbeTool(),),
        ),
        orchestration_config=OrchestrationConfig(),
        storage_root=str(tmp_path / "item5_disabled"),
    )
    assert bp_disabled.registry.get("custom_hpc_probe") is None
    assert bp_disabled.execution_spec is not None
    assert bp_disabled.execution_spec.unavailable_tools == (
        ("custom_hpc_probe", ("job_scheduler",)),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["submit", "replace"])
async def test_p0_cancel_during_start_notification_finalizes_registered_run(
    tmp_path: Path,
    mode: str,
) -> None:
    """Cancelling while start runtime_state is publishing must never orphan a running DB row."""
    from core.runtime.bus import user_topic

    notify_entered = asyncio.Event()
    release_notify = asyncio.Event()
    block_running_once = {"active": False}

    async def _slow_user_subscriber(payload: dict[str, Any]) -> None:
        inner = payload.get("payload") if isinstance(payload, dict) else None
        if (
            block_running_once["active"]
            and isinstance(inner, dict)
            and inner.get("state") == "running"
        ):
            block_running_once["active"] = False
            notify_entered.set()
            await release_notify.wait()

    rt = await create_headless_runtime(
        llm=ScriptedLlmClient(
            [
                LlmScriptStep(content="seed answer"),
                LlmScriptStep(content="normal follow-up answer"),
                LlmScriptStep(content="normal replaced answer"),
            ]
        ),
        storage_dir=tmp_path / f"start_notify_cancel_{mode}",
        include_builtin_tools=False,
    )
    rt.bus.register(user_topic(rt.actor.user_id), "slow_sub", _slow_user_subscriber)
    try:
        sid = f"web_notify_{mode[:3]}01"
        await rt.sessions.get_or_create(as_chat_session_id(sid), user_id=rt.actor.user_id)

        seed_handle = None
        if mode == "replace":
            seed_handle = await rt.submit_turn(session_id=sid, content="Seed turn")
            await asyncio.wait_for(seed_handle.wait(), timeout=5.0)

        # Arm slow subscriber ONLY for the target turn's start notification.
        block_running_once["active"] = True
        if mode == "submit":
            handle = await rt.submit_turn(session_id=sid, content="Cancel during start notify")
        else:
            assert seed_handle is not None
            preview = await rt.preview_replace_turn(
                session_id=sid, message_id=seed_handle.message_id
            )
            handle = await rt.replace_turn(
                session_id=sid,
                message_id=preview.target_message_id,
                content="Edited then cancel during start notify",
                expected_history_revision=preview.history_revision,
                expected_turn_generation=preview.turn_generation,
            )

        await asyncio.wait_for(notify_entered.wait(), timeout=5.0)
        cancelled = await rt.cancel_turn(
            sid, force=True, reason="user_cancelled", occupancy_id=handle.occupancy_id
        )
        assert cancelled is True
        release_notify.set()
        await asyncio.wait_for(handle.wait(), timeout=5.0)

        assert handle.task.done()
        assert rt.runtime.active_run_ids() == []
        assert await rt.agent_runs.list_active() == []
        latest = await rt.agent_runs.latest_for_session(sid)
        assert latest is not None
        assert latest.state == AgentRunState.CANCELLED

        # Subsequent normal submit & replace still reach DONE cleanly.
        if mode == "submit":
            h_ok = await rt.submit_turn(session_id=sid, content="Normal after cancel")
            await asyncio.wait_for(h_ok.wait(), timeout=5.0)
        else:
            prev2 = await rt.preview_replace_turn(session_id=sid, message_id=handle.message_id)
            h_ok = await rt.replace_turn(
                session_id=sid,
                message_id=prev2.target_message_id,
                content="Normal replace after cancel",
                expected_history_revision=prev2.history_revision,
                expected_turn_generation=prev2.turn_generation,
            )
            await asyncio.wait_for(h_ok.wait(), timeout=5.0)
        assert await rt.agent_runs.list_active() == []
        latest_ok = await rt.agent_runs.latest_for_session(sid)
        assert latest_ok is not None
        assert latest_ok.state == AgentRunState.DONE
    finally:
        release_notify.set()
        rt.bus.unregister(user_topic(rt.actor.user_id), "slow_sub")
        await rt.aclose()
