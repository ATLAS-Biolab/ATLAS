"""MSG-HIST-1: windowed slim history for session restore."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from core.auth.models import Role, User
from core.auth.repository import UserRepository, new_user_id
from core.messages.models import (
    DisplayMessage,
    MessageType,
    UnifiedMessage,
    to_history_display,
)
from core.messages.parts import ImagePart, TextPart
from core.providers.dialect import MYSQL_DIALECT, POSTGRES_DIALECT, SQLITE_DIALECT
from core.session.repository import SessionRepository, _slim_metadata_sql, new_chat_session_id
from core.storage import SqliteAdapter
from core.storage.migration import MigrationManager
from core.storage.sql_bind import prepare_statement


def test_to_history_display_omits_tool_details() -> None:
    unified = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.TOOL_RESULT,
        content="stdout " * 200,
        display_content="bash exit 0",
        tool_name="bash",
        metadata={
            "data": {
                "summary": "bash exit 0",
                "details": "stdout " * 200,
                "tool_params": {"cmd": "ls"},
            }
        },
        message_index=3,
    )
    live = DisplayMessage.from_unified(unified)
    assert "stdout" in str(live.data.get("details"))
    slim = to_history_display(unified)
    assert "details" not in slim.data
    assert "tool_params" not in slim.data
    assert slim.data.get("details_omitted") is True
    assert slim.data.get("summary") == "bash exit 0"
    assert slim.display_content == "bash exit 0"


def test_to_history_display_keeps_subagent_run_pointers() -> None:
    payload = [
        {
            "run_id": "run_aaa111",
            "agent_id": "med-chem-expert",
            "output": "x" * 4000,
            "status": "succeeded",
        },
        {
            "run_id": "run_bbb222",
            "agent_id": "admet-expert",
            "output": "y" * 4000,
            "status": "succeeded",
        },
    ]
    unified = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.TOOL_RESULT,
        content=json.dumps(payload),
        display_content="2 subagent run(s)",
        tool_name="call_subagent",
        metadata={
            "data": {
                "summary": "2 subagent run(s)",
                "details": json.dumps(payload),
                "subagent_runs": [
                    {"run_id": "run_aaa111", "agent_id": "med-chem-expert", "status": "succeeded"},
                    {"run_id": "run_bbb222", "agent_id": "admet-expert", "status": "succeeded"},
                ],
            }
        },
        message_index=4,
    )
    slim = to_history_display(unified)
    assert "details" not in slim.data
    assert slim.data.get("details_omitted") is True
    assert slim.data.get("subagent_runs") == [
        {"run_id": "run_aaa111", "agent_id": "med-chem-expert", "status": "succeeded"},
        {"run_id": "run_bbb222", "agent_id": "admet-expert", "status": "succeeded"},
    ]


def test_to_history_display_recovers_run_refs_from_details_json() -> None:
    details = (
        '[{"run_id": "run_old1", "agent_id": "worker", "output": "huge", "status": "succeeded"}]'
    )
    unified = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.TOOL_RESULT,
        content=details,
        display_content="1 subagent run(s)",
        tool_name="call_subagent",
        metadata={"data": {"summary": "1 subagent run(s)", "details": details}},
        message_index=2,
    )
    slim = to_history_display(unified)
    assert slim.data.get("subagent_runs") == [
        {"run_id": "run_old1", "agent_id": "worker", "status": "succeeded"},
    ]


def test_from_unified_fills_details_from_content_when_metadata_omits_them() -> None:
    unified = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.TOOL_RESULT,
        content="full body",
        display_content="ok",
        tool_name="python",
        message_index=1,
    )
    live = DisplayMessage.from_unified(unified)
    assert live.data.get("details") == "full body"


@pytest.mark.asyncio
async def test_history_page_returns_latest_window_and_has_more() -> None:
    db = SqliteAdapter(":memory:")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC)
        user = User(
            id=new_user_id(),
            username="hist-page",
            password_hash="x",
            role=Role.USER,
            created_at=now,
            updated_at=now,
        )
        await UserRepository(db).create(user)
        sessions = SessionRepository(db)
        session = await sessions.get_or_create(new_chat_session_id(), user_id=user.id, title="t")
        fat = "PDB " + ("ATOM " * 5000)
        for index in range(12):
            if index % 2 == 0:
                await sessions.save_message(
                    session.id,
                    UnifiedMessage(
                        session_id=session.id,
                        message_type=MessageType.USER_INPUT,
                        content=f"q{index}",
                        display_content=f"q{index}",
                        message_index=index,
                    ),
                )
            else:
                await sessions.save_message(
                    session.id,
                    UnifiedMessage(
                        session_id=session.id,
                        message_type=MessageType.TOOL_RESULT,
                        content=fat,
                        display_content="ok",
                        tool_name="bash",
                        tool_result=fat,
                        metadata={"data": {"details": fat, "summary": "ok"}},
                        message_index=index,
                    ),
                )
        page = await sessions.get_history_page(session.id, limit=4, for_display=True)
        assert page.has_more is True
        assert page.total == 12
        assert len(page.messages) >= 4
        assert page.messages[0].message_type == MessageType.USER_INPUT
        assert all(item.message_index >= page.oldest_index for item in page.messages)
        assert all(item.content != fat for item in page.messages)
        older = await sessions.get_history_page(
            session.id,
            limit=4,
            before_index=page.oldest_index,
            for_display=True,
        )
        assert older.messages
        assert older.messages[-1].message_index < page.oldest_index
        ids = {item.id for item in page.messages} & {item.id for item in older.messages}
        assert not ids
        full = await sessions.get_message(session.id, page.messages[-1].id)
        assert full is not None
        if full.message_type == MessageType.TOOL_RESULT:
            assert full.content == fat or (full.metadata.get("data") or {}).get("details") == fat
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_display_history_keeps_user_image_parts() -> None:
    """MM-16: slim 首屏必须带上 content_parts，刷新后气泡才能画出缩略图。"""
    db = SqliteAdapter(":memory:")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC)
        user = User(
            id=new_user_id(),
            username="hist-img",
            password_hash="x",
            role=Role.USER,
            created_at=now,
            updated_at=now,
        )
        await UserRepository(db).create(user)
        sessions = SessionRepository(db)
        session = await sessions.get_or_create(new_chat_session_id(), user_id=user.id, title="t")
        att_payload = {
            "path": "/workspace/uploads/logo.png",
            "name": "logo.png",
            "mime_type": "image/png",
            "size": 120,
            "kind": "image",
        }
        part = ImagePart(
            path="/workspace/uploads/logo.png",
            sha256="cd" * 32,
            mime_type="image/png",
            width=64,
            height=48,
            byte_size=120,
            display_name="logo.png",
        )
        await sessions.save_message(
            session.id,
            UnifiedMessage(
                session_id=session.id,
                message_type=MessageType.USER_INPUT,
                content="这是什么",
                display_content="这是什么",
                metadata={"data": {"attachments": [att_payload]}},
                message_index=0,
            ),
        )
        await sessions.save_message(
            session.id,
            UnifiedMessage(
                session_id=session.id,
                message_type=MessageType.TOOL_RESULT,
                content="Image /workspace/uploads/logo.png",
                content_parts=[TextPart(text="Image /workspace/uploads/logo.png"), part],
                tool_name="file_read",
                tool_call_id="c1",
                message_index=1,
            ),
        )
        page = await sessions.get_history_page(session.id, limit=10, for_display=True)
        user_msg = next(
            item for item in page.messages if item.message_type == MessageType.USER_INPUT
        )
        tool_msg = next(
            item for item in page.messages if item.message_type == MessageType.TOOL_RESULT
        )
        assert tool_msg.images() == [part]
        display = to_history_display(user_msg)
        assert display.data["attachments"][0]["path"] == "/workspace/uploads/logo.png"
        assert display.data["attachments"][0]["name"] == "logo.png"
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_get_message_does_not_scan_session() -> None:
    db = SqliteAdapter(":memory:")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC)
        user = User(
            id=new_user_id(),
            username="hist-one",
            password_hash="x",
            role=Role.USER,
            created_at=now,
            updated_at=now,
        )
        await UserRepository(db).create(user)
        sessions = SessionRepository(db)
        session = await sessions.get_or_create(new_chat_session_id(), user_id=user.id, title="t")
        message = UnifiedMessage(
            session_id=session.id,
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="hello",
            display_content="hello",
            message_index=0,
        )
        await sessions.save_message(session.id, message)
        found = await sessions.get_message(session.id, message.id)
        assert found is not None
        assert found.content == "hello"
        assert await sessions.get_message(session.id, "msg_missing") is None
    finally:
        await db.disconnect()


def test_to_history_display_omits_reasoning_and_marks_flag() -> None:
    unified = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="answer",
        display_content="answer",
        metadata={"reasoning_content": "long chain of thought " * 50},
        message_index=1,
    )
    live = DisplayMessage.from_unified(unified)
    assert "chain of thought" in str(live.data.get("reasoning_content"))
    slim = to_history_display(unified)
    assert "reasoning_content" not in slim.data
    assert slim.data.get("reasoning_omitted") is True


def test_postgres_slim_metadata_sql_avoids_placeholder_clash() -> None:
    sql = _slim_metadata_sql(POSTGRES_DIALECT)
    assert "?" not in sql
    assert "reasoning_content" in sql
    assert "tool_params" in sql
    assert "details" in sql
    bound, values = prepare_statement(
        f"SELECT {sql} AS metadata FROM messages WHERE session_id = ?",
        {"session_id": "s1"},
        POSTGRES_DIALECT,
    )
    assert "::jsonb" in bound
    assert bound.count("$1") == 1
    assert values == ("s1",)

    for dialect in (POSTGRES_DIALECT, SQLITE_DIALECT, MYSQL_DIALECT):
        trace_sql = _slim_metadata_sql(dialect, drop_tool_data=True)
        assert "?" not in trace_sql
        assert "deferred_tool" in trace_sql
        assert "tool_name IS NULL OR tool_name NOT IN" in trace_sql


@pytest.mark.asyncio
async def test_display_history_strips_toasts_and_keeps_delegation_refs() -> None:
    db = SqliteAdapter(":memory:")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC)
        user = User(
            id=new_user_id(),
            username="hist-slim",
            password_hash="x",
            role=Role.USER,
            created_at=now,
            updated_at=now,
        )
        await UserRepository(db).create(user)
        sessions = SessionRepository(db)
        session = await sessions.get_or_create(new_chat_session_id(), user_id=user.id, title="t")
        think = "THINK " + ("why " * 4000)
        worker = "WORKER " + ("out " * 4000)
        params = {"tasks": [{"agent_id": "chem", "task": "TASK " + ("do " * 2000)}]}
        await sessions.save_message(
            session.id,
            UnifiedMessage(
                session_id=session.id,
                message_type=MessageType.USER_INPUT,
                content="run experts",
                display_content="run experts",
                message_index=0,
            ),
        )
        await sessions.save_message(
            session.id,
            UnifiedMessage(
                session_id=session.id,
                message_type=MessageType.ASSISTANT_RESPONSE,
                content="delegating",
                display_content="delegating",
                metadata={"reasoning_content": think},
                message_index=1,
            ),
        )
        await sessions.save_message(
            session.id,
            UnifiedMessage(
                session_id=session.id,
                message_type=MessageType.TOOL_RESULT,
                content=json.dumps(
                    [
                        {
                            "run_id": "run_slim1",
                            "agent_id": "chem",
                            "output": worker,
                            "status": "succeeded",
                        }
                    ]
                ),
                display_content="1 subagent run(s)",
                tool_name="call_subagent",
                tool_result=worker,
                tool_params=json.dumps(params),
                metadata={
                    "data": {
                        "summary": "1 subagent run(s)",
                        "tool_params": params,
                        "subagent_runs": [
                            {"run_id": "run_slim1", "agent_id": "chem", "status": "succeeded"}
                        ],
                    }
                },
                message_index=2,
            ),
        )
        page = await sessions.get_history_page(session.id, limit=10, for_display=True)
        assistant = next(
            item for item in page.messages if item.message_type == MessageType.ASSISTANT_RESPONSE
        )
        tool = next(item for item in page.messages if item.message_type == MessageType.TOOL_RESULT)
        assert assistant.metadata.get("reasoning_content") is None
        assert assistant.metadata.get("reasoning_omitted")
        assert think not in json.dumps(assistant.metadata)
        assert tool.content == ""
        assert tool.tool_result is None
        assert tool.tool_params is None
        data = tool.metadata.get("data") or {}
        assert data.get("tool_params") is None
        assert data.get("subagent_runs") == [
            {"run_id": "run_slim1", "agent_id": "chem", "status": "succeeded"}
        ]
        slim = to_history_display(tool)
        assert slim.data.get("subagent_runs") == data["subagent_runs"]
        assert worker not in str(slim.data)
        full_assistant = await sessions.get_message(session.id, assistant.id)
        assert full_assistant is not None
        assert full_assistant.metadata.get("reasoning_content") == think
        first_user = await sessions.get_first_message_of_types(
            session.id, ("user_input",), for_display=True
        )
        assert first_user is not None
        assert first_user.display_content == "run experts"
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_session_reload_preserves_empty_display_for_attachment_and_mention_only_turns() -> (
    None
):
    """纯附件 / 纯 @ 引用提问落库重读（全量、首屏 slim、raw）绝不把模型合成 prompt 灌回气泡。"""
    db = SqliteAdapter(":memory:")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC)
        user = User(
            id=new_user_id(),
            username="att-only-reload",
            password_hash="x",
            role=Role.USER,
            created_at=now,
            updated_at=now,
        )
        await UserRepository(db).create(user)
        sessions = SessionRepository(db)
        session = await sessions.get_or_create(new_chat_session_id(), user_id=user.id, title="t")

        await sessions.save_message(
            session.id,
            UnifiedMessage(
                session_id=session.id,
                message_type=MessageType.USER_INPUT,
                content=(
                    "Continue with the files I attached.\n\nAttached files:\n"
                    "- /workspace/attachments/report.docx (application/octet-stream, 10 B)"
                ),
                display_content="",
                metadata={
                    "data": {
                        "attachments": [
                            {
                                "path": "/workspace/attachments/report.docx",
                                "name": "report.docx",
                                "mime_type": "application/octet-stream",
                                "size": 10,
                                "kind": "file",
                            }
                        ]
                    }
                },
                message_index=0,
            ),
        )
        await sessions.save_message(
            session.id,
            UnifiedMessage(
                session_id=session.id,
                message_type=MessageType.USER_INPUT,
                content="Continue with the resources I referenced.",
                display_content="",
                metadata={
                    "data": {
                        "composer_mentions": [
                            {"kind": "workspace_path", "id": "/workspace/a.csv", "label": "a.csv"}
                        ]
                    }
                },
                message_index=1,
            ),
        )
        await sessions.save_message(
            session.id,
            UnifiedMessage(
                session_id=session.id,
                message_type=MessageType.USER_INPUT,
                content="legacy text-only prompt",
                display_content="",
                metadata={},
                message_index=2,
            ),
        )

        full = await sessions.get_messages(session.id)
        page = await sessions.get_history_page(session.id, limit=10, for_display=True)
        raw = await sessions.get_messages_raw(session.id)

        for loaded in (full, page.messages):
            assert [m.display_content for m in loaded] == ["", "", "legacy text-only prompt"]
            assert [DisplayMessage.from_unified(m).display_content for m in loaded] == [
                "",
                "",
                "legacy text-only prompt",
            ]
            assert [to_history_display(m).display_content for m in loaded] == [
                "",
                "",
                "legacy text-only prompt",
            ]
        assert [item["display_content"] for item in raw] == ["", "", "legacy text-only prompt"]
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_history_page_ignores_hidden_subagent_result_and_keeps_long_turn_whole() -> None:
    """Repro web_d10b3140ecfc: hidden [Sub-agent update] (message_type=user_input) must NOT
    chop a long multi-subagent turn in half on F5 refresh."""
    db = SqliteAdapter(":memory:")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC)
        user = User(
            id=new_user_id(),
            username="hist-long-turn",
            password_hash="x",
            role=Role.USER,
            created_at=now,
            updated_at=now,
        )
        await UserRepository(db).create(user)
        sessions = SessionRepository(db)
        session = await sessions.get_or_create(new_chat_session_id(), user_id=user.id, title="t")

        await sessions.save_message(
            session.id,
            UnifiedMessage(
                session_id=session.id,
                message_type=MessageType.USER_INPUT,
                content="Investigate MASH targets",
                display_content="Investigate MASH targets",
                message_index=0,
            ),
        )
        for idx in range(1, 160):
            if idx == 96:
                await sessions.save_message(
                    session.id,
                    UnifiedMessage(
                        session_id=session.id,
                        message_type=MessageType.USER_INPUT,
                        content="[Sub-agent update] done",
                        display_content="",
                        metadata={"subagent_result": True},
                        message_index=idx,
                    ),
                )
            else:
                await sessions.save_message(
                    session.id,
                    UnifiedMessage(
                        session_id=session.id,
                        message_type=MessageType.TOOL_RESULT,
                        content=f"step {idx}",
                        display_content=f"step {idx}",
                        tool_name="bash",
                        message_index=idx,
                    ),
                )

        page = await sessions.get_history_page(session.id, limit=80, for_display=True)
        assert page.oldest_index == 0
        assert page.has_more is False
        assert page.messages[0].message_type == MessageType.USER_INPUT
        assert page.messages[0].display_content == "Investigate MASH targets"
        assert len(page.messages) == 160
    finally:
        await db.disconnect()


def test_history_page_size_is_single_constant_300() -> None:
    """History page size is unified at 300 without separate default/max knobs."""
    from core.messages import history as history_mod

    assert history_mod.HISTORY_PAGE_SIZE == 300
    assert not hasattr(history_mod, "DEFAULT_HISTORY_PAGE_SIZE")
    assert not hasattr(history_mod, "MAX_HISTORY_PAGE_SIZE")
