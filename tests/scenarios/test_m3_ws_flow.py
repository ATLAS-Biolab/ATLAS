"""M3 SSE stream + HTTP command flow tests — API-1/4."""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from uuid import uuid4

import pytest
from apps.web_api.app_factory import create_app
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
    SseTestStream,
    open_session_sse,
    post_cancel,
    post_turn,
)

_TERMINAL_STATES = {"done", "failed", "error", "cancelled", "interrupted"}


class SlowScriptedLlmClient(ScriptedLlmClient):
    async def stream(self, *, model, messages, tools=None, **kwargs):
        del tools
        async for item in super().stream(model=model, messages=messages, tools=None, **kwargs):
            await asyncio.sleep(0.05)
            yield item


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    settings = AtlasSettings(
        database=DatabaseConfig(url="sqlite+aiosqlite:///:memory:"), auth=AuthConfig()
    )
    app = create_app(settings, dsn=":memory:")
    with TestClient(app) as test_client:
        llm = ScriptedLlmClient(
            steps=[LlmScriptStep(content="Hello from WS", finish_reason="stop")]
        )
        patch_scripted_llm(test_client.app.state.container, llm, monkeypatch)
        register = test_client.post(
            "/api/auth/register", json=register_payload("wsuser", "secret12")
        )
        assert register.status_code == 200
        login = test_client.post("/api/auth/login", json=register_payload("wsuser", "secret12"))
        assert login.status_code == 200
        test_client.auth_session_id = login.json()["auth_session_id"]
        test_client.project_id = create_test_project(
            test_client, csrf_headers(test_client.auth_session_id)
        )
        yield test_client


def _patch_llm(client: TestClient, llm: ScriptedLlmClient, monkeypatch: pytest.MonkeyPatch) -> None:
    patch_scripted_llm(client.app.state.container, llm, monkeypatch)


def _drain_snapshot(stream: SseTestStream) -> dict:
    """Consume initial stream.snapshot emitted on every fresh SSE subscribe."""
    snap = stream.receive()
    assert snap["type"] == "stream.snapshot"
    return snap


def test_api1_invalid_envelope_rejected(client: TestClient) -> None:
    chat_id = f"web_{uuid4().hex[:12]}"
    resp = client.post(
        f"/api/sessions/{chat_id}/turns",
        headers=csrf_headers(client.auth_session_id),
        json={"type": "query"},
    )
    assert resp.status_code == 422


def test_ws_session_usable_after_handler_exception(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    chat_id = f"web_{uuid4().hex[:12]}"
    handler = client.app.state.container.query_handler
    original_handle_query = handler.handle_query
    failed_once = False

    async def fail_once(*args, **kwargs):
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise RuntimeError("boom")
        return await original_handle_query(*args, **kwargs)

    monkeypatch.setattr(handler, "handle_query", fail_once)

    first = post_turn(
        client,
        chat_id,
        client.auth_session_id,
        content="trigger boom",
        project_id=client.project_id,
        message_id="msg_ping1234567",
    )
    assert first.status_code == 202

    deadline = time.monotonic() + 2.0
    while client.app.state.container.active_queries.is_running(chat_id):
        assert time.monotonic() < deadline, "session remained busy after handler exception"
        time.sleep(0.01)

    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        _drain_snapshot(stream)
        recovered = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="recovered",
            project_id=client.project_id,
            message_id="msg_recover12345",
        )
        assert recovered.status_code == 202
        events = stream.receive_turn(session_id=chat_id)
        for ev in events:
            assert (ev.get("payload", {}).get("error") or {}).get("code") != "session_busy"
        assert events[-1]["type"] == "run.state"
        assert events[-1]["payload"]["state"] == "done"


def test_login_ws_query_stream(client: TestClient) -> None:
    chat_id = f"web_{uuid4().hex[:12]}"
    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        _drain_snapshot(stream)
        resp = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="hi",
            project_id=client.project_id,
            message_id="msg_abc123456789",
        )
        assert resp.status_code == 202
        events = stream.receive_turn(session_id=chat_id)
        types = [ev["type"] for ev in events]
        assert any(
            ev["type"] == "run.state" and ev["payload"].get("state") == "running" for ev in events
        )
        assert "item.completed" in types or "item.delta" in types
        assert events[-1]["type"] == "run.state"
        assert events[-1]["payload"]["state"] == "done"


