"""Unified SSE stream & HTTP command contract tests (ADR-002 / ADR-005 / ADR-007)."""

from __future__ import annotations

from uuid import uuid4

import pytest
from apps.web_api.app_factory import create_app
from apps.web_api.stream.bus import EventStreamBus, _StreamOverflowError
from apps.web_api.stream.events import StreamEventBuilder, StreamEventType, format_sse
from core.config.models import AtlasSettings, AuthConfig, DatabaseConfig
from core.providers.scripted_llm import LlmScriptStep, ScriptedLlmClient
from fastapi.testclient import TestClient
from tests.conftest import (
    create_test_project,
    csrf_headers,
    patch_scripted_llm,
    register_payload,
)
from tests.fixtures.sse_client import (
    open_session_sse,
    open_user_sse,
    patch_preferences,
    post_cancel,
    post_turn,
)


def _new_app() -> create_app:
    return create_app(
        AtlasSettings(
            database=DatabaseConfig(url="sqlite+aiosqlite:///:memory:"),
            auth=AuthConfig(),
        ),
        dsn=":memory:",
    )


def _login(client: TestClient, username: str) -> tuple[str, str]:
    reg = client.post("/api/auth/register", json=register_payload(username, "secret12"))
    assert reg.status_code == 200
    login = client.post("/api/auth/login", json=register_payload(username, "secret12"))
    assert login.status_code == 200
    auth_id = login.json()["auth_session_id"]
    project_id = create_test_project(client, csrf_headers(auth_id))
    return auth_id, project_id


@pytest.mark.asyncio
async def test_event_stream_bus_monotonic_seq_replay_and_overflow() -> None:
    bus = EventStreamBus(instance_id="inst-1", replay_size=16)
    builder = StreamEventBuilder()
    topic = "web_bus_test01"

    for i in range(1, 21):
        ev = builder.item_delta(session_id=topic, item_id="msg_1", delta=f"c{i}")
        stamped = await bus.publish(topic, ev.model_dump(mode="json"))
        assert stamped["seq"] == i

    assert bus.current_seq(topic) == 20
    # Cursor inside ring buffer (16..20 retained; oldest=5, so after_seq=17 is complete)
    events, complete = bus.replay_after(topic, 17)
    assert complete is True
    assert [e["seq"] for e in events] == [18, 19, 20]

    # Cursor already at head
    events, complete = bus.replay_after(topic, 20)
    assert complete is True
    assert events == []

    # Cursor evicted from ring buffer -> must fall back to snapshot
    events, complete = bus.replay_after(topic, 2)
    assert complete is False
    assert events == []

    # Slow subscriber fails fast on queue overflow
    sub = bus.subscribe([topic], maxsize=2)
    try:
        for i in range(5):
            ev = builder.item_delta(session_id=topic, item_id="msg_1", delta=f"ov{i}")
            await bus.publish(topic, ev.model_dump(mode="json"))
        with pytest.raises(_StreamOverflowError):
            await sub.get(timeout=0.5)
    finally:
        sub.close()


class _ReasoningScriptedLlm(ScriptedLlmClient):
    async def stream(self, *, model, messages, tools=None, **kwargs):
        del model, messages, tools, kwargs
        step = self._next_step()
        if self._index == 1:
            yield {"delta_reasoning": "checking ", "finish_reason": None}
            yield {"delta_reasoning": "single contract", "finish_reason": None}
        for i in range(0, len(step.content), 8):
            yield {"delta_content": step.content[i : i + 8], "finish_reason": None}
        yield {"delta_content": "", "finish_reason": step.finish_reason or "stop"}


