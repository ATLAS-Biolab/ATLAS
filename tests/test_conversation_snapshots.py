"""Conversation snapshots (S4)."""

from __future__ import annotations

import asyncio
import io
import shutil
from pathlib import Path

import pytest
from apps.web_api.app_factory import create_app
from core.messages.models import MessageType, UnifiedMessage
from core.projects import ProjectRepository, ProjectRole
from core.session.ids import as_chat_session_id
from core.session.repository import SessionRepository
from core.snapshots.models import SnapshotAudience, SnapshotResourceKind
from core.snapshots.repository import SnapshotRepository, SnapshotResourceRepository
from core.snapshots.service import (
    SnapshotForbiddenError,
    SnapshotLimitError,
    SnapshotLimits,
    SnapshotNotFoundError,
    SnapshotRevokedError,
    SnapshotService,
    SnapshotSourceError,
    freeze_messages,
)
from core.storage import SqliteAdapter
from core.storage.migration import MigrationManager
from core.tools.paths import member_scope, session_scope, workspace_root
from fastapi.testclient import TestClient
from PIL import Image
from tests.conftest import register_and_login, seed_legacy_daily_session, tmp_storage_settings

_NOW = "2026-01-01T00:00:00+00:00"
_LIMITS = SnapshotLimits(max_files=5, max_total_bytes=1024 * 1024)


def _png(width: int = 6, height: int = 4) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (10, 120, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
async def db() -> SqliteAdapter:
    adapter = SqliteAdapter(":memory:")
    await adapter.connect()
    await MigrationManager(adapter).upgrade()
    yield adapter
    await adapter.disconnect()


class Env:
    def __init__(self, db: SqliteAdapter, root: Path) -> None:
        self.db = db
        self.root = root
        self.sessions = SessionRepository(db)
        self.projects = ProjectRepository(db)
        self.service = SnapshotService(
            str(root),
            SnapshotRepository(db),
            SnapshotResourceRepository(db),
            self.sessions,
        )

    async def add_users(self, *user_ids: str) -> None:
        for user_id in user_ids:
            await self.db.execute(
                "INSERT INTO users (id, username, password_hash, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                {
                    "id": user_id,
                    "username": user_id,
                    "password_hash": "hash",
                    "created_at": _NOW,
                    "updated_at": _NOW,
                },
            )

    async def conversation(self, session_id: str, *, user_id: str, project_id: str | None = None):
        chat_id = as_chat_session_id(session_id)
        session = await self.sessions.get_or_create(
            chat_id, user_id=user_id, title="Docking study", project_id=project_id
        )
        scope = (
            member_scope(project_id, user_id) if project_id else session_scope(user_id, session_id)
        )
        raw = _png()
        disk_path = workspace_root(str(self.root), scope) / "uploads" / "pocket.png"
        disk_path.parent.mkdir(parents=True, exist_ok=True)
        disk_path.write_bytes(raw)
        attachment = {
            "path": "/workspace/uploads/pocket.png",
            "name": "pocket.png",
            "mime_type": "image/png",
            "size": len(raw),
            "kind": "image",
        }
        rows = [
            UnifiedMessage(
                content="Compare these poses",
                display_content="Compare these poses",
                session_id=session_id,
                message_type=MessageType.USER_INPUT,
                metadata={"data": {"attachments": [attachment]}},
                message_index=0,
            ),
            UnifiedMessage(
                session_id=session_id,
                message_type=MessageType.TOOL_CALL,
                content="",
                tool_name="file_read",
                tool_call_id="call_1",
                metadata={"tool_summary": "read notes/secret.md", "details": "SECRET BODY"},
                message_index=1,
            ),
            UnifiedMessage(
                session_id=session_id,
                message_type=MessageType.TOOL_RESULT,
                content="SECRET BODY",
                display_content="SECRET BODY",
                tool_name="file_read",
                tool_call_id="call_1",
                message_index=2,
            ),
            UnifiedMessage(
                session_id=session_id,
                message_type=MessageType.ASSISTANT_RESPONSE,
                content="Pose B binds deeper.",
                display_content="Pose B binds deeper.",
                message_index=3,
            ),
        ]
        for row in rows:
            await self.sessions.save_message(chat_id, row)
        return session, raw, disk_path


@pytest.fixture
async def env(db, tmp_path) -> Env:
    environment = Env(db, tmp_path)
    await environment.add_users("alice", "bob", "carol")
    return environment