def test_query_emits_single_assistant_message_envelope(client: TestClient) -> None:
    chat_id = f"web_{uuid4().hex[:12]}"
    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        _drain_snapshot(stream)
        resp = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="hi",
            project_id=client.project_id,
            message_id="msg_abc123456789",
        )
        assert resp.status_code == 202
        events = stream.receive_turn(session_id=chat_id)
        assistant_messages = [
            ev
            for ev in events
            if ev["type"] == "item.completed"
            and ev["payload"]["item"].get("message_type") == "assistant_response"
        ]
        assert len(assistant_messages) == 1


class CountingLlmClient(ScriptedLlmClient):
    """Reports how many user-turn messages were in the LLM request (excluding model-only carriers)."""

    @staticmethod
    def _user_turns(messages: list[dict]) -> int:
        return sum(
            1
            for item in messages
            if item.get("role") == "user"
            and not str(item.get("content") or "").startswith("<system-reminder>")
        )

    async def stream(self, *, model, messages, tools=None, **kwargs):
        del model, tools, kwargs
        user_count = self._user_turns(messages)
        text = f"user_messages={user_count}"
        yield {"delta_content": text, "finish_reason": None}
        yield {"delta_content": "", "finish_reason": "stop"}

    async def complete(self, *, model, messages, tools=None, **kwargs):
        del model, tools, kwargs
        user_count = self._user_turns(messages)
        return {
            "content": f"user_messages={user_count}",
            "tool_calls": None,
            "finish_reason": "stop",
        }


def test_reconnect_restores_llm_context(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_llm(client, CountingLlmClient(), monkeypatch)
    chat_id = f"web_{uuid4().hex[:12]}"
    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        _drain_snapshot(stream)
        resp = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="hello",
            project_id=client.project_id,
            message_id="msg_abc123456789",
        )
        assert resp.status_code == 202
        stream.receive_turn(session_id=chat_id)

    # Evict cached QuerySession to verify full DB-backed LLM context restoration on reconnect.
    client.app.state.container.session_commands._query_sessions.pop(chat_id, None)  # noqa: SLF001

    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        _drain_snapshot(stream)
        resp = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="follow up",
            project_id=client.project_id,
            message_id="msg_followup12345",
        )
        assert resp.status_code == 202
        events = stream.receive_turn(session_id=chat_id)
        chunks = [
            ev["payload"]["delta"]
            for ev in events
            if ev["type"] == "item.delta" and ev["payload"].get("channel") == "text"
        ]
        assert "user_messages=2" in "".join(chunks)


def test_new_session_sends_empty_sync_messages(client: TestClient) -> None:
    """New sessions must sync (even if empty) so the UI can leave historyLoading."""
    chat_id = f"web_{uuid4().hex[:12]}"
    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        snap = _drain_snapshot(stream)
        assert snap["payload"]["messages"] == []


def test_reconnect_sync_messages(client: TestClient) -> None:
    chat_id = f"web_{uuid4().hex[:12]}"
    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        _drain_snapshot(stream)
        resp = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="hello",
            project_id=client.project_id,
            message_id="msg_abc123456789",
        )
        assert resp.status_code == 202
        stream.receive_turn(session_id=chat_id)

    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        snap = _drain_snapshot(stream)
        assert len(snap["payload"]["messages"]) >= 1
        assert snap["payload"]["has_more"] is False


