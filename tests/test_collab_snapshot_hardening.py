"""Regression tests for first-principles collaboration and snapshot hardening."""

from __future__ import annotations

import dataclasses
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from apps.web_api.app_factory import create_app
from core.auth.account_cleanup import purge_private_records
from core.auth.models import Role
from core.config import load_settings
from core.hpc.jobs import HpcJobIndexService
from core.llm.encryption import encrypt_secret
from core.messages.models import MessageType, UnifiedMessage
from core.projects.invites import _sign, _to_base36
from core.projects.markdown_assets import MAX_MARKDOWN_PLAN_BYTES
from core.projects.models import JoinMode, ProjectState
from core.projects.shared_files import SharedFileVersionError
from core.runtime.active import ActiveQueryRegistry
from core.runtime.bus import EventStreamBus
from core.runtime.events import StreamPublisher
from core.runtime.job_supervisor import JobWakeService
from core.session.ids import as_chat_session_id
from core.session.models import ChatSession
from core.session.review import ReviewSessionError, ReviewSessionService
from core.snapshots.service import SnapshotLimitError, _copy_with_hash
from core.tools.base import CancelSignal
from core.tools.builtin.shared_tools import SharedPublishTool
from core.tools.paths import PathEscapeError, member_scope, shared_root, workspace_root
from fastapi.testclient import TestClient
from tests.conftest import register_and_login, tmp_storage_settings


@pytest.fixture
def make_client(tmp_path: Path):
    def _factory(*, allow_public_snapshots: bool = True, encryption_key: str = "test-enc-key-1234"):
        base = tmp_storage_settings(tmp_path)
        settings = dataclasses.replace(
            base,
            auth=dataclasses.replace(base.auth, allow_public_snapshots=allow_public_snapshots),
            llm=dataclasses.replace(base.llm, encryption_key=encryption_key),
        )
        app = create_app(settings, dsn=f"sqlite+aiosqlite:///{tmp_path / 'hardening.db'}")
        return TestClient(app)

    return _factory


def _uid(client: TestClient, headers: dict[str, str]) -> str:
    return client.get("/api/auth/me", headers=headers).json()["user"]["id"]


def _seed_session(client: TestClient, *, user_id: str, project_id: str, sid: str) -> ChatSession:
    container = client.app.state.container
    now = datetime.now(UTC)
    session = ChatSession(
        id=sid,
        user_id=user_id,
        project_id=project_id,
        title="Demo",
        created_at=now,
        updated_at=now,
    )
    chat_id = as_chat_session_id(sid)
    client.portal.call(container.sessions.create, session)
    client.portal.call(
        lambda: container.sessions.save_message(
            chat_id,
            UnifiedMessage(
                session_id=sid,
                message_type=MessageType.USER_INPUT,
                content="hello",
                display_content="hello",
                message_index=0,
            ),
        )
    )
    client.portal.call(
        lambda: container.sessions.save_message(
            chat_id,
            UnifiedMessage(
                session_id=sid,
                message_type=MessageType.ASSISTANT_RESPONSE,
                content="world",
                display_content="world",
                message_index=1,
            ),
        )
    )
    return session


def test_shared_publish_tool_is_always_confirm_and_share_link_module_removed() -> None:
    assert SharedPublishTool().metadata.permission_tier == "always_confirm"
    assert importlib.util.find_spec("core.snapshots.share_link") is None


def test_auth_config_reads_allow_public_snapshots_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATLAS_AUTH_ALLOW_PUBLIC_SNAPSHOTS", "false")
    assert load_settings().auth.allow_public_snapshots is False
    monkeypatch.setenv("ATLAS_AUTH_ALLOW_PUBLIC_SNAPSHOTS", "true")
    assert load_settings().auth.allow_public_snapshots is True