def _write(root: Path, scope, rel: str, content: str) -> None:
    path = workspace_root(str(root), scope) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


async def test_freeze_keeps_conversation_but_not_tool_output(env: Env) -> None:
    session, _, _ = await env.conversation("web_frz", user_id="alice")
    history = (await env.sessions.get_history_page(session.id, limit=50)).messages

    frozen = freeze_messages(history)

    assert [item["message_type"] for item in frozen] == [
        "user_input",
        "tool_call",
        "assistant_response",
    ]
    assert frozen[0]["data"]["attachments"][0]["path"] == "/workspace/uploads/pocket.png"
    assert frozen[1] == {**frozen[1], "display_content": "", "tool_name": "file_read", "data": {}}
    assert "SECRET BODY" not in repr(frozen)
    assert "notes/secret.md" not in repr(frozen)


async def _append_turns(env: Env, session, rows: list[tuple[MessageType, str]]) -> None:
    chat_id = as_chat_session_id(str(session.id))
    start = len((await env.sessions.get_history_page(chat_id, limit=200)).messages)
    for offset, (kind, text) in enumerate(rows):
        await env.sessions.save_message(
            chat_id,
            UnifiedMessage(
                session_id=str(session.id),
                message_type=kind,
                content=text,
                display_content=text,
                tool_name="bash" if kind == MessageType.TOOL_CALL else None,
                tool_call_id="call_x" if kind == MessageType.TOOL_CALL else None,
                message_index=start + offset,
            ),
        )


async def test_preview_splits_messages_and_unanswered_replies_cannot_be_frozen(
    env: Env,
) -> None:
    session, _, _ = await env.conversation("web_sel", user_id="alice")
    await _append_turns(
        env,
        session,
        [
            (MessageType.USER_INPUT, "second question"),
            (MessageType.ASSISTANT_RESPONSE, "second answer"),
            (MessageType.USER_INPUT, "interrupted question"),
            (MessageType.TOOL_CALL, ""),
            (MessageType.USER_INPUT, "unanswered question"),
        ],
    )

    turns = await env.service.preview(creator_id="alice", session=session)

    assert [(turn["role"], turn["selectable"]) for turn in turns] == [
        ("user", True),
        ("agent", True),
        ("user", True),
        ("agent", True),
        ("user", True),
        ("agent", False),
        ("user", True),
    ]
    assert [turn["id"] for turn in turns] == [turn["messages"][0]["id"] for turn in turns]
    with pytest.raises(SnapshotForbiddenError):
        await env.service.preview(creator_id="bob", session=session)

    create = dict(
        creator_id="alice",
        session=session,
        scope=session_scope("alice", "web_sel"),
        audience=SnapshotAudience.LINK,
        viewer_ids=[],
        files=[],
        limits=_LIMITS,
    )
    # 只要回答不要问题、只要问题不要回答都可以；不可勾选的回复总被丢弃。
    picked, _ = await env.service.create(
        **create, turn_ids=[turns[3]["id"], turns[4]["id"], turns[5]["id"]]
    )
    assert [m["display_content"] for m in await env.service.messages(picked)] == [
        "second answer",
        "interrupted question",
    ]
    # 未勾选的用户消息里的图片不进快照。
    assert await env.service.resources(picked) == []

    whole, _ = await env.service.create(**create)
    assert whole.message_count == 7
    att_resources = [
        r for r in await env.service.resources(whole) if r.kind == SnapshotResourceKind.ATTACHMENT
    ]
    assert [r.name for r in att_resources] == ["pocket.png"]

    with pytest.raises(SnapshotSourceError):
        await env.service.create(**create, turn_ids=[turns[5]["id"]])