def test_reconnect_restore_history_failure_does_not_crash_endpoint(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重连时快照构建抛错不得泄漏订阅或导致后续重连卡死。"""
    chat_id = f"web_{uuid4().hex[:12]}"
    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        _drain_snapshot(stream)
        resp = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="hello",
            project_id=client.project_id,
            message_id="msg_abc123456789",
        )
        assert resp.status_code == 202
        stream.receive_turn(session_id=chat_id)

    async def fail_snapshot(*args, **kwargs):
        del args, kwargs
        raise RuntimeError('Cannot call "send" once a close message has been sent.')

    with monkeypatch.context() as mp:
        mp.setattr(client.app.state.container.query_handler, "build_snapshot", fail_snapshot)
        with (
            suppress(Exception),
            open_session_sse(
                client,
                chat_id,
                auth_session_id=client.auth_session_id,
                project_id=client.project_id,
            ) as failed_stream,
        ):
            assert failed_stream.status_code == 500

    # Subscription must be cleaned up on failure so no orphan subscribers remain.
    assert not client.app.state.container.fanout._local.get(chat_id)  # noqa: SLF001

    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        assert stream.status_code == 200
        snap = _drain_snapshot(stream)
        assert len(snap["payload"]["messages"]) >= 1


def test_cancel_query_stops_stream(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    long_text = "chunked-stream-response-" + ("x" * 48)
    llm = SlowScriptedLlmClient(steps=[LlmScriptStep(content=long_text, finish_reason="stop")])
    _patch_llm(client, llm, monkeypatch)
    chat_id = f"web_{uuid4().hex[:12]}"
    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        _drain_snapshot(stream)
        resp = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="slow",
            project_id=client.project_id,
            message_id="msg_abc123456789",
        )
        assert resp.status_code == 202
        chunks: list[str] = []
        cancelled = False
        terminal_state: str | None = None
        while True:
            ev = stream.receive()
            if ev["type"] == "item.delta" and ev["payload"].get("channel") == "text":
                chunks.append(ev["payload"]["delta"])
                if len(chunks) >= 2 and not cancelled:
                    cancelled = True
                    cancel_resp = post_cancel(
                        client,
                        chat_id,
                        client.auth_session_id,
                        project_id=client.project_id,
                    )
                    assert cancel_resp.status_code == 200
            if (
                ev["type"] == "run.state"
                and ev["session_id"] == chat_id
                and ev["payload"].get("state") in _TERMINAL_STATES
            ):
                terminal_state = ev["payload"]["state"]
                break
        assert terminal_state is not None
        assert len("".join(chunks)) < len(long_text)


def test_query_stream_emits_message_stream_chunks(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "Hello from WS chunks"
    llm = ScriptedLlmClient(steps=[LlmScriptStep(content=text, finish_reason="stop")])
    _patch_llm(client, llm, monkeypatch)
    chat_id = f"web_{uuid4().hex[:12]}"
    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        _drain_snapshot(stream)
        resp = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="stream",
            project_id=client.project_id,
            message_id="msg_abc123456789",
        )
        assert resp.status_code == 202
        events = stream.receive_turn(session_id=chat_id)
        chunks = [
            ev["payload"]["delta"]
            for ev in events
            if ev["type"] == "item.delta" and ev["payload"].get("channel") == "text"
        ]
        assert chunks
        assert "".join(chunks) == text


def test_session_title_updates_after_first_and_second_user_message(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = ScriptedLlmClient(
        steps=[
            LlmScriptStep(content="first reply", finish_reason="stop"),
            LlmScriptStep(content="second reply", finish_reason="stop"),
            LlmScriptStep(content="登录故障排查", finish_reason="stop"),
        ]
    )
    _patch_llm(client, llm, monkeypatch)
    chat_id = f"web_{uuid4().hex[:12]}"
    with open_session_sse(
        client, chat_id, auth_session_id=client.auth_session_id, project_id=client.project_id
    ) as stream:
        _drain_snapshot(stream)
        resp1 = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="登录失败时页面一直转圈，需要排查原因",
            project_id=client.project_id,
            message_id="msg_titlefirst12",
        )
        assert resp1.status_code == 202
        events1 = stream.receive_turn(session_id=chat_id)
        first_title = ""
        for ev in events1:
            if ev["type"] == "session.updated" and "title" in ev["payload"]:
                first_title = ev["payload"]["title"]
        assert first_title == "登录失败时页面一直转圈，需要排查原因"

        resp2 = post_turn(
            client,
            chat_id,
            client.auth_session_id,
            content="用户点击登录按钮后没有任何错误提示",
            project_id=client.project_id,
            message_id="msg_titlesecond1",
        )
        assert resp2.status_code == 202
        generated_title = ""
        got_done = False
        # LLM 标题在 run.state(done) 之后发送，避免终稿上屏后 composer 仍停在运行态。
        while not (got_done and generated_title):
            ev = stream.receive()
            if ev["type"] == "session.updated" and "title" in ev["payload"]:
                generated_title = ev["payload"]["title"]
            if (
                ev["type"] == "run.state"
                and ev["session_id"] == chat_id
                and ev["payload"].get("state") == "done"
            ):
                got_done = True
        assert generated_title == "登录故障排查"