def test_sse_turn_deterministic_item_id_and_last_event_id_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TestClient(_new_app()) as client:
        llm = _ReasoningScriptedLlm(
            steps=[
                LlmScriptStep(
                    content="Hello unified SSE world!",
                    finish_reason="stop",
                ),
                LlmScriptStep(
                    content="Second turn after reconnect.",
                    finish_reason="stop",
                ),
            ]
        )
        patch_scripted_llm(client.app.state.container, llm, monkeypatch)
        auth_id, project_id = _login(client, "sseuser1")
        chat_id = f"web_{uuid4().hex[:12]}"

        with open_session_sse(
            client, chat_id, auth_session_id=auth_id, project_id=project_id
        ) as stream:
            assert stream.status_code == 200
            snap = stream.receive()
            assert snap["type"] == StreamEventType.STREAM_SNAPSHOT.value
            assert snap["payload"]["messages"] == []
            assert snap["payload"]["querying"] is False

            turn_resp = post_turn(
                client,
                chat_id,
                auth_id,
                content="hi sse",
                project_id=project_id,
                message_id="msg_user000001",
            )
            assert turn_resp.status_code == 202
            assert turn_resp.json()["message_id"] == "msg_user000001"

            turn_events = stream.receive_turn(session_id=chat_id)
            started = [
                e
                for e in turn_events
                if e["type"] == "item.started"
                and e["payload"].get("message_type") == "assistant_response"
            ]
            deltas = [e for e in turn_events if e["type"] == "item.delta"]
            completed_assistants = [
                e
                for e in turn_events
                if e["type"] == "item.completed"
                and e["payload"]["item"]["message_type"] == "assistant_response"
            ]

            assert len(started) == 1
            assert len(completed_assistants) == 1
            canonical_id = completed_assistants[0]["payload"]["item"]["id"]
            assert canonical_id.startswith("msg_")
            # Core invariant: started, every delta (text + reasoning), and completed share one ID.
            assert started[0]["payload"]["item_id"] == canonical_id
            assert deltas
            assert all(d["payload"]["item_id"] == canonical_id for d in deltas)
            assert any(d["payload"]["channel"] == "reasoning" for d in deltas)
            assert any(d["payload"]["channel"] == "text" for d in deltas)

            seqs = [e["seq"] for e in turn_events if e["seq"] > 0]
            assert seqs == sorted(seqs)
            assert len(set(seqs)) == len(seqs)
            last_seq = seqs[-1]

        # Publish a second turn while disconnected, then resume via Last-Event-ID!
        turn2 = post_turn(
            client,
            chat_id,
            auth_id,
            content="second turn",
            project_id=project_id,
            message_id="msg_user000002",
        )
        assert turn2.status_code == 202

        with open_session_sse(
            client,
            chat_id,
            auth_session_id=auth_id,
            project_id=project_id,
            last_event_id=last_seq,
        ) as resumed:
            assert resumed.status_code == 200
            replayed = resumed.receive_turn(session_id=chat_id)
            # Fast-path replay delivers only missed events (seq > last_seq), NOT a snapshot.
            assert all(e["type"] != "stream.snapshot" for e in replayed)
            assert all(e["seq"] > last_seq for e in replayed if e["seq"] > 0)
            completed2 = [
                e
                for e in replayed
                if e["type"] == "item.completed"
                and e["payload"]["item"]["message_type"] == "assistant_response"
            ]
            assert len(completed2) == 1
            assert "Second turn" in completed2[0]["payload"]["item"]["display_content"]

        # Reconnecting with a mismatched epoch (cross-instance / restart) forces atomic snapshot.
        with open_session_sse(
            client,
            chat_id,
            auth_session_id=auth_id,
            project_id=project_id,
            last_event_id=f"deadbeef:{last_seq}",
        ) as failover:
            assert failover.status_code == 200
            snap_after_failover = failover.receive()
            assert snap_after_failover["type"] == StreamEventType.STREAM_SNAPSHOT.value

        # Non-ASCII Unicode superscript digits in Last-Event-ID must never cause HTTP 500.
        with open_session_sse(
            client,
            chat_id,
            auth_session_id=auth_id,
            project_id=project_id,
            last_event_id="deadbeef:²",
        ) as unicode_id:
            assert unicode_id.status_code == 200
            assert unicode_id.receive()["type"] == StreamEventType.STREAM_SNAPSHOT.value


def test_user_events_sse_receives_cross_session_run_state_and_auth_revoked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with TestClient(_new_app()) as client:
        llm = ScriptedLlmClient(steps=[LlmScriptStep(content="done", finish_reason="stop")])
        patch_scripted_llm(client.app.state.container, llm, monkeypatch)
        auth_id, project_id = _login(client, "sseuser2")
        chat_id = f"web_{uuid4().hex[:12]}"

        with open_user_sse(client, auth_session_id=auth_id) as user_stream:
            assert user_stream.status_code == 200
            resp = post_turn(
                client,
                chat_id,
                auth_id,
                content="cross session",
                project_id=project_id,
            )
            assert resp.status_code == 202

            seen_states: list[str] = []
            for _ in range(10):
                ev = user_stream.receive(timeout=5.0)
                if ev["type"] == "run.state" and ev["session_id"] == chat_id:
                    seen_states.append(ev["payload"]["state"])
                    if ev["payload"]["state"] == "done":
                        break
            assert "running" in seen_states
            assert "done" in seen_states

            # Logging in again in single-session mode pushes auth.revoked and closes stream.
            second_login = client.post(
                "/api/auth/login", json=register_payload("sseuser2", "secret12")
            )
            assert second_login.status_code == 200
            revoked = user_stream.receive_until(lambda e: e.get("type") == "auth.revoked")
            assert revoked[-1]["payload"] == {"reason": "logged_in_elsewhere"}


