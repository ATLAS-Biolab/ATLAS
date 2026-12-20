"""RT-2.2 invariants: typed ToolExecutionContext, ToolServices DI, and zero raw ctx.ports.get."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from core.memory.models import MemoryDocument
from core.tools.base import (
    ToolExecutionContext,
    ToolServices,
    TurnCapabilities,
    TurnIdentity,
    extract_extensions,
)
from core.tools.builtin.memory_tools import MemoryRememberTool
from core.tools.builtin.review_tools import SessionReadTool, build_review_own_tools
from core.tools.manifest_loader import register_builtin_tools
from core.tools.paths import user_scope
from core.tools.registry import ToolRegistry


def _make_ctx(
    tmp_path: Path,
    *,
    ports: dict[str, Any] | None = None,
    identity: TurnIdentity | None = None,
    capabilities: TurnCapabilities | None = None,
    services: ToolServices | None = None,
    extensions: dict[str, Any] | None = None,
) -> ToolExecutionContext:
    return ToolExecutionContext(
        user_id="u1",
        username="alice",
        session_id="web_0123456789ab",
        storage_root=str(tmp_path),
        workspace_scope=user_scope("u1"),
        connection_id=None,
        container_name=None,
        registry=ToolRegistry(),
        ports=ports if ports is not None else {},
        identity=identity,
        capabilities=capabilities,
        services=services,
        extensions=extensions if extensions is not None else {},
    )


def test_cap1_typed_context_separates_identity_capabilities_services_and_extensions(
    tmp_path: Path,
) -> None:
    """CAP-1: known keys map into typed views; unknown plugin keys flow into extensions."""
    sentinel_quota = object()
    sentinel_policy = object()
    sentinel_plugin = {"custom": True}
    raw_ports = {
        "run_id": "run_42",
        "agent_depth": 2,
        "language": "en-US",
        "review_readonly": True,
        "storage_quota": sentinel_quota,
        "policy_evaluator": sentinel_policy,
        "third_party_plugin_client": sentinel_plugin,
    }
    ctx = _make_ctx(
        tmp_path,
        ports=raw_ports,
        extensions=extract_extensions(raw_ports),
    )

    ident = ctx.turn_identity
    assert ident.run_id == "run_42"
    assert ident.agent_depth == 2
    assert ident.language == "en-US"
    assert ident.review_readonly is True

    assert ctx.tool_services.storage_quota is sentinel_quota
    assert ctx.turn_capabilities.policy_evaluator is sentinel_policy
    assert ctx.extensions == {"third_party_plugin_client": sentinel_plugin}


@pytest.mark.asyncio
async def test_cap2_constructor_di_runs_without_ctx_ports(tmp_path: Path) -> None:
    """CAP-2: builtin tools with injected ToolServices work with empty ctx.ports."""

    class _FakeMemory:
        async def read(self, user_id: str) -> MemoryDocument:
            assert user_id == "u1"
            return MemoryDocument(profile="", notes="", revision="rev_1", tokens=0, max_tokens=1000)

    class _FakeSessions:
        async def get_messages(self, session_id: str, **_kwargs: Any) -> list[Any]:
            assert session_id == "web_abcdef012345"
            return []

    services = ToolServices(memory=_FakeMemory(), session_repo=_FakeSessions())
    registry = ToolRegistry()
    register_builtin_tools(registry, services=services)

    mem_tool = registry.get("memory_remember")
    assert isinstance(mem_tool, MemoryRememberTool)
    ctx = _make_ctx(tmp_path, ports={})
    outputs = [out async for out in mem_tool.call({"operation": "read"}, ctx)]
    assert len(outputs) == 1
    assert not outputs[0].is_error
    assert "rev_1" in outputs[0].details

    review_tools = {t.name: t for t in build_review_own_tools(services=services)}
    read_tool = review_tools["session_read"]
    assert isinstance(read_tool, SessionReadTool)
    review_ctx = _make_ctx(
        tmp_path,
        ports={},
        identity=TurnIdentity(
            user_id="u1",
            username="alice",
            session_id="web_review_0123456789ab",
            root_session_id="web_review_0123456789ab",
            review_source_session_id="web_abcdef012345",
        ),
    )
    review_outs = [out async for out in read_tool.call({}, review_ctx)]
    assert len(review_outs) == 1
    assert not review_outs[0].is_error
    assert '"source_session_id": "web_abcdef012345"' in review_outs[0].details


def test_cap2_update_catalog_snapshot_syncs_typed_and_legacy_views(tmp_path: Path) -> None:
    """CAP-2: same-turn catalog mutation keeps typed TurnCapabilities and legacy ports aligned."""
    caps = TurnCapabilities()
    ctx = _make_ctx(tmp_path, ports={}, capabilities=caps)
    fake_skill = SimpleNamespace(skill_id="s1", layer="user")
    ctx.update_catalog_snapshot(user_skill_summaries=[fake_skill])

    assert ctx.turn_capabilities.catalog.user_skill_summaries == [fake_skill]
    assert ctx.ports["user_skill_summaries"] == [fake_skill]


def test_cap3_no_raw_ctx_ports_get_in_core_tools() -> None:
    """CAP-3: core/tools/ must access identity/services/capabilities via typed properties."""
    tools_root = Path(__file__).resolve().parents[2] / "core" / "tools"
    violations: list[str] = []

    for path in sorted(tools_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr == "get"):
                continue
            target = func.value
            if isinstance(target, ast.Attribute) and target.attr == "ports":
                rel = path.relative_to(tools_root.parents[1])
                violations.append(f"{rel}:{node.lineno}")

    assert violations == [], f"Unexpected raw .ports.get() calls in core/tools: {violations}"


# ---------------------------------------------------------------------------
# Phase 1 / 01: Core Protocol propagation through ToolServices and builtin tools
# ---------------------------------------------------------------------------


def test_tool_services_static_protocol_annotations() -> None:
    """01: ToolServices annotates the 8 stable provider fields with their exact Protocols."""
    from typing import get_args, get_type_hints

    from core.providers.container import SandboxRuntime
    from core.providers.hpc import HpcClient
    from core.providers.image_gen import ImageGenClient
    from core.providers.image_raster import ImageRasterPort
    from core.providers.memory import MemoryPort
    from core.providers.remote_compute import RemoteComputeProvider
    from core.providers.web_search import WebSearchClient
    from core.providers.workspace import WorkspaceResolver

    localns = {
        "SandboxRuntime": SandboxRuntime,
        "WorkspaceResolver": WorkspaceResolver,
        "WebSearchClient": WebSearchClient,
        "HpcClient": HpcClient,
        "RemoteComputeProvider": RemoteComputeProvider,
        "MemoryPort": MemoryPort,
        "ImageGenClient": ImageGenClient,
        "ImageRasterPort": ImageRasterPort,
    }
    hints = get_type_hints(ToolServices, localns=localns)
    expected = {
        "sandbox": SandboxRuntime,
        "workspace_resolver": WorkspaceResolver,
        "web_search_client": WebSearchClient,
        "hpc_client": HpcClient,
        "remote_compute": RemoteComputeProvider,
        "memory": MemoryPort,
        "image_gen": ImageGenClient,
        "image_raster": ImageRasterPort,
    }
    for field_name, proto in expected.items():
        hint = hints[field_name]
        args = set(get_args(hint))
        assert proto in args and type(None) in args, f"{field_name} has unexpected type {hint!r}"


class _MinimalSandbox:
    """Implements ONLY SandboxRuntime (zero private members)."""

    supports_secret_egress = False

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def exec(self, **kwargs: Any) -> dict[str, Any]:
        cmd = list(kwargs["command"])
        self.calls.append(cmd)
        return {"exit_code": 0, "stdout": "minimal-sandbox-ok\n", "stderr": ""}

    async def start_background(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        return {"job_id": "bg-1", "status": "running"}

    async def poll_job(self, job_id: str, *, workspace: Any = None) -> dict[str, Any]:
        del job_id, workspace
        return {"status": "completed", "exit_code": 0}

    async def cancel_job(self, job_id: str, *, workspace: Any = None) -> dict[str, Any]:
        del job_id, workspace
        return {"status": "cancelled"}

    async def filesystem(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        return {"ok": True}

    async def revoke_plugin_credentials(self, user_id: str, pack_id: str) -> None:
        del user_id, pack_id


class _MinimalWorkspaceResolver:
    """Implements ONLY WorkspaceResolver (zero storage_root attribute)."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self.resolved: list[str] = []

    def root_for(self, scope: Any) -> Path:
        del scope
        self._root.mkdir(parents=True, exist_ok=True)
        return self._root

    def normalize_path(self, scope: Any, path: str, *, user_id: str | None = None) -> str:
        del scope, user_id
        rel = path.removeprefix("/workspace/").removeprefix("/workspace").lstrip("/")
        return f"/workspace/{rel}" if rel else "/workspace"

    def resolve_path(
        self,
        scope: Any,
        path: str,
        *,
        user_id: str | None = None,
        allowed_plugin_ids: Any = None,
        skill_scope: Any = None,
    ) -> Path:
        del scope, user_id, allowed_plugin_ids, skill_scope
        self.resolved.append(path)
        rel = path.removeprefix("/workspace/").removeprefix("/workspace").lstrip("/")
        return self._root / rel

    def display_path(self, scope: Any, path: str, *, user_id: str | None = None) -> str:
        return self.normalize_path(scope, path, user_id=user_id)

    def metadata_root_for(self, scope: Any) -> Path:
        del scope
        meta = self._root / ".meta"
        meta.mkdir(parents=True, exist_ok=True)
        return meta


