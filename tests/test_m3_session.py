"""M3 session tests — SESS-1/2."""

from __future__ import annotations

import pytest
from core.session.ids import (
    as_auth_session_id,
    as_chat_session_id,
    ensure_distinct,
    is_user_facing_chat_session_id,
)
from core.session.repository import SessionRepository, new_chat_session_id
from core.storage.adapters.sqlite import SqliteAdapter
from core.storage.migration import MigrationManager


@pytest.fixture
async def session_env():
    db = SqliteAdapter(":memory:")
    await db.connect()
    await MigrationManager(db).upgrade()
    repo = SessionRepository(db)
    yield db, repo
    await db.disconnect()


def test_sess1_ids_are_distinct_types() -> None:
    auth_id = as_auth_session_id("session_abc123")
    chat_id = as_chat_session_id("web_abc123")
    ensure_distinct(auth_id, chat_id)
    with pytest.raises(TypeError):
        as_auth_session_id("web_bad")
    with pytest.raises(TypeError):
        as_chat_session_id("session_bad")


def test_user_facing_chat_session_id_excludes_internal() -> None:
    assert is_user_facing_chat_session_id("web_abcdef012345")
    assert not is_user_facing_chat_session_id("web_sub_run_abc123")
    assert not is_user_facing_chat_session_id("web_review_abcdef012345")
    assert not is_user_facing_chat_session_id("web_coord_team1")
    assert not is_user_facing_chat_session_id("web_teamrun1_researcher")
    assert not is_user_facing_chat_session_id("session_abc")


@pytest.mark.asyncio
async def test_list_sessions_hides_subagent_transcripts(session_env) -> None:
    db, repo = session_env
    from datetime import UTC, datetime

    from core.auth.models import Role, User
    from core.auth.repository import UserRepository, new_user_id
    from core.session.ids import as_chat_session_id

    users = UserRepository(db)
    now = datetime.now(UTC)
    await users.create(
        User(
            id=new_user_id(),
            username="carol",
            password_hash="x",
            role=Role.USER,
            created_at=now,
            updated_at=now,
        )
    )
    user = await users.find_by_username("carol")
    assert user is not None

    primary = await repo.get_or_create(new_chat_session_id(), user_id=user.id, title="main chat")
    await repo.get_or_create(
        as_chat_session_id("web_sub_run_deadbeef"),
        user_id=user.id,
        title="subagent transcript",
    )

    items = await repo.list_sessions(user.id)
    assert [str(item.id) for item in items] == [str(primary.id)]


@pytest.mark.asyncio
async def test_lazy_chat_session_create(session_env) -> None:
    db, repo = session_env
    from datetime import UTC, datetime

    from core.auth.models import Role, User
    from core.auth.repository import UserRepository, new_user_id

    users = UserRepository(db)
    now = datetime.now(UTC)
    await users.create(
        User(
            id=new_user_id(),
            username="bob",
            password_hash="x",
            role=Role.USER,
            created_at=now,
            updated_at=now,
        )
    )
    user = await users.find_by_username("bob")
    assert user is not None
    chat_id = new_chat_session_id()
    session = await repo.get_or_create(chat_id, user_id=user.id, title="hello")
    assert session.id == chat_id
    again = await repo.get_or_create(chat_id, user_id=user.id)
    assert again.id == chat_id


@pytest.mark.asyncio
async def test_prune_empty_sessions_drops_only_ghosts(session_env) -> None:
    """prune_empty_sessions removes empty-title sessions with no messages but
    preserves real conversations (titled, or untitled-but-with-messages)."""
    db, repo = session_env
    from datetime import UTC, datetime

    from core.auth.models import Role, User
    from core.auth.repository import UserRepository, new_user_id
    from core.messages.models import MessageType, UnifiedMessage

    users = UserRepository(db)
    now = datetime.now(UTC)
    await users.create(
        User(
            id=new_user_id(),
            username="alice",
            password_hash="x",
            role=Role.USER,
            created_at=now,
            updated_at=now,
        )
    )
    user = await users.find_by_username("alice")
    assert user is not None

    ghost = await repo.get_or_create(new_chat_session_id(), user_id=user.id)
    titled = await repo.get_or_create(new_chat_session_id(), user_id=user.id, title="real chat")
    untitled_with_msgs = await repo.get_or_create(new_chat_session_id(), user_id=user.id)
    await repo.save_message(
        untitled_with_msgs.id,
        UnifiedMessage(
            id="msg-1",
            session_id=untitled_with_msgs.id,
            message_type=MessageType.USER_INPUT,
            content="hi",
            display_content="hi",
            created_at=datetime.now(UTC),
        ),
    )

    removed = await repo.prune_empty_sessions()
    assert removed == 1
    assert await repo.find_by_id(str(ghost.id)) is None
    assert await repo.find_by_id(str(titled.id)) is not None
    assert await repo.find_by_id(str(untitled_with_msgs.id)) is not None

    # Idempotent: nothing left to prune.
    assert await repo.prune_empty_sessions() == 0