async def test_users_audience_freezes_selected_files_and_attachments(env: Env) -> None:
    session, raw_png, _ = await env.conversation("web_usr", user_id="alice")
    scope = session_scope("alice", "web_usr")
    _write(env.root, scope, "report.md", "# findings")
    _write(env.root, scope, "draft.md", "not shared")

    snapshot, token = await env.service.create(
        creator_id="alice",
        session=session,
        scope=scope,
        audience=SnapshotAudience.USERS,
        viewer_ids=["bob", "alice"],
        files=["/workspace/report.md"],
        limits=_LIMITS,
    )

    assert token is None
    assert snapshot.title == "Docking study"
    assert await env.service.viewers(snapshot) == ["bob"]
    assert (await env.service.open_by_id(snapshot.id, "bob")).id == snapshot.id
    assert (await env.service.open_by_id(snapshot.id, "alice")).id == snapshot.id
    with pytest.raises(SnapshotNotFoundError):
        await env.service.open_by_id(snapshot.id, "carol")

    resources = await env.service.resources(snapshot)
    assert {(item.kind, item.name) for item in resources} == {
        (SnapshotResourceKind.FILE, "report.md"),
        (SnapshotResourceKind.ATTACHMENT, "pocket.png"),
    }
    file_id = next(item.id for item in resources if item.kind == SnapshotResourceKind.FILE)
    att_id = next(item.id for item in resources if item.kind == SnapshotResourceKind.ATTACHMENT)
    _, path = await env.service.file(snapshot, file_id)
    assert path.read_text() == "# findings"
    assert env.root.resolve() / "snapshots" in path.resolve().parents
    _, att_path = await env.service.attachment(snapshot, att_id)
    assert att_path.read_bytes() == raw_png
    with pytest.raises(SnapshotNotFoundError):
        await env.service.file(snapshot, att_id)


async def test_link_audience_is_only_reachable_by_token(env: Env) -> None:
    session, _, _ = await env.conversation("web_lnk", user_id="alice")

    snapshot, token = await env.service.create(
        creator_id="alice",
        session=session,
        scope=session_scope("alice", "web_lnk"),
        audience=SnapshotAudience.LINK,
        viewer_ids=["bob"],
        files=[],
        limits=_LIMITS,
    )

    assert token and snapshot.token_hash and token not in snapshot.model_dump_json()
    assert await env.service.viewers(snapshot) == []
    assert (await env.service.open_by_token(token)).id == snapshot.id
    assert (await env.service.open_by_id(snapshot.id, "alice")).id == snapshot.id
    with pytest.raises(SnapshotNotFoundError):
        await env.service.open_by_id(snapshot.id, "bob")
    with pytest.raises(SnapshotNotFoundError):
        await env.service.open_by_token("not-a-token")


async def test_snapshot_outlives_source_session_membership_and_project(env: Env) -> None:
    project = await env.projects.create_with_owner(name="Team", owner_id="carol")
    member = await env.projects.add_member(project.id, "alice", ProjectRole.EDITOR)
    session, raw_png, _ = await env.conversation("web_prj", user_id="alice", project_id=project.id)
    _write(env.root, member.workspace_scope(), "out/result.csv", "a,b\n1,2\n")
    snapshot, _ = await env.service.create(
        creator_id="alice",
        session=session,
        scope=member.workspace_scope(),
        audience=SnapshotAudience.USERS,
        viewer_ids=["bob"],
        files=["/workspace/out/result.csv"],
        limits=_LIMITS,
    )

    # 等价于成员退出 + 项目删除：会话行与成员盘全部消失，快照独立副本仍可读。
    await env.sessions.delete(session.id)
    shutil.rmtree(workspace_root(str(env.root), member.workspace_scope()))
    await env.projects.remove_member(project.id, "alice")

    opened = await env.service.open_by_id(snapshot.id, "bob")
    assert [item["message_type"] for item in await env.service.messages(opened)][0] == "user_input"
    resources = await env.service.resources(opened)
    file_id = next(item.id for item in resources if item.kind == SnapshotResourceKind.FILE)
    att_id = next(item.id for item in resources if item.kind == SnapshotResourceKind.ATTACHMENT)
    assert (await env.service.file(opened, file_id))[1].read_text() == "a,b\n1,2\n"
    assert (await env.service.attachment(opened, att_id))[1].read_bytes() == raw_png
    assert [item.id for item in await env.service.list_mine("alice")] == [snapshot.id]


async def test_revoke_makes_content_and_resources_unreadable(env: Env) -> None:
    session, _, disk_path = await env.conversation("web_rev", user_id="alice")
    scope = session_scope("alice", "web_rev")
    _write(env.root, scope, "report.md", "# findings")
    snapshot, token = await env.service.create(
        creator_id="alice",
        session=session,
        scope=scope,
        audience=SnapshotAudience.LINK,
        viewer_ids=[],
        files=["/workspace/report.md"],
        limits=_LIMITS,
    )
    att_id = next(
        r.id
        for r in await env.service.resources(snapshot)
        if r.kind == SnapshotResourceKind.ATTACHMENT
    )

    with pytest.raises(SnapshotNotFoundError):
        await env.service.revoke(snapshot.id, "bob")
    revoked = await env.service.revoke(snapshot.id, "alice")

    assert revoked.revoked
    with pytest.raises(SnapshotRevokedError):
        await env.service.open_by_token(token)
    with pytest.raises(SnapshotRevokedError):
        await env.service.open_by_id(snapshot.id, "alice")
    assert not (env.root / "snapshots" / snapshot.id).exists()
    with pytest.raises(SnapshotNotFoundError):
        await env.service.attachment(snapshot, att_id)
    # 撤销快照不影响源工作区原文件。
    assert disk_path.exists()
    assert (await env.service.revoke(snapshot.id, "alice")).revoked


