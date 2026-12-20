"""Phase 3 invariants: Headless SessionRuntime (HDL-1..5) and DB session preferences (PREF-1)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from core.auth.permissions import PermissionManager
from core.config.models import OrchestrationConfig
from core.messages.context import InMemoryMessageContext
from core.messages.db_store import DbMessageStore
from core.messages.models import MessageType, is_superseded
from core.orchestration.permission_hook import RbacPermissionHook
from core.orchestration.query_session import QuerySession
from core.providers.scripted_llm import LlmScriptStep, ScriptedLlmClient
from core.providers.workspace import LocalDirectoryWorkspaceResolver
from core.runtime.active import ActiveQueryRegistry
from core.runtime.actor import ActorContext
from core.runtime.bus import EventStreamBus
from core.runtime.events import StreamEventType, StreamPublisher
from core.runtime.permissions import PermissionBroker, RuntimeToolAllowlist
from core.runtime.runs import AgentRunRepository, AgentRunState
from core.runtime.service import SessionRuntime
from core.runtime.turn_executor import TurnExecutor
from core.session.ids import as_chat_session_id
from core.session.repository import SessionRepository
from core.storage.factory import build_database_adapter
from core.storage.migration import MigrationManager
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput, ToolServices
from core.tools.builtin.filesystem import FileReadTool, FileWriteTool
from core.tools.paths import local_root_scope
from core.tools.registry import ToolRegistry


class _ConfirmEchoTool:
    name = "confirm_echo"
    description = "Echo text after explicit user confirmation."
    metadata = ToolMetadata(
        read_only=False,
        concurrency_safe=False,
        permission_tier="confirm",
        timeout_seconds=30.0,
    )

    def get_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        }

    async def needs_permission(self, parameters: dict[str, Any]) -> bool:
        del parameters
        return True

    async def call(
        self, parameters: dict[str, Any], ctx: ToolExecutionContext
    ) -> AsyncIterator[ToolOutput]:
        del ctx
        text = str(parameters.get("text") or "")
        yield ToolOutput(summary=f"echoed {text}", details=f"ECHO:{text}")


class _HeadlessHarness:
    def __init__(
        self,
        *,
        db: Any,
        tmp_path: Path,
        llm: ScriptedLlmClient,
    ) -> None:
        self.db = db
        self.tmp_path = tmp_path
        self.llm = llm
        self.sessions = SessionRepository(db)
        self.agent_runs = AgentRunRepository(db)
        self.bus = EventStreamBus(instance_id="headless-test")
        self.active = ActiveQueryRegistry()
        self.publisher = StreamPublisher()
        self.broker = PermissionBroker(timeout_seconds=10.0, bus=self.bus)
        self.allowlist = RuntimeToolAllowlist(auth=None)
        self.perm_mgr = PermissionManager(confirm_port=self.broker)
        self.local_dir = tmp_path / "local_project"
        self.local_dir.mkdir(exist_ok=True)
        self.resolver = LocalDirectoryWorkspaceResolver({"proj": self.local_dir})
        self.executor = TurnExecutor(
            sessions=self.sessions,
            publisher=self.publisher,
            permission_bridge=self.broker,
            permission_allowlist=self.allowlist,
            active_queries=self.active,
            fanout=self.bus,
            agent_runs=self.agent_runs,
            is_single_instance=True,
            instance_id="headless-test",
        )
        self.runtime = self.make_runtime()

    def create_query_session(self, **_kwargs: Any) -> QuerySession:
        reg = ToolRegistry()
        services = ToolServices(workspace_resolver=self.resolver)
        reg.register(FileWriteTool(runtime=None, workspace_resolver=self.resolver))
        reg.register(FileReadTool(runtime=None, workspace_resolver=self.resolver))
        reg.register(_ConfirmEchoTool())
        qs = QuerySession(
            llm=self.llm,
            model="scripted",
            store=DbMessageStore(self.sessions),
            context=InMemoryMessageContext(),
            tool_registry=reg,
            permission_hook=RbacPermissionHook(
                self.perm_mgr,
                self.allowlist,
                tool_lookup=reg.get,
            ),
            config=OrchestrationConfig(),
            storage_root=str(self.tmp_path / "storage"),
            ports={"workspace_resolver": services.workspace_resolver},
        )
        return qs

    def make_runtime(self) -> SessionRuntime:
        return SessionRuntime(
            sessions=self.sessions,
            turn_executor=self.executor,
            active_queries=self.active,
            bus=self.bus,
            permission_broker=self.broker,
            create_query_session=self.create_query_session,
            storage_root=str(self.tmp_path / "storage"),
            agent_runs=self.agent_runs,
            publisher=self.publisher,
        )


async def _open_migrated_db(tmp_path: Path, *user_ids: str) -> Any:
    db = build_database_adapter(f"sqlite+aiosqlite:///{tmp_path / 'headless.db'}")
    await db.connect()
    await MigrationManager(db).upgrade()
    now = datetime.now(UTC).isoformat()
    for uid in user_ids or ("u_local", "u_pref"):
        await db.execute(
            """
            INSERT INTO users (id, username, password_hash, role, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            {
                "id": uid,
                "username": f"{uid}_name",
                "password_hash": "local-no-pw",
                "role": "user",
                "created_at": now,
                "updated_at": now,
            },
        )
    return db


