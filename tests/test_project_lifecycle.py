"""Leave / remove / transfer / delete with generation-scoped cleanup (S3)."""

from __future__ import annotations

from pathlib import Path

import pytest
from apps.web_api.app_factory import create_app
from core.projects import ProjectRepository, ProjectRole
from core.projects.invites import InviteUnavailableError, ProjectInviteService
from core.projects.lifecycle import (
    ConfirmationMismatchError,
    NotProjectOwnerError,
    OwnerMustTransferError,
    ProjectLifecycleService,
)
from core.projects.models import ProjectState
from core.projects.repository import (
    ProjectCleanupJobRepository,
    ProjectInviteRepository,
    SharedFileRepository,
)
from core.projects.shared_files import SharedFileService
from core.retrieval import UnifiedRetriever
from core.session.cleanup import session_workspace_path
from core.session.repository import SessionRepository, new_chat_session_id
from core.storage import SqliteAdapter
from core.storage.migration import MigrationManager
from core.tools.paths import member_root, shared_root, storage_base, workspace_root
from fastapi.testclient import TestClient
from tests.conftest import register_and_login, tmp_storage_settings

_NOW = "2026-01-01T00:00:00+00:00"


class Env:
    def __init__(self, db: SqliteAdapter, root: Path) -> None:
        self.db = db
        self.root = root
        self.projects = ProjectRepository(db)
        self.sessions = SessionRepository(db)
        self.jobs = ProjectCleanupJobRepository(db)
        self.shared_repo = SharedFileRepository(db)
        self.shared = SharedFileService(str(root), self.shared_repo, self.projects)
        self.invites = ProjectInviteService(
            ProjectInviteRepository(db), self.projects, ttl_days=lambda: 7
        )
        self.revoked: list[tuple[str, list[str]]] = []
        self.notified: list[tuple[list[str], str]] = []

        async def on_revoked(project_id: str, user_ids: list[str]) -> None:
            self.revoked.append((project_id, user_ids))

        async def notify(user_ids: list[str], event_type: str, data: dict) -> None:
            del data
            self.notified.append((user_ids, event_type))

        self.lifecycle = ProjectLifecycleService(
            storage_root=str(root),
            projects=self.projects,
            jobs=self.jobs,
            shared=self.shared_repo,
            sessions=self.sessions,
            on_revoked=on_revoked,
            notify=notify,
        )

    async def session(self, project_id: str, user_id: str) -> str:
        sid = new_chat_session_id()
        await self.sessions.get_or_create(sid, user_id=user_id, project_id=project_id)
        folder = session_workspace_path(str(self.root), user_id, str(sid))
        folder.mkdir(parents=True)
        (folder / ".todos").write_text("[]")
        return str(sid)

    def write(self, member, rel: str, content: str = "x") -> Path:
        path = workspace_root(str(self.root), member.workspace_scope()) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path


@pytest.fixture
async def env(tmp_path):
    adapter = SqliteAdapter(":memory:")
    await adapter.connect()
    await MigrationManager(adapter).upgrade()
    for uid in ("alice", "bob", "carol"):
        await adapter.execute(
            "INSERT INTO users (id, username, password_hash, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            {
                "id": uid,
                "username": uid,
                "password_hash": "h",
                "created_at": _NOW,
                "updated_at": _NOW,
            },
        )
    yield Env(adapter, tmp_path)
    await adapter.disconnect()


async def _team(env: Env):
    project = await env.projects.create_with_owner(name="Team", owner_id="alice")
    alice = await env.projects.get_member(project.id, "alice")
    bob = await env.projects.add_member(project.id, "bob", ProjectRole.EDITOR)
    return project, alice, bob


