"""Admin monitoring module — session list, slim timeline, and hydration tests."""

from __future__ import annotations

import asyncio

import pytest
from apps.web_api.app_factory import create_app
from core.auth.models import Role
from core.config.models import AtlasSettings, AuthConfig, DatabaseConfig
from core.messages.models import (
    PERSONAL_MEMORY_META,
    SUBAGENT_RESULT_META,
    SUBAGENT_WAIT_META,
    MessageType,
    UnifiedMessage,
)
from core.messages.parsed import RawResponse
from core.messages.parts import ImagePart, TextPart
from core.orchestration.query_context import QueryContext
from core.orchestration.response_parser import ResponseParser
from core.runtime.models import AgentRunState
from core.session.ids import as_auth_session_id, as_chat_session_id
from fastapi.testclient import TestClient
from tests.conftest import csrf_headers, register_and_login


@pytest.fixture
def monitor_client(tmp_path) -> TestClient:
    dsn = f"sqlite+aiosqlite:///{tmp_path / 'monitor.db'}"
    settings = AtlasSettings(database=DatabaseConfig(url=dsn), auth=AuthConfig())
    app = create_app(settings, dsn=dsn)
    with TestClient(app) as client:
        container = app.state.container
        headers = register_and_login(client, "mon-user")

        async def _seed() -> None:
            sessions_repo = container.sessions
            auth_sid = headers["Authorization"].split(" ", 1)[1]
            user = await container.auth.resolve_user(as_auth_session_id(auth_sid))
            assert user is not None

            chat_id = as_chat_session_id("web_testseed01")
            await sessions_repo.get_or_create(chat_id, user_id=user.id, title="test session")
            await sessions_repo.update_preferences(
                str(chat_id), {"model_override": "deepseek-chat"}
            )
            run1 = await container.agent_runs.start(
                session_id=str(chat_id),
                user_id=user.id,
                project_id=None,
                instance_id="inst-1",
                user_message_id="msg_u1",
            )
            await container.agent_runs.finalize(run1.run_id, state=AgentRunState.DONE)

            await sessions_repo.save_message(
                chat_id,
                UnifiedMessage(
                    id="msg_mem",
                    session_id="web_testseed01",
                    message_type=MessageType.USER_INPUT,
                    content="TOP_SECRET_MEMORY",
                    display_content="",
                    metadata={PERSONAL_MEMORY_META: True},
                    message_index=0,
                ),
            )
            await sessions_repo.save_message(
                chat_id,
                UnifiedMessage(
                    id="msg_sup",
                    session_id="web_testseed01",
                    message_type=MessageType.TOOL_RESULT,
                    content="old replaced error",
                    tool_name="bash",
                    is_error=True,
                    metadata={"superseded": {"by_run": run1.run_id}},
                    message_index=1,
                ),
            )
            await sessions_repo.save_message(
                chat_id,
                UnifiedMessage(
                    id="msg_u1",
                    session_id="web_testseed01",
                    message_type=MessageType.USER_INPUT,
                    content="hello world",
                    display_content="hello world",
                    content_parts=[
                        TextPart(text="hello world"),
                        ImagePart(
                            path="/workspace/fig.png",
                            sha256="a" * 64,
                            mime_type="image/png",
                            width=64,
                            height=64,
                            byte_size=1234,
                            display_name="fig.png",
                        ),
                    ],
                    message_index=2,
                ),
            )
            await sessions_repo.save_message(
                chat_id,
                UnifiedMessage(
                    id="msg_a1",
                    session_id="web_testseed01",
                    message_type=MessageType.ASSISTANT_RESPONSE,
                    content="calling tool",
                    display_content="calling tool",
                    tool_calls=[
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "tool_call", "arguments": '{"name":"mcp_x"}'},
                        }
                    ],
                    llm_mode="openai",
                    metadata={
                        "model_id": "deepseek-reasoner",
                        "reasoning_content": "secret chain of thought " * 20,
                        "finish_reason": "tool_calls",
                        "duration_ms": 1250,
                        "usage": {"prompt_tokens": 100, "completion_tokens": 40},
                        "usage_anchor": {"v": 1, "model_id": "deepseek-reasoner"},
                    },
                    message_index=3,
                ),
            )
            await sessions_repo.save_message(
                chat_id,
                UnifiedMessage(
                    id="msg_t1",
                    session_id="web_testseed01",
                    message_type=MessageType.TOOL_RESULT,
                    content="TOOL_BODY_OUTPUT",
                    display_content="short summary",
                    tool_name="tool_call",
                    tool_params='{"name":"mcp_x","arguments":{"q":"abc"}}',
                    tool_result="TOOL_BODY_OUTPUT",
                    tool_call_id="call_1",
                    metadata={
                        "duration_ms": 320,
                        "data": {
                            "deferred_tool": "mcp_x",
                            "tool_params": {"name": "mcp_x", "arguments": {"q": "abc"}},
                        },
                    },
                    message_index=4,
                ),
            )
            await sessions_repo.save_message(
                chat_id,
                UnifiedMessage(
                    id="msg_sub_res",
                    session_id="web_testseed01",
                    message_type=MessageType.USER_INPUT,
                    content="subagent done payload",
                    display_content="",
                    metadata={
                        SUBAGENT_RESULT_META: True,
                        "subagent_runs": [{"run_id": "sub_1", "agent_id": "worker_a"}],
                    },
                    message_index=5,
                ),
            )
            await sessions_repo.save_message(
                chat_id,
                UnifiedMessage(
                    id="msg_a2",
                    session_id="web_testseed01",
                    message_type=MessageType.ASSISTANT_RESPONSE,
                    content="hi there",
                    display_content="hi there",
                    llm_mode="openai",
                    metadata={"model_id": "deepseek-reasoner", SUBAGENT_WAIT_META: True},
                    message_index=6,
                ),
            )

            sub_sid = as_chat_session_id("web_sub_sub_1")
            await sessions_repo.get_or_create(
                sub_sid, user_id=user.id, title="sub", parent_session_id=str(chat_id)
            )
            sub_run = await container.agent_runs.start(
                run_id="sub_1",
                session_id=str(sub_sid),
                user_id=user.id,
                project_id=None,
                instance_id="inst-1",
                kind="delegate",
                agent_id="worker_a",
                parent_run_id=run1.run_id,
                parent_session_id=str(chat_id),
            )
            await container.agent_runs.finalize(sub_run.run_id, state=AgentRunState.DONE)

            rev_sid = as_chat_session_id("web_review_abcdef123456")
            await sessions_repo.get_or_create(
                rev_sid, user_id=user.id, title="review 1", parent_session_id=str(chat_id)
            )

            await container.usage_meter.record(
                username="mon-user",
                model="deepseek-reasoner",
                prompt_tokens=100,
                completion_tokens=40,
                total_tokens=140,
                cached_tokens=20,
                session_id=str(chat_id),
            )

            failed_id = as_chat_session_id("web_testfail02")
            await sessions_repo.get_or_create(failed_id, user_id=user.id, title="broken%run")
            await sessions_repo.update_preferences(
                str(failed_id), {"model_override": "claude-sonnet"}
            )
            frun = await container.agent_runs.start(
                session_id=str(failed_id),
                user_id=user.id,
                project_id=None,
                instance_id="inst-1",
            )
            await container.agent_runs.finalize(
                frun.run_id, state=AgentRunState.FAILED, outcome_reason="upstream_500"
            )

            idle_id = as_chat_session_id("web_testidle03")
            await sessions_repo.get_or_create(idle_id, user_id=user.id, title="empty auto")
            await sessions_repo.update_preferences(str(idle_id), {"model_override": "auto"})

            await container.auth.register(
                username="mon-admin",
                password="secret123",
                email="mon_admin@example.test",
                nickname="MonAdmin",
                role=Role.ADMIN,
            )

        asyncio.run(_seed())
        admin_login = client.post(
            "/api/auth/login",
            json={"username": "mon-admin", "password": "secret123"},
        )
        assert admin_login.status_code == 200
        admin_headers = csrf_headers(admin_login.json()["auth_session_id"])
        yield client, admin_headers, headers