def test_http_commands_error_codes_and_preferences() -> None:
    with TestClient(_new_app()) as client:
        auth_id, project_id = _login(client, "sseuser3")
        other_auth_id, _ = _login(client, "sseuser4")
        chat_id = f"web_{uuid4().hex[:12]}"

        # Missing project_id on brand-new session -> 400 project_required
        no_proj = post_turn(client, chat_id, auth_id, content="hello")
        assert no_proj.status_code == 400
        assert no_proj.json()["detail"]["code"] == "project_required"

        # Preferences language update works on new session with project_id
        pref = patch_preferences(client, chat_id, auth_id, project_id=project_id, language="en-US")
        assert pref.status_code == 200
        assert pref.json()["language"] == "en-US"

        # Idle cancel returns 200 {cancelled: false}
        cancel = post_cancel(client, chat_id, auth_id, project_id=project_id)
        assert cancel.status_code == 200
        assert cancel.json() == {"cancelled": False}

        # Create persisted session and verify cross-user SSE access is 404
        created = client.post(
            "/api/sessions",
            headers=csrf_headers(auth_id),
            json={"title": "Private", "project_id": project_id},
        )
        assert created.status_code == 200
        sid = created.json()["id"]
        with open_session_sse(client, sid, auth_session_id=other_auth_id) as denied:
            assert denied.status_code == 404

        # Thinking preference updates cleanly even when `selection` is omitted
        think_pref = patch_preferences(
            client,
            chat_id,
            auth_id,
            project_id=project_id,
            thinking_enabled=False,
            thinking_effort="low",
        )
        assert think_pref.status_code == 200
        stored_prefs = client.app.state.container.session_commands._prefs.get(chat_id) or {}
        assert stored_prefs.get("thinking_payload") == {
            "thinking_enabled": False,
            "thinking_effort": "low",
        }


def test_format_sse_emits_snapshot_seq_id() -> None:
    builder = StreamEventBuilder()
    snap = builder.snapshot(
        session_id="web_aabbccddeeff",
        snapshot_seq=17,
        messages=[],
        streaming_items=[],
        active_runs=[],
        pending_permissions=[],
    ).model_dump(mode="json")
    frame = format_sse(snap)
    assert frame.startswith("id: 17\nevent: stream.snapshot\n")

    zero_snap = builder.snapshot(
        session_id="web_aabbccddeeff",
        snapshot_seq=0,
        messages=[],
        streaming_items=[],
        active_runs=[],
        pending_permissions=[],
    ).model_dump(mode="json")
    zero_frame = format_sse(zero_snap)
    assert zero_frame.startswith("event: stream.snapshot\n")

    epoch_frame = format_sse(snap, epoch="deadbeef")
    assert epoch_frame.startswith("id: deadbeef:17\nevent: stream.snapshot\n")


@pytest.mark.asyncio
async def test_build_snapshot_clears_querying_when_turn_finishes_mid_db_await() -> None:
    """Review regression: a turn finishing during build_snapshot DB await must yield querying=False."""
    from core.session.ids import as_chat_session_id
    from core.tools.base import CancelSignal

    app = _new_app()
    async with app.router.lifespan_context(app):
        container = app.state.container
        chat_key = f"web_{uuid4().hex[:12]}"
        chat_id = as_chat_session_id(chat_key)

        claim = container.active_queries.claim(
            chat_key,
            cancel_signal=CancelSignal(),
            user_id="u1",
        )
        original_collect = container.query_handler._collect_orphan_subagent_runs

        async def _collect_that_finishes_turn(*args, **kwargs):
            # Simulate turn finishing mid-DB-await right before synchronous snapshot phase.
            container.active_queries.clear(chat_key, occupancy_id=claim.occupancy_id)
            await container.fanout.publish(
                chat_key,
                container.publisher.run_state(
                    session_id=chat_key,
                    run_id="run_race_1",
                    state="done",
                ).model_dump(mode="json"),
            )
            return await original_collect(*args, **kwargs)

        container.query_handler._collect_orphan_subagent_runs = _collect_that_finishes_turn  # type: ignore[method-assign]
        snapshot = await container.query_handler.build_snapshot(chat_id, messages=[])
        assert snapshot.payload["querying"] is False
        assert snapshot.payload["snapshot_seq"] >= 1