async def test_leave_revokes_then_cleans_only_that_generation(env: Env) -> None:
    project, alice, bob = await _team(env)
    bob_session = await env.session(project.id, "bob")
    alice_session = await env.session(project.id, "alice")
    env.write(bob, "notes.md")
    env.write(alice, "keep.md")
    env.write(bob, "report.md", "shared")
    await env.shared.publish(bob, source="/workspace/report.md")

    retriever = UnifiedRetriever(storage_root=str(env.root))
    for member in (alice, bob):
        retriever.search(
            "notes", scope=member.workspace_scope(), user_id=member.user_id, method="bm25"
        )
    indexes = env.root / ".retrieval"
    assert len(list(indexes.iterdir())) == 2

    impact = await env.lifecycle.departure_impact(project.id, "bob")
    assert impact.session_count == 1 and impact.owned_shared_files == 1

    job = await env.lifecycle.leave(project.id, "bob")
    [kept] = list(indexes.iterdir())
    assert "__u_alice" in kept.name

    assert await env.projects.get_member(project.id, "bob") is None
    assert env.revoked == [(project.id, ["bob"])]
    assert (await env.lifecycle.job(job.id)).status == "done"
    assert await env.sessions.find_by_id(bob_session) is None
    assert not session_workspace_path(str(env.root), "bob", bob_session).exists()
    assert not member_root(str(env.root), bob.workspace_scope()).exists()
    assert (env.root / "projects" / project.id / "members" / "bob").exists() is False
    assert await env.sessions.find_by_id(alice_session) is not None
    assert (workspace_root(str(env.root), alice.workspace_scope()) / "keep.md").exists()

    entry = await env.shared_repo.get(project.id, "report.md")
    assert entry is not None
    assert entry.owner_user_id == "alice" and entry.published_by_user_id == "bob"
    assert (shared_root(str(env.root), project.id) / "report.md").read_text() == "shared"


async def test_owner_cannot_leave_without_transfer(env: Env) -> None:
    project, _, _ = await _team(env)
    with pytest.raises(OwnerMustTransferError):
        await env.lifecycle.leave(project.id, "alice")


async def test_only_owner_removes_and_removed_member_is_notified(env: Env) -> None:
    project, _, _ = await _team(env)
    await env.projects.add_member(project.id, "carol", ProjectRole.EDITOR)
    with pytest.raises(NotProjectOwnerError):
        await env.lifecycle.remove(project.id, "bob", "carol")
    await env.lifecycle.remove(project.id, "alice", "carol")
    assert await env.projects.get_member(project.id, "carol") is None
    assert env.notified and env.notified[-1][0] == ["carol"]


async def test_rejoin_gets_empty_disk(env: Env) -> None:
    project, _, bob = await _team(env)
    env.write(bob, "old.md")
    await env.lifecycle.leave(project.id, "bob")
    token = (await env.invites.issue_link(project.id)).token
    outcome = await env.invites.accept(token, user_id="bob")
    assert outcome.joined and outcome.member is not None
    disk = workspace_root(str(env.root), outcome.member.workspace_scope())
    assert not (disk / "old.md").exists()


async def test_transfer_swaps_roles_then_old_owner_can_leave(env: Env) -> None:
    project, _, _ = await _team(env)
    updated = await env.lifecycle.transfer(project.id, "alice", "bob")
    assert updated.owner_id == "bob"
    assert (await env.projects.get_member(project.id, "bob")).role == ProjectRole.OWNER
    assert (await env.projects.get_member(project.id, "alice")).role == ProjectRole.EDITOR
    with pytest.raises(NotProjectOwnerError):
        await env.lifecycle.transfer(project.id, "alice", "bob")
    await env.lifecycle.leave(project.id, "alice")
    assert await env.projects.get_member(project.id, "alice") is None


async def test_delete_project_requires_name_and_removes_everything(env: Env) -> None:
    project, alice, bob = await _team(env)
    bob_session = await env.session(project.id, "bob")
    env.write(bob, "b.md")
    env.write(alice, "a.md")
    await env.shared.publish(alice, source="/workspace/a.md")
    token = (await env.invites.issue_link(project.id)).token

    impact = await env.lifecycle.deletion_impact(project.id)
    assert (impact.member_count, impact.session_count, impact.shared_file_count) == (2, 1, 1)
    with pytest.raises(ConfirmationMismatchError):
        await env.lifecycle.delete_project(project.id, "alice", confirm_name="nope")
    with pytest.raises(NotProjectOwnerError):
        await env.lifecycle.delete_project(project.id, "bob", confirm_name="Team")

    job = await env.lifecycle.delete_project(project.id, "alice", confirm_name="Team")

    assert (await env.lifecycle.job(job.id)).status == "done"
    assert await env.projects.find_by_id(project.id) is None
    assert await env.sessions.find_by_id(bob_session) is None
    assert not (storage_base(str(env.root)) / "projects" / project.id).exists()
    assert await env.shared_repo.list_for_project(project.id) == []
    assert sorted(env.revoked[-1][1]) == ["alice", "bob"]
    assert env.notified[-1][0] == ["bob"]
    with pytest.raises(InviteUnavailableError):
        await env.invites.accept(token, user_id="carol")