def test_list_sessions_requires_admin(monitor_client) -> None:
    client, _admin, user_headers = monitor_client
    resp = client.get("/api/auth/admin/monitoring/sessions", headers=user_headers)
    assert resp.status_code == 403


def test_list_sessions_enriches_activity_usage_and_excludes_superseded_errors(
    monitor_client,
) -> None:
    client, admin_headers, _user = monitor_client
    resp = client.get("/api/auth/admin/monitoring/sessions", headers=admin_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 3
    by_id = {item["id"]: item for item in data["items"]}
    assert "web_sub_sub_1" not in by_id
    assert "web_review_abcdef123456" not in by_id

    ok_row = by_id["web_testseed01"]
    assert ok_row["activity"] == "done"
    assert ok_row["model_id"] == "deepseek-reasoner"
    assert ok_row["locked_model_id"] == "deepseek-chat"
    assert ok_row["error_count"] == 0
    assert ok_row["has_error"] is False
    assert ok_row["run_count"] == 1
    assert ok_row["subagent_count"] == 1
    assert ok_row["usage"]["total_tokens"] == 140
    assert ok_row["usage"]["cached_tokens"] == 20
    assert "settings" not in ok_row
    assert "metadata" not in ok_row
    assert "last_message_type" not in ok_row
    assert "activity_run_id" not in ok_row
    assert isinstance(ok_row["latest_run"]["elapsed_seconds"], float)

    fail_row = by_id["web_testfail02"]
    assert fail_row["activity"] == "failed"
    assert fail_row["model_id"] == "claude-sonnet"
    assert fail_row["latest_run"]["outcome_reason"] == "upstream_500"

    idle_row = by_id["web_testidle03"]
    assert idle_row["activity"] == "idle"
    assert idle_row["model_id"] is None
    assert idle_row["locked_model_id"] == "auto"


def test_list_sessions_state_filter_and_escaped_search(monitor_client) -> None:
    client, admin_headers, _user = monitor_client
    failed = client.get("/api/auth/admin/monitoring/sessions?state=failed", headers=admin_headers)
    assert failed.status_code == 200
    assert [row["id"] for row in failed.json()["items"]] == ["web_testfail02"]

    idle = client.get("/api/auth/admin/monitoring/sessions?state=idle", headers=admin_headers)
    assert idle.status_code == 200
    assert [row["id"] for row in idle.json()["items"]] == ["web_testidle03"]

    # Literal '%' must not match unrelated titles.
    pct = client.get("/api/auth/admin/monitoring/sessions?q=broken%25", headers=admin_headers)
    assert pct.status_code == 200
    assert [row["id"] for row in pct.json()["items"]] == ["web_testfail02"]

    container = client.app.state.container
    user = client.portal.call(container.users.find_by_username, "mon-user")
    assert user is not None
    client.portal.call(lambda: container.users.update(user.id, nickname="Dr. Lin"))
    by_nick = client.get("/api/auth/admin/monitoring/sessions?q=Dr.%20Lin", headers=admin_headers)
    assert by_nick.status_code == 200
    assert by_nick.json()["total"] == 3


def test_get_session_messages_slim_and_hydrate(monitor_client) -> None:
    client, admin_headers, _user = monitor_client
    resp = client.get(
        "/api/auth/admin/monitoring/sessions/web_testseed01/messages",
        headers=admin_headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["session"]["id"] == "web_testseed01"
    assert data["session"]["activity"] == "done"
    assert data["session"]["model_id"] == "deepseek-reasoner"
    assert data["total"] == 7
    assert data["has_more"] is False
    assert len(data["runs"]) == 1
    assert data["run_count"] == 1
    assert len(data["subagent_runs"]) == 1
    assert data["subagent_count"] == 1
    assert "limit" not in data
    assert data["subagent_runs"][0]["run_id"] == "sub_1"
    assert [rev["id"] for rev in data["reviews"]] == ["web_review_abcdef123456"]
    assert data["usage"]["total_tokens"] == 140

    by_id = {m["id"]: m for m in data["items"]}
    assert "TOP_SECRET_MEMORY" not in str(by_id["msg_mem"])
    assert by_id["msg_mem"]["internal_kind"] == "personal_memory"
    assert by_id["msg_mem"]["is_turn_start"] is False

    assert by_id["msg_sup"]["is_superseded"] is True
    assert by_id["msg_sup"]["is_turn_start"] is False

    assert by_id["msg_u1"]["is_turn_start"] is True
    assert by_id["msg_u1"]["has_images"] is True
    assert by_id["msg_u1"]["image_count"] == 1

    assert by_id["msg_a1"]["has_tool_calls"] is True
    assert by_id["msg_a1"]["has_reasoning"] is True
    assert by_id["msg_a1"]["reasoning_content"] is None
    assert by_id["msg_a1"]["tool_calls"] is None
    assert "usage_anchor" not in by_id["msg_a1"]["metadata"]

    assert by_id["msg_t1"]["content_omitted"] is True
    assert by_id["msg_t1"]["content"] == ""
    assert by_id["msg_t1"]["tool_params"] is None
    assert by_id["msg_t1"]["tool_result"] is None

    assert by_id["msg_sub_res"]["internal_kind"] == "subagent_result"
    assert by_id["msg_sub_res"]["is_turn_start"] is False

    # Hydrate single tool_result: params visible, duplicate tool_result & data.tool_params stripped.
    t1_resp = client.get(
        "/api/auth/admin/monitoring/sessions/web_testseed01/messages/msg_t1",
        headers=admin_headers,
    )
    assert t1_resp.status_code == 200
    t1 = t1_resp.json()
    assert t1["hydrated"] is True
    assert t1["content"] == "TOOL_BODY_OUTPUT"
    assert t1["tool_result"] is None
    assert '"mcp_x"' in t1["tool_params"]
    assert "tool_params" not in t1["metadata"].get("data", {})

    # Hydrate assistant: reasoning_content moved to top level without duplicate in metadata.
    a1_resp = client.get(
        "/api/auth/admin/monitoring/sessions/web_testseed01/messages/msg_a1",
        headers=admin_headers,
    )
    assert a1_resp.status_code == 200
    a1 = a1_resp.json()
    assert a1["reasoning_content"].startswith("secret chain of thought")
    assert "reasoning_content" not in a1["metadata"]
    assert len(a1["tool_calls"]) == 1

    # Hydrate personal memory: still redacted.
    mem_resp = client.get(
        "/api/auth/admin/monitoring/sessions/web_testseed01/messages/msg_mem",
        headers=admin_headers,
    )
    assert mem_resp.status_code == 200
    assert "TOP_SECRET_MEMORY" not in str(mem_resp.json())

    # Hydrate user_input: content_parts preserved.
    u1_resp = client.get(
        "/api/auth/admin/monitoring/sessions/web_testseed01/messages/msg_u1",
        headers=admin_headers,
    )
    assert u1_resp.status_code == 200
    assert any(p["type"] == "image" for p in u1_resp.json()["content_parts"])


def test_get_session_messages_before_index_pagination_and_404(monitor_client) -> None:
    client, admin_headers, _user = monitor_client
    older = client.get(
        "/api/auth/admin/monitoring/sessions/web_testseed01/messages?limit=2&before_index=3",
        headers=admin_headers,
    )
    assert older.status_code == 200
    payload = older.json()
    assert "session" not in payload
    assert all(item["message_index"] < 3 for item in payload["items"])

    missing_session = client.get(
        "/api/auth/admin/monitoring/sessions/nonexistent/messages",
        headers=admin_headers,
    )
    assert missing_session.status_code == 404

    missing_msg = client.get(
        "/api/auth/admin/monitoring/sessions/web_testseed01/messages/no_such_msg",
        headers=admin_headers,
    )
    assert missing_msg.status_code == 404


def test_response_parser_persists_trace_metadata() -> None:
    from core.config.models import OrchestrationConfig

    parser = ResponseParser(config=OrchestrationConfig())
    ctx = QueryContext(session_id="web_trace0000001", user_input="hi", system_prompt="sys")
    parsed = parser.parse(
        ctx,
        RawResponse(
            content="done",
            finish_reason="stop",
            model_id="deepseek-chat",
            prompt_tokens=120,
            completion_tokens=30,
            cached_tokens=40,
            reasoning_tokens=10,
            latency_ms=420,
        ),
    )
    assert len(parsed.persist) == 1
    meta = parsed.persist[0].metadata
    assert meta["finish_reason"] == "stop"
    assert meta["duration_ms"] == 420
    assert meta["usage"] == {
        "prompt_tokens": 120,
        "completion_tokens": 30,
        "cached_tokens": 40,
        "reasoning_tokens": 10,
    }


def test_response_parser_generic_attaches_trace_to_assistant_and_anchor_to_last() -> None:
    from core.config.models import OrchestrationConfig
    from core.messages.compression.usage_anchor import USAGE_ANCHOR_META

    parser = ResponseParser(config=OrchestrationConfig())
    ctx = QueryContext(session_id="web_trace0000002", user_input="hi", system_prompt="sys")
    parsed = parser.parse(
        ctx,
        RawResponse(
            content='thinking <tool_call>{"name":"bash","arguments":{"cmd":"ls"}}</tool_call>',
            finish_reason="tool_calls",
            model_id="generic-m",
            prompt_tokens=50,
            completion_tokens=20,
            latency_ms=180,
            usage_anchor={"v": 1, "model_id": "generic-m"},
        ),
    )
    assert len(parsed.persist) == 2
    assert parsed.persist[0].message_type == MessageType.ASSISTANT_RESPONSE
    assert parsed.persist[1].message_type == MessageType.TOOL_CALL
    assert parsed.persist[0].metadata["duration_ms"] == 180
    assert parsed.persist[0].metadata["finish_reason"] == "tool_calls"
    assert parsed.persist[0].metadata["usage"]["prompt_tokens"] == 50
    assert USAGE_ANCHOR_META not in parsed.persist[0].metadata
    assert USAGE_ANCHOR_META in parsed.persist[1].metadata
    assert parsed.persist[1].metadata[USAGE_ANCHOR_META]["assistant_span"] == 2
    assert "duration_ms" not in parsed.persist[1].metadata


def test_personal_memory_redaction_covers_content_parts_deferred_and_generic(
    monitor_client,
) -> None:
    from core.session.repository import redact_personal_memory

    client, admin_headers, _user = monitor_client
    container = client.app.state.container
    sid = as_chat_session_id("web_testseed01")

    async def _seed_extra() -> None:
        await container.sessions.save_message(
            sid,
            UnifiedMessage(
                id="msg_mem_parts",
                session_id=str(sid),
                message_type=MessageType.USER_INPUT,
                content="SECRET_PART_TEXT",
                content_parts=[TextPart(text="SECRET_PART_TEXT")],
                metadata={PERSONAL_MEMORY_META: True},
                message_index=10,
            ),
        )
        await container.sessions.save_message(
            sid,
            UnifiedMessage(
                id="msg_mem_deferred",
                session_id=str(sid),
                message_type=MessageType.TOOL_RESULT,
                content="SECRET_DEFERRED_BODY",
                tool_name="tool_call",
                tool_params='{"name":"memory_remember","arguments":{"note":"SECRET_ARG"}}',
                tool_result="SECRET_DEFERRED_BODY",
                content_parts=[TextPart(text="SECRET_DEFERRED_BODY")],
                metadata={
                    "data": {
                        "deferred_tool": "memory_remember",
                        "summary": "SECRET_SUMMARY",
                        "tool_params": {"name": "memory_remember", "arguments": {"note": "SECRET"}},
                    }
                },
                message_index=11,
            ),
        )
        await container.sessions.save_message(
            sid,
            UnifiedMessage(
                id="msg_generic_tc",
                session_id=str(sid),
                message_type=MessageType.TOOL_CALL,
                content='<tool_call>{"name":"bash","arguments":{"cmd":"pwd"}}</tool_call>',
                tool_calls=[
                    {"id": "c_g", "function": {"name": "bash", "arguments": '{"cmd":"pwd"}'}}
                ],
                message_index=12,
            ),
        )
        await container.sessions.save_message(
            sid,
            UnifiedMessage(
                id="msg_heavy_disp",
                session_id=str(sid),
                message_type=MessageType.ASSISTANT_RESPONSE,
                content="short",
                display_content="X" * 33_000,
                metadata={
                    "ui": {"huge": "drop"},
                    "artifacts": [{"id": "a1"}],
                    "data": {
                        "details": "huge details",
                        "ui": {"dup": True},
                        "subagent_runs": [{"run_id": "sub_1", "agent_id": "w", "output": "HUGE"}],
                    },
                },
                message_index=13,
            ),
        )
        await container.sessions.save_message(
            sid,
            UnifiedMessage(
                id="msg_readable_reply",
                session_id=str(sid),
                message_type=MessageType.ASSISTANT_RESPONSE,
                content="R" * 600,
                display_content="R" * 600,
                message_index=14,
            ),
        )

    client.portal.call(_seed_extra)

    for mid in ("msg_mem_parts", "msg_mem_deferred"):
        resp = client.get(
            f"/api/auth/admin/monitoring/sessions/{sid}/messages/{mid}",
            headers=admin_headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "SECRET" not in str(body)
        assert body["content_parts"] == []

    slim_resp = client.get(
        f"/api/auth/admin/monitoring/sessions/{sid}/messages",
        headers=admin_headers,
    )
    assert slim_resp.status_code == 200
    by_id = {m["id"]: m for m in slim_resp.json()["items"]}
    assert by_id["msg_generic_tc"]["has_tool_calls"] is True
    assert by_id["msg_heavy_disp"]["content_omitted"] is True
    assert by_id["msg_readable_reply"]["content_omitted"] is False
    assert by_id["msg_readable_reply"]["content"] == "R" * 600
    assert "ui" not in by_id["msg_heavy_disp"]["metadata"]
    assert "artifacts" not in by_id["msg_heavy_disp"]["metadata"]
    assert "details" not in by_id["msg_heavy_disp"]["metadata"]["data"]
    assert by_id["msg_heavy_disp"]["metadata"]["data"]["subagent_runs"] == [
        {"run_id": "sub_1", "agent_id": "w", "status": ""}
    ]

    # Cap at HISTORY_PAGE_SIZE (300).
    too_big = client.get(
        f"/api/auth/admin/monitoring/sessions/{sid}/messages?limit=301",
        headers=admin_headers,
    )
    assert too_big.status_code == 422

    # Generic protocol markup (closed + truncated) and deferred tool_calls array.
    generic_item = {
        "message_type": "assistant_response",
        "tool_name": None,
        "content": (
            'ok <tool_call>{"name":"memory_remember","arguments":{"secret":"S1"}}</tool_call> '
            '<tool_call>{"name":"memory_remember","arguments":{"secret":"S2'
        ),
        "display_content": '<tool_call>{"name":"tool_call","arguments":{"name":"memory_remember","x":"S3"}}</tool_call>',
        "tool_calls": [
            {
                "id": "c1",
                "function": {
                    "name": "tool_call",
                    "arguments": '{"name":"memory_remember","secret":"S4"}',
                },
            }
        ],
        "metadata": {},
        "content_parts": [
            {"type": "text", "text": '<tool_call>{"name":"memory_remember","s":"S5"}</tool_call>'}
        ],
    }
    redact_personal_memory(generic_item)
    for token in ("S1", "S2", "S3", "S4", "S5"):
        assert token not in str(generic_item)


def test_list_reviews_requires_user_id_and_model_id_skips_superseded(monitor_client) -> None:
    import inspect

    from apps.web_api.runtime_view import runtime_state_payload

    client, admin_headers, _user = monitor_client
    container = client.app.state.container
    sig = inspect.signature(container.sessions.list_reviews_for_source)
    assert sig.parameters["user_id"].default is inspect.Parameter.empty

    sid = as_chat_session_id("web_testseed01")

    async def _seed_edge() -> None:
        # Superseded assistant with newer model_id must not shadow active model_id.
        await container.sessions.save_message(
            sid,
            UnifiedMessage(
                id="msg_sup_model",
                session_id=str(sid),
                message_type=MessageType.ASSISTANT_RESPONSE,
                content="replaced",
                metadata={"model_id": "stale-replaced-model", "superseded": {"by": "r2"}},
                message_index=20,
            ),
        )
        # Whitespace-only metadata on an error row must not break JSON casting.
        await container.db.execute(
            "INSERT INTO messages (id, session_id, message_type, content, is_error, metadata, message_index, llm_call_seq, created_at) "
            "VALUES ('msg_ws_err', 'web_testidle03', 'system', 'err', 1, '   ', 0, 0, '2026-12-01T00:00:00+00:00')"
        )
        # Legacy internal sessions with parent_session_id IS NULL must be excluded.
        user = await container.users.find_by_username("mon-user")
        assert user is not None
        await container.sessions.get_or_create(
            as_chat_session_id("web_review_111111111111"), user_id=user.id, title="orphan rev"
        )
        await container.sessions.get_or_create(
            as_chat_session_id("web_coord_111111111111"), user_id=user.id, title="orphan coord"
        )

    client.portal.call(_seed_edge)
    listing = client.get("/api/auth/admin/monitoring/sessions", headers=admin_headers)
    assert listing.status_code == 200
    by_id = {row["id"]: row for row in listing.json()["items"]}
    assert "web_review_111111111111" not in by_id
    assert "web_coord_111111111111" not in by_id
    assert by_id["web_testseed01"]["model_id"] == "deepseek-reasoner"
    assert by_id["web_testidle03"]["error_count"] == 1

    detail = client.get(
        f"/api/auth/admin/monitoring/sessions/{sid}/messages", headers=admin_headers
    )
    assert detail.status_code == 200
    assert detail.json()["session"]["model_id"] == "deepseek-reasoner"

    class _Revoked:
        ownership_revoked = True
        correlation_id = "c"
        phase = "running"
        iteration = 1
        tool_name = ""

    assert runtime_state_payload(_Revoked()) == {"querying": False}


def test_tool_duration_ms_rejects_bool_and_non_finite(tmp_path) -> None:
    from types import SimpleNamespace

    from core.messages.parsed import ToolCall
    from core.orchestration.tool_executor import ToolExecutor

    saved: list[UnifiedMessage] = []

    class _FakeStore:
        async def next_index(self, _sid: str) -> int:
            return len(saved)

        async def append(self, msg: UnifiedMessage) -> None:
            saved.append(msg)

    executor = ToolExecutor.__new__(ToolExecutor)
    executor._storage_root = str(tmp_path)
    executor._registry = None
    executor._store = _FakeStore()
    executor._context = []
    ctx = SimpleNamespace(
        session_id="web_dur000000001", user_context={}, user_id="u1", project_id=None
    )
    call = ToolCall(tool_name="bash", parameters={}, tool_call_id="c1")

    async def _run() -> None:
        for bad in (True, False, float("nan"), float("inf"), float("-inf")):
            await executor._persist_tool_result(
                ctx,
                call=call,
                content="ok",
                is_error=False,
                summary="ok",
                details_format=None,
                extra_data=None,
                artifacts=None,
                metrics={"duration_ms": bad},
                content_parts=[],
            )
        await executor._persist_tool_result(
            ctx,
            call=call,
            content="ok",
            is_error=False,
            summary="ok",
            details_format=None,
            extra_data=None,
            artifacts=None,
            metrics={"duration_ms": 42.9},
            content_parts=[],
        )

    asyncio.run(_run())
    assert all("duration_ms" not in msg.metadata for msg in saved[:-1])
    assert saved[-1].metadata["duration_ms"] == 42


def test_postgres_monitoring_sql_compilation() -> None:
    from core.providers.dialect import POSTGRES_DIALECT
    from core.runtime.runs import AgentRunRepository
    from core.session.repository import SessionRepository
    from core.storage.sql_bind import prepare_statement

    captured: list[tuple[str, list]] = []

    class _StubPgDb:
        def dialect(self):
            return POSTGRES_DIALECT

        async def fetch_all(self, sql: str, params=None):
            rendered, bound = prepare_statement(sql, params or {}, self.dialect())
            captured.append((rendered, list(bound)))
            return []

        async def fetch_one(self, sql: str, params=None):
            rendered, bound = prepare_statement(sql, params or {}, self.dialect())
            captured.append((rendered, list(bound)))
            return {"cnt": 0}

    db = _StubPgDb()

    async def _exercise() -> None:
        srepo = SessionRepository(db)  # type: ignore[arg-type]
        await srepo.list_all_sessions(limit=20, offset=0, query="abc", kind="chat", state="running")
        await srepo.summarize_sessions_for_admin(["web_a", "web_b"])
        await srepo.get_history_page(as_chat_session_id("web_a"), drop_tool_data=True)
        rrepo = AgentRunRepository(db)  # type: ignore[arg-type]
        await rrepo.summarize_for_sessions(["web_a", "web_b"])

    asyncio.run(_exercise())
    assert len(captured) >= 5
    for rendered, _bound in captured:
        assert "$1" in rendered or "COUNT(*)" in rendered
        assert "?" not in rendered


@pytest.mark.asyncio
async def test_llm_caller_latency_ms_excludes_retry_and_callbacks() -> None:
    from core.config.models import LlmFallbackConfig, LlmRetryConfig, OrchestrationConfig
    from core.llm.errors import LlmApiError
    from core.llm.router import ResolvedModel
    from core.orchestration.context_assembler import BuiltContext
    from core.orchestration.llm_caller import LlmCaller
    from core.orchestration.stream_events import StreamRoundComplete
    from tests.fixtures.llm_stack import FakePool, build_catalog, build_router

    class _SlowFailThenFastClient:
        def __init__(self) -> None:
            self.calls = 0

        async def stream(self, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                await asyncio.sleep(0.08)
                raise LlmApiError("upstream 503", status_code=503, error_class="transient")
            yield {"delta_content": "ok"}
            yield {"delta_content": "", "finish_reason": "stop"}

        async def complete(self, **_kwargs):  # pragma: no cover
            raise NotImplementedError

    async def _slow_close(_chunk: str, is_final: bool) -> None:
        if is_final:
            await asyncio.sleep(0.08)

    no_fallback = LlmFallbackConfig(enabled=False)
    config = OrchestrationConfig(
        llm_retry=LlmRetryConfig(max_attempts=2, base_delay_ms=0, max_delay_ms=0),
        llm_fallback=no_fallback,
    )
    catalog = build_catalog()
    client = _SlowFailThenFastClient()
    caller = LlmCaller(
        pool=FakePool(client, credentialed=frozenset({"deepseek"})),
        router=build_router(catalog=catalog, fallback_config=no_fallback),
        catalog=catalog,
        default_model="deepseek-v4-flash",
        config=config,
    )
    ctx = QueryContext(
        session_id="web_lat000000001",
        user_input="hi",
        system_prompt="sys",
        stream_callback=_slow_close,
    )
    ctx.resolved_model = ResolvedModel(
        model_id="deepseek-v4-flash",
        provider_id="deepseek",
        tool_calling_mode="openai",
        context_window=256_000,
        max_output_tokens=16_384,
        route_reason="user_explicit",
        was_auto=False,
        selection_source="session",
    )
    built = BuiltContext(messages=[{"role": "user", "content": "hi"}], tools=[])
    events = [ev async for ev in caller.call_streaming(ctx, built)]
    complete = next(ev for ev in events if isinstance(ev, StreamRoundComplete))
    assert client.calls == 2
    assert complete.response.latency_ms is not None
    assert 0 <= complete.response.latency_ms < 60


def test_slim_metadata_whitelist_and_hydrate_truncation(monitor_client) -> None:
    import json

    client, admin_headers, _user = monitor_client
    container = client.app.state.container
    sid = as_chat_session_id("web_testseed01")

    async def _seed_heavy() -> None:
        await container.sessions.save_message(
            sid,
            UnifiedMessage(
                id="msg_bio_huge",
                session_id=str(sid),
                message_type=MessageType.TOOL_RESULT,
                tool_name="pharmgkb_query_variant_annotation",
                content="B" * 560_000,
                display_content="bio result",
                tool_result="B" * 560_000,
                metadata={
                    "duration_ms": 840,
                    "custom_blob": "Z" * 1000,
                    "data": {
                        "annotations": "A" * 300_000,
                        "enrichment": ["E" * 500] * 10,
                    },
                },
                message_index=30,
            ),
        )
        await container.sessions.save_message(
            sid,
            UnifiedMessage(
                id="msg_deferred_huge",
                session_id=str(sid),
                message_type=MessageType.TOOL_RESULT,
                tool_name="tool_call",
                content="ok",
                display_content="mcp_bio",
                metadata={
                    "duration_ms": 120,
                    "data": {"deferred_tool": "mcp_bio", "results": "R" * 50_000},
                },
                message_index=31,
            ),
        )
        await container.sessions.save_message(
            sid,
            UnifiedMessage(
                id="msg_null_tool_name",
                session_id=str(sid),
                message_type=MessageType.TOOL_RESULT,
                tool_name=None,
                content="ok",
                display_content="null tool",
                metadata={"data": {"results": "N" * 5_000}},
                message_index=32,
            ),
        )
        await container.sessions.save_message(
            sid,
            UnifiedMessage(
                id="msg_assistant_extra_meta",
                session_id=str(sid),
                message_type=MessageType.ASSISTANT_RESPONSE,
                content="done",
                display_content="done",
                metadata={"model_id": "deepseek-chat", "custom_debug": {"k": "v"}},
                message_index=33,
            ),
        )

    client.portal.call(_seed_heavy)
    slim = client.get(f"/api/auth/admin/monitoring/sessions/{sid}/messages", headers=admin_headers)
    assert slim.status_code == 200
    by_id = {m["id"]: m for m in slim.json()["items"]}

    bio = by_id["msg_bio_huge"]
    assert bio["metadata"] == {"duration_ms": 840}
    assert bio["metadata_omitted"] is True

    deferred = by_id["msg_deferred_huge"]
    assert deferred["metadata"] == {"duration_ms": 120, "data": {"deferred_tool": "mcp_bio"}}
    assert deferred["metadata_omitted"] is True

    null_tool = by_id["msg_null_tool_name"]
    assert "data" not in null_tool["metadata"]

    extra = by_id["msg_assistant_extra_meta"]
    assert extra["metadata"] == {"model_id": "deepseek-chat"}
    assert extra["metadata_omitted"] is True

    # Hydrate caps oversized content and metadata while keeping telemetry.
    full_resp = client.get(
        f"/api/auth/admin/monitoring/sessions/{sid}/messages/msg_bio_huge",
        headers=admin_headers,
    )
    assert full_resp.status_code == 200
    full = full_resp.json()
    assert full["hydrated"] is True
    assert full["content_truncated"] is True
    assert full["content"].endswith("… [truncated]")
    assert full["metadata_truncated"] is True
    assert full["metadata"]["duration_ms"] == 840
    assert full["metadata"]["data"]["annotations"]["_truncated"] is True
    assert len(json.dumps(full["metadata"], ensure_ascii=False).encode("utf-8")) <= 256_000


def test_admin_monitoring_indexes_present(monitor_client) -> None:
    client, _admin, _user = monitor_client
    db = client.app.state.container.db

    async def _check() -> None:
        rows = await db.fetch_all(
            "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_chat_sessions_%'"
        )
        names = {str(row["name"]) for row in rows}
        assert "idx_chat_sessions_updated_desc" in names
        assert "idx_chat_sessions_kind_updated_desc" in names
        assert "idx_chat_sessions_parent_session" in names

    client.portal.call(_check)