@pytest.mark.asyncio
async def test_snapshot_preserves_completed_prefix_text_with_text_done_true() -> None:
    """F5 snapshot preserves prefix text and text_done=True during tool-arg streaming."""
    import json
    from pathlib import Path

    from core.session.ids import as_chat_session_id
    from core.tools.base import CancelSignal
    from jsonschema import Draft202012Validator, RefResolver

    app = _new_app()
    async with app.router.lifespan_context(app):
        container = app.state.container
        chat_key = f"web_{uuid4().hex[:12]}"
        chat_id = as_chat_session_id(chat_key)

        container.active_queries.claim(
            chat_key,
            cancel_signal=CancelSignal(),
            user_id="u1",
        )
        container.active_queries.start_round_stream(chat_key, "msg_prefix_1")
        container.active_queries.append_streaming_text(
            chat_key, "Preparing files...", False, item_id="msg_prefix_1"
        )
        container.active_queries.append_streaming_text(chat_key, "", True, item_id="msg_prefix_1")

        snapshot = await container.query_handler.build_snapshot(chat_id, messages=[])
        items = snapshot.payload["streaming_items"]
        assert len(items) == 1
        assert items[0]["item_id"] == "msg_prefix_1"
        assert items[0]["text"] == "Preparing files..."
        assert items[0]["text_done"] is True

        schema_path = Path("contracts/stream/types/stream_snapshot.schema.json").resolve()
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        resolver = RefResolver(base_uri=schema_path.as_uri(), referrer=schema)
        Draft202012Validator(schema, resolver=resolver).validate(snapshot.payload)


@pytest.mark.asyncio
async def test_orphan_subagent_runs_preserve_interrupted_state() -> None:
    """Interrupted subagent runs from DB or EventLog must stay 'interrupted' (not 'cancelled')."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from core.session.ids import as_chat_session_id

    app = _new_app()
    async with app.router.lifespan_context(app):
        container = app.state.container
        chat_key = f"web_{uuid4().hex[:12]}"
        chat_id = as_chat_session_id(chat_key)

        class _FakeRuns:
            async def list_for_parent_session(self, parent_sid: str, limit: int = 50):
                del parent_sid, limit
                return [
                    SimpleNamespace(
                        run_id="run_db_interrupted",
                        agent_id="research",
                        session_id="web_sub_db_int",
                        parent_run_id="run_parent_1",
                        state="interrupted",
                        started_at=datetime.now(UTC),
                    )
                ]

        container.query_handler._agent_runs = _FakeRuns()  # type: ignore[assignment]
        orphans = await container.query_handler._collect_orphan_subagent_runs(
            chat_id,
            messages=[],
            anchored=set(),
            seen_run_ids=set(),
            event_log_summaries=[
                {
                    "run_id": "run_ev_interrupted",
                    "agent_id": "research",
                    "session_id": "web_sub_ev_int",
                    "state": "interrupted",
                    "output": "",
                    "created_at": datetime.now(UTC).isoformat(),
                }
            ],
        )
        by_id = {item["run_id"]: item for item in orphans}
        assert by_id["run_db_interrupted"]["state"] == "interrupted"
        assert by_id["run_ev_interrupted"]["state"] == "interrupted"


def test_sse_turn_without_llm_credentials_fails_with_no_llm_credentials() -> None:
    """Unconfigured deployments must fail cleanly instead of returning scripted fallback text."""
    with TestClient(_new_app()) as client:
        auth_id, project_id = _login(client, "nocreds1")
        chat_id = f"web_{uuid4().hex[:12]}"

        with open_session_sse(
            client,
            chat_id,
            auth_session_id=auth_id,
            project_id=project_id,
        ) as sse:
            assert sse.receive()["type"] == "stream.snapshot"
            resp = post_turn(
                client,
                chat_id,
                auth_id,
                content="你好",
                project_id=project_id,
            )
            assert resp.status_code == 202
            events = sse.receive_turn(session_id=chat_id)

        terminal = events[-1]
        assert terminal["type"] == "run.state"
        assert terminal["payload"]["state"] == "failed"

        completed_items = [ev["payload"]["item"] for ev in events if ev["type"] == "item.completed"]
        assert not any(item["message_type"] == "assistant_response" for item in completed_items)
        assert not any(
            "Atlas scripted fallback" in str(item.get("display_content") or "")
            for item in completed_items
        )
        error_items = [
            item
            for item in completed_items
            if item["message_type"] == "system" and item.get("is_error") is True
        ]
        assert len(error_items) == 1
        assert error_items[0]["data"]["error_code"] == "no_llm_credentials"

        history = client.get(
            f"/api/sessions/{chat_id}/messages",
            headers=csrf_headers(auth_id),
        )
        assert history.status_code == 200
        msgs = history.json()["items"]
        assert any(
            m["message_type"] == "system"
            and m.get("is_error") is True
            and (m.get("data") or {}).get("error_code") == "no_llm_credentials"
            for m in msgs
        )
        assert all(
            "Atlas scripted fallback" not in str(m.get("display_content") or "") for m in msgs
        )