async def test_only_own_workspace_files_within_limits_can_be_frozen(env: Env) -> None:
    session, _, _ = await env.conversation("web_src", user_id="alice")
    scope = session_scope("alice", "web_src")
    _write(env.root, scope, ".memory/notes.md", "private memory")
    _write(env.root, scope, "big.bin", "x" * 64)

    async def attempt(files: list[str], limits: SnapshotLimits = _LIMITS, creator="alice"):
        return await env.service.create(
            creator_id=creator,
            session=session,
            scope=scope,
            audience=SnapshotAudience.USERS,
            viewer_ids=[],
            files=files,
            limits=limits,
        )

    for bad in (["/workspace/.memory/notes.md"], ["/shared/a.md"], ["/workspace/missing.md"]):
        with pytest.raises(SnapshotSourceError):
            await attempt(bad)
    with pytest.raises(SnapshotLimitError):
        await attempt(["/workspace/big.bin"], SnapshotLimits(max_files=5, max_total_bytes=10))
    with pytest.raises(SnapshotLimitError):
        await attempt(["/workspace/big.bin"], SnapshotLimits(max_files=0, max_total_bytes=100))
    with pytest.raises(SnapshotForbiddenError):
        await attempt([], creator="bob")
    assert await env.service.list_mine("alice") == []
    assert not any((env.root / "snapshots").glob("snap_*"))


async def test_selected_folders_expand_to_visible_files(env: Env) -> None:
    session, _, _ = await env.conversation("web_src", user_id="alice")
    scope = session_scope("alice", "web_src")
    for rel in ("figs/a.png", "figs/sub/b.png", "figs/.cache/c.bin", "figs/.gitkeep", "notes.md"):
        _write(env.root, scope, rel, "data")
    (workspace_root(str(env.root), scope) / "figs" / "link.md").symlink_to(
        workspace_root(str(env.root), scope) / "notes.md"
    )

    async def create(files: list[str], limits: SnapshotLimits = _LIMITS):
        return await env.service.create(
            creator_id="alice",
            session=session,
            scope=scope,
            audience=SnapshotAudience.LINK,
            viewer_ids=[],
            files=files,
            limits=limits,
        )

    snapshot, _ = await create(["/workspace/figs", "/workspace/figs/a.png", "/workspace/notes.md"])
    resources = await env.service.resources(snapshot)
    names = sorted(r.name for r in resources if r.kind == SnapshotResourceKind.FILE)
    assert names == ["figs/a.png", "figs/sub/b.png", "notes.md"]

    with pytest.raises(SnapshotLimitError):
        await create(["/workspace/figs"], SnapshotLimits(max_files=1, max_total_bytes=1024))
    with pytest.raises(SnapshotSourceError):
        await create(["/workspace"])


# ── REST ─────────────────────────────────────────────────────────────────


@pytest.fixture
def client(tmp_path):
    app = create_app(
        tmp_storage_settings(tmp_path), dsn=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    )
    with TestClient(app) as test_client:
        yield test_client


def _seed_messages(client: TestClient, session_id: str) -> None:
    sessions = client.app.state.container.sessions

    async def seed() -> None:
        chat_id = as_chat_session_id(session_id)
        for index, (kind, text) in enumerate(
            [(MessageType.USER_INPUT, "hello"), (MessageType.ASSISTANT_RESPONSE, "hi there")]
        ):
            await sessions.save_message(
                chat_id,
                UnifiedMessage(
                    session_id=session_id,
                    message_type=kind,
                    content=text,
                    display_content=text,
                    message_index=index,
                ),
            )

    asyncio.run(seed())


