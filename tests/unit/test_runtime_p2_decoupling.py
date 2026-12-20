"""RT-2.3 invariants: WorkspaceResolver Port and optional ExecutionRuntime (Lite mode)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from apps.web_api.adapters.sandbox_runtime import build_agent_sandbox_runtime
from apps.web_api.app_factory import create_app
from core.config.loader import load_settings
from core.config.models import AtlasSettings, ContainerConfig
from core.providers.workspace import (
    LocalDirectoryWorkspaceResolver,
    ManagedStorageWorkspaceResolver,
    WorkspaceResolver,
)
from core.tools.base import ToolExecutionContext, ToolServices
from core.tools.builtin.filesystem import (
    FileEditTool,
    FileReadTool,
    FileWriteTool,
    GlobTool,
    GrepTool,
    LsTool,
)
from core.tools.manifest_loader import register_builtin_tools
from core.tools.paths import PathEscapeError, local_root_scope, user_scope, workspace_root
from core.tools.registry import ToolRegistry
from fastapi.testclient import TestClient


def test_dec1_sandbox_disabled_builds_none_and_rejects_unsafe_host_fallback() -> None:
    """DEC-1: runtime='disabled' returns None; unsafe host/local_restricted remain fail-closed."""
    assert build_agent_sandbox_runtime(ContainerConfig(runtime="disabled")) is None
    with pytest.raises(RuntimeError, match="sandbox"):
        build_agent_sandbox_runtime(ContainerConfig(runtime="host"))
    with pytest.raises(RuntimeError, match="sandbox"):
        build_agent_sandbox_runtime(ContainerConfig(runtime="local_restricted"))


def test_dec1_config_loader_preserves_disabled_container_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DEC-1: YAML config accepts container.runtime='disabled' without coercing to 'sandbox'."""
    monkeypatch.delenv("ATLAS_CONTAINER_RUNTIME", raising=False)
    monkeypatch.setenv("ATLAS_LOAD_DOTENV", "0")
    cfg_path = tmp_path / "atlas.yaml"
    cfg_path.write_text("container:\n  runtime: disabled\n", encoding="utf-8")
    settings = load_settings(config_path=cfg_path)
    assert settings.container.runtime == "disabled"


@pytest.mark.asyncio
async def test_dec1_lite_mode_boots_without_sandbox_and_omits_exec_tools(tmp_path: Path) -> None:
    """DEC-1: container.runtime='disabled' boots cleanly, drops bash/python/package_list, keeps safe FS."""
    base = AtlasSettings()
    settings = replace(
        base,
        storage=replace(base.storage, root=str(tmp_path / "storage")),
        database=replace(base.database, url=f"sqlite+aiosqlite:///{tmp_path / 'lite.db'}"),
        container=replace(base.container, runtime="disabled"),
    )
    with TestClient(create_app(settings=settings)) as client:
        container = client.app.state.container
        assert container.container_runtime is None
        default_names = {tool.name for tool in container.tool_registry.list()}
        assert {"bash", "python", "package_list"}.isdisjoint(default_names)
        assert {"file_read", "file_write", "file_edit", "ls", "grep", "glob"}.issubset(
            default_names
        )

        qs = container.create_query_session()
        session_names = {tool.name for tool in qs._registry.list()}
        assert {"bash", "python", "package_list"}.isdisjoint(session_names)
        assert {"file_read", "file_write", "skill_search", "delegate"}.issubset(session_names)

        # Verify workspace file I/O runs safely without a sandbox container.
        ctx = ToolExecutionContext(
            user_id="u1",
            username="alice",
            session_id="web_0123456789ab",
            storage_root=settings.storage.root,
            workspace_scope=user_scope("u1"),
            connection_id=None,
            container_name=None,
            registry=qs._registry,
            services=container.tool_services(),
        )
        write_tool = qs._registry.get("file_write")
        read_tool = qs._registry.get("file_read")
        assert write_tool is not None and read_tool is not None
        write_outs = [
            out
            async for out in write_tool.call(
                {"path": "/workspace/hello.txt", "content": "lite-mode-ok", "remark": "test"},
                ctx,
            )
        ]
        assert not write_outs[0].is_error
        read_outs = [
            out
            async for out in read_tool.call({"path": "/workspace/hello.txt", "remark": "read"}, ctx)
        ]
        assert not read_outs[0].is_error
        assert "lite-mode-ok" in read_outs[0].details