class _MinimalWebSearch:
    """Implements ONLY WebSearchClient."""

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def search(self, query: str, *, max_results: int = 5):
        from core.providers.web_search import SearchHit, WebSearchResult

        del max_results
        self.queries.append(query)
        return WebSearchResult.from_hits(
            [SearchHit(title="Neutral Result", url="https://example.org/doc", snippet="ok")]
        )


class _MinimalHpcClient:
    """Implements ONLY HpcClient."""

    name = "minimal-hpc"

    def __init__(self) -> None:
        self.polled: list[str] = []

    def owns_service(self, service: str) -> bool:
        return service == "sim"

    async def submit(self, spec: Any):
        from core.providers.hpc import JobHandle

        del spec
        return JobHandle(service="sim", job_id="job-1")

    async def poll(self, handle: Any):
        from core.providers.hpc import JobState, JobStatus

        self.polled.append(handle.job_id)
        return JobStatus(state=JobState.COMPLETED, exit_code=0)

    async def cancel(self, handle: Any) -> None:
        del handle

    async def fetch_log(self, handle: Any, *, tail_kb: int = 64) -> str:
        del handle, tail_kb
        return "done"

    async def get_usage(self, handle: Any):
        del handle
        return None

    async def close(self) -> None:
        return None


class _MinimalRemoteCompute:
    """Implements ONLY RemoteComputeProvider."""

    name = "minimal-ssh"

    def __init__(self) -> None:
        self.exec_calls: list[str] = []

    def generate_keypair(self, *, comment: str = "atlas"):
        from core.providers.remote_compute import GeneratedKeyPair

        del comment
        return GeneratedKeyPair(private_key_pem="k", public_key_openssh="p", fingerprint="fp")

    def inspect_private_key(self, private_key_pem: str, *, passphrase: str = "") -> tuple[str, str]:
        del private_key_pem, passphrase
        return ("p", "fp")

    async def probe(self, spec: Any, creds: Any, *, trust_on_first_use: bool = False):
        from core.providers.remote_compute import HostProbeResult

        del spec, creds, trust_on_first_use
        return HostProbeResult(reachable=True)

    async def install_public_key(self, spec: Any, creds: Any, public_key_openssh: str) -> None:
        del spec, creds, public_key_openssh

    async def exec(
        self,
        spec: Any,
        creds: Any,
        *,
        command: str,
        workdir: str | None = None,
        timeout_s: float | None = None,
        env: dict[str, str] | None = None,
    ):
        from core.providers.remote_compute import RemoteExecResult

        del spec, creds, workdir, timeout_s, env
        self.exec_calls.append(command)
        return RemoteExecResult(exit_code=0, stdout="ssh-ok\n", stderr="")

    async def submit_job(self, spec: Any, creds: Any, job: Any):
        from core.providers.remote_compute import RemoteJobHandle

        del spec, creds, job
        return RemoteJobHandle(resource_id="r1", job_id="j1", scheduler="none")

    async def poll_job(self, spec: Any, creds: Any, handle: Any):
        from core.providers.hpc import JobState
        from core.providers.remote_compute import RemoteJobStatus

        del spec, creds, handle
        return RemoteJobStatus(state=JobState.COMPLETED, exit_code=0)

    async def cancel_job(self, spec: Any, creds: Any, handle: Any) -> None:
        del spec, creds, handle

    async def fetch_log(self, spec: Any, creds: Any, handle: Any, *, tail_kb: int = 64) -> str:
        del spec, creds, handle, tail_kb
        return ""

    async def push_files(self, spec: Any, creds: Any, *, local_paths: Any, remote_dir: str):
        from core.providers.remote_compute import RemoteSyncResult

        del spec, creds, local_paths, remote_dir
        return RemoteSyncResult(direction="push")

    async def pull_files(
        self,
        spec: Any,
        creds: Any,
        *,
        remote_paths: Any,
        local_dir: Path,
        max_bytes: int | None = None,
    ):
        from core.providers.remote_compute import RemoteSyncResult

        del spec, creds, remote_paths, local_dir, max_bytes
        return RemoteSyncResult(direction="pull")

    async def close_host(self, resource_id: str) -> None:
        del resource_id

    async def close_all(self) -> None:
        return None


