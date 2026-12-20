"""Security invariants for the sandbox sidecar boundary."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from apps.sandbox_runner.app import create_app
from apps.sandbox_runner.backends.docker import DockerRuntime
from apps.web_api.adapters.sandbox_runtime import (
    SandboxRuntimeClient,
    build_agent_sandbox_runtime,
)
from core.config import load_settings
from core.config.models import ContainerConfig
from core.providers.container import SandboxWorkspace
from core.tools.base import CancelToken, ToolExecutionContext
from core.tools.builtin.filesystem import FileReadTool
from core.tools.manifest_loader import register_builtin_tools
from core.tools.paths import user_scope
from core.tools.registry import ToolRegistry
from fastapi.testclient import TestClient


class UnavailableRuntime:
    async def exec(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        raise RuntimeError("runner offline")

    async def start_background(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        raise RuntimeError("runner offline")

    async def poll_job(self, job_id: str) -> dict[str, Any]:
        del job_id
        raise RuntimeError("runner offline")

    async def cancel_job(self, job_id: str) -> dict[str, Any]:
        del job_id
        raise RuntimeError("runner offline")

    async def filesystem(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        raise RuntimeError("runner offline")


def _ctx(storage_root: str) -> ToolExecutionContext:
    return ToolExecutionContext(
        user_id="user_1",
        username="demo",
        session_id="session_1",
        storage_root=storage_root,
        workspace_scope=user_scope("user_1"),
        connection_id=None,
        container_name=None,
        registry=ToolRegistry(),
        ports={},
        cancel=CancelToken(),
    )


@pytest.mark.asyncio
async def test_filesystem_tool_fails_closed_when_runner_is_unavailable(tmp_path) -> None:
    host_file = tmp_path / "host-secret.txt"
    host_file.write_text("unchanged", encoding="utf-8")
    tool = FileReadTool(runtime=UnavailableRuntime())

    outputs = [
        output
        async for output in tool.call(
            {"path": "/workspace/host-secret.txt"},
            _ctx(str(tmp_path / "storage")),
        )
    ]

    assert outputs[-1].is_error is True
    assert outputs[-1].summary == "sandbox unavailable"
    assert host_file.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.asyncio
async def test_filesystem_tool_rejects_arbitrary_host_path(tmp_path) -> None:
    tool = FileReadTool(runtime=UnavailableRuntime())
    outputs = [
        output
        async for output in tool.call(
            {"path": "/etc/passwd"},
            _ctx(str(tmp_path / "storage")),
        )
    ]
    assert outputs[-1].is_error is True
    assert outputs[-1].summary == "invalid path"


def test_docker_runtime_rejects_workspace_scope_traversal(tmp_path) -> None:
    runtime = DockerRuntime(
        storage_root=str(tmp_path / "storage"),
        shared_conda_root=str(tmp_path / "conda"),
    )
    with pytest.raises(ValueError, match="invalid sandbox workspace id"):
        runtime._workspace_path(  # noqa: SLF001 - security boundary invariant
            tmp_path / "storage",
            SandboxWorkspace(kind="user", id="../other-user"),
        )


def test_all_agent_filesystem_and_exec_tools_receive_sandbox_runtime() -> None:
    runtime = UnavailableRuntime()
    registry = ToolRegistry()
    register_builtin_tools(registry, runtime=runtime)
    for name in {
        "file_read",
        "file_write",
        "file_edit",
        "ls",
        "grep",
        "glob",
    }:
        assert registry.get(name)._runtime is runtime  # noqa: SLF001
    for name in {"bash", "python"}:
        assert registry.get(name).runtime is runtime


def test_runner_requires_token_and_rejects_host_workdir(monkeypatch) -> None:
    monkeypatch.setenv("ATLAS_SANDBOX_TOKEN", "test-runner-token-0123456789abcdef")
    monkeypatch.setenv("ATLAS_SANDBOX_CPU_LIMIT", "1")
    client = TestClient(create_app())
    body = {
        "workspace": {"kind": "user", "id": "user_1"},
        "command": ["pwd"],
        "workdir": "/etc",
        "timeout_seconds": 10,
        "limits": {"cpu": 1, "memory_mb": 128, "pids": 32},
    }
    assert client.post("/v1/exec", json=body).status_code == 401
    response = client.post(
        "/v1/exec",
        json=body,
        headers={"Authorization": "Bearer test-runner-token-0123456789abcdef"},
    )
    assert response.status_code == 422
    assert (
        "workdir must stay under /workspace, /data, /shared, /public, or /skills"
        in response.json()["detail"]
    )
    body["workdir"] = "/workspace"
    body["limits"]["cpu"] = 2
    response = client.post(
        "/v1/exec",
        json=body,
        headers={"Authorization": "Bearer test-runner-token-0123456789abcdef"},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "sandbox resource limits exceed policy"


def test_runner_inherits_default_yaml_resource_ceiling_ssot(monkeypatch) -> None:
    monkeypatch.setenv("ATLAS_SANDBOX_TOKEN", "test-runner-token-0123456789abcdef")
    monkeypatch.delenv("ATLAS_SANDBOX_CPU_LIMIT", raising=False)
    monkeypatch.delenv("ATLAS_SANDBOX_MEMORY_LIMIT", raising=False)
    client = TestClient(create_app())
    body = {
        "workspace": {"kind": "user", "id": "user_1"},
        "command": ["pwd"],
        "workdir": "/workspace",
        "timeout_seconds": 10,
        "limits": {"cpu": 5, "memory_mb": 128, "pids": 32},
    }
    response = client.post(
        "/v1/exec",
        json=body,
        headers={"Authorization": "Bearer test-runner-token-0123456789abcdef"},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "sandbox resource limits exceed policy"


def test_runner_logs_exact_exceeded_resource_limits(monkeypatch, caplog) -> None:
    monkeypatch.setenv("ATLAS_SANDBOX_TOKEN", "test-runner-token-0123456789abcdef")
    monkeypatch.setenv("ATLAS_SANDBOX_CPU_LIMIT", "2")
    monkeypatch.setenv("ATLAS_SANDBOX_MEMORY_LIMIT", "1g")
    monkeypatch.setenv("ATLAS_SANDBOX_PIDS_LIMIT", "128")
    client = TestClient(create_app())
    body = {
        "workspace": {"kind": "user", "id": "user_1"},
        "command": ["pwd"],
        "workdir": "/workspace",
        "timeout_seconds": 10,
        "limits": {"cpu": 2, "memory_mb": 1024, "pids": 256},
    }
    with caplog.at_level("WARNING", logger="apps.sandbox_runner.app"):
        response = client.post(
            "/v1/exec",
            json=body,
            headers={"Authorization": "Bearer test-runner-token-0123456789abcdef"},
        )
    assert response.status_code == 422
    assert response.json()["detail"] == "sandbox resource limits exceed policy"
    assert any("pids=256>128" in rec.message for rec in caplog.records)


def test_http_error_detail_reads_fastapi_detail() -> None:
    from apps.web_api.adapters.sandbox_runtime import http_error_detail

    request = httpx.Request("POST", "http://127.0.0.1:8010/v1/filesystem")
    response = httpx.Response(
        422,
        json={"detail": "sandbox resource limits exceed policy"},
        request=request,
    )
    assert http_error_detail(response) == "sandbox resource limits exceed policy"


def test_runner_background_returns_immediately(monkeypatch) -> None:
    async def _start(self, **kwargs):
        del self
        return {
            "job_id": kwargs["job_id"],
            "state": "running",
            "log_path": f"/workspace/.jobs/{kwargs['job_id']}/stdout.log",
            "runtime": "docker",
        }

    monkeypatch.setenv("ATLAS_SANDBOX_TOKEN", "test-runner-token-0123456789abcdef")
    monkeypatch.setattr(DockerRuntime, "start_background", _start)
    client = TestClient(create_app())
    body = {
        "workspace": {"kind": "user", "id": "user_1"},
        "command": ["sleep", "30"],
        "workdir": "/workspace",
        "timeout_seconds": 3600,
        "limits": {"cpu": 1, "memory_mb": 128, "pids": 32},
        "job_id": "job_bg",
        "session_id": "web_0123456789ab",
        "callback_url": "http://127.0.0.1:8000/internal/sandbox-jobs/completed",
        "callback_token": "test-runner-token-0123456789abcdef",
    }
    response = client.post(
        "/v1/exec/background",
        json=body,
        headers={"Authorization": "Bearer test-runner-token-0123456789abcdef"},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["job_id"] == "job_bg"
    assert data["state"] == "running"


@pytest.mark.asyncio
async def test_runner_disconnect_cancels_ordinary_foreground_exec() -> None:
    """普通 /v1/exec 在调用方断开 HTTP 后也必须取消底层 exec 协程并清理容器。"""
    from apps.sandbox_runner.egress.execution import (
        ClientDisconnectedError,
        ProtectedExecution,
        while_connected,
    )

    started = asyncio.Event()
    cancelled = False

    class _SlowRuntime:
        async def exec(self, **kwargs):
            nonlocal cancelled
            del kwargs
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled = True
                raise

    class _DisconnectingRequest:
        async def is_disconnected(self) -> bool:
            await started.wait()
            return True

    execution = ProtectedExecution(_SlowRuntime(), None, 60)
    with pytest.raises(ClientDisconnectedError):
        await while_connected(
            _DisconnectingRequest(),
            execution.exec(
                command=["python", "scripts/50_render_s5.py"],
                workspace=SandboxWorkspace(kind="user", id="user_1"),
            ),
            disconnect_error=ClientDisconnectedError,
        )
    assert cancelled


@pytest.mark.asyncio
async def test_sidecar_client_never_falls_back_when_runner_is_offline() -> None:
    client = SandboxRuntimeClient(
        base_url="http://127.0.0.1:9",
        token="test-runner-token-0123456789abcdef",
        timeout_seconds=0.1,
    )
    with pytest.raises(RuntimeError, match="sandbox runner unavailable"):
        await client.exec(
            image=None,
            command=["echo", "must-not-run-on-host"],
            workspace=SandboxWorkspace(kind="user", id="user_1"),
        )


@pytest.mark.parametrize("runtime", ["host", "docker"])
def test_agent_composition_root_rejects_non_sidecar_runtime(runtime: str) -> None:
    config = ContainerConfig(runtime=runtime)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="require the sandbox sidecar"):
        build_agent_sandbox_runtime(config)


def test_runner_executes_filesystem_request_in_real_sandbox(monkeypatch, tmp_path) -> None:
    if not DockerRuntime.is_available():
        pytest.skip("docker CLI not available")
    target_image = load_settings().container.default_image
    image = subprocess.run(
        ["docker", "image", "inspect", target_image],
        check=False,
        capture_output=True,
    )
    if image.returncode != 0:
        pytest.skip(f"{target_image} not built")
    storage_root = tmp_path / "storage"
    shared_conda = tmp_path / "conda"
    monkeypatch.setenv("ATLAS_SANDBOX_TOKEN", "test-runner-token-0123456789abcdef")
    monkeypatch.setenv("ATLAS_SANDBOX_STORAGE_ROOT", str(storage_root))
    monkeypatch.setenv("ATLAS_SANDBOX_HOST_STORAGE_ROOT", str(storage_root))
    monkeypatch.setenv("ATLAS_SANDBOX_SHARED_CONDA_ROOT", str(shared_conda))
    monkeypatch.setenv("ATLAS_SANDBOX_HOST_SHARED_CONDA_ROOT", str(shared_conda))
    monkeypatch.setenv("ATLAS_SANDBOX_UID", str(os.getuid()))
    monkeypatch.setenv("ATLAS_SANDBOX_GID", str(os.getgid()))
    client = TestClient(create_app())

    response = client.post(
        "/v1/filesystem",
        json={
            "workspace": {"kind": "user", "id": "sidecar-user"},
            "operation": "write",
            "parameters": {
                "path": "/workspace/sidecar.txt",
                "content": "isolated",
            },
            "timeout_seconds": 30,
            "limits": {"cpu": 1, "memory_mb": 256, "pids": 64},
        },
        headers={"Authorization": "Bearer test-runner-token-0123456789abcdef"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True, body
    written = storage_root / "users" / "sidecar-user" / "sidecar.txt"
    assert written.read_text(encoding="utf-8") == "isolated"


def test_runner_lifespan_cleans_exited_and_ensures_egress_network(monkeypatch) -> None:
    events: list[str] = []

    async def fake_cleanup(self) -> int:
        del self
        events.append("cleanup")
        return 1

    async def fake_ensure(self) -> None:
        del self
        events.append("ensure_network")

    monkeypatch.setenv("ATLAS_SANDBOX_TOKEN", "test-runner-token-0123456789abcdef")
    monkeypatch.setenv("ATLAS_SECRET_EGRESS_ENABLED", "false")
    monkeypatch.setattr(DockerRuntime, "cleanup_exited_containers", fake_cleanup)
    monkeypatch.setattr(DockerRuntime, "ensure_egress_network", fake_ensure)

    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200

    assert events == ["cleanup", "ensure_network"]


def test_resolve_mount_source_maps_named_volume_subpaths_and_prefers_deepest() -> None:
    from apps.sandbox_runner.app import _resolve_mount_source

    mounts = [
        {"Destination": "/runner", "Source": "/host/outer"},
        {
            "Destination": "/runner/data",
            "Source": "/var/lib/docker/volumes/atlas_atlas_data/_data",
        },
    ]
    assert (
        _resolve_mount_source(Path("/runner/data/workspace"), mounts)
        == "/var/lib/docker/volumes/atlas_atlas_data/_data/workspace"
    )
    assert (
        _resolve_mount_source(Path("/runner/data"), mounts)
        == "/var/lib/docker/volumes/atlas_atlas_data/_data"
    )
    assert _resolve_mount_source(Path("/unrelated/path"), mounts) is None


def test_runner_auto_discovers_host_storage_root_only_inside_container(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from apps.sandbox_runner import app as runner_app

    calls: list[str] = []

    def fake_mounts() -> list[dict[str, str]]:
        calls.append("inspect")
        return [
            {
                "Destination": str(tmp_path),
                "Source": "/var/lib/docker/volumes/atlas_atlas_data/_data",
            }
        ]

    monkeypatch.setenv("ATLAS_SANDBOX_TOKEN", "test-runner-token-0123456789abcdef")
    monkeypatch.setenv("ATLAS_SECRET_EGRESS_ENABLED", "false")
    monkeypatch.setenv("ATLAS_SANDBOX_STORAGE_ROOT", str(tmp_path / "workspace"))
    monkeypatch.setenv("ATLAS_SANDBOX_SHARED_CONDA_ROOT", str(tmp_path / "sandbox-conda"))
    monkeypatch.delenv("ATLAS_SANDBOX_HOST_STORAGE_ROOT", raising=False)
    monkeypatch.delenv("ATLAS_SANDBOX_HOST_SHARED_CONDA_ROOT", raising=False)
    monkeypatch.setattr(runner_app, "_discover_container_mounts", fake_mounts)

    # Bare-host mode never invokes docker inspect.
    monkeypatch.setattr(runner_app, "_running_in_container", lambda: False)
    runner_app.create_app()
    assert calls == []

    # Container mode auto-discovers host volume subpaths when env overrides are absent.
    captured: dict[str, Any] = {}
    orig_init = DockerRuntime.__init__

    def spy_init(self, *args: Any, **kwargs: Any) -> None:
        captured["host_storage_root"] = kwargs.get("host_storage_root")
        captured["host_shared_conda_root"] = kwargs.get("host_shared_conda_root")
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(runner_app, "_running_in_container", lambda: True)
    monkeypatch.setattr(DockerRuntime, "__init__", spy_init)
    runner_app.create_app()
    assert len(calls) == 1
    assert (
        captured["host_storage_root"] == "/var/lib/docker/volumes/atlas_atlas_data/_data/workspace"
    )
    assert (
        captured["host_shared_conda_root"]
        == "/var/lib/docker/volumes/atlas_atlas_data/_data/sandbox-conda"
    )

    # Explicit host path override takes precedence and skips docker inspect.
    calls.clear()
    monkeypatch.setenv("ATLAS_SANDBOX_HOST_STORAGE_ROOT", "/mnt/explicit/workspace")
    monkeypatch.setenv("ATLAS_SANDBOX_HOST_SHARED_CONDA_ROOT", "/mnt/explicit/conda")
    runner_app.create_app()
    assert calls == []
    assert captured["host_storage_root"] == "/mnt/explicit/workspace"
    assert captured["host_shared_conda_root"] == "/mnt/explicit/conda"