@pytest.mark.asyncio
async def test_dec2_local_directory_workspace_resolver_supports_desktop_folder(
    tmp_path: Path,
) -> None:
    """DEC-2: LocalDirectoryWorkspaceResolver binds arbitrary host folders fail-closed."""
    local_dir = tmp_path / "desktop_repo"
    local_dir.mkdir()
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET", encoding="utf-8")

    resolver = LocalDirectoryWorkspaceResolver({"repo1": local_dir})
    assert isinstance(resolver, WorkspaceResolver)
    assert isinstance(ManagedStorageWorkspaceResolver(str(tmp_path)), WorkspaceResolver)

    scope = local_root_scope("repo1")
    with pytest.raises(PathEscapeError):
        workspace_root(str(tmp_path), scope)
    with pytest.raises(PathEscapeError):
        resolver.resolve_path(local_root_scope("unknown"), "/workspace/a.txt")
    with pytest.raises(PathEscapeError):
        resolver.resolve_path(scope, "/workspace/../outside_secret.txt")
    with pytest.raises(PathEscapeError):
        resolver.resolve_path(scope, str(outside_secret))

    services = ToolServices(workspace_resolver=resolver)
    registry = ToolRegistry()
    register_builtin_tools(registry, runtime=None, allow_exec_tools=False, services=services)
    assert registry.get("bash") is None
    assert isinstance(registry.get("file_write"), FileWriteTool)

    ctx = ToolExecutionContext(
        user_id="desktop_user",
        username="desktop",
        session_id="web_abcdef012345",
        storage_root=str(tmp_path / "unused_storage"),
        workspace_scope=scope,
        connection_id=None,
        container_name=None,
        registry=registry,
        services=services,
    )

    write_tool: FileWriteTool = registry.get("file_write")  # type: ignore[assignment]
    edit_tool: FileEditTool = registry.get("file_edit")  # type: ignore[assignment]
    read_tool: FileReadTool = registry.get("file_read")  # type: ignore[assignment]
    ls_tool: LsTool = registry.get("ls")  # type: ignore[assignment]
    grep_tool: GrepTool = registry.get("grep")  # type: ignore[assignment]
    glob_tool: GlobTool = registry.get("glob")  # type: ignore[assignment]

    w_out = [
        o
        async for o in write_tool.call(
            {"path": "/workspace/src/app.py", "content": "x = 1\n", "remark": "write"}, ctx
        )
    ][0]
    assert not w_out.is_error
    assert (local_dir / "src" / "app.py").read_text(encoding="utf-8") == "x = 1\n"

    e_out = [
        o
        async for o in edit_tool.call(
            {
                "path": "/workspace/src/app.py",
                "old_string": "x = 1",
                "new_string": "x = 42",
                "remark": "edit",
            },
            ctx,
        )
    ][0]
    assert not e_out.is_error

    r_out = [
        o async for o in read_tool.call({"path": "/workspace/src/app.py", "remark": "read"}, ctx)
    ][0]
    assert not r_out.is_error
    assert "x = 42" in r_out.details

    ls_out = [o async for o in ls_tool.call({"path": "/workspace/src"}, ctx)][0]
    assert not ls_out.is_error
    assert "app.py" in ls_out.details

    grep_out = [o async for o in grep_tool.call({"pattern": "42", "path": "/workspace"}, ctx)][0]
    assert not grep_out.is_error
    assert "/workspace/src/app.py:1:x = 42" in grep_out.details
    assert str(local_dir) not in grep_out.details

    glob_out = [o async for o in glob_tool.call({"pattern": "**/*.py", "path": "/workspace"}, ctx)][
        0
    ]
    assert not glob_out.is_error
    assert "/workspace/src/app.py" in glob_out.details
    assert str(local_dir) not in glob_out.details

    # Escape attempt returns tool error instead of leaking outside_secret.
    esc_out = [
        o
        async for o in read_tool.call(
            {"path": "/workspace/../outside_secret.txt", "remark": "escape"}, ctx
        )
    ][0]
    assert esc_out.is_error
    assert "TOP_SECRET" not in esc_out.details

    # Host-path input accepted inside local_dir must redact extra_data["path"] & workspace_paths.
    host_file = local_dir / "src" / "host_written.txt"
    hw_out = [
        o
        async for o in write_tool.call(
            {"path": str(host_file), "content": "hi\n", "remark": "host write"}, ctx
        )
    ][0]
    assert not hw_out.is_error
    assert hw_out.extra_data["path"] == "/workspace/src/host_written.txt"
    assert hw_out.extra_data["workspace_paths"] == ["/workspace/src/host_written.txt"]
    assert str(local_dir) not in str(hw_out.extra_data)