def test_symlink_nofollow_and_markdown_size_cap(make_client, tmp_path: Path) -> None:
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret")
    with make_client() as client:
        owner = register_and_login(client, "sym-own")
        owner_id = _uid(client, owner)
        container = client.app.state.container
        pid = client.post("/api/projects", headers=owner, json={"name": "Sym"}).json()["project"][
            "id"
        ]
        member = client.portal.call(container.projects.get_member, pid, owner_id)
        ws = workspace_root(container.settings.storage.root, member.workspace_scope())
        ws.mkdir(parents=True, exist_ok=True)
        link = ws / "leak.txt"
        link.symlink_to(outside)

        with pytest.raises((PathEscapeError, Exception)):
            client.portal.call(
                lambda: container.shared_files.publish(member, source="/workspace/leak.txt")
            )

        # Even if caller passes a pre-resolved path pointing to a symlink, _copy_workspace_file
        # uses open_regular_nofollow and refuses to read outside.
        with pytest.raises(PathEscapeError):
            client.portal.call(
                lambda: container.shared_files._copy_workspace_file(  # noqa: SLF001
                    member, link, "leak.txt", False, None
                )
            )

        # Copy-to-workspace must refuse symlinked destination directories.
        s_dir = shared_root(container.settings.storage.root, pid)
        s_dir.mkdir(parents=True, exist_ok=True)
        (s_dir / "note.txt").write_text("ok")
        target_dir = ws / "esc"
        escape_dst = tmp_path / "escape-dst"
        escape_dst.mkdir()
        target_dir.symlink_to(escape_dst)
        with pytest.raises(PathEscapeError):
            client.portal.call(
                lambda: container.shared_files.copy_to_workspace(
                    member, source="/shared/note.txt", target="/workspace/esc/note.txt"
                )
            )
        assert not (escape_dst / "note.txt").exists()

        # Huge markdown is capped via bounded read without OOM.
        big_md = ws / "big.md"
        with big_md.open("wb") as fh:
            fh.truncate(MAX_MARKDOWN_PLAN_BYTES + 1024)
        preview = client.portal.call(
            lambda: container.shared_files.preview_publish(member, source="/workspace/big.md")
        )
        assert any(w.reason == "too_large" for w in preview.warnings)


def test_invites_reset_reapply_id_and_expired_preview(make_client) -> None:
    with make_client() as client:
        owner = register_and_login(client, "inv-r-own")
        alice = register_and_login(client, "inv-r-ali")
        pid = client.post("/api/projects", headers=owner, json={"name": "SecretProj"}).json()[
            "project"
        ]["id"]
        container = client.app.state.container

        tok1 = client.post(f"/api/projects/{pid}/invites", headers=owner).json()["token"]
        prev = client.get(f"/api/project-invites/{tok1}", headers=alice).json()
        assert prev["status"] == "active"
        assert "username" not in prev["owner"]
        assert "user_id" not in prev["owner"]
        assert "nickname" in prev["owner"]

        # Expired invite preview leaks neither project name nor owner.
        settings = client.portal.call(container.project_invites.settings, pid)
        old_ms = int((datetime.now(UTC) - timedelta(days=30)).timestamp() * 1000)
        old_payload = f"{pid}.{_to_base36(old_ms)}"
        expired_tok = f"{old_payload}.{_sign(settings.link_secret, old_payload)}"
        exp_resp = client.get(f"/api/project-invites/{expired_tok}", headers=alice)
        assert exp_resp.status_code == 200
        assert exp_resp.json() == {"status": "expired"}

        # Resetting invite link invalidates tok1.
        reset_resp = client.post(f"/api/projects/{pid}/invites/reset", headers=owner)
        assert reset_resp.status_code == 200 and reset_resp.json()["reset"] is True
        assert client.get(f"/api/project-invites/{tok1}", headers=alice).status_code == 404

        # Rejected -> re-apply generates a new request id so old notification actions fail.
        client.portal.call(container.project_invites.set_join_mode, pid, JoinMode.APPROVAL)
        tok2 = client.post(f"/api/projects/{pid}/invites", headers=owner).json()["token"]
        assert client.post(f"/api/project-invites/{tok2}/accept", headers=alice).status_code == 200
        reqs1 = client.get(f"/api/projects/{pid}/join-requests", headers=owner).json()["items"]
        assert len(reqs1) == 1
        assert reqs1[0]["user"]["display_identifier"]
        req_id_1 = reqs1[0]["id"]
        assert (
            client.post(
                f"/api/projects/{pid}/join-requests/{req_id_1}/reject", headers=owner
            ).status_code
            == 200
        )
        assert client.post(f"/api/project-invites/{tok2}/accept", headers=alice).status_code == 200
        reqs2 = client.get(f"/api/projects/{pid}/join-requests", headers=owner).json()["items"]
        assert len(reqs2) == 1 and reqs2[0]["id"] != req_id_1
        assert (
            client.post(
                f"/api/projects/{pid}/join-requests/{req_id_1}/approve", headers=owner
            ).status_code
            == 404
        )


