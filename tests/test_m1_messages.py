"""UnifiedMessage and DisplayMessage tests."""

import asyncio

import pytest
from core.messages.models import DisplayMessage, MessageType, UnifiedMessage, is_user_visible
from core.messages.sanitize import strip_null_bytes
from core.session.repository import SessionRepository, new_chat_session_id
from core.storage import SqliteAdapter
from core.storage.migration import MigrationManager


def test_strip_null_bytes_removes_nested_nuls() -> None:
    payload = {
        "text": "a\x00b",
        "items": ["x\x00", {"k": "v\x00w"}],
        "ok": 1,
    }
    assert strip_null_bytes(payload) == {
        "text": "ab",
        "items": ["x", {"k": "vw"}],
        "ok": 1,
    }
    assert "\x00" not in strip_null_bytes("hello\x00world")


def test_display_message_from_unified_projects_metadata() -> None:
    unified = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="hello",
        display_content="hello",
        message_index=1,
        metadata={"data": {"kind": "text"}, "tool_summary": "sum"},
    )
    display = DisplayMessage.from_unified(unified)
    assert display.message_index == 1
    assert display.data["kind"] == "text"
    assert display.data["tool_summary"] == "sum"


def test_display_message_from_unified_projects_reasoning() -> None:
    unified = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.ASSISTANT_RESPONSE,
        content="hello",
        display_content="hello",
        metadata={"reasoning_content": "first plan the files"},
    )
    display = DisplayMessage.from_unified(unified)
    assert display.data["reasoning_content"] == "first plan the files"


def test_display_message_from_unified_projects_job_callback() -> None:
    unified = UnifiedMessage(
        session_id="s1",
        message_type=MessageType.SYSTEM,
        content="Tell the user the job is done (or failed).",
        display_content="Tell the user the job is done (or failed).",
        message_index=2,
        metadata={"source": "job_callback", "job_id": "bash_1", "state": "completed"},
    )
    display = DisplayMessage.from_unified(unified)
    assert display.data["source"] == "job_callback"
    assert display.data["job_id"] == "bash_1"
    assert display.data["state"] == "completed"
    assert display.display_content == ""
    assert is_user_visible(unified) is True
    assert is_user_visible(display) is True


def test_message_index_monotonic_in_store() -> None:
    from core.messages.store import InMemoryMessageStore

    store = InMemoryMessageStore()

    async def run() -> None:
        for idx in range(3):
            await store.append(
                UnifiedMessage(
                    session_id="s1",
                    message_type=MessageType.USER_INPUT,
                    content=f"m{idx}",
                    message_index=idx,
                )
            )
        assert await store.next_index("s1") == 3

    asyncio.run(run())


@pytest.mark.asyncio
async def test_save_message_strips_nul_bytes_before_persist() -> None:
    from datetime import UTC, datetime

    from core.auth.models import Role, User
    from core.auth.repository import UserRepository, new_user_id

    db = SqliteAdapter(":memory:")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC)
        user = User(
            id=new_user_id(),
            username="nul-test",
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
                message_type=MessageType.TOOL_RESULT,
                content="bin\x00ary",
                display_content="sum\x00mary",
                tool_name="bash",
                tool_params='{"cmd":"echo \x00x"}',
                tool_result="out\x00put",
                metadata={"data": {"details": "d\x00et", "tool_params": {"q": "a\x00b"}}},
                message_index=0,
            ),
        )
        rows = await db.fetch_all(
            "SELECT content, display_content, tool_params, tool_result, metadata FROM messages"
        )
        assert len(rows) == 1
        row = rows[0]
        for key in ("content", "display_content", "tool_params", "tool_result", "metadata"):
            assert "\x00" not in (row[key] or "")
        assert row["content"] == "binary"
        assert row["display_content"] == "summary"
    finally:
        await db.disconnect()


@pytest.mark.asyncio
async def test_user_image_parts_survive_sqlite_roundtrip() -> None:
    """刷新后缩略图靠落库的 content_parts，不能只活在进程内存里。"""
    from datetime import UTC, datetime

    from core.auth.models import Role, User
    from core.auth.repository import UserRepository, new_user_id
    from core.messages.parts import ImagePart, TextPart

    db = SqliteAdapter(":memory:")
    await db.connect()
    try:
        await MigrationManager(db).upgrade()
        now = datetime.now(UTC)
        user = User(
            id=new_user_id(),
            username="mm-restore",
            password_hash="x",
            role=Role.USER,
            created_at=now,
            updated_at=now,
        )
        await UserRepository(db).create(user)
        sessions = SessionRepository(db)
        session = await sessions.get_or_create(new_chat_session_id(), user_id=user.id, title="t")
        att_payload = {
            "path": "/workspace/uploads/cow.png",
            "name": "cow.png",
            "mime_type": "image/png",
            "size": 120,
            "kind": "image",
        }
        part = ImagePart(
            path="/workspace/uploads/cow.png",
            sha256="ab" * 32,
            mime_type="image/png",
            width=64,
            height=48,
            byte_size=120,
            display_name="cow.png",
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
                content="Image /workspace/uploads/cow.png",
                content_parts=[TextPart(text="Image /workspace/uploads/cow.png"), part],
                tool_name="file_read",
                tool_call_id="c1",
                message_index=1,
            ),
        )
        restored = await sessions.get_messages(session.id)
        assert len(restored) == 2
        display = DisplayMessage.from_unified(restored[0])
        assert display.data["attachments"][0]["path"] == "/workspace/uploads/cow.png"
        assert restored[1].images() == [part]
        rows = await db.fetch_all("SELECT content_parts FROM messages")
        assert all("base64" not in (row["content_parts"] or "") for row in rows)
    finally:
        await db.disconnect()