@pytest.mark.asyncio
async def test_dec2_local_resolver_metadata_root_and_ancestor_internal_dir_safety(
    tmp_path: Path,
) -> None:
    """DEC-2 security: metadata_root_for is fail-closed, and .atlas storage_root doesn't break /data."""
    from core.providers.workspace import ManagedStorageWorkspaceResolver
    from core.tools.paths import PathEscapeError, session_scope

    local_dir = tmp_path / "repo"
    local_dir.mkdir()
    meta_base = tmp_path / "meta"
    resolver = LocalDirectoryWorkspaceResolver({"repo": local_dir}, metadata_base=meta_base)

    # Traversal / multi-segment local_root ids rejected at construction.
    with pytest.raises(ValueError):
        local_root_scope("../../escape")

    # Unregistered root id must fail closed even when metadata_base is configured.
    with pytest.raises(PathEscapeError):
        resolver.metadata_root_for(local_root_scope("unregistered"))
    assert not (meta_base / "unregistered").exists()

    # NUL bytes raise PathEscapeError (not raw ValueError).
    with pytest.raises(PathEscapeError):
        resolver.normalize_path(local_root_scope("repo"), "/workspace/a\x00b")

    # Symlink .atlas inside local_root must fail closed when metadata_base is None.
    outside = tmp_path / "outside"
    outside.mkdir()
    (local_dir / ".atlas").symlink_to(outside)
    no_base_resolver = LocalDirectoryWorkspaceResolver({"repo": local_dir})
    with pytest.raises(PathEscapeError):
        no_base_resolver.metadata_root_for(local_root_scope("repo"))

    # ManagedStorageWorkspaceResolver under an ancestor named '.atlas' must still allow /data writes.
    atlas_root = tmp_path / ".atlas" / "workspace_store"
    atlas_root.mkdir(parents=True)
    managed = ManagedStorageWorkspaceResolver(str(atlas_root))
    reg = ToolRegistry()
    services = ToolServices(workspace_resolver=managed)
    register_builtin_tools(reg, runtime=None, allow_exec_tools=False, services=services)
    ctx = ToolExecutionContext(
        user_id="u1",
        username="u1",
        session_id="web_001122334455",
        storage_root=str(atlas_root),
        workspace_scope=session_scope("u1", "web_001122334455"),
        connection_id=None,
        container_name=None,
        registry=reg,
        services=services,
    )
    write_tool: FileWriteTool = reg.get("file_write")  # type: ignore[assignment]
    res = [
        o
        async for o in write_tool.call(
            {"path": "/data/notes.txt", "content": "ok", "remark": "save"}, ctx
        )
    ][0]
    assert not res.is_error, res.details