def test_patch_settings_allowlist_and_upload_revocation(make_client) -> None:
    with make_client() as client:
        owner = register_and_login(client, "cfg-own")
        member_h = register_and_login(client, "cfg-mem")
        member_id = _uid(client, member_h)
        container = client.app.state.container
        pid = client.post("/api/projects", headers=owner, json={"name": "Cfg"}).json()["project"][
            "id"
        ]
        client.portal.call(container.projects.add_member, pid, member_id, "editor")

        assert (
            client.patch(
                f"/api/projects/{pid}", headers=owner, json={"settings": {"evil_key": True}}
            ).status_code
            == 400
        )
        assert (
            client.patch(
                f"/api/projects/{pid}", headers=owner, json={"settings": {"description": "ok"}}
            ).status_code
            == 200
        )

        # Start chunked upload as member, then revoke membership before chunk/status.
        init = client.post(
            "/api/filesystem/uploads/init",
            headers=member_h,
            json={
                "directory": "/workspace",
                "filename": "data.bin",
                "total_size": 4,
                "chunk_size": 4,
                "total_chunks": 1,
                "project_id": pid,
            },
        )
        assert init.status_code == 200
        upload_id = init.json()["upload_id"]
        client.portal.call(container.projects.remove_member, pid, member_id)
        assert (
            client.get(f"/api/filesystem/uploads/{upload_id}", headers=member_h).status_code == 403
        )
        chunk_resp = client.post(
            "/api/filesystem/uploads/chunk",
            headers=member_h,
            data={"upload_id": upload_id, "index": "0"},
            files={"chunk": ("part", b"abcd")},
        )
        assert chunk_resp.status_code == 403


def test_transfer_rollback_closing_state_retirement_and_dream_cleanup(make_client) -> None:
    with make_client() as client:
        owner = register_and_login(client, "tr-own")
        bob = register_and_login(client, "tr-bob")
        owner_id, bob_id = _uid(client, owner), _uid(client, bob)
        container = client.app.state.container
        pid = client.post("/api/projects", headers=owner, json={"name": "Tr"}).json()["project"][
            "id"
        ]
        # Transfer to non-member must roll back and preserve owner_id.
        with pytest.raises(ValueError, match="not a project member"):
            client.portal.call(container.projects.transfer_ownership, pid, owner_id, bob_id)
        proj = client.portal.call(container.projects.find_by_id, pid)
        assert proj is not None and proj.owner_id == owner_id

        # Closing project is hidden from get_member and does not block account retirement preview.
        client.portal.call(container.projects.set_state, pid, ProjectState.CLOSING)
        assert client.portal.call(container.projects.get_member, pid, owner_id) is None
        preview = client.portal.call(container.account_retirement.preview, owner_id)
        assert preview["owned_projects"] == []

        # Dream tables are purged by purge_private_records.
        async def _seed_and_purge() -> int:
            await container.db.execute(
                "INSERT INTO assistant_dream_state (user_id, updated_at) VALUES (?, ?)",
                {"u": bob_id, "at": datetime.now(UTC).isoformat()},
            )
            user = await container.users.find_by_id(bob_id)
            assert user is not None
            await purge_private_records(container.db, user)
            row = await container.db.fetch_one(
                "SELECT COUNT(*) AS c FROM assistant_dream_state WHERE user_id = ?",
                {"u": bob_id},
            )
            return int(row["c"])

        assert client.portal.call(_seed_and_purge) == 0