class _MinimalMemory:
    """Implements ONLY MemoryPort."""

    def __init__(self) -> None:
        self.notes: list[str] = []

    async def read(self, user_id: str) -> MemoryDocument:
        del user_id
        return MemoryDocument(
            profile="",
            notes="\n".join(self.notes),
            revision="min-rev-1",
            tokens=10,
            max_tokens=1000,
        )

    async def mutate(
        self,
        user_id: str,
        *,
        operation: str,
        category: str,
        content: str = "",
        old_text: str = "",
        expected_revision: str | None = None,
    ):
        from core.memory.models import MemoryMutation

        del user_id, category, old_text, expected_revision
        if operation == "add":
            self.notes.append(content)
        doc = await self.read("u1")
        return MemoryMutation(document=doc, changed=True)

    async def erase(self, user_id: str) -> None:
        del user_id
        self.notes.clear()


class _MinimalImageGen:
    """Implements ONLY ImageGenClient."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def generate(self, request: Any):
        from core.providers.image_gen import ImageGenResult

        self.prompts.append(request.prompt)
        return ImageGenResult(
            data=_TINY_PNG,
            mime_type="image/png",
            model_id=request.model_id,
            width=1,
            height=1,
        )


class _MinimalImageRaster:
    """Implements ONLY ImageRasterPort."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def image_size(self, data: bytes) -> tuple[int, int]:
        del data
        self.calls.append("image_size")
        return (1, 1)

    def render_sketch(self, size: tuple[int, int], regions: Any) -> bytes:
        del size, regions
        self.calls.append("render_sketch")
        return _TINY_PNG

    def render_mask(self, size: tuple[int, int], regions: Any, polarity: Any) -> tuple[str, bytes]:
        del size, regions, polarity
        self.calls.append("render_mask")
        return ("image/png", _TINY_PNG)


