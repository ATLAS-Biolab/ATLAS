"""Project member workspaces + read-only /shared (S1)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from core.filesystem.access import PathNotWritableError, assert_path_writable
from core.projects import ProjectRepository, ProjectRole
from core.projects.member_migration import MemberWorkspaceMigration, rewrite_project_paths
from core.storage import SqliteAdapter
from core.storage.migration import MigrationManager
from core.tools.paths import (
    PathEscapeError,
    WorkspaceScope,
    member_scope,
    normalize_workspace_path,
    project_scope,
    resolve_workspace_path,
    scope_project_id,
    user_scope,
    workspace_root,
)

_NOW = "2026-01-01T00:00:00+00:00"


@pytest.fixture
async def db() -> SqliteAdapter:
    adapter = SqliteAdapter(":memory:")
    await adapter.connect()
    await MigrationManager(adapter).upgrade()
    yield adapter
    await adapter.disconnect()


async def _add_user(db: SqliteAdapter, user_id: str) -> None:
    await db.execute(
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


def test_member_scope_id_is_project_and_user() -> None:
    assert member_scope("p1", "u1").id == "p1/u1"
    for bad in ("p1", "p1/u1/mem", "p1/", "p1/.."):
        with pytest.raises(ValueError):
            WorkspaceScope(kind="member", id=bad)


def test_scope_project_id() -> None:
    assert scope_project_id(member_scope("p1", "u1")) == "p1"
    assert scope_project_id(project_scope("p1")) == "p1"
    assert scope_project_id(user_scope("u1")) is None
    assert scope_project_id(None) is None


def test_two_members_resolve_to_disjoint_disks(tmp_path) -> None:
    alice = member_scope("p1", "alice")
    bob = member_scope("p1", "bob")
    a_file = resolve_workspace_path(str(tmp_path), alice, "/workspace/a.txt")
    b_file = resolve_workspace_path(str(tmp_path), bob, "/workspace/a.txt")
    assert a_file == (tmp_path / "projects/p1/members/alice/workspace/a.txt").resolve()
    assert a_file != b_file
    # Host path into another member's disk is not addressable.
    bob_root = workspace_root(str(tmp_path), bob)
    with pytest.raises(PathEscapeError):
        normalize_workspace_path(str(tmp_path), alice, str(bob_root / "a.txt"))
    with pytest.raises(PathEscapeError):
        resolve_workspace_path(str(tmp_path), alice, "/workspace/../../bob/workspace/a.txt")


def test_shared_is_project_wide_and_member_only(tmp_path) -> None:
    alice = member_scope("p1", "alice")
    bob = member_scope("p1", "bob")
    shared_a = resolve_workspace_path(str(tmp_path), alice, "/shared/report.md")
    shared_b = resolve_workspace_path(str(tmp_path), bob, "/shared/report.md")
    assert shared_a == shared_b == (tmp_path / "projects/p1/shared/workspace/report.md").resolve()
    host = tmp_path / "projects/p1/shared/workspace/report.md"
    assert normalize_workspace_path(str(tmp_path), alice, str(host)) == "/shared/report.md"
    with pytest.raises(PathEscapeError):
        resolve_workspace_path(str(tmp_path), user_scope("alice"), "/shared/report.md")
    with pytest.raises(PathEscapeError):
        resolve_workspace_path(str(tmp_path), alice, "/shared/../members/bob/x.txt")


def test_resolve_rejects_sibling_prefix_escape(tmp_path) -> None:
    scope = user_scope("u1")
    (tmp_path / "users" / "u1x").mkdir(parents=True)
    with pytest.raises(PathEscapeError):
        resolve_workspace_path(str(tmp_path), scope, "/workspace/../u1x/secret.txt")


def test_shared_is_read_only_for_writes() -> None:
    for path in ("/shared", "/shared/a.txt"):
        with pytest.raises(PathNotWritableError):
            assert_path_writable(path)
    assert_path_writable("/workspace/a.txt")


@pytest.mark.asyncio
async def test_member_workspace_scope_is_project_and_user(db: SqliteAdapter) -> None:
    await _add_user(db, "u1")
    await _add_user(db, "u2")
    repo = ProjectRepository(db)
    project = await repo.create_with_owner(name="Alpha", owner_id="u1")
    joined = await repo.add_member(project.id, "u2", ProjectRole.EDITOR)
    assert joined.workspace_scope() == member_scope(project.id, "u2")
    role_changed = await repo.add_member(project.id, "u2", ProjectRole.VIEWER)
    assert role_changed.role == ProjectRole.VIEWER
    assert role_changed.workspace_scope() == joined.workspace_scope()


def test_rewrite_project_paths_is_idempotent(tmp_path) -> None:
    kw = {"base": tmp_path, "project_id": "p1", "owner_id": "u1"}
    old = f"{tmp_path}/projects/p1/.atlas/team_runs/r1"
    once = rewrite_project_paths(old, **kw)
    assert once == f"{tmp_path}/projects/p1/members/u1/workspace/.atlas/team_runs/r1"
    assert rewrite_project_paths(once, **kw) == once
    other = f"{tmp_path}/projects/p10/a.txt"
    assert rewrite_project_paths(other, **kw) == other


async def _seed_legacy_project(db: SqliteAdapter, root: Path) -> tuple[str, WorkspaceScope]:
    await _add_user(db, "u1")
    await _add_user(db, "u2")
    repo = ProjectRepository(db)
    project = await repo.create_with_owner(name="Legacy", owner_id="u1")
    owner = await repo.get_member(project.id, "u1")
    assert owner is not None
    legacy = root / "projects" / project.id
    (legacy / "data").mkdir(parents=True)
    (legacy / "data" / "a.csv").write_text("x", encoding="utf-8")
    (legacy / "report.md").write_text("r", encoding="utf-8")
    (legacy / ".atlas" / "team_runs" / "teamrun_1").mkdir(parents=True)
    (root / ".atlas" / "projects" / project.id).mkdir(parents=True)
    (root / ".atlas" / "projects" / project.id / "index.db").write_text("", encoding="utf-8")
    (root / "projects" / "proj_orphan").mkdir(parents=True)
    for session_id, user_id in (("web_own", "u1"), ("web_stray", "u2")):
        await db.execute(
            "INSERT INTO chat_sessions (id, user_id, title, created_at, updated_at, project_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            {
                "id": session_id,
                "user_id": user_id,
                "title": "",
                "created_at": _NOW,
                "updated_at": _NOW,
                "project_id": project.id,
            },
        )
    base = root.resolve()
    await db.execute(
        "INSERT INTO team_runs (id, session_id, project_id, team_profile_id, goal, state, "
        "agent_states, worktree_root, created_by, metadata, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        {
            "id": "teamrun_1",
            "session_id": "web_own",
            "project_id": project.id,
            "team_profile_id": "tp",
            "goal": "g",
            "state": "failed",
            "agent_states": json.dumps(
                [{"worktree_path": f"{base}/projects/{project.id}/.atlas/team_runs/teamrun_1/w"}]
            ),
            "worktree_root": f"{base}/projects/{project.id}/.atlas/team_runs/teamrun_1",
            "created_by": "u1",
            "metadata": "{}",
            "created_at": _NOW,
            "updated_at": _NOW,
        },
    )
    hpc = root / "users" / "u1" / "sessions" / "web_own" / ".hpc"
    hpc.mkdir(parents=True)
    (hpc / "jobs.json").write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "job_id": "j1",
                        "workspace_kind": "project",
                        "workspace_id": project.id,
                        "output_dir": f"{base}/projects/{project.id}/out",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return project.id, owner.workspace_scope()


@pytest.mark.asyncio
async def test_startup_migration_moves_legacy_root_to_owner_disk(
    db: SqliteAdapter, tmp_path
) -> None:
    project_id, scope = await _seed_legacy_project(db, tmp_path)

    await MemberWorkspaceMigration(db, str(tmp_path)).run()

    disk = workspace_root(str(tmp_path), scope)
    assert (disk / "data" / "a.csv").read_text(encoding="utf-8") == "x"
    assert (disk / "report.md").is_file()
    legacy = tmp_path / "projects" / project_id
    assert sorted(p.name for p in legacy.iterdir()) == ["members"]
    assert not (tmp_path / ".atlas").exists()
    assert (tmp_path / "projects" / "proj_orphan").is_dir()

    row = await db.fetch_one(
        "SELECT worktree_root, agent_states, metadata FROM team_runs WHERE id = 'teamrun_1'"
    )
    assert row["worktree_root"] == str(disk.resolve() / ".atlas" / "team_runs" / "teamrun_1")
    assert "/members/u1/workspace/.atlas/team_runs" in row["agent_states"]
    assert json.loads(row["metadata"])["workspace_scope"] == {"kind": "member", "id": scope.id}
    job = json.loads(
        (tmp_path / "users/u1/sessions/web_own/.hpc/jobs.json").read_text(encoding="utf-8")
    )["jobs"][0]
    assert (job["workspace_kind"], job["workspace_id"]) == ("member", scope.id)
    assert job["output_dir"] == str(disk.resolve() / "out")

    snapshot = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    await MemberWorkspaceMigration(db, str(tmp_path)).run()
    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == snapshot


@pytest.mark.asyncio
async def test_startup_migration_keeps_owner_files_on_name_conflict(
    db: SqliteAdapter, tmp_path
) -> None:
    project_id, scope = await _seed_legacy_project(db, tmp_path)
    disk = workspace_root(str(tmp_path), scope)
    (disk / "report.md").write_text("new", encoding="utf-8")
    await MemberWorkspaceMigration(db, str(tmp_path)).run()
    assert (tmp_path / "projects" / project_id / "report.md").read_text(encoding="utf-8") == "r"
    assert (disk / "report.md").read_text(encoding="utf-8") == "new"
    assert (disk / "data" / "a.csv").is_file()


def _memory_line(memory_id: str, content: str, project_id: str | None = None) -> str:
    row: dict = {
        "id": memory_id,
        "kind": "artifact_index" if project_id else "fact",
        "content": content,
        "created_at": _NOW,
        "status": "active",
        "scope_kind": "user",
    }
    if project_id:
        row["source"] = {"session_id": "web_own", "project_id": project_id}
        row["artifact_path"] = "/workspace/report.md"
    return json.dumps(row)


@pytest.mark.asyncio
async def test_startup_migration_never_exposes_legacy_memory_to_member_disks(
    db: SqliteAdapter, tmp_path
) -> None:
    # 记忆已改为账号级 memory/users/<uid>.md（MEM-1），旧 JSONL 不再读取，也不搬进成员盘。
    project_id, scope = await _seed_legacy_project(db, tmp_path)
    legacy = tmp_path / "users" / "u1" / ".memory" / "memories.jsonl"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join([_memory_line("m_keep", "general"), _memory_line("m_card", "LDL", project_id)])
    legacy.write_text(text + "\n", encoding="utf-8")

    await MemberWorkspaceMigration(db, str(tmp_path)).run()

    assert legacy.read_text(encoding="utf-8") == text + "\n"
    assert not (workspace_root(str(tmp_path), scope) / ".memory").exists()


@pytest.mark.asyncio
async def test_team_collaboration_schema_columns_present(db: SqliteAdapter) -> None:
    projects = {row["name"] for row in await db.fetch_all("PRAGMA table_info(projects)")}
    assert "state" in projects
    members = {row["name"] for row in await db.fetch_all("PRAGMA table_info(project_members)")}
    assert "membership_id" not in members


async def test_sandbox_file_tools_read_shared_but_never_write_it(tmp_path: Path) -> None:
    from core.tools.base import ToolExecutionContext
    from core.tools.builtin.filesystem import (
        FileReadTool,
        FileWriteTool,
        GrepTool,
        LsTool,
        write_workspace_bytes,
    )

    class RecordingRuntime:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        async def filesystem(self, *, operation: str, parameters: dict, **_: object) -> dict:
            self.calls.append((operation, parameters))
            return {"ok": True, "result": {"content": "", "entries": [], "matches": []}}

    ctx = ToolExecutionContext(
        user_id="alice",
        username="alice",
        session_id="s1",
        storage_root=str(tmp_path),
        workspace_scope=member_scope("p1", "alice"),
        connection_id=None,
        container_name=None,
        registry=None,
    )
    runtime = RecordingRuntime()
    for tool, params in (
        (FileReadTool(runtime), {"path": "/shared/report.md"}),
        (LsTool(runtime), {"path": "/shared"}),
        (GrepTool(runtime), {"pattern": "x", "path": "/shared"}),
    ):
        [item async for item in tool.call(params, ctx)]
    assert [params["path"] for _, params in runtime.calls] == [
        "/shared/report.md",
        "/shared",
        "/shared",
    ]

    runtime.calls.clear()
    outputs = [
        item
        async for item in FileWriteTool(runtime).call(
            {"path": "/shared/report.md", "content": "nope"}, ctx
        )
    ]
    assert outputs[0].is_error and "read-only" in outputs[0].details
    assert runtime.calls == []
    with pytest.raises(PathEscapeError):
        write_workspace_bytes(ctx, "/shared/plot.png", b"png")
    assert not (tmp_path / "projects/p1/members/alice/workspace/shared").exists()