def test_review_guard_shared_delete_version_and_departure_bytes(make_client) -> None:
    with make_client() as client:
        owner = register_and_login(client, "rev-own")
        bob = register_and_login(client, "rev-bob")
        owner_id, bob_id = _uid(client, owner), _uid(client, bob)
        container = client.app.state.container
        pid = client.post("/api/projects", headers=owner, json={"name": "Rev"}).json()["project"][
            "id"
        ]
        client.portal.call(container.projects.add_member, pid, bob_id, "editor")
        bob_member = client.portal.call(container.projects.get_member, pid, bob_id)
        owner_member = client.portal.call(container.projects.get_member, pid, owner_id)

        # Departure impact reports owned_shared_bytes.
        client.post(
            "/api/filesystem/write",
            headers=bob,
            json={"project_id": pid, "path": "/workspace/f.txt", "content": "123456"},
        )
        client.portal.call(
            lambda: container.shared_files.publish(bob_member, source="/workspace/f.txt")
        )
        impact = client.get(
            f"/api/projects/{pid}/members/{bob_id}/departure-impact", headers=owner
        ).json()
        assert impact["owned_shared_files"] == 1
        assert impact["owned_shared_bytes"] == 6

        # Concurrent delete vs publish version bump restores tombstone and rejects delete.
        entry = client.portal.call(container.shared_files._repo.get, pid, "f.txt")  # noqa: SLF001
        orig_stage = container.shared_files._stage_delete_tombstone  # noqa: SLF001
        bumped = {"done": False}

        def _stage_and_bump(dest: Path, *, require_file: bool):
            tomb = orig_stage(dest, require_file=require_file)
            if not bumped["done"]:
                bumped["done"] = True
                client.portal.call(
                    lambda: container.shared_files._repo.bump_version(  # noqa: SLF001
                        entry, sha256="x", size_bytes=6, at=datetime.now(UTC)
                    )
                )
            return tomb

        container.shared_files._stage_delete_tombstone = _stage_and_bump  # noqa: SLF001
        try:
            with pytest.raises(SharedFileVersionError):
                client.portal.call(container.shared_files.delete, owner_member, "/shared/f.txt")
        finally:
            container.shared_files._stage_delete_tombstone = orig_stage  # noqa: SLF001
        s_dir = shared_root(container.settings.storage.root, pid)
        assert (s_dir / "f.txt").exists()
        assert not list(s_dir.glob(".atlas-del-*"))

        # ReviewSessionService blocks revoked project member.
        _seed_session(client, user_id=bob_id, project_id=pid, sid="web_abcdef000001")
        msgs = client.portal.call(container.sessions.get_messages, "web_abcdef000001")
        answer_id = msgs[-1].id
        client.portal.call(container.projects.remove_member, pid, bob_id)
        svc = ReviewSessionService(container.sessions, projects=container.projects)
        with pytest.raises(ReviewSessionError) as exc_info:
            client.portal.call(
                lambda: svc.create("web_abcdef000001", user_id=bob_id, message_id=answer_id)
            )
        assert exc_info.value.status == 404


def test_revocation_closes_sse_and_cancels_turn_and_admin_endpoints(make_client) -> None:
    with make_client() as client:
        admin_h = register_and_login(client, "adm-root")
        owner_h = register_and_login(client, "adm-own")
        bob_h = register_and_login(client, "adm-bob")
        admin_id, bob_id = _uid(client, admin_h), _uid(client, bob_h)
        owner_id = _uid(client, owner_h)
        container = client.app.state.container
        client.portal.call(lambda: container.users.update(admin_id, role=Role.ADMIN.value))

        pid = client.post("/api/projects", headers=owner_h, json={"name": "AdmProj"}).json()[
            "project"
        ]["id"]
        client.portal.call(container.projects.add_member, pid, bob_id, "editor")
        sid = "web_abcdef000002"
        _seed_session(client, user_id=bob_id, project_id=pid, sid=sid)

        # Subscribe to session topic and verify removal closes it + force-cancels active turn.
        sub = container.fanout.subscribe([sid])
        sig = CancelSignal()
        container.active_queries.claim(sid, cancel_signal=sig, user_id=bob_id, project_id=pid)
        client.portal.call(
            lambda: container.permission_allowlist.allow(
                scope="session", user_id=bob_id, session_id=sid, tool_name="file_write"
            )
        )
        assert (
            client.delete(
                f"/api/projects/{pid}/members/{bob_id}", headers=owner_h, params={"confirm": True}
            ).status_code
            == 200
        )
        assert sig.cancelled
        assert client.portal.call(sub.get_delivery) is None
        assert not client.portal.call(
            lambda: container.permission_allowlist.is_allowed(
                scope="session", user_id=bob_id, session_id=sid, tool_name="file_write"
            )
        )

        # Admin emergency endpoints: 403 for non-admin, 200 for admin.
        client.portal.call(container.projects.add_member, pid, bob_id, "editor")
        assert (
            client.post(
                f"/api/admin/projects/{pid}/transfer", headers=bob_h, json={"user_id": bob_id}
            ).status_code
            == 403
        )
        tr = client.post(
            f"/api/admin/projects/{pid}/transfer", headers=admin_h, json={"user_id": bob_id}
        )
        assert tr.status_code == 200 and tr.json()["project"]["owner_id"] == bob_id

        # Admin revoke snapshot.
        snap_sid = "web_abcdef000003"
        _seed_session(client, user_id=owner_id, project_id=pid, sid=snap_sid)
        created = client.post(
            "/api/snapshots", headers=owner_h, json={"session_id": snap_sid, "audience": "link"}
        ).json()
        snap_id = created["snapshot"]["id"]
        assert client.delete(f"/api/admin/snapshots/{snap_id}", headers=bob_h).status_code == 403
        assert client.delete(f"/api/admin/snapshots/{snap_id}", headers=admin_h).status_code == 200
        assert client.get(f"/api/snapshot-links/{created['token']}").status_code == 410

        # Admin delete project.
        assert client.delete(f"/api/admin/projects/{pid}", headers=bob_h).status_code == 403
        assert client.delete(f"/api/admin/projects/{pid}", headers=admin_h).status_code == 200