def test_snapshot_lifecycle_over_rest(client: TestClient) -> None:
    owner = register_and_login(client, "snap-own")
    viewer = register_and_login(client, "snap-view")
    stranger = register_and_login(client, "snap-str")
    session = seed_legacy_daily_session(client, owner, "Chat")
    sid = session["id"]
    _seed_messages(client, sid)
    write = client.post(
        "/api/filesystem/write",
        headers=owner,
        json={"session_id": sid, "path": "/workspace/page.html", "content": "<script>x</script>"},
    )
    assert write.status_code == 200, write.text

    unknown = client.post(
        "/api/snapshots",
        headers=owner,
        json={"session_id": sid, "audience": "users", "usernames": ["nobody-here"]},
    )
    assert unknown.status_code == 400
    assert unknown.json()["detail"]["code"] == "unknown_users"
    foreign = client.post("/api/snapshots", headers=stranger, json={"session_id": sid})
    assert foreign.status_code == 404
    preview = client.get(f"/api/snapshots/preview?session_id={sid}", headers=owner)
    assert preview.status_code == 200, preview.text
    turns = preview.json()["turns"]
    assert [(turn["role"], turn["selectable"]) for turn in turns] == [
        ("user", True),
        ("agent", True),
    ]
    assert (
        client.get(f"/api/snapshots/preview?session_id={sid}", headers=stranger).status_code == 404
    )
    nothing = client.post(
        "/api/snapshots", headers=owner, json={"session_id": sid, "turn_ids": ["not-a-turn"]}
    )
    assert nothing.status_code == 400

    created = client.post(
        "/api/snapshots",
        headers=owner,
        json={
            "session_id": sid,
            "audience": "users",
            "usernames": ["snap-view"],
            "turn_ids": [turn["id"] for turn in turns],
            "files": ["/workspace/page.html"],
        },
    )
    assert created.status_code == 200, created.text
    snap_id = created.json()["snapshot"]["id"]
    assert created.json()["token"] is None

    detail = client.get(f"/api/snapshots/{snap_id}", headers=viewer)
    assert detail.status_code == 200
    body = detail.json()
    assert [m["display_content"] for m in body["messages"]] == ["hello", "hi there"]
    assert body["is_creator"] is False and "viewers" not in body
    download = client.get(
        f"/api/snapshots/{snap_id}/files/{body['files'][0]['id']}", headers=viewer
    )
    assert download.status_code == 200
    assert download.headers["content-disposition"].startswith("attachment")
    assert download.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"/api/snapshots/{snap_id}", headers=stranger).status_code == 404
    mine = client.get("/api/snapshots", headers=owner).json()["items"]
    assert [item["id"] for item in mine] == [snap_id]
    shared = client.get("/api/snapshots?scope=shared", headers=viewer).json()["items"]
    assert [item["id"] for item in shared] == [snap_id]
    owner_view = client.get(f"/api/snapshots/{snap_id}", headers=owner).json()
    assert [item["username"] for item in owner_view["viewers"]] == ["snap-view"]

    # 默认即公开链接：拿到链接的人无需登录即可读取正文与产物。
    linked = client.post(
        "/api/snapshots",
        headers=owner,
        json={"session_id": sid, "files": ["/workspace/page.html"]},
    ).json()
    token = linked["token"]
    assert linked["snapshot"]["audience"] == "link"
    assert linked["link_path"] == f"/s/{token}"
    assert client.get(f"/api/snapshot-links/{token}", headers=stranger).status_code == 200
    public = client.get(f"/api/snapshot-links/{token}")
    assert public.status_code == 200
    assert public.json()["is_creator"] is False and "viewers" not in public.json()
    public_file = client.get(f"/api/snapshot-links/{token}/files/{public.json()['files'][0]['id']}")
    assert public_file.status_code == 200
    assert public_file.headers["content-disposition"].startswith("attachment")
    assert client.get("/api/snapshot-links/not-a-real-token").status_code == 404
    link_id = linked["snapshot"]["id"]
    assert client.get(f"/api/snapshots/{link_id}", headers=stranger).status_code == 404

    assert client.delete(f"/api/snapshots/{link_id}", headers=stranger).status_code == 404
    assert client.delete(f"/api/snapshots/{link_id}", headers=owner).status_code == 200
    gone = client.get(f"/api/snapshot-links/{token}")
    assert gone.status_code == 410
    assert gone.json()["detail"]["code"] == "revoked"


