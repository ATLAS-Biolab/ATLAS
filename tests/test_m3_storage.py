"""M3 storage layer tests — STOR-1/2."""

from __future__ import annotations

import ast
import importlib
import inspect
from pathlib import Path

import pytest
from core.projects import ProjectAccessPolicy, ProjectRepository, ProjectRole
from core.storage import BaseRepository, SqliteAdapter
from core.storage.migration import MigrationManager
from core.tools.paths import (
    PathEscapeError,
    normalize_workspace_path,
    project_scope,
    resolve_workspace_path,
    session_scope,
    user_scope,
    workspace_root,
)


@pytest.fixture
async def db() -> SqliteAdapter:
    adapter = SqliteAdapter(":memory:")
    await adapter.connect()
    yield adapter
    await adapter.disconnect()


@pytest.mark.asyncio
async def test_stor1_migration_roundtrip(db: SqliteAdapter) -> None:
    manager = MigrationManager(db)
    assert await manager.current_version() == 0
    await manager.upgrade()
    latest = max(m.version for m in manager.discover())
    assert await manager.current_version() == latest
    rows = await db.fetch_all("SELECT name FROM sqlite_master WHERE type='table'")
    table_names = {row["name"] for row in rows}
    assert {
        "users",
        "auth_sessions",
        "chat_sessions",
        "messages",
        "projects",
        "project_members",
        "project_tasks",
        "resource_bindings",
        "resource_secrets",
        "schema_migrations",
        "llm_catalog_overrides",
        "team_runs",
        "team_run_bindings",
        "traffic_usage",
        "agent_configs",
        "plugin_packages",
        "user_plugin_pack_opt_ins",
        "agent_runs",
        "personal_llm_bindings",
        "personal_llm_jobs",
        "announcements",
        "announcement_reads",
        "inbox_items",
        "email_deliveries",
    } <= table_names
    assert await db.fetch_all("SELECT user_id FROM personal_llm_bindings") == []
    assert await db.fetch_all("SELECT job_id FROM personal_llm_jobs") == []
    assert await db.fetch_all("SELECT credential_source FROM traffic_usage") == []
    cols = {row["name"] for row in await db.fetch_all("PRAGMA table_info(team_runs)")}
    assert "coordinator_state" in cols
    await manager.downgrade(to=0)
    assert await manager.current_version() == 0


@pytest.mark.asyncio
async def test_stor1_upgrade_idempotent(db: SqliteAdapter) -> None:
    manager = MigrationManager(db)
    await manager.upgrade()
    await manager.upgrade()
    latest = max(m.version for m in manager.discover())
    assert await manager.current_version() == latest


def test_stor1_migration_versions_unique() -> None:
    versions = [item.version for item in MigrationManager(SqliteAdapter(":memory:")).discover()]
    assert versions == sorted(set(versions))


def _discover_repository_classes() -> list[type]:
    repos: list[type] = []
    for package_name in (
        "core.auth.repository",
        "core.session.repository",
        "core.projects.repository",
        "core.projects.tasks",
    ):
        try:
            module = importlib.import_module(package_name)
        except ModuleNotFoundError:
            continue
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, BaseRepository) and obj is not BaseRepository:
                repos.append(obj)
    return repos


def test_stor2_repositories_extend_base_repository() -> None:
    repos = _discover_repository_classes()
    assert repos, "expected at least one repository after auth/session land"
    for repo_cls in repos:
        assert issubclass(repo_cls, BaseRepository)


def test_stor2_repositories_no_inline_ddl() -> None:
    repo_dir = Path(__file__).resolve().parents[1] / "core"
    offenders: list[str] = []
    for path in repo_dir.rglob("repository.py"):
        if "storage" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                upper = node.value.upper()
                if "CREATE TABLE" in upper:
                    offenders.append(f"{path}:{node.lineno}")
    assert offenders == []


def test_stor3_workspace_scope_isolates_paths(tmp_path) -> None:
    user_file = resolve_workspace_path(str(tmp_path), user_scope("u1"), "/workspace/a.txt")
    project_file = resolve_workspace_path(str(tmp_path), project_scope("p1"), "/workspace/a.txt")
    public_file = resolve_workspace_path(str(tmp_path), user_scope("u1"), "/public/readme.txt")
    assert user_file == tmp_path / "users" / "u1" / "a.txt"
    assert project_file == tmp_path / "projects" / "p1" / "a.txt"
    assert public_file == tmp_path / "public" / "readme.txt"
    with pytest.raises(PathEscapeError):
        resolve_workspace_path(str(tmp_path), user_scope("u1"), "/workspace/../u2/secret.txt")
    with pytest.raises(PathEscapeError):
        resolve_workspace_path(str(tmp_path), user_scope("u1"), "/Users/alice/secret.txt")


def test_normalize_absolute_path_under_session_scope(tmp_path) -> None:
    scope = session_scope("u1", "web_sess1")
    worktree = workspace_root(str(tmp_path), scope) / ".atlas/team_runs/r1/worktrees/agent"
    worktree.mkdir(parents=True)
    normalized = normalize_workspace_path(str(tmp_path), scope, str(worktree))
    assert normalized == "/workspace/.atlas/team_runs/r1/worktrees/agent"
    assert resolve_workspace_path(str(tmp_path), scope, str(worktree)) == worktree.resolve()


@pytest.mark.asyncio
async def test_acl1_project_membership_policy(db: SqliteAdapter) -> None:
    await MigrationManager(db).upgrade()
    await db.execute(
        """
        INSERT INTO users (id, username, password_hash, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        {
            "id": "u1",
            "username": "alice",
            "password_hash": "hash",
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
        },
    )
    repo = ProjectRepository(db)
    project = await repo.create_with_owner(name="Alpha", slug="alpha", owner_id="u1")
    owner = await repo.get_member(project.id, "u1")
    assert ProjectAccessPolicy.can_read(owner)
    assert ProjectAccessPolicy.can_write(owner)
    await db.execute(
        """
        INSERT INTO users (id, username, password_hash, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        {
            "id": "u2",
            "username": "bob",
            "password_hash": "hash",
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
        },
    )
    viewer = await repo.add_member(project.id, "u2", ProjectRole.VIEWER)
    assert ProjectAccessPolicy.can_read(viewer)
    assert not ProjectAccessPolicy.can_write(viewer)
    assert not ProjectAccessPolicy.can_read(await repo.get_member(project.id, "missing"))


def test_filesystem_service_ignores_host_ancestor_dot_tmp(tmp_path: Path) -> None:
    """Host ancestors named like internal dirs (e.g. ``.tmp``) must not block workspace paths."""
    from core.filesystem.service import FilesystemService, InternalPathError

    storage = tmp_path / ".tmp" / "checkout" / "workspace-root"
    fs = FilesystemService(storage_root=str(storage))
    scope = user_scope("u1")
    fs.write_file(scope, "/workspace/notes.md", "hello")
    resolved = fs.safe_resolve(scope, "/workspace/notes.md")
    assert resolved.read_text(encoding="utf-8") == "hello"

    with pytest.raises(ValueError, match="internal"):
        fs.write_file(scope, "/workspace/.tmp/hidden.txt", "no")
    with pytest.raises(InternalPathError):
        fs.safe_resolve(scope, "/workspace/.atlas/secret")