_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.mark.asyncio
async def test_minimal_protocol_fakes_present_and_absent(tmp_path: Path) -> None:
    """01: All 8 core Protocols work with minimal fakes (no private members) and fail cleanly when absent."""
    from core.image_gen.catalog import (
        ImageCatalog,
        ImageGenModel,
        ImageGenProvider,
        ImageGenProviderKind,
        RegionEditCapability,
    )
    from core.image_gen.regions import RegionEncoding
    from core.providers.container import SandboxRuntime
    from core.providers.hpc import HpcClient
    from core.providers.image_gen import ImageGenClient
    from core.providers.image_raster import ImageRasterPort
    from core.providers.memory import MemoryPort
    from core.providers.remote_compute import RemoteComputeProvider
    from core.providers.web_search import WebSearchClient
    from core.providers.workspace import WorkspaceResolver
    from core.resources.models import ResourceBinding, ResourceScope, ResourceScopeType
    from core.tools.builtin.exec_tools import BashTool
    from core.tools.builtin.filesystem import FileReadTool
    from core.tools.builtin.hpc_tools import HpcStatusTool
    from core.tools.builtin.image_gen_tools import GenerateImageTool
    from core.tools.builtin.ssh_tools import SshExecTool
    from core.tools.builtin.web_tools import WebSearchTool

    custom_root = tmp_path / "custom_workspace"
    custom_root.mkdir()
    (custom_root / "note.txt").write_text("protocol-resolver-data", encoding="utf-8")

    sandbox = _MinimalSandbox()
    resolver = _MinimalWorkspaceResolver(custom_root)
    web_search = _MinimalWebSearch()
    hpc = _MinimalHpcClient()
    remote = _MinimalRemoteCompute()
    memory = _MinimalMemory()
    image_gen = _MinimalImageGen()
    image_raster = _MinimalImageRaster()

    # Runtime structural protocol checks
    assert isinstance(sandbox, SandboxRuntime)
    assert isinstance(resolver, WorkspaceResolver)
    assert isinstance(web_search, WebSearchClient)
    assert isinstance(hpc, HpcClient)
    assert isinstance(remote, RemoteComputeProvider)
    assert isinstance(memory, MemoryPort)
    assert isinstance(image_gen, ImageGenClient)
    assert isinstance(image_raster, ImageRasterPort)

    catalog = ImageCatalog(
        providers={
            "p1": ImageGenProvider(
                id="p1",
                display_name="Mock",
                kind=ImageGenProviderKind.OPENAI_IMAGES,
            )
        },
        models={
            "img-1": ImageGenModel(
                id="img-1",
                provider_id="p1",
                display_name="Mock Image",
                supports_reference_images=True,
                region_edit=RegionEditCapability(encodings=(RegionEncoding.SKETCH_REFERENCE,)),
            )
        },
    )

    class _FakeResourceRepo:
        async def list_for_scope(self, scope: ResourceScope, *, enabled_only: bool = True):
            del enabled_only
            if scope.type != ResourceScopeType.USER:
                return []
            return [
                ResourceBinding(
                    id="res-1",
                    scope=ResourceScope(type=ResourceScopeType.USER, user_id="u1"),
                    kind="compute_host",
                    slug="box-a",
                    name="Box A",
                    config={
                        "host": "10.0.0.5",
                        "port": 22,
                        "username": "runner",
                        "auth_type": "password",
                    },
                    credentials_ref="cred-1",
                    enabled=True,
                    created_at="2026-01-01T00:00:00Z",
                    updated_at="2026-01-01T00:00:00Z",
                )
            ]

    class _FakeResourceSecrets:
        async def get(self, credentials_ref: str):
            del credentials_ref
            return {"password": "pw"}

    services = ToolServices(
        sandbox=sandbox,
        workspace_resolver=resolver,
        web_search_client=web_search,
        hpc_client=hpc,
        remote_compute=remote,
        resource_repository=_FakeResourceRepo(),
        resource_secrets=_FakeResourceSecrets(),
        memory=memory,
        image_gen=image_gen,
        image_raster=image_raster,
        image_catalog=catalog,
    )
    ctx_present = _make_ctx(tmp_path, services=services)
    ctx_absent = _make_ctx(tmp_path, services=ToolServices())

    # 1. SandboxRuntime (present -> invokes minimal fake; absent -> exec tools excluded from pool)
    bash_present = [
        o
        async for o in BashTool(runtime=sandbox).call(
            {"command": "echo hi", "remark": "r"}, ctx_present
        )
    ]
    assert not bash_present[0].is_error and "minimal-sandbox-ok" in bash_present[0].details
    assert sandbox.calls
    reg_no_sandbox = ToolRegistry()
    register_builtin_tools(
        reg_no_sandbox,
        runtime=None,
        allow_exec_tools=False,
        services=ToolServices(),
        load_entry_points=False,
    )
    assert reg_no_sandbox.get("bash") is None
    assert reg_no_sandbox.get("python") is None
    assert reg_no_sandbox.get("package_list") is None
    assert reg_no_sandbox.get("file_read") is not None

    # 2. WorkspaceResolver (present -> uses minimal resolver without storage_root attr;
    #    absent -> falls back cleanly to storage_root path resolution)
    file_read = [
        o
        async for o in FileReadTool(workspace_resolver=resolver).call(
            {"path": "/workspace/note.txt"}, ctx_present
        )
    ]
    assert not file_read[0].is_error and "protocol-resolver-data" in file_read[0].details
    assert resolver.resolved
    from core.tools.paths import workspace_root

    default_file = workspace_root(str(tmp_path), user_scope("u1")) / "fallback.txt"
    default_file.parent.mkdir(parents=True, exist_ok=True)
    default_file.write_text("fallback-ok", encoding="utf-8")
    file_read_absent = [
        o async for o in FileReadTool().call({"path": "/workspace/fallback.txt"}, ctx_absent)
    ]
    assert not file_read_absent[0].is_error and "fallback-ok" in file_read_absent[0].details

    # 3. WebSearchClient via ToolServices (present)
    ws_out = [o async for o in WebSearchTool().call({"query": "atlas", "remark": "r"}, ctx_present)]
    assert not ws_out[0].is_error and "Neutral Result" in ws_out[0].details
    assert web_search.queries == ["atlas"]

    # 4. HpcClient (present vs absent)
    from core.hpc.jobs import HpcJobIndexService
    from core.providers.hpc import JobHandle, JobState
    from core.tools.paths import conversation_scope

    job_index = HpcJobIndexService(storage_root=str(tmp_path))
    job_index.record(
        conversation_scope(user_id=ctx_present.user_id, session_id=ctx_present.session_id),
        handle=JobHandle(service="sim", job_id="job-1"),
        job_name="job-1",
        state=JobState.RUNNING.value,
        submitted_at="2026-01-01T00:00:00+00:00",
        session_id=ctx_present.session_id,
        user_id=ctx_present.user_id,
    )
    hpc_out = [
        o
        async for o in HpcStatusTool(hpc_job_index=job_index).call(
            {"service": "sim", "job_id": "job-1"}, ctx_present
        )
    ]
    assert not hpc_out[0].is_error and hpc.polled == ["job-1"]
    with pytest.raises(RuntimeError, match="hpc_client not configured"):
        _ = [
            o async for o in HpcStatusTool().call({"service": "sim", "job_id": "job-1"}, ctx_absent)
        ]

    # 5. RemoteComputeProvider (present vs absent)
    ssh_present = [
        o
        async for o in SshExecTool().call(
            {"host": "box-a", "command": "uptime", "remark": "r"}, ctx_present
        )
    ]
    assert not ssh_present[0].is_error, ssh_present[0].details
    assert remote.exec_calls == ["uptime"]
    ssh_absent = [
        o
        async for o in SshExecTool().call(
            {"host": "box-a", "command": "uptime", "remark": "r"}, ctx_absent
        )
    ]
    assert ssh_absent[0].is_error

    # 6. MemoryPort (present vs absent)
    mem_add = [
        o
        async for o in MemoryRememberTool().call(
            {"operation": "add", "category": "notes", "content": "remembered"}, ctx_present
        )
    ]
    assert not mem_add[0].is_error and memory.notes == ["remembered"]
    mem_absent = [o async for o in MemoryRememberTool().call({"operation": "read"}, ctx_absent)]
    assert mem_absent[0].is_error

    # 7 & 8. ImageGenClient + ImageRasterPort (present with region edit via custom workspace_resolver vs absent)
    (custom_root / "src.png").write_bytes(_TINY_PNG)
    (custom_root / "regions.json").write_text(
        '{"version":1,"source":"/workspace/src.png","source_size":{"width":1,"height":1},'
        '"regions":[{"id":1,"shape":"rect","x":0,"y":0,"w":1,"h":1,"instruction":"recolor"}]}',
        encoding="utf-8",
    )
    img_out = [
        o
        async for o in GenerateImageTool().call(
            {
                "prompt": "clean edit",
                "regions_path": "/workspace/regions.json",
                "filename": "/workspace/out.png",
                "remark": "r",
            },
            ctx_present,
        )
    ]
    assert not img_out[0].is_error, img_out[0].details
    assert (
        image_gen.prompts
        and "image_size" in image_raster.calls
        and "render_sketch" in image_raster.calls
    )
    assert (custom_root / "out.png").is_file()
    img_absent = [
        o async for o in GenerateImageTool().call({"prompt": "x", "remark": "r"}, ctx_absent)
    ]
    assert img_absent[0].is_error