async def test_snapshot_workspace_mentions_preserved_only_for_shared_files(env: Env) -> None:
    chat_id = as_chat_session_id("web_wsm")
    session = await env.sessions.get_or_create(chat_id, user_id="alice", title="CSV analysis")
    scope = session_scope("alice", "web_wsm")
    _write(env.root, scope, "data-1.csv", "a,b\n1,2\n")
    _write(env.root, scope, "private.csv", "secret\n")
    _write(env.root, scope, "results/summary.csv", "x,y\n3,4\n")

    rows = [
        # File-only user turn (no typed text) referencing two workspace files plus private/invalid ones.
        UnifiedMessage(
            session_id="web_wsm",
            message_type=MessageType.USER_INPUT,
            content="",
            display_content="",
            metadata={
                "data": {
                    "composer_mentions": [
                        {
                            "kind": "workspace_path",
                            "id": "/workspace/data-1.csv",
                            "label": "data-1.csv",
                        },
                        {
                            "kind": "workspace_path",
                            "id": "/workspace/private.csv",
                            "label": "private.csv",
                        },
                        {
                            "kind": "workspace_path",
                            "id": "/workspace/.memory/notes.md",
                            "label": "notes.md",
                        },
                        {"kind": "resource", "id": "mcp:secret", "label": "Secret MCP"},
                    ]
                }
            },
            message_index=0,
        ),
        UnifiedMessage(
            session_id="web_wsm",
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="Summary ready.",
            display_content="Summary ready.",
            message_index=1,
        ),
        UnifiedMessage(
            session_id="web_wsm",
            message_type=MessageType.USER_INPUT,
            content="Check folder output",
            display_content="Check folder output",
            metadata={
                "data": {
                    "composer_mentions": [
                        {
                            "kind": "workspace_path",
                            "id": "/workspace/results/summary.csv",
                            "label": "summary.csv",
                        }
                    ]
                }
            },
            message_index=2,
        ),
        UnifiedMessage(
            session_id="web_wsm",
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="Looks good.",
            display_content="Looks good.",
            message_index=3,
        ),
    ]
    for row in rows:
        await env.sessions.save_message(chat_id, row)

    # Preview (creator-only) preserves workspace_path mentions (including file-only turns)
    # while still dropping internal/.memory and non-workspace mentions.
    turns = await env.service.preview(creator_id="alice", session=session)
    assert [turn["role"] for turn in turns] == ["user", "agent", "user", "agent"]
    assert turns[0]["messages"][0]["data"]["composer_mentions"] == [
        {"kind": "workspace_path", "id": "/workspace/data-1.csv", "label": "data-1.csv"},
        {"kind": "workspace_path", "id": "/workspace/private.csv", "label": "private.csv"},
    ]

    # Creating a snapshot sharing data-1.csv and results/ keeps only those mentions, never private.csv.
    shared_snap, _ = await env.service.create(
        creator_id="alice",
        session=session,
        scope=scope,
        audience=SnapshotAudience.LINK,
        viewer_ids=[],
        files=["/workspace/data-1.csv", "/workspace/results"],
        limits=_LIMITS,
    )
    shared_msgs = await env.service.messages(shared_snap)
    assert len(shared_msgs) == 4
    assert shared_msgs[0]["data"]["composer_mentions"] == [
        {"kind": "workspace_path", "id": "/workspace/data-1.csv", "label": "data-1.csv"}
    ]
    assert shared_msgs[2]["data"]["composer_mentions"] == [
        {"kind": "workspace_path", "id": "/workspace/results/summary.csv", "label": "summary.csv"}
    ]
    assert "private.csv" not in repr(shared_msgs)

    # Creating a snapshot WITHOUT sharing any files strips all workspace mentions
    # and omits the file-only user turn so nothing empty or private leaks.
    text_only_snap, _ = await env.service.create(
        creator_id="alice",
        session=session,
        scope=scope,
        audience=SnapshotAudience.LINK,
        viewer_ids=[],
        files=[],
        limits=_LIMITS,
    )
    text_only_msgs = await env.service.messages(text_only_snap)
    assert [m["display_content"] for m in text_only_msgs] == [
        "Summary ready.",
        "Check folder output",
        "Looks good.",
    ]
    assert "composer_mentions" not in text_only_msgs[1]["data"]
    assert "data-1.csv" not in repr(text_only_msgs)
    assert "private.csv" not in repr(text_only_msgs)

    # Selecting ONLY the file-only turn without sharing its file leaves nothing shareable.
    with pytest.raises(SnapshotSourceError):
        await env.service.create(
            creator_id="alice",
            session=session,
            scope=scope,
            audience=SnapshotAudience.LINK,
            viewer_ids=[],
            files=[],
            limits=_LIMITS,
            turn_ids=[turns[0]["id"]],
        )