async def test_failed_cleanup_keeps_access_revoked_and_retries(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    import core.projects.lifecycle as lifecycle_mod

    project, _, bob = await _team(env)
    env.write(bob, "b.md")
    real_rmtree = lifecycle_mod.shutil.rmtree
    failed_once = False

    def flaky_rmtree(*args, **kwargs):
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise OSError("disk busy")
        return real_rmtree(*args, **kwargs)

    monkeypatch.setattr(lifecycle_mod.shutil, "rmtree", flaky_rmtree)
    job = await env.lifecycle.leave(project.id, "bob")
    failed = await env.lifecycle.job(job.id)
    assert failed is not None and failed.status == "failed" and failed.attempts == 1
    assert await env.projects.get_member(project.id, "bob") is None

    assert await env.lifecycle.run_pending() == 1
    assert (await env.lifecycle.job(job.id)).status == "done"
    assert not member_root(str(env.root), bob.workspace_scope()).exists()


async def test_closing_project_is_hidden_and_blocks_invites(env: Env) -> None:
    project, _, _ = await _team(env)
    token = (await env.invites.issue_link(project.id)).token
    await env.projects.set_state(project.id, ProjectState.CLOSING)
    assert await env.projects.list_for_user("alice") == []
    with pytest.raises(InviteUnavailableError):
        await env.invites.accept(token, user_id="carol")


# ── REST ─────────────────────────────────────────────────────────────────


@pytest.fixture
def client(tmp_path):
    app = create_app(
        tmp_storage_settings(tmp_path), dsn=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    )
    with TestClient(app) as test_client:
        yield test_client


def test_lifecycle_over_rest(client: TestClient) -> None:
    owner = register_and_login(client, "lc-own")
    member = register_and_login(client, "lc-mem")
    member_id = client.get("/api/auth/me", headers=member).json()["user"]["id"]
    pid = client.post("/api/projects", headers=owner, json={"name": "LC"}).json()["project"]["id"]
    token = client.post(f"/api/projects/{pid}/invites", headers=owner, json={}).json()["token"]
    client.post(f"/api/project-invites/{token}/accept", headers=member)

    impact = client.get(f"/api/projects/{pid}/members/{member_id}/departure-impact", headers=member)
    assert impact.status_code == 200 and impact.json()["is_owner"] is False
    owner_id = client.get("/api/auth/me", headers=owner).json()["user"]["id"]
    assert (
        client.get(f"/api/projects/{pid}/members/{owner_id}/departure-impact", headers=member)
    ).status_code == 403

    assert client.post(f"/api/projects/{pid}/leave", headers=member, json={}).status_code == 400
    owner_leave = client.post(f"/api/projects/{pid}/leave", headers=owner, json={"confirm": True})
    assert owner_leave.status_code == 409
    assert owner_leave.json()["detail"]["code"] == "owner_must_transfer"

    left = client.post(f"/api/projects/{pid}/leave", headers=member, json={"confirm": True})
    assert left.status_code == 200 and left.json()["cleanup"]["status"] == "done"
    assert client.get(f"/api/projects/{pid}/members", headers=member).status_code == 403

    client.post(f"/api/project-invites/{token}/accept", headers=member)
    assert (
        client.delete(f"/api/projects/{pid}/members/{member_id}", headers=owner).status_code == 400
    )
    removed = client.delete(
        f"/api/projects/{pid}/members/{member_id}", headers=owner, params={"confirm": True}
    )
    assert removed.status_code == 200

    client.post(f"/api/project-invites/{token}/accept", headers=member)
    transferred = client.post(
        f"/api/projects/{pid}/transfer", headers=owner, json={"user_id": member_id}
    )
    assert transferred.status_code == 200 and transferred.json()["project"]["owner_id"] == member_id

    preview = client.get(f"/api/projects/{pid}/deletion-impact", headers=member)
    assert preview.json()["member_count"] == 2
    wrong = client.delete(f"/api/projects/{pid}", headers=member, params={"confirm_name": "x"})
    assert wrong.status_code == 400
    deleted = client.delete(f"/api/projects/{pid}", headers=member, params={"confirm_name": "LC"})
    assert deleted.status_code == 200 and deleted.json()["cleanup"]["status"] == "done"
    assert client.get(f"/api/projects/{pid}", headers=owner).status_code == 403
    assert client.get("/api/projects", headers=owner).json()["total"] == 0