@pytest.mark.asyncio
async def test_job_supervisor_skips_revoked_project_member_and_bus_close_topic(
    tmp_path: Path,
) -> None:
    bus = EventStreamBus(instance_id="i1")
    await bus.publish("chat_1", {"type": "ping"})
    sub = bus.subscribe(["chat_1"])
    assert bus.close_topic("chat_1") == 1
    assert await sub.get_delivery() is None
    assert bus.current_seq("chat_1") == 0

    class _Sessions:
        async def find_by_id(self, _sid):
            return SimpleNamespace(user_id="bob", project_id="p1")

    wake = JobWakeService(
        sessions=_Sessions(),  # type: ignore[arg-type]
        job_index=HpcJobIndexService(storage_root=str(tmp_path)),
        active_queries=ActiveQueryRegistry(),
        fanout=bus,
        publisher=StreamPublisher(),
        query_handler=SimpleNamespace(),  # type: ignore[arg-type]
        create_query_session=lambda **_: None,  # type: ignore[arg-type]
        storage_root=str(tmp_path),
        can_access_project=lambda _p, _u: _async_bool(False),
    )
    res = await wake.handle_completed(
        {
            "job_id": "j1",
            "session_id": "web_job000000001",
            "state": "completed",
            "workspace": {"kind": "member", "id": "p1/bob", "user_id": "bob"},
        }
    )
    assert res.get("revoked") is True and res.get("woken") is False
    assert not wake._job_index.list(member_scope("p1", "bob"))  # noqa: SLF001

    # Deleted session row still checks member workspace scope from payload (no fail-open).
    class _MissingSessions:
        async def find_by_id(self, _sid):
            return None

    wake_missing = JobWakeService(
        sessions=_MissingSessions(),  # type: ignore[arg-type]
        job_index=HpcJobIndexService(storage_root=str(tmp_path)),
        active_queries=ActiveQueryRegistry(),
        fanout=bus,
        publisher=StreamPublisher(),
        query_handler=SimpleNamespace(),  # type: ignore[arg-type]
        create_query_session=lambda **_: None,  # type: ignore[arg-type]
        storage_root=str(tmp_path),
        can_access_project=lambda _p, _u: _async_bool(False),
    )
    res_missing = await wake_missing.handle_completed(
        {
            "job_id": "j2",
            "session_id": "web_abcdef000009",
            "state": "completed",
            "workspace": {"kind": "member", "id": "p1/bob", "user_id": "bob"},
        }
    )
    assert res_missing.get("revoked") is True and res_missing.get("woken") is False

    # Mid-delivery revocation must terminate cleanly instead of spinning in _try_deliver_session.
    from core.providers.hpc import JobHandle
    from core.tools.paths import conversation_scope

    allowed = {"ok": True}
    calls = {"n": 0}

    async def _flip_access(_p: str, _u: str) -> bool:
        calls["n"] += 1
        return allowed["ok"]

    idx_dir = tmp_path / "flip"
    idx = HpcJobIndexService(storage_root=str(idx_dir))
    ptr_scope = conversation_scope(user_id="bob", session_id="web_abcdef000010")
    idx.record(
        ptr_scope,
        handle=JobHandle(service="hpc", job_id="j3"),
        job_name="j3",
        state="completed",
        submitted_at="2026-01-01T00:00:00+00:00",
        kind="hpc",
        session_id="web_abcdef000010",
        user_id="bob",
        collected=True,
        reported=False,
        workspace_kind="member",
        workspace_id="p1/bob",
    )

    class _FlipSessions:
        async def find_by_id(self, _sid):
            return SimpleNamespace(user_id="bob", project_id="p1", kind="chat")

        async def get_messages(self, _sid, **_kw):
            return []

    wake_flip = JobWakeService(
        sessions=_FlipSessions(),  # type: ignore[arg-type]
        job_index=idx,
        active_queries=ActiveQueryRegistry(),
        fanout=bus,
        publisher=StreamPublisher(),
        query_handler=SimpleNamespace(),  # type: ignore[arg-type]
        create_query_session=lambda **_: None,  # type: ignore[arg-type]
        storage_root=str(idx_dir),
        can_access_project=_flip_access,
    )

    orig_persist = wake_flip._persist_pending  # noqa: SLF001

    async def _revoke_then_persist(*args, **kwargs):
        allowed["ok"] = False
        return await orig_persist(*args, **kwargs)

    wake_flip._persist_pending = _revoke_then_persist  # type: ignore[method-assign] # noqa: SLF001
    res_flip = await wake_flip._try_deliver_session("web_abcdef000010")  # noqa: SLF001
    assert res_flip.get("revoked") is True and res_flip.get("woken") is False
    assert calls["n"] < 10