async def _drain_until_terminal(sub: Any, *, timeout: float = 10.0) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError(f"timed out waiting for terminal run.state; got {events}")
        ev = await sub.get(timeout=remaining)
        if ev is None:
            break
        events.append(ev)
        if ev.get("type") == StreamEventType.RUN_STATE.value:
            state = (ev.get("payload") or {}).get("state")
            if state in {"done", "failed", "cancelled", "interrupted"}:
                break
    return events


def test_hdl1_core_runtime_has_zero_web_framework_imports() -> None:
    """HDL-1: Importing core.runtime + SessionRuntime loads zero FastAPI/Starlette/apps modules."""
    repo_root = Path(__file__).resolve().parents[2]
    code = (
        "import sys, core.runtime\n"
        "from core.runtime import SessionRuntime, TurnExecutor, JobSupervisor, ActorContext, "
        "EventStreamBus, ActiveQueryRegistry, PermissionBroker\n"
        "bad = [m for m in sys.modules if m.startswith(('fastapi', 'starlette', 'uvicorn', 'apps'))]\n"
        "assert bad == [], f'Forbidden imports: {bad}'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(repo_root),
        env={"PYTHONPATH": str(repo_root)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


@pytest.mark.asyncio
async def test_hdl2_hdl3_headless_tool_and_permission_approval(tmp_path: Path) -> None:
    """HDL-2 & HDL-3: Headless SessionRuntime runs tools + HITL permission approval without FastAPI."""
    db = await _open_migrated_db(tmp_path)
    try:
        llm = ScriptedLlmClient(
            steps=[
                LlmScriptStep(
                    content="",
                    tool_calls=[
                        {
                            "id": "call_write",
                            "type": "function",
                            "function": {
                                "name": "file_write",
                                "arguments": json.dumps(
                                    {
                                        "path": "/workspace/note.txt",
                                        "content": "hello-headless",
                                        "remark": "save note",
                                    }
                                ),
                            },
                        },
                        {
                            "id": "call_confirm",
                            "type": "function",
                            "function": {
                                "name": "confirm_echo",
                                "arguments": json.dumps({"text": "approved-msg"}),
                            },
                        },
                    ],
                    finish_reason="tool_calls",
                ),
                LlmScriptStep(content="All tools succeeded.", finish_reason="stop"),
            ]
        )
        harness = _HeadlessHarness(db=db, tmp_path=tmp_path, llm=llm)
        actor = ActorContext(
            user_id="u_local",
            username="desktop_user",
            permission_level="confirm",
            language="en-US",
        )
        sid = "web_111122223333"
        sub = harness.runtime.subscribe(sid)
        try:
            handle = await harness.runtime.submit_turn(
                actor=actor,
                session_id=sid,
                content="Write note and echo",
                workspace_scope=local_root_scope("proj"),
            )
            events: list[dict[str, Any]] = []
            while True:
                ev = await sub.get(timeout=5.0)
                assert ev is not None
                events.append(ev)
                if ev.get("type") == StreamEventType.PERMISSION_UPDATED.value:
                    payload = ev.get("payload") or {}
                    if payload.get("status") == "pending":
                        ok = await harness.runtime.respond_permission(
                            actor=actor,
                            session_id=sid,
                            request_id=str(payload["request_id"]),
                            decision=True,
                        )
                        assert ok is True
                if ev.get("type") == StreamEventType.RUN_STATE.value and (
                    ev.get("payload") or {}
                ).get("state") in {"done", "failed", "cancelled"}:
                    break
            await handle.wait()
        finally:
            sub.close()

        assert (harness.local_dir / "note.txt").read_text(encoding="utf-8") == "hello-headless"
        types = [e["type"] for e in events]
        assert StreamEventType.PERMISSION_UPDATED.value in types
        assert StreamEventType.ITEM_COMPLETED.value in types
        terminal = [e for e in events if e["type"] == StreamEventType.RUN_STATE.value][-1]
        assert terminal["payload"]["state"] == "done"

        runs = await harness.agent_runs.list_for_session(sid)
        assert len(runs) == 1
        assert runs[0].state == AgentRunState.DONE.value
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_hdl4_hdl5_headless_cancel_and_replace_turn(tmp_path: Path) -> None:
    """HDL-4 & HDL-5: Headless cancel unblocks permission wait; replace_turn commits atomically."""
    db = await _open_migrated_db(tmp_path)
    try:
        llm = ScriptedLlmClient(
            steps=[
                LlmScriptStep(content="first answer", finish_reason="stop"),
                LlmScriptStep(content="replaced answer", finish_reason="stop"),
                LlmScriptStep(
                    content="",
                    tool_calls=[
                        {
                            "id": "call_wait",
                            "type": "function",
                            "function": {
                                "name": "confirm_echo",
                                "arguments": json.dumps({"text": "will-cancel"}),
                            },
                        }
                    ],
                    finish_reason="tool_calls",
                ),
            ]
        )
        harness = _HeadlessHarness(db=db, tmp_path=tmp_path, llm=llm)
        actor = ActorContext(
            user_id="u_local",
            username="desktop_user",
            permission_level="confirm",
        )
        sid = "web_444455556666"
        scope = local_root_scope("proj")

        # Turn 1
        sub1 = harness.runtime.subscribe(sid)
        h1 = await harness.runtime.submit_turn(
            actor=actor, session_id=sid, content="original question", workspace_scope=scope
        )
        await _drain_until_terminal(sub1)
        await h1.wait()
        sub1.close()

        # Replace Turn 1 atomically
        msgs = await harness.sessions.get_messages(as_chat_session_id(sid))
        first_user = next(m for m in msgs if m.message_type == MessageType.USER_INPUT)
        sub2 = harness.runtime.subscribe(sid)
        h2 = await harness.runtime.replace_turn(
            actor=actor,
            session_id=sid,
            message_id=first_user.id,
            content="edited question",
            workspace_scope=scope,
        )
        ev2 = await _drain_until_terminal(sub2)
        await h2.wait()
        sub2.close()
        assert any(e["type"] == StreamEventType.TURN_REPLACED.value for e in ev2)

        after_replace = await harness.sessions.get_messages(as_chat_session_id(sid))
        visible_users = [
            m
            for m in after_replace
            if m.message_type == MessageType.USER_INPUT and not m.metadata.get("superseded")
        ]
        assert [m.content for m in visible_users] == ["edited question"]

        # Turn 3: blocks on permission -> cancel headlessly
        sub3 = harness.runtime.subscribe(sid)
        h3 = await harness.runtime.submit_turn(
            actor=actor, session_id=sid, content="trigger confirm", workspace_scope=scope
        )
        while True:
            ev = await sub3.get(timeout=5.0)
            assert ev is not None
            if (
                ev.get("type") == StreamEventType.PERMISSION_UPDATED.value
                and (ev.get("payload") or {}).get("status") == "pending"
            ):
                cancelled = await harness.runtime.cancel_turn(sid)
                assert cancelled is True
                break
        ev3 = await _drain_until_terminal(sub3)
        await h3.wait()
        sub3.close()
        terminal_states = [
            (e.get("payload") or {}).get("state")
            for e in ev3
            if e.get("type") == StreamEventType.RUN_STATE.value
        ]
        assert "cancelled" in terminal_states
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_pref1_session_preferences_persist_across_runtime_restart(tmp_path: Path) -> None:
    """PREF-1: Session preferences survive runtime restart and hydrate into snapshots."""
    db = await _open_migrated_db(tmp_path)
    try:
        cols = {str(r["name"]) for r in await db.fetch_all("PRAGMA table_info(chat_sessions)")}
        assert "preferences_json" in cols

        llm = ScriptedLlmClient(steps=[LlmScriptStep(content="ok", finish_reason="stop")])
        harness1 = _HeadlessHarness(db=db, tmp_path=tmp_path, llm=llm)
        actor = ActorContext(user_id="u_pref", username="pref_user", language="zh-CN")
        sid = "web_777788889999"
        await harness1.sessions.get_or_create(as_chat_session_id(sid), user_id=actor.user_id)

        updated = await harness1.runtime.update_preferences(
            actor=actor,
            session_id=sid,
            language="en-US",
            thinking_enabled=True,
            thinking_effort="high",
        )
        assert updated["language"] == "en-US"
        assert updated["thinking_payload"]["thinking_enabled"] is True

        # Simulate full process restart: brand-new SessionRuntime reading the same SQLite DB.
        harness2 = _HeadlessHarness(db=db, tmp_path=tmp_path, llm=llm)
        assert harness2.runtime.cached_preferences(sid) == {}
        reloaded = await harness2.runtime.load_preferences(sid)
        assert reloaded["language"] == "en-US"
        assert reloaded["thinking_payload"]["thinking_enabled"] is True
        assert reloaded["thinking_payload"]["thinking_effort"] == "high"

        # Snapshot on fresh runtime also hydrates cleanly without errors.
        snap, _epoch = await harness2.runtime.build_snapshot(sid, actor=actor)
        assert snap.type == StreamEventType.STREAM_SNAPSHOT
    finally:
        await db.disconnect()


def test_actor_context_reads_user_settings_and_emits_canonical_llm_keys() -> None:
    """ActorContext.from_user reads user.settings['llm']['default_selection'] and emits llm_settings/llm_selection."""
    from types import SimpleNamespace

    fake_user = SimpleNamespace(
        id="u_llm",
        username="llm_owner",
        role="user",
        preferences={"language": "en-US", "tool_permission_level": "confirm"},
        settings={
            "llm": {"default_selection": "personal:openai/gpt-5", "thinking": {"enabled": True}}
        },
    )
    actor = ActorContext.from_user(fake_user)
    assert actor.llm_selection == "personal:openai/gpt-5"
    assert actor.llm_settings["thinking"] == {"enabled": True}
    ctx = actor.to_user_context(
        session_id="web_123412341234",
        session_preferences={"model_override": "platform:claude"},
    )
    assert ctx["llm_settings"]["default_selection"] == "personal:openai/gpt-5"
    assert ctx["llm_selection"] == "platform:claude"
    assert "llm" not in ctx


@pytest.mark.asyncio
async def test_pref1_new_session_pre_first_turn_preferences_persist_and_access_guard_runs_pre_commit(
    tmp_path: Path,
) -> None:
    """Brand-new session preferences flush on first turn; replace_turn runs access_guard before DB commit."""
    db = await _open_migrated_db(tmp_path)
    try:
        llm = ScriptedLlmClient(
            steps=[
                LlmScriptStep(content="turn 1 done", finish_reason="stop"),
                LlmScriptStep(content="turn 2 done", finish_reason="stop"),
            ]
        )
        harness1 = _HeadlessHarness(db=db, tmp_path=tmp_path, llm=llm)
        actor = ActorContext(user_id="u_local", username="desktop_user")
        sid = "web_888899990000"
        scope = local_root_scope("proj")

        # Update preferences BEFORE the chat_sessions row exists in DB.
        await harness1.runtime.update_preferences(
            actor=actor,
            session_id=sid,
            language="en-US",
            thinking_enabled=True,
            thinking_effort="high",
        )
        sub1 = harness1.runtime.subscribe(sid)
        h1 = await harness1.runtime.submit_turn(
            actor=actor,
            session_id=sid,
            content="first turn on brand-new session",
            workspace_scope=scope,
            language="en-US",
        )
        await _drain_until_terminal(sub1)
        await h1.wait()
        sub1.close()

        # Restart runtime: preferences written before row creation MUST be durably in DB!
        harness2 = _HeadlessHarness(db=db, tmp_path=tmp_path, llm=llm)
        reloaded = await harness2.runtime.load_preferences(sid)
        assert reloaded["language"] == "en-US"
        assert reloaded["thinking_payload"]["thinking_enabled"] is True
        assert reloaded["thinking_payload"]["thinking_effort"] == "high"

        # Failed access_guard on replace_turn must reject BEFORE mutating DB messages!
        msgs_before = await harness2.sessions.get_messages(as_chat_session_id(sid))
        first_user = next(m for m in msgs_before if m.message_type == MessageType.USER_INPUT)

        async def _deny_guard() -> None:
            raise PermissionError("access_revoked")

        with pytest.raises(PermissionError, match="access_revoked"):
            await harness2.runtime.replace_turn(
                actor=actor,
                session_id=sid,
                message_id=first_user.id,
                content="unauthorized edit",
                workspace_scope=scope,
                access_guard=_deny_guard,
            )
        msgs_after = await harness2.sessions.get_messages(as_chat_session_id(sid))
        assert [m.id for m in msgs_after] == [m.id for m in msgs_before]
        assert not any(m.metadata.get("superseded") for m in msgs_after)
        assert not harness2.active.is_running(sid)

        # Failed access_guard on submit_turn must reject BEFORE mutating preferences or claiming!
        sid_denied = "web_888899990099"
        assert await harness2.runtime.load_preferences(sid_denied) == {}
        with pytest.raises(PermissionError, match="access_revoked"):
            await harness2.runtime.submit_turn(
                actor=actor,
                session_id=sid_denied,
                content="blocked turn",
                workspace_scope=scope,
                language="en-US",
                access_guard=_deny_guard,
            )
        assert harness2.runtime.cached_preferences(sid_denied) == {}
        assert await harness2.runtime.load_preferences(sid_denied) == {}
        assert not harness2.active.is_running(sid_denied)

        # Exception inside before_run (post-claim task boot) must emit terminal run.state(failed)
        # and release occupancy cleanly without hanging subscribers!
        async def _fail_before_run(_ctx: dict[str, Any]) -> bool:
            raise RuntimeError("before_run_boom")

        sub_err = harness2.runtime.subscribe(sid)
        h_err = await harness2.runtime.submit_turn(
            actor=actor,
            session_id=sid,
            content="blocked inside task",
            workspace_scope=scope,
            before_run=_fail_before_run,
        )
        err_events = await _drain_until_terminal(sub_err)
        await h_err.wait()
        sub_err.close()
        assert err_events[-1]["payload"]["state"] == "failed"
        assert not harness2.active.is_running(sid)
    finally:
        await db.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["readback", "seen", "hook"])
async def test_committed_done_survives_projection_failure(tmp_path, monkeypatch, failure):
    db = await _open_migrated_db(tmp_path)
    try:
        h = _HeadlessHarness(
            db=db,
            tmp_path=tmp_path,
            llm=ScriptedLlmClient(steps=[LlmScriptStep(content="ok", finish_reason="stop")]),
        )
        sid = "web_777788889999"
        subs = [h.runtime.subscribe(sid), h.runtime.subscribe_user("u_local")]
        qs = h.runtime.get_or_attach_query_session(sid, user_id="u_local")
        catalogs = []
        prepare = qs.prepare_turn_tools

        def record_catalog(**kwargs):
            catalog = prepare(**kwargs)
            catalogs.append(catalog)
            return catalog

        monkeypatch.setattr(qs, "prepare_turn_tools", record_catalog)
        faults = []

        async def fail(*args, **kwargs):
            faults.append(failure)
            raise RuntimeError(failure)

        if failure == "readback":
            monkeypatch.setattr(h.agent_runs, "find_by_id", fail)
        elif failure == "seen":
            monkeypatch.setattr(h.sessions, "mark_run_seen", fail)
        else:
            h.executor.set_dream_activity_hook(fail)
        turn = await h.runtime.submit_turn(
            actor=ActorContext(user_id="u_local", username="desktop"),
            session_id=sid,
            content="hello",
            workspace_scope=local_root_scope("proj"),
        )
        await turn.wait()
        row = await h.agent_runs.latest_for_session(sid)
        assert row.state == "done"
        for sub in subs:
            terminal = (await _drain_until_terminal(sub, timeout=2))[-1]
            assert (terminal["run_id"], terminal["payload"]["state"]) == (row.run_id, "done")
            sub.close()
        assert faults == ([] if failure == "readback" else [failure])
        assert len(catalogs) == 1
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_claim_precedes_preference_write_and_releases_on_prepare_error(tmp_path, monkeypatch):
    from core.runtime import SessionBusyError

    db = await _open_migrated_db(tmp_path)
    try:
        h = _HeadlessHarness(
            db=db,
            tmp_path=tmp_path,
            llm=ScriptedLlmClient(steps=[LlmScriptStep(content="ok", finish_reason="stop")]),
        )
        sid = "web_777788880000"
        await h.sessions.get_or_create(as_chat_session_id(sid), user_id="u_local")
        entered, release = asyncio.Event(), asyncio.Event()
        write = h.sessions.update_preferences_with_status

        async def delayed_write(key, patch, **kwargs):
            if patch.get("language") == "en-US":
                entered.set()
                await release.wait()
                raise RuntimeError("prepare failed")
            return await write(key, patch, **kwargs)

        monkeypatch.setattr(h.sessions, "update_preferences_with_status", delayed_write)

        async def submit(language):
            return await h.runtime.submit_turn(
                actor=ActorContext(user_id="u_local", username="desktop"),
                session_id=sid,
                content="hello",
                language=language,
                workspace_scope=local_root_scope("proj"),
            )

        pending = asyncio.create_task(submit("en-US"))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            with pytest.raises(SessionBusyError):
                await submit("zh-CN")
            assert await h.sessions.get_preferences(sid) == {}
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
        with pytest.raises(RuntimeError, match="prepare failed"):
            await pending
        assert not h.active.is_running(sid)
        await (await submit("zh-CN")).wait()
        assert (await h.sessions.get_preferences(sid))["language"] == "zh-CN"
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_shutdown_does_not_cancel_inflight_terminal_commit(tmp_path, monkeypatch):
    db = await _open_migrated_db(tmp_path)
    try:
        h = _HeadlessHarness(
            db=db,
            tmp_path=tmp_path,
            llm=ScriptedLlmClient(steps=[LlmScriptStep(content="ok", finish_reason="stop")]),
        )
        sid = "web_777788881111"
        entered, release = asyncio.Event(), asyncio.Event()
        finalize = h.agent_runs.finalize

        async def paused_commit(*args, **kwargs):
            entered.set()
            await release.wait()
            return await finalize(*args, **kwargs)

        monkeypatch.setattr(h.agent_runs, "finalize", paused_commit)
        sub = h.runtime.subscribe(sid)
        turn = await h.runtime.submit_turn(
            actor=ActorContext(user_id="u_local", username="desktop"),
            session_id=sid,
            content="hello",
            workspace_scope=local_root_scope("proj"),
        )
        await asyncio.wait_for(entered.wait(), 3)
        shutdown = asyncio.create_task(h.runtime.aclose())
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(shutdown, 3)
        await turn.wait()
        row = await h.agent_runs.latest_for_session(sid)
        terminal = (await _drain_until_terminal(sub, timeout=2))[-1]
        assert row.state == terminal["payload"]["state"] == "done"
        sub.close()
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_preview_replace_turn_reports_active_jobs_without_side_effects(tmp_path):
    from core.hpc.jobs import HpcJobIndexService
    from core.providers.hpc import JobHandle
    from core.tools.paths import conversation_scope

    db = await _open_migrated_db(tmp_path)
    try:
        h = _HeadlessHarness(
            db=db,
            tmp_path=tmp_path,
            llm=ScriptedLlmClient(
                steps=[LlmScriptStep(content="first reply", finish_reason="stop")]
            ),
        )
        job_index = HpcJobIndexService(storage_root=str(tmp_path / "storage"))
        runtime = SessionRuntime(
            sessions=h.sessions,
            turn_executor=h.executor,
            active_queries=h.active,
            bus=h.bus,
            permission_broker=h.broker,
            create_query_session=h.create_query_session,
            storage_root=str(tmp_path / "storage"),
            agent_runs=h.agent_runs,
            publisher=h.publisher,
            hpc_job_index=job_index,
        )
        actor = ActorContext(user_id="u_local", username="desktop")
        sid = "web_888811112222"
        handle = await runtime.submit_turn(
            actor=actor,
            session_id=sid,
            content="launch dock",
            workspace_scope=local_root_scope("proj"),
        )
        await handle.wait()

        scope = conversation_scope(user_id=actor.user_id, session_id=sid)
        job_index.record(
            scope,
            handle=JobHandle(job_id="hpc_job_1", service="mock-hpc"),
            job_name="dock-run",
            state="running",
            submitted_at=datetime.now(UTC).isoformat(),
            kind="hpc",
            session_id=sid,
            user_id=actor.user_id,
            origin_message_id=handle.message_id,
            origin_generation=1,
        )

        preview = await runtime.preview_replace_turn(
            actor=actor,
            session_id=sid,
            message_id=handle.message_id,
        )
        assert preview.to_dict() == {
            "target_message_id": handle.message_id,
            "history_revision": 2,
            "turn_generation": 1,
            "has_active_tasks": True,
            "active_query": False,
            "active_jobs": [{"job_id": "hpc_job_1", "kind": "hpc"}],
        }
        # Side-effect-free: neither the job nor the message history changed.
        assert job_index.list(scope)[0].state == "running"
        rows = await DbMessageStore(h.sessions).list_for_session(sid)
        user_rows = [r for r in rows if r.message_type == MessageType.USER_INPUT]
        assert len(user_rows) == 1
        assert user_rows[0].id == handle.message_id
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_replace_turn_never_cancels_newer_turn_started_between_preview_and_confirm(tmp_path):
    from core.orchestration.turn_replace import ReplaceTurnError

    db = await _open_migrated_db(tmp_path)
    try:
        h = _HeadlessHarness(
            db=db,
            tmp_path=tmp_path,
            llm=ScriptedLlmClient(
                steps=[
                    LlmScriptStep(content="reply one", finish_reason="stop"),
                    LlmScriptStep(content="reply two", finish_reason="stop"),
                ]
            ),
        )
        actor = ActorContext(user_id="u_local", username="desktop")
        sid = "web_888822223333"
        first = await h.runtime.submit_turn(
            actor=actor,
            session_id=sid,
            content="first turn",
            workspace_scope=local_root_scope("proj"),
        )
        await first.wait()

        preview = await h.runtime.preview_replace_turn(
            actor=actor,
            session_id=sid,
            message_id=first.message_id,
        )
        assert preview.has_active_tasks is False

        # Between preview and confirm, another client starts turn M2 and holds
        # occupancy BEFORE M2 has even been written to DB.
        entered, release = asyncio.Event(), asyncio.Event()
        captured_claim: list[Any] = []

        async def _pause_before_launch(claim: Any) -> None:
            captured_claim.append(claim)
            entered.set()
            await release.wait()
            return None

        second_task = asyncio.create_task(
            h.runtime.submit_turn(
                actor=actor,
                session_id=sid,
                content="brand new second turn",
                workspace_scope=local_root_scope("proj"),
                before_launch=_pause_before_launch,
            )
        )
        try:
            await asyncio.wait_for(entered.wait(), 3)
            with pytest.raises(ReplaceTurnError) as preview_exc:
                await h.runtime.preview_replace_turn(
                    actor=actor,
                    session_id=sid,
                    message_id=first.message_id,
                )
            assert preview_exc.value.code == "not_latest_user_message"

            with pytest.raises(ReplaceTurnError) as replace_exc:
                await h.runtime.replace_turn(
                    actor=actor,
                    session_id=sid,
                    message_id=first.message_id,
                    content="stale edit of turn one",
                    workspace_scope=local_root_scope("proj"),
                )
            assert replace_exc.value.code == "not_latest_user_message"
            # Crucial invariant: the newly claimed second turn must NOT be cancelled.
            assert captured_claim[0].cancel_signal.cancelled is False
        finally:
            release.set()

        second_handle = await asyncio.wait_for(second_task, 3)
        await second_handle.wait()
        rows = await DbMessageStore(h.sessions).list_for_session(sid)
        user_rows = [r for r in rows if r.message_type == MessageType.USER_INPUT]
        assert [r.id for r in user_rows] == [first.message_id, second_handle.message_id]
        assert all(not is_superseded(r) for r in user_rows)
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_replace_turn_refuses_concurrent_protected_replace_without_cancelling(tmp_path):
    from core.runtime.active import SessionBusyError
    from core.tools.base import CancelSignal

    db = await _open_migrated_db(tmp_path)
    try:
        h = _HeadlessHarness(
            db=db,
            tmp_path=tmp_path,
            llm=ScriptedLlmClient(steps=[LlmScriptStep(content="reply one", finish_reason="stop")]),
        )
        actor = ActorContext(user_id="u_local", username="desktop")
        sid = "web_888833334444"
        first = await h.runtime.submit_turn(
            actor=actor,
            session_id=sid,
            content="first turn",
            workspace_scope=local_root_scope("proj"),
        )
        await first.wait()

        protected_signal = CancelSignal()
        claim = h.active.claim(
            sid,
            cancel_signal=protected_signal,
            user_id=actor.user_id,
            turn_message_id=first.message_id,
            protect_from_task_cancel=True,
        )
        try:
            with pytest.raises(SessionBusyError) as exc_info:
                await h.runtime.replace_turn(
                    actor=actor,
                    session_id=sid,
                    message_id=first.message_id,
                    content="competing edit",
                    workspace_scope=local_root_scope("proj"),
                )
            assert exc_info.value.code == "replace_in_progress"
            assert protected_signal.cancelled is False
        finally:
            h.active.clear(sid, occupancy_id=claim.occupancy_id)
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_replace_turn_cancels_active_job_wake_and_replaces_latest_turn(tmp_path):
    from core.tools.base import CancelSignal

    db = await _open_migrated_db(tmp_path)
    try:
        h = _HeadlessHarness(
            db=db,
            tmp_path=tmp_path,
            llm=ScriptedLlmClient(
                steps=[
                    LlmScriptStep(content="reply one", finish_reason="stop"),
                    LlmScriptStep(content="replaced reply", finish_reason="stop"),
                ]
            ),
        )
        actor = ActorContext(user_id="u_local", username="desktop")
        sid = "web_888844445555"
        first = await h.runtime.submit_turn(
            actor=actor,
            session_id=sid,
            content="first turn",
            workspace_scope=local_root_scope("proj"),
        )
        await first.wait()

        # Simulate a job_wake continuation (turn_message_id=None) currently running for M1.
        wake_signal = CancelSignal()
        wake_started = asyncio.Event()
        wake_cancelled = False
        wake_claim = h.active.claim(sid, cancel_signal=wake_signal, user_id=actor.user_id)

        async def _wake_worker() -> None:
            nonlocal wake_cancelled
            wake_started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                wake_cancelled = True
                raise
            finally:
                h.active.clear(sid, occupancy_id=wake_claim.occupancy_id)

        wake_task = asyncio.create_task(_wake_worker())
        h.active.bind(
            sid,
            task=wake_task,
            cancel_signal=wake_signal,
            occupancy_id=wake_claim.occupancy_id,
            user_id=actor.user_id,
        )
        await asyncio.wait_for(wake_started.wait(), 2)

        preview = await h.runtime.preview_replace_turn(
            actor=actor,
            session_id=sid,
            message_id=first.message_id,
        )
        assert preview.has_active_tasks is True
        assert preview.active_query is True

        replaced = await h.runtime.replace_turn(
            actor=actor,
            session_id=sid,
            message_id=first.message_id,
            content="edited first turn",
            workspace_scope=local_root_scope("proj"),
        )
        await replaced.wait()
        assert wake_cancelled is True
        assert wake_signal.cancelled is True
        rows = await DbMessageStore(h.sessions).list_for_session(sid)
        visible_users = [
            r for r in rows if r.message_type == MessageType.USER_INPUT and not is_superseded(r)
        ]
        assert len(visible_users) == 1
        assert visible_users[0].id == replaced.message_id
        assert visible_users[0].content == "edited first turn"
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_session_runtime_custom_job_controller_and_public_recovery(tmp_path):
    from core.orchestration.turn_replace import JobRef

    class _StubJobController:
        def __init__(self) -> None:
            self.cancelled: list[str] = []

        def list_active_jobs(self, scope, message) -> list[JobRef]:
            del scope, message
            return [JobRef(job_id="custom_job_7", kind="custom_runner")]

        async def cancel_turn_jobs(self, scope, message, *, user_id: str, project_id=None):
            del scope, message, user_id, project_id
            self.cancelled.append("custom_job_7")
            return [JobRef(job_id="custom_job_7", kind="custom_runner")], []

    db = await _open_migrated_db(tmp_path)
    try:
        h = _HeadlessHarness(
            db=db,
            tmp_path=tmp_path,
            llm=ScriptedLlmClient(
                steps=[
                    LlmScriptStep(content="r1", finish_reason="stop"),
                    LlmScriptStep(content="r2", finish_reason="stop"),
                ]
            ),
        )
        controller = _StubJobController()
        runtime = SessionRuntime(
            sessions=h.sessions,
            turn_executor=h.executor,
            active_queries=h.active,
            bus=h.bus,
            permission_broker=h.broker,
            create_query_session=h.create_query_session,
            storage_root=str(tmp_path / "storage"),
            agent_runs=h.agent_runs,
            publisher=h.publisher,
            job_controller=controller,
        )
        actor = ActorContext(user_id="u_local", username="desktop")
        sid = "web_888866667777"
        h1 = await runtime.submit_turn(
            actor=actor,
            session_id=sid,
            content="start custom job",
            workspace_scope=local_root_scope("proj"),
        )
        await h1.wait()

        preview = await runtime.preview_replace_turn(
            actor=actor, session_id=sid, message_id=h1.message_id
        )
        assert preview.to_dict() == {
            "target_message_id": h1.message_id,
            "history_revision": 2,
            "turn_generation": 1,
            "has_active_tasks": True,
            "active_query": False,
            "active_jobs": [{"job_id": "custom_job_7", "kind": "custom_runner"}],
        }
        h2 = await runtime.replace_turn(
            actor=actor,
            session_id=sid,
            message_id=h1.message_id,
            content="restart custom job",
            workspace_scope=local_root_scope("proj"),
        )
        await h2.wait()
        assert controller.cancelled == ["custom_job_7"]

        # Public startup recovery recovers stale running rows without reaching into internals.
        stale = await h.agent_runs.start(
            session_id=sid,
            user_id=actor.user_id,
            project_id=None,
            instance_id="dead-instance",
            trigger_source="user",
        )
        recovered_count = await runtime.recover_interrupted_runs(stale_after_seconds=0)
        assert recovered_count == 1
        row = await h.agent_runs.find_by_id(stale.run_id)
        assert row is not None and row.state == "interrupted"
    finally:
        await db.disconnect()
