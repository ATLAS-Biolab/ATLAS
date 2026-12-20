"""Project invite links + shared-area publishing (S2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from apps.web_api.app_factory import create_app
from core.projects import ProjectRepository, ProjectRole
from core.projects.invites import (
    InviteUnavailableError,
    ProjectInviteService,
    _sign,
    _to_base36,
)
from core.projects.models import JoinMode, JoinRequestStatus
from core.projects.repository import ProjectInviteRepository, SharedFileRepository
from core.projects.shared_files import (
    SharedFileConflictError,
    SharedFileForbiddenError,
    SharedFileLimitError,
    SharedFileNotFoundError,
    SharedFileService,
    SharedFileVersionError,
    shared_relative_path,
)
from core.storage import SqliteAdapter
from core.storage.migration import MigrationManager
from core.tools.base import ToolExecutionContext
from core.tools.builtin.shared_tools import SharedPublishTool
from core.tools.paths import PathEscapeError, shared_root, workspace_root
from fastapi.testclient import TestClient
from tests.conftest import register_and_login, tmp_storage_settings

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


@pytest.fixture
async def project_env(db, tmp_path):
    for uid in ("alice", "bob", "carol"):
        await _add_user(db, uid)
    projects = ProjectRepository(db)
    project = await projects.create_with_owner(name="Team", owner_id="alice")
    alice = await projects.get_member(project.id, "alice")
    bob = await projects.add_member(project.id, "bob", ProjectRole.EDITOR)
    shared = SharedFileService(str(tmp_path), SharedFileRepository(db), projects)
    return projects, project, alice, bob, shared, tmp_path


def _write_member_file(storage_root: Path, member, rel: str, content: str) -> Path:
    path = workspace_root(str(storage_root), member.workspace_scope()) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


# ── invites ──────────────────────────────────────────────────────────────


def _invite_service(db, projects: ProjectRepository) -> ProjectInviteService:
    return ProjectInviteService(ProjectInviteRepository(db), projects, ttl_days=lambda: 7)


async def test_direct_link_is_reusable_and_idempotent(db) -> None:
    for uid in ("alice", "bob", "carol"):
        await _add_user(db, uid)
    projects = ProjectRepository(db)
    invites = _invite_service(db, projects)
    project = await projects.create_with_owner(name="Team", owner_id="alice")

    link = await invites.issue_link(project.id)
    assert link.token.startswith(f"{project.id}.")
    settings = await invites.settings(project.id)
    assert settings.link_secret not in link.token

    first = await invites.accept(link.token, user_id="bob")
    assert first.joined and first.member is not None
    assert first.member.role == ProjectRole.EDITOR
    second = await invites.accept(link.token, user_id="carol")
    assert second.joined
    again = await invites.accept(link.token, user_id="bob")
    assert not again.joined and again.member is not None
    owner = await invites.accept(link.token, user_id="alice")
    assert owner.member is not None and owner.member.role == ProjectRole.OWNER


async def test_link_expires_by_issue_time_and_rejects_forgery(db) -> None:
    for uid in ("alice", "bob", "carol"):
        await _add_user(db, uid)
    projects = ProjectRepository(db)
    invites = _invite_service(db, projects)
    project = await projects.create_with_owner(name="Team", owner_id="alice")

    link = await invites.issue_link(project.id)
    assert link.expires_at - datetime.now(UTC) > timedelta(days=6, hours=23)
    settings = await invites.settings(project.id)
    issued = _to_base36(int((datetime.now(UTC) - timedelta(days=8)).timestamp() * 1000))
    payload = f"{project.id}.{issued}"
    old_token = f"{payload}.{_sign(settings.link_secret, payload)}"
    preview = await invites.preview(old_token, user_id="bob")
    assert preview.status == "expired"
    with pytest.raises(InviteUnavailableError) as exc:
        await invites.accept(old_token, user_id="bob")
    assert exc.value.status == "expired"

    newer = await invites.issue_link(project.id)
    assert (await invites.accept(link.token, user_id="bob")).joined
    assert (await invites.accept(newer.token, user_id="carol")).joined
    forged = link.token.rsplit(".", 1)[0] + ".AAAAAAAAAAAAAAAAAAAAAA"
    for bad in ("not-a-token", forged, f"{project.id}.zz.x"):
        with pytest.raises(InviteUnavailableError):
            await invites.preview(bad, user_id="carol")


async def test_approval_mode_creates_request_until_owner_decides(db) -> None:
    for uid in ("alice", "bob", "carol"):
        await _add_user(db, uid)
    projects = ProjectRepository(db)
    invites = _invite_service(db, projects)
    project = await projects.create_with_owner(name="Team", owner_id="alice")
    await invites.set_join_mode(project.id, JoinMode.APPROVAL)
    token = (await invites.issue_link(project.id)).token

    outcome = await invites.accept(token, user_id="bob")
    assert outcome.member is None and outcome.request is not None
    assert outcome.request.status == JoinRequestStatus.PENDING
    assert await projects.get_member(project.id, "bob") is None
    repeat = await invites.accept(token, user_id="bob")
    assert repeat.request is not None and repeat.request.id == outcome.request.id
    await invites.accept(token, user_id="carol")
    pending = await invites.pending_requests(project.id)
    assert [item.user_id for item in pending] == ["bob", "carol"]

    other = await projects.create_with_owner(name="Other", owner_id="alice")
    assert (
        await invites.decide(
            project_id=other.id, request_id=pending[0].id, approve=True, decided_by="alice"
        )
        is None
    )
    approved = await invites.decide(
        project_id=project.id, request_id=pending[0].id, approve=True, decided_by="alice"
    )
    assert approved is not None and approved[1] is not None
    assert (await projects.get_member(project.id, "bob")).role == ProjectRole.EDITOR
    assert (
        await invites.decide(
            project_id=project.id, request_id=pending[0].id, approve=False, decided_by="alice"
        )
        is None
    )
    rejected = await invites.decide(
        project_id=project.id, request_id=pending[1].id, approve=False, decided_by="alice"
    )
    assert rejected is not None and rejected[1] is None
    assert await projects.get_member(project.id, "carol") is None
    assert await invites.pending_requests(project.id) == []

    retry = await invites.accept(token, user_id="carol")
    assert retry.request is not None and retry.request.status == JoinRequestStatus.PENDING
    preview = await invites.preview(token, user_id="carol")
    assert preview.request is not None and preview.request.status == JoinRequestStatus.PENDING


# ── shared files ─────────────────────────────────────────────────────────


def test_shared_relative_path_rejects_escapes() -> None:
    assert shared_relative_path("/shared/a/b.md") == "a/b.md"
    assert shared_relative_path("a/./b.md") == "a/b.md"
    for bad in ("/workspace/a", "/shared", "../x", "/shared/../x", "/shared/.atlas/x", ""):
        with pytest.raises(PathEscapeError):
            shared_relative_path(bad)


async def test_publish_copies_and_keeps_original(project_env) -> None:
    _, project, _, bob, shared, root = project_env
    original = _write_member_file(root, bob, "out/report.md", "v1")

    entry, created = await shared.publish(bob, source="/workspace/out/report.md")
    assert created is True
    assert entry.path == "report.md"
    assert entry.owner_user_id == entry.published_by_user_id == "bob"
    assert entry.version == 1 and entry.size_bytes == 2
    published = shared_root(str(root), project.id) / "report.md"
    assert published.read_text() == "v1"
    assert original.read_text() == "v1"

    original.write_text("v1-edited")
    assert published.read_text() == "v1"
    assert not list(published.parent.glob(".*.tmp"))


async def test_first_publish_to_taken_path_conflicts(project_env) -> None:
    _, _, alice, bob, shared, root = project_env
    _write_member_file(root, bob, "a.md", "bob")
    _write_member_file(root, alice, "a.md", "alice")
    await shared.publish(bob, source="/workspace/a.md", target="/shared/docs/a.md")
    with pytest.raises(SharedFileConflictError):
        await shared.publish(alice, source="/workspace/a.md", target="/shared/docs/a.md")
    with pytest.raises(SharedFileConflictError):
        await shared.publish(bob, source="/workspace/a.md", target="/shared/docs/a.md")


async def test_only_current_owner_updates_or_deletes(project_env) -> None:
    repo, project, alice, bob, shared, root = project_env
    carol = await repo.add_member(project.id, "carol", "editor")
    _write_member_file(root, bob, "a.md", "v1")
    _write_member_file(root, alice, "a.md", "alice")
    await shared.publish(bob, source="/workspace/a.md")

    # 覆盖更新仍仅限当前文件所有者（项目所有者也不例外）；其他编辑者不可删除。
    with pytest.raises(SharedFileForbiddenError):
        await shared.publish(alice, source="/workspace/a.md", overwrite=True)
    with pytest.raises(SharedFileForbiddenError):
        await shared.delete(carol, "/shared/a.md")

    _write_member_file(root, bob, "a.md", "v2")
    with pytest.raises(SharedFileVersionError):
        await shared.publish(bob, source="/workspace/a.md", overwrite=True, expected_version=5)
    entry, created = await shared.publish(
        bob, source="/workspace/a.md", overwrite=True, expected_version=1
    )
    assert created is False and entry.version == 2
    assert (shared_root(str(root), project.id) / "a.md").read_text() == "v2"

    deleted = await shared.delete(bob, "/shared/a.md")
    assert deleted is not None
    assert not (shared_root(str(root), project.id) / "a.md").exists()
    assert await shared.list(project.id) == []
    with pytest.raises(SharedFileNotFoundError):
        await shared.delete(bob, "/shared/a.md")


async def test_unregistered_shared_file_belongs_to_project_owner(project_env) -> None:
    _, project, alice, bob, shared, root = project_env
    legacy = shared_root(str(root), project.id) / "legacy" / "old.txt"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("old")
    with pytest.raises(SharedFileForbiddenError):
        await shared.delete(bob, "/shared/legacy/old.txt")
    await shared.delete(alice, "/shared/legacy/old.txt")
    assert not legacy.exists()
    assert not legacy.parent.exists()


async def test_publish_rejects_non_workspace_and_internal_sources(project_env) -> None:
    _, project, _, bob, shared, root = project_env
    _write_member_file(root, bob, ".memory/notes.md", "private")
    (shared_root(str(root), project.id) / "x.md").write_text("x")
    for source in ("/workspace/.memory/notes.md", "/shared/x.md", "/public/x.md"):
        with pytest.raises(PathEscapeError):
            await shared.publish(bob, source=source)
    with pytest.raises(SharedFileNotFoundError):
        await shared.publish(bob, source="/workspace/missing.md")
    _write_member_file(root, bob, "ok.md", "ok")
    with pytest.raises(PathEscapeError):
        await shared.publish(bob, source="/workspace/ok.md", target="/shared/../escape.md")


async def test_publish_folder_is_all_or_nothing(project_env) -> None:
    _, project, alice, bob, shared, root = project_env
    for rel, content in {
        "kit/SKILL.md": "s1",
        "kit/scripts/run.py": "r1",
        "kit/.atlas/state.json": "internal",
    }.items():
        _write_member_file(root, bob, rel, content)
    outside = root / "outside.txt"
    outside.write_text("secret")
    kit = workspace_root(str(root), bob.workspace_scope()) / "kit"
    (kit / "link.txt").symlink_to(outside)
    _write_member_file(root, alice, "run.py", "alice")
    await shared.publish(
        alice, source="/workspace/run.py", target="/shared/skills/kit/scripts/run.py"
    )

    # 任一文件冲突或属于他人 → 整体不发布，连不冲突的 SKILL.md 也不落盘。
    with pytest.raises(SharedFileConflictError):
        await shared.publish_folder(bob, source="/workspace/kit", target="/shared/skills/kit")
    with pytest.raises(SharedFileForbiddenError):
        await shared.publish_folder(
            bob, source="/workspace/kit", target="/shared/skills/kit", overwrite=True
        )
    area = shared_root(str(root), project.id)
    assert not (area / "skills" / "kit" / "SKILL.md").exists()
    assert [e.path for e in await shared.list(project.id)] == ["skills/kit/scripts/run.py"]

    results = await shared.publish_folder(
        bob, source="/workspace/kit", target="/shared/skills/bob-kit"
    )
    assert sorted(entry.path for entry, _ in results) == [
        "skills/bob-kit/SKILL.md",
        "skills/bob-kit/scripts/run.py",
    ]
    assert all(created and entry.owner_user_id == "bob" for entry, created in results)
    assert not (area / "skills" / "bob-kit" / "link.txt").exists()

    with pytest.raises(SharedFileConflictError):
        await shared.publish_folder(bob, source="/workspace/kit", target="/shared/skills/bob-kit")
    _write_member_file(root, bob, "kit/SKILL.md", "s2")
    again = await shared.publish_folder(
        bob, source="/workspace/kit", target="/shared/skills/bob-kit", overwrite=True
    )
    assert {entry.version for entry, _ in again} == {2}
    assert not any(created for _, created in again)
    assert (area / "skills" / "bob-kit" / "SKILL.md").read_text() == "s2"


async def test_markdown_publish_copies_images_without_touching_the_original(project_env) -> None:
    _, project, _, bob, shared, root = project_env
    original = "![ok](figures/a.png)\n![web](https://cdn.example/a.png)\n![gone](missing.png)\n"
    _write_member_file(root, bob, "reports/q3.md", original)
    _write_member_file(root, bob, "reports/figures/a.png", "PNG")

    preview = await shared.preview_publish(
        bob, source="/workspace/reports/q3.md", target="/shared/reports/q3.md"
    )
    assert preview.markdown is True
    assert preview.assets[0].target == "/shared/reports/figures/a.png"
    assert [item.reason for item in preview.warnings] == ["remote", "not_found"]

    result = await shared.publish_document(
        bob,
        source="/workspace/reports/q3.md",
        target="/shared/reports/q3.md",
        include_assets=True,
    )
    area = shared_root(str(root), project.id)
    assert (area / "reports" / "q3.md").read_text() == original
    assert (area / "reports" / "figures" / "a.png").read_text() == "PNG"
    assert result.planned[0].source == "/workspace/reports/figures/a.png"
    workspace = workspace_root(str(root), bob.workspace_scope())
    assert (workspace / "reports" / "q3.md").read_text() == original


async def test_markdown_publish_rewrites_only_the_shared_copy(project_env) -> None:
    _, project, _, bob, shared, root = project_env
    original = "![p](/workspace/out/plot.png)\n"
    _write_member_file(root, bob, "reports/q3.md", original)
    _write_member_file(root, bob, "out/plot.png", "PLOT")

    await shared.publish_document(
        bob,
        source="/workspace/reports/q3.md",
        target="/shared/reports/q3.md",
        include_assets=True,
    )
    area = shared_root(str(root), project.id)
    assert (area / "reports" / "q3.md").read_text() == "![p](../out/plot.png)\n"
    assert (area / "out" / "plot.png").read_text() == "PLOT"
    workspace = workspace_root(str(root), bob.workspace_scope())
    assert (workspace / "reports" / "q3.md").read_text() == original

    flat = "![p](/workspace/other/plot.png)\n"
    _write_member_file(root, bob, "reports/flat.md", flat)
    _write_member_file(root, bob, "other/plot.png", "PARK")
    await shared.publish_document(
        bob, source="/workspace/reports/flat.md", target="/shared/flat.md", include_assets=True
    )
    assert (area / "flat.md").read_text() == "![p](_assets/plot.png)\n"
    assert (area / "_assets" / "plot.png").read_text() == "PARK"
    assert (workspace / "reports" / "flat.md").read_text() == flat


async def test_markdown_publish_is_all_or_nothing_when_an_image_is_taken(project_env) -> None:
    _, project, alice, bob, shared, root = project_env
    _write_member_file(root, alice, "a.png", "alice")
    await shared.publish(alice, source="/workspace/a.png", target="/shared/figures/a.png")
    _write_member_file(root, bob, "note.md", "![a](figures/a.png)\n")
    _write_member_file(root, bob, "figures/a.png", "bob")

    with pytest.raises(SharedFileConflictError):
        await shared.publish_document(
            bob, source="/workspace/note.md", target="/shared/note.md", include_assets=True
        )
    area = shared_root(str(root), project.id)
    assert not (area / "note.md").exists()
    assert (area / "figures" / "a.png").read_text() == "alice"
    assert [entry.path for entry in await shared.list(project.id)] == ["figures/a.png"]


async def test_markdown_publish_leaves_removed_images_in_place(project_env) -> None:
    _, project, _, bob, shared, root = project_env
    _write_member_file(root, bob, "note.md", "![a](a.png)\n")
    _write_member_file(root, bob, "a.png", "PNG")
    await shared.publish_document(
        bob, source="/workspace/note.md", target="/shared/note.md", include_assets=True
    )
    _write_member_file(root, bob, "note.md", "no image\n")
    await shared.publish_document(
        bob,
        source="/workspace/note.md",
        target="/shared/note.md",
        overwrite=True,
        include_assets=True,
    )
    area = shared_root(str(root), project.id)
    assert (area / "note.md").read_text() == "no image\n"
    assert (area / "a.png").read_text() == "PNG"


async def test_markdown_symlink_image_is_left_as_a_warning(project_env) -> None:
    _, project, _, bob, shared, root = project_env
    workspace = workspace_root(str(root), bob.workspace_scope())
    _write_member_file(root, bob, "real.png", "PNG")
    _write_member_file(root, bob, "note.md", "![a](link.png)\n")
    (workspace / "link.png").symlink_to(workspace / "real.png")

    result = await shared.publish_document(
        bob, source="/workspace/note.md", target="/shared/note.md", include_assets=True
    )
    assert [item.reason for item in result.warnings] == ["symlink"]
    assert result.planned == []
    area = shared_root(str(root), project.id)
    assert (area / "note.md").read_text() == "![a](link.png)\n"
    assert not (area / "link.png").exists()
    assert not (area / "real.png").exists()


async def test_markdown_image_limit_publishes_nothing(project_env) -> None:
    projects, project, _, bob, _, root = project_env
    limited = SharedFileService(
        str(root),
        SharedFileRepository(projects._db),  # noqa: SLF001
        projects,
        asset_max_files=lambda: 0,
    )
    _write_member_file(root, bob, "note.md", "![a](a.png)\n")
    _write_member_file(root, bob, "a.png", "PNG")
    with pytest.raises(SharedFileLimitError):
        await limited.publish_document(bob, source="/workspace/note.md", include_assets=True)
    assert not (shared_root(str(root), project.id) / "note.md").exists()


async def test_folder_publish_closes_markdown_images(project_env) -> None:
    _, project, _, bob, shared, root = project_env
    _write_member_file(root, bob, "reports/q3.md", "![p](/workspace/out/plot.png)\n")
    _write_member_file(root, bob, "reports/readme.txt", "hi")
    _write_member_file(root, bob, "out/plot.png", "PLOT")

    result = await shared.publish_folder(
        bob, source="/workspace/reports", target="/shared/reports", include_assets=True
    )
    paths = sorted(entry.path for entry, _ in result)
    assert paths == ["out/plot.png", "reports/q3.md", "reports/readme.txt"]
    area = shared_root(str(root), project.id)
    assert (area / "reports" / "q3.md").read_text() == "![p](../out/plot.png)\n"
    assert (area / "out" / "plot.png").read_text() == "PLOT"
    workspace = workspace_root(str(root), bob.workspace_scope())
    assert (workspace / "reports" / "q3.md").read_text().startswith("![p](/workspace/")


async def test_publish_folder_rejects_bad_sources(project_env) -> None:
    _, _, _, bob, shared, root = project_env
    _write_member_file(root, bob, "a.md", "a")
    _write_member_file(root, bob, "hidden/.atlas/x", "x")
    _write_member_file(root, bob, ".memory/notes.md", "private")
    with pytest.raises(SharedFileNotFoundError):
        await shared.publish_folder(bob, source="/workspace/a.md")
    with pytest.raises(SharedFileNotFoundError):
        await shared.publish_folder(bob, source="/workspace/hidden")
    for source in ("/workspace", "/workspace/.memory"):
        with pytest.raises(PathEscapeError):
            await shared.publish_folder(bob, source=source)


async def test_transfer_owner_keeps_publisher(project_env) -> None:
    projects, project, _, bob, shared, root = project_env
    _write_member_file(root, bob, "a.md", "v1")
    await shared.publish(bob, source="/workspace/a.md")
    repo = SharedFileRepository(projects._db)  # noqa: SLF001
    assert await repo.transfer_owner(project.id, "bob", "alice") == 1
    entry = await repo.get(project.id, "a.md")
    assert entry is not None
    assert entry.owner_user_id == "alice"
    assert entry.published_by_user_id == "bob"


async def test_shared_publish_tool_uses_live_membership(project_env) -> None:
    projects, project, _, bob, shared, root = project_env
    _write_member_file(root, bob, "fig.png", "png")

    async def current_member():
        return await projects.get_member(project.id, "bob")

    ctx = ToolExecutionContext(
        user_id="bob",
        username="bob",
        session_id="s1",
        storage_root=str(root),
        workspace_scope=bob.workspace_scope(),
        connection_id=None,
        container_name=None,
        registry=None,
        ports={"shared_files": shared, "project_member": current_member},
    )
    tool = SharedPublishTool()
    outputs = [out async for out in tool.call({"source": "/workspace/fig.png"}, ctx)]
    assert not outputs[-1].is_error
    assert outputs[-1].artifacts == ["/shared/fig.png"]

    await projects.remove_member(project.id, "bob")
    outputs = [out async for out in tool.call({"source": "/workspace/fig.png"}, ctx)]
    assert outputs[-1].is_error

    no_project = ToolExecutionContext(
        user_id="bob",
        username="bob",
        session_id="s1",
        storage_root=str(root),
        workspace_scope=bob.workspace_scope(),
        connection_id=None,
        container_name=None,
        registry=None,
    )
    outputs = [out async for out in tool.call({"source": "/workspace/fig.png"}, no_project)]
    assert outputs[-1].is_error


async def test_shared_publish_tool_publishes_folders(project_env) -> None:
    projects, project, _, bob, shared, root = project_env
    _write_member_file(root, bob, "skills/kit/SKILL.md", "s")
    _write_member_file(root, bob, "skills/kit/run.py", "r")

    async def current_member():
        return await projects.get_member(project.id, "bob")

    ctx = ToolExecutionContext(
        user_id="bob",
        username="bob",
        session_id="s1",
        storage_root=str(root),
        workspace_scope=bob.workspace_scope(),
        connection_id=None,
        container_name=None,
        registry=None,
        ports={"shared_files": shared, "project_member": current_member},
    )
    params = {"source": "/workspace/skills/kit", "target": "/shared/skills/kit"}
    outputs = [out async for out in SharedPublishTool().call(params, ctx)]
    assert not outputs[-1].is_error
    assert sorted(outputs[-1].artifacts) == [
        "/shared/skills/kit/SKILL.md",
        "/shared/skills/kit/run.py",
    ]
    outputs = [out async for out in SharedPublishTool().call(params, ctx)]
    assert outputs[-1].is_error


async def test_shared_publish_tool_closes_markdown_images(project_env) -> None:
    projects, project, _, bob, shared, root = project_env
    _write_member_file(root, bob, "reports/q3.md", "![p](/workspace/out/plot.png)\n")
    _write_member_file(root, bob, "out/plot.png", "PLOT")

    async def current_member():
        return await projects.get_member(project.id, "bob")

    ctx = ToolExecutionContext(
        user_id="bob",
        username="bob",
        session_id="s1",
        storage_root=str(root),
        workspace_scope=bob.workspace_scope(),
        connection_id=None,
        container_name=None,
        registry=None,
        ports={"shared_files": shared, "project_member": current_member},
    )
    params = {"source": "/workspace/reports/q3.md", "target": "/shared/reports/q3.md"}
    outputs = [out async for out in SharedPublishTool().call(params, ctx)]
    assert not outputs[-1].is_error
    assert outputs[-1].artifacts == ["/shared/reports/q3.md", "/shared/out/plot.png"]
    area = shared_root(str(root), project.id)
    assert (area / "reports" / "q3.md").read_text() == "![p](../out/plot.png)\n"
    assert (
        (workspace_root(str(root), bob.workspace_scope()) / "reports" / "q3.md")
        .read_text()
        .startswith("![p](/workspace/")
    )

    bare = [
        out
        async for out in SharedPublishTool().call(
            {**params, "include_assets": False, "overwrite": True}, ctx
        )
    ]
    assert bare[-1].artifacts == ["/shared/reports/q3.md"]
    assert (area / "reports" / "q3.md").read_text().startswith("![p](/workspace/")


# ── REST ─────────────────────────────────────────────────────────────────


@pytest.fixture
def client(tmp_path):
    app = create_app(
        tmp_storage_settings(tmp_path), dsn=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    )
    with TestClient(app) as test_client:
        yield test_client


def test_invite_join_and_shared_publish_over_rest(client: TestClient) -> None:
    owner = register_and_login(client, "inv-own")
    joiner = register_and_login(client, "inv-join")
    stranger = register_and_login(client, "inv-str")
    project = client.post("/api/projects", headers=owner, json={"name": "Team"}).json()["project"]
    pid = project["id"]

    created = client.post(f"/api/projects/{pid}/invites", headers=owner, json={})
    assert created.status_code == 200
    token = created.json()["token"]
    assert created.json()["path"] == f"/invite/{token}"
    assert created.json()["join_mode"] == "direct"
    assert created.json()["ttl_days"] == 7

    preview = client.get(f"/api/project-invites/{token}", headers=joiner)
    assert preview.status_code == 200
    assert preview.json()["project"] == {"id": pid, "name": "Team"}
    assert preview.json()["status"] == "active"
    assert preview.json()["already_member"] is False
    assert preview.json()["join_mode"] == "direct"
    assert preview.json()["request_status"] is None
    assert client.get(f"/api/project-invites/{token}").status_code == 401

    accepted = client.post(f"/api/project-invites/{token}/accept", headers=joiner)
    assert accepted.status_code == 200
    assert accepted.json()["joined"] is True
    assert accepted.json()["role"] == "editor"

    members = client.get(f"/api/projects/{pid}/members", headers=joiner).json()
    assert {m["role"] for m in members["items"]} == {"owner", "editor"}
    assert members["my_role"] == "editor"
    assert client.get(f"/api/projects/{pid}/members", headers=stranger).status_code == 403

    # 普通成员不能管理项目。
    assert client.post(f"/api/projects/{pid}/invites", headers=joiner, json={}).status_code == 403
    assert client.get(f"/api/projects/{pid}/invite-settings", headers=joiner).status_code == 403
    assert client.get(f"/api/projects/{pid}/join-requests", headers=joiner).status_code == 403
    assert (
        client.delete(
            f"/api/projects/{pid}", headers=joiner, params={"confirm_name": "Team"}
        ).status_code
        == 403
    )
    assert client.put(f"/api/projects/{pid}", headers=joiner, json={"name": "X"}).status_code == 403

    write = client.post(
        "/api/filesystem/write",
        headers=joiner,
        json={"project_id": pid, "path": "/workspace/result.csv", "content": "a,b"},
    )
    assert write.status_code == 200
    published = client.post(
        f"/api/projects/{pid}/shared/publish",
        headers=joiner,
        json={"source": "/workspace/result.csv", "target": "/shared/data/result.csv"},
    )
    assert published.status_code == 200
    assert published.json()["file"]["path"] == "/shared/data/result.csv"
    assert published.json()["file"]["owner"]["username"] == "inv-join"
    again = client.post(
        f"/api/projects/{pid}/shared/publish",
        headers=joiner,
        json={"source": "/workspace/result.csv", "target": "/shared/data/result.csv"},
    )
    assert again.status_code == 409

    owner_read = client.get(
        "/api/filesystem/raw",
        headers=owner,
        params={"project_id": pid, "path": "/shared/data/result.csv"},
    )
    assert owner_read.status_code == 200
    assert owner_read.text == "a,b"
    listed = client.get(f"/api/projects/{pid}/shared/files", headers=owner).json()
    assert [item["path"] for item in listed["items"]] == ["/shared/data/result.csv"]

    # 项目所有者可以删除任意共享文件，但覆盖仍被 403 拒绝。
    client.post(
        "/api/filesystem/write",
        headers=owner,
        json={"project_id": pid, "path": "/workspace/owner.csv", "content": "x"},
    )
    owner_overwrite = client.post(
        f"/api/projects/{pid}/shared/publish",
        headers=owner,
        json={
            "source": "/workspace/owner.csv",
            "target": "/shared/data/result.csv",
            "overwrite": True,
        },
    )
    assert owner_overwrite.status_code == 403
    owner_delete = client.delete(
        f"/api/projects/{pid}/shared/files",
        headers=owner,
        params={"path": "/shared/data/result.csv"},
    )
    assert owner_delete.status_code == 200
    republish = client.post(
        f"/api/projects/{pid}/shared/publish",
        headers=joiner,
        json={"source": "/workspace/result.csv", "target": "/shared/data/result.csv"},
    )
    assert republish.status_code == 200
    own_delete = client.delete(
        f"/api/projects/{pid}/shared/files",
        headers=joiner,
        params={"path": "/shared/data/result.csv"},
    )
    assert own_delete.status_code == 200

    fresh = client.post(f"/api/projects/{pid}/invites", headers=owner).json()["token"]
    assert fresh != token
    late = client.post(f"/api/project-invites/{token}/accept", headers=stranger)
    assert late.status_code == 200 and late.json()["joined"] is True


def test_approval_mode_join_request_over_rest(client: TestClient) -> None:
    owner = register_and_login(client, "apr-own")
    applicant = register_and_login(client, "apr-app")
    pid = client.post("/api/projects", headers=owner, json={"name": "Apr"}).json()["project"]["id"]
    updated = client.put(
        f"/api/projects/{pid}/invite-settings", headers=owner, json={"join_mode": "approval"}
    )
    assert updated.json() == {"join_mode": "approval", "ttl_days": 7}
    bad = client.put(
        f"/api/projects/{pid}/invite-settings", headers=owner, json={"join_mode": "open"}
    )
    assert bad.status_code == 422
    token = client.post(f"/api/projects/{pid}/invites", headers=owner).json()["token"]

    applied = client.post(f"/api/project-invites/{token}/accept", headers=applicant)
    assert applied.status_code == 200
    assert applied.json()["joined"] is False
    assert applied.json()["request_status"] == "pending"
    assert client.get(f"/api/projects/{pid}/members", headers=applicant).status_code == 403
    preview = client.get(f"/api/project-invites/{token}", headers=applicant).json()
    assert (preview["join_mode"], preview["request_status"]) == ("approval", "pending")

    pending = client.get(f"/api/projects/{pid}/join-requests", headers=owner).json()["items"]
    assert [item["user"]["username"] for item in pending] == ["apr-app"]
    base = f"/api/projects/{pid}/join-requests/{pending[0]['id']}"
    assert client.post(f"{base}/approve", headers=applicant).status_code == 403
    assert client.post(f"{base}/maybe", headers=owner).status_code == 404
    approved = client.post(f"{base}/approve", headers=owner)
    assert approved.status_code == 200
    assert approved.json()["member"] is True
    assert client.post(f"{base}/reject", headers=owner).status_code == 404
    members = client.get(f"/api/projects/{pid}/members", headers=applicant).json()
    assert members["my_role"] == "editor"
    assert client.get(f"/api/projects/{pid}/join-requests", headers=owner).json()["items"] == []


def _join_notices(client: TestClient, headers: dict) -> list[dict]:
    items = client.get("/api/notifications/history", headers=headers).json()["items"]
    return [item for item in items if item["event_type"] == "project.join_requested"]


def test_owner_decides_join_requests_from_the_notification(client: TestClient) -> None:
    owner = register_and_login(client, "ntf-own")
    first = register_and_login(client, "ntf-a")
    second = register_and_login(client, "ntf-b")
    pid = client.post("/api/projects", headers=owner, json={"name": "Ntf"}).json()["project"]["id"]
    client.put(
        f"/api/projects/{pid}/invite-settings", headers=owner, json={"join_mode": "approval"}
    )
    token = client.post(f"/api/projects/{pid}/invites", headers=owner).json()["token"]
    for headers in (first, second):
        client.post(f"/api/project-invites/{token}/accept", headers=headers)

    notices = _join_notices(client, owner)
    assert [(n["state"], [a["id"] for a in n["actions"]]) for n in notices] == [
        (None, ["approve", "reject"]),
        (None, ["approve", "reject"]),
    ]
    newest, oldest = notices
    # 通知只发给所有者：申请人拿不到，也不能代为处理。
    assert (
        client.post(f"/api/notifications/{newest['id']}/actions/approve", headers=first).status_code
        == 404
    )

    approved = client.post(f"/api/notifications/{oldest['id']}/actions/approve", headers=owner)
    assert approved.status_code == 200, approved.text
    assert approved.json() == {"id": oldest["id"], "actions": [], "state": "approved", "read": True}
    assert client.get(f"/api/projects/{pid}/members", headers=first).json()["my_role"] == "editor"
    again = client.post(f"/api/notifications/{oldest['id']}/actions/reject", headers=owner)
    assert again.status_code == 409
    assert again.json()["detail"] == {
        "code": "action_unavailable",
        "state": "approved",
        "read": True,
    }

    # 在成员弹窗里处理后，通知随之显示结果，不再给按钮。
    pending = client.get(f"/api/projects/{pid}/join-requests", headers=owner).json()["items"]
    client.post(f"/api/projects/{pid}/join-requests/{pending[0]['id']}/reject", headers=owner)
    assert [(n["state"], n["actions"]) for n in _join_notices(client, owner)] == [
        ("rejected", []),
        ("approved", []),
    ]


def test_project_tasks_are_private_to_their_creator(client: TestClient) -> None:
    owner = register_and_login(client, "task-own")
    member = register_and_login(client, "task-mem")
    member_id = client.get("/api/auth/me", headers=member).json()["user"]["id"]
    pid = client.post("/api/projects", headers=owner, json={"name": "T"}).json()["project"]["id"]
    client.portal.call(client.app.state.container.projects.add_member, pid, member_id, "editor")
    task = client.post(
        f"/api/projects/{pid}/tasks", headers=owner, json={"title": "secret"}
    ).json()["task"]
    listed = client.get(f"/api/projects/{pid}/tasks", headers=member).json()["items"]
    assert task["id"] not in {item["id"] for item in listed}
    dispatch = client.post(
        f"/api/projects/{pid}/tasks/{task['id']}/dispatch", headers=member, json={}
    )
    assert dispatch.status_code == 404


def test_project_list_previews_members_owner_first_and_filters_scope(client: TestClient) -> None:
    owner = register_and_login(client, "lst-own")
    members = [register_and_login(client, f"lst-m{i}") for i in range(5)]
    pid = client.post("/api/projects", headers=owner, json={"name": "Shared"}).json()["project"][
        "id"
    ]
    token = client.post(f"/api/projects/{pid}/invites", headers=owner).json()["token"]
    for headers in members:
        assert client.post(f"/api/project-invites/{token}/accept", headers=headers).json()["joined"]
    mine = client.post("/api/projects", headers=members[0], json={"name": "Mine"}).json()

    listed = client.get("/api/projects", headers=members[0]).json()
    shared = next(item for item in listed["items"] if item["id"] == pid)
    assert shared["member_count"] == 6
    assert [m["username"] for m in shared["members_preview"]] == [
        "lst-own",
        "lst-m0",
        "lst-m1",
        "lst-m2",
        "lst-m3",
    ]

    joined = client.get("/api/projects", headers=members[0], params={"scope": "joined"}).json()
    assert [item["id"] for item in joined["items"]] == [pid]
    assert joined["total"] == 1
    owned = client.get("/api/projects", headers=members[0], params={"scope": "owned"}).json()
    assert [item["id"] for item in owned["items"]] == [mine["project"]["id"]]
    bad = client.get("/api/projects", headers=members[0], params={"scope": "other"})
    assert bad.status_code == 422