async def _async_bool(value: bool) -> bool:
    return value


def test_snapshot_unified_link_audience_ban_quota_and_headers(make_client, tmp_path: Path) -> None:
    # Streaming _copy_with_hash aborts mid-copy on max_bytes.
    src_root = tmp_path / "copy_root"
    src_root.mkdir()
    big = src_root / "big.bin"
    big.write_bytes(b"a" * 100)
    with pytest.raises(SnapshotLimitError):
        _copy_with_hash(src_root, big, tmp_path / "out.bin", max_bytes=10)

    with make_client(allow_public_snapshots=True, encryption_key="k-one-secret-1234") as client:
        alice_h = register_and_login(client, "sn-alice")
        bob_h = register_and_login(client, "sn-bob")
        alice_id, bob_id = _uid(client, alice_h), _uid(client, bob_h)
        container = client.app.state.container
        client.portal.call(lambda: container.users.update(alice_id, nickname="Alice"))
        pid = client.post("/api/projects", headers=alice_h, json={"name": "Sn"}).json()["project"][
            "id"
        ]
        sid = "web_abcdef000004"
        _seed_session(client, user_id=alice_id, project_id=pid, sid=sid)

        # Attach an image and a txt file in workspace.
        member = client.portal.call(container.projects.get_member, pid, alice_id)
        ws = workspace_root(container.settings.storage.root, member.workspace_scope())
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n1234")
        (ws / "note.txt").write_text("hello")
        client.portal.call(
            lambda: container.sessions.save_message(
                as_chat_session_id(sid),
                UnifiedMessage(
                    session_id=sid,
                    message_type=MessageType.USER_INPUT,
                    content="see pic",
                    display_content="see pic",
                    metadata={
                        "data": {
                            "attachments": [
                                {
                                    "path": "/workspace/pic.png",
                                    "name": "pic.png",
                                    "mime_type": "image/png",
                                    "kind": "image",
                                }
                            ]
                        }
                    },
                    message_index=2,
                ),
            )
        )

        # Preview exposes allow_public_snapshots.
        prev = client.get(f"/api/snapshots/preview?session_id={sid}", headers=alice_h)
        assert prev.status_code == 200 and prev.json()["allow_public_snapshots"] is True

        # Create public link snapshot: create link_path == list_mine link_path.
        created = client.post(
            "/api/snapshots",
            headers=alice_h,
            json={"session_id": sid, "audience": "link", "files": ["/workspace/note.txt"]},
        )
        assert created.status_code == 200, created.text
        link_path = created.json()["link_path"]
        token = created.json()["token"]
        snap_id = created.json()["snapshot"]["id"]
        listed = client.get("/api/snapshots?scope=mine", headers=alice_h).json()["items"]
        assert listed[0]["link_path"] == link_path

        # Legacy snap_<id>.<sig> is rejected (404).
        assert client.get(f"/api/snapshot-links/{snap_id}.deadbeef").status_code == 404

        # Anonymous GET hides user_id/username/avatar_url, strips attachments[].path, sets headers.
        anon = client.get(f"/api/snapshot-links/{token}")
        assert anon.status_code == 200
        assert anon.headers.get("x-robots-tag") == "noindex, nofollow"
        assert "no-store" in (anon.headers.get("cache-control") or "")
        body = anon.json()
        assert body["creator"] == {"nickname": "Alice"}
        att_msgs = [m for m in body["messages"] if (m.get("data") or {}).get("attachments")]
        assert att_msgs
        att = att_msgs[0]["data"]["attachments"][0]
        assert "path" not in att
        att_resp = client.get(f"/api/snapshot-links/{token}/attachments/{att['resource_id']}")
        assert att_resp.status_code == 200
        assert att_resp.content == b"\x89PNG\r\n\x1a\n1234"
        assert att_resp.headers.get("x-robots-tag") == "noindex, nofollow"

        # Authenticated audience: 401 anonymous, 200 signed-in.
        auth_snap = client.post(
            "/api/snapshots",
            headers=alice_h,
            json={"session_id": sid, "audience": "authenticated"},
        ).json()
        auth_tok = auth_snap["token"]
        r401 = client.get(f"/api/snapshot-links/{auth_tok}")
        assert r401.status_code == 401 and r401.json()["detail"]["code"] == "auth_required"
        bob_read = client.get(f"/api/snapshot-links/{auth_tok}", headers=bob_h)
        assert bob_read.status_code == 200
        # Signed-in non-creator also receives masked creator label (no username/user_id).
        assert bob_read.json()["creator"] == {"nickname": "Alice"}

        # Banning creator hides snapshot (404); unbanning restores it.
        client.portal.call(lambda: container.users.update(alice_id, is_banned=1))
        assert client.get(f"/api/snapshot-links/{token}").status_code == 404
        client.portal.call(lambda: container.users.update(alice_id, is_banned=0))
        assert client.get(f"/api/snapshot-links/{token}").status_code == 200

        # Key rotation/mismatch returns link_path=None gracefully without breaking public read.
        wrong_ct = encrypt_secret(token, secret="different-key-9999")
        client.portal.call(
            lambda: container.db.execute(
                "UPDATE conversation_snapshots SET token_encrypted = ? WHERE id = ?",
                {"ct": wrong_ct, "id": snap_id},
            )
        )
        listed_rot = client.get("/api/snapshots?scope=mine", headers=alice_h).json()["items"]
        row = next(i for i in listed_rot if i["id"] == snap_id)
        assert row["link_path"] is None
        assert client.get(f"/api/snapshot-links/{token}").status_code == 200

        # Quota enforcement blocks exceeding user's quota with 507.
        client.portal.call(
            lambda: container.storage_quota.set_assignment(alice_id, mode="custom", quota_bytes=5)
        )
        over = client.post(
            "/api/snapshots",
            headers=alice_h,
            json={"session_id": sid, "audience": "link", "files": ["/workspace/note.txt"]},
        )
        assert over.status_code == 507
        client.portal.call(
            lambda: container.storage_quota.set_assignment(alice_id, mode="unlimited")
        )

        # Inactive viewer rejected in users audience.
        client.portal.call(lambda: container.users.update(bob_id, account_state="deleted"))
        bad_viewer = client.post(
            "/api/snapshots",
            headers=alice_h,
            json={"session_id": sid, "audience": "users", "usernames": ["sn-bob"]},
        )
        assert (
            bad_viewer.status_code == 400 and bad_viewer.json()["detail"]["code"] == "unknown_users"
        )

        # Disabling public snapshots blocks new link creation with 403 and gates existing link.
        container.settings = dataclasses.replace(
            container.settings,
            auth=dataclasses.replace(container.settings.auth, allow_public_snapshots=False),
        )
        prev_off = client.get(f"/api/snapshots/preview?session_id={sid}", headers=alice_h)
        assert prev_off.json()["allow_public_snapshots"] is False
        denied_create = client.post(
            "/api/snapshots", headers=alice_h, json={"session_id": sid, "audience": "link"}
        )
        assert (
            denied_create.status_code == 403
            and denied_create.json()["detail"]["code"] == "public_snapshots_disabled"
        )
        assert client.get(f"/api/snapshot-links/{token}").status_code == 401
        assert client.get(f"/api/snapshot-links/{token}", headers=alice_h).status_code == 200

        # Revoke clears token_encrypted.
        assert client.delete(f"/api/snapshots/{snap_id}", headers=alice_h).status_code == 200
        stored = client.portal.call(container.snapshots._snapshots.find_by_id, snap_id)  # noqa: SLF001
        assert stored is not None and stored.token_encrypted is None
