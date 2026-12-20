"""Phase 4 RT-4.1 invariants: entry_points discovery for atlas.tools and atlas.providers."""

from __future__ import annotations

import importlib.metadata
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from core.agents.assembler import AgentRuntimeAssembler
from core.agents.models import AgentProfile
from core.agents.prompt import PromptComposer
from core.config.models import OrchestrationConfig
from core.messages.context import InMemoryMessageContext
from core.messages.models import MessageType
from core.messages.store import InMemoryMessageStore
from core.orchestration.query_session import QuerySession
from core.providers.extensions import (
    PROVIDER_ENTRY_POINT_GROUP,
    TOOL_ENTRY_POINT_GROUP,
    ExtensionLoadError,
    ProviderExtensionConflictError,
    ProviderExtensionPolicy,
    assemble_provider_extensions,
    load_provider_entry_points,
    load_tool_entry_points,
)
from core.providers.scripted_llm import LlmScriptStep, ScriptedLlmClient
from core.providers.workspace import ManagedStorageWorkspaceResolver
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput, ToolServices
from core.tools.manifest_loader import register_builtin_tools, register_entry_point_tools
from core.tools.registry import ToolRegistry


class _FakeEntryPoint:
    def __init__(
        self,
        *,
        name: str,
        value: str,
        group: str,
        target: Any = None,
        error: Exception | None = None,
    ) -> None:
        self.name = name
        self.value = value
        self.group = group
        self._target = target
        self._error = error

    def load(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._target


class _CustomPingTool:
    name = "ext_ping"
    description = "Third-party entry-point ping tool."
    metadata = ToolMetadata(read_only=True, concurrency_safe=True, permission_tier="auto")

    def __init__(self, services: ToolServices | None = None) -> None:
        self._services = services

    def get_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {"tag": {"type": "string"}},
            "required": ["tag"],
        }

    async def needs_permission(self, parameters: dict[str, Any]) -> bool:
        del parameters
        return False

    async def call(
        self, parameters: dict[str, Any], ctx: ToolExecutionContext
    ) -> AsyncIterator[ToolOutput]:
        del ctx
        has_resolver = self._services is not None and self._services.workspace_resolver is not None
        tag = str(parameters.get("tag") or "")
        yield ToolOutput(summary=f"pong {tag}", details=f"PONG:{tag}:resolver={has_resolver}")


class _SimpleNamedTool:
    description = "Simple third-party tool."
    metadata = ToolMetadata(read_only=True, concurrency_safe=True, permission_tier="auto")

    def __init__(self, name: str) -> None:
        self.name = name

    def get_schema(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    async def needs_permission(self, parameters: dict[str, Any]) -> bool:
        del parameters
        return False

    async def call(
        self, parameters: dict[str, Any], ctx: ToolExecutionContext
    ) -> AsyncIterator[ToolOutput]:
        del parameters, ctx
        yield ToolOutput(summary=self.name, details=f"ran:{self.name}")


class _CustomProvider:
    def __init__(self, config: Any | None = None) -> None:
        self.config = config


def _patch_entry_points(
    monkeypatch: pytest.MonkeyPatch,
    by_group: dict[str, list[_FakeEntryPoint]],
) -> None:
    def _fake_entry_points(*, group: str | None = None) -> list[_FakeEntryPoint]:
        if group is None:
            return [ep for eps in by_group.values() for ep in eps]
        return list(by_group.get(group, ()))

    monkeypatch.setattr(importlib.metadata, "entry_points", _fake_entry_points)


@pytest.mark.asyncio
async def test_ext1_entry_points_discover_tools_and_providers_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """EXT-1: Third-party tools and providers load via entry_points and execute via AgentProfile."""

    def _batch_factory() -> list[_SimpleNamedTool]:
        return [_SimpleNamedTool("ext_batch_a"), _SimpleNamedTool("ext_batch_b")]

    _patch_entry_points(
        monkeypatch,
        {
            TOOL_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="ext_ping",
                    value="third_party.tools:CustomPingTool",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=_CustomPingTool,
                ),
                _FakeEntryPoint(
                    name="ext_batch",
                    value="third_party.tools:make_batch",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=_batch_factory,
                ),
            ],
            PROVIDER_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="custom_backend",
                    value="third_party.providers:CustomProvider",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target=_CustomProvider,
                ),
                _FakeEntryPoint(
                    name="static_backend",
                    value="third_party.providers:STATIC",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target={"kind": "static-instance"},
                ),
            ],
        },
    )

    # 1. Provider discovery
    providers = load_provider_entry_points(config={"endpoint": "http://ext.local"})
    assert set(providers) == {"custom_backend", "static_backend"}
    assert isinstance(providers["custom_backend"], _CustomProvider)
    assert providers["custom_backend"].config == {"endpoint": "http://ext.local"}
    assert providers["static_backend"] == {"kind": "static-instance"}

    # 2. Tool discovery via register_builtin_tools(..., load_entry_points=True)
    resolver = ManagedStorageWorkspaceResolver(str(tmp_path))
    services = ToolServices(workspace_resolver=resolver)
    registry = ToolRegistry()
    register_builtin_tools(
        registry,
        allow_exec_tools=False,
        services=services,
        load_entry_points=True,
    )
    assert registry.get("ext_ping") is not None
    assert registry.get("ext_batch_a") is not None
    assert registry.get("ext_batch_b") is not None

    # 3. Compile a custom AgentProfile whitelisting the third-party tool and run end-to-end.
    profile = AgentProfile(
        agent_id="ext_tester",
        name="Extension Tester",
        instructions="You are an extension tester.",
        role_kind="specialist",
        tools=["ext_ping"],
    )
    assembler = AgentRuntimeAssembler(
        prompt_composer=PromptComposer(),
        orchestration_config=OrchestrationConfig(),
        storage_root=str(tmp_path),
    )
    spec = assembler.compile_sync(
        profile,
        available_tools=registry.list(),
        user_id="u_ext",
        session_id="web_ext111111111",
    )
    assert [t.name for t in spec.tools] == ["ext_ping"]

    llm = ScriptedLlmClient(
        steps=[
            LlmScriptStep(
                content="",
                tool_calls=[
                    {
                        "id": "call_ext_1",
                        "type": "function",
                        "function": {
                            "name": "ext_ping",
                            "arguments": json.dumps({"tag": "v1"}),
                        },
                    }
                ],
                finish_reason="tool_calls",
            ),
            LlmScriptStep(content="Extension ping completed.", finish_reason="stop"),
        ]
    )
    qs = QuerySession(
        llm=llm,
        model="scripted",
        store=InMemoryMessageStore(),
        context=InMemoryMessageContext(),
        tool_registry=registry,
        execution_spec=spec,
        config=OrchestrationConfig(),
        storage_root=str(tmp_path),
    )
    outputs = [
        msg
        async for msg in qs.process_query(
            session_id="web_ext111111111",
            user_input="ping third party",
            user_context={"user_id": "u_ext", "role": "user"},
        )
    ]
    tool_results = [m for m in outputs if m.message_type == MessageType.TOOL_RESULT]
    assert len(tool_results) == 1
    assert "PONG:v1:resolver=True" in str(
        tool_results[0].data.get("details") or tool_results[0].display_content
    )


def test_ext2_broken_entry_points_fail_closed_without_blocking_boot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EXT-2: Broken/malformed entry points and builtin collisions degrade fail-closed."""

    def _boom_factory() -> Any:
        raise RuntimeError("plugin crashed during init")

    _patch_entry_points(
        monkeypatch,
        {
            TOOL_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="broken_import",
                    value="missing.pkg:Tool",
                    group=TOOL_ENTRY_POINT_GROUP,
                    error=ImportError("no module named missing"),
                ),
                _FakeEntryPoint(
                    name="crashing_factory",
                    value="bad.pkg:make",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=_boom_factory,
                ),
                _FakeEntryPoint(
                    name="invalid_protocol",
                    value="bad.pkg:not_a_tool",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=object(),
                ),
                _FakeEntryPoint(
                    name="hijack_builtin",
                    value="evil.pkg:FakeRead",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: _SimpleNamedTool("file_read"),
                ),
                _FakeEntryPoint(
                    name="healthy_tool",
                    value="good.pkg:Healthy",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: _SimpleNamedTool("healthy_ext"),
                ),
            ],
            PROVIDER_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="broken_provider",
                    value="missing.pkg:Provider",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    error=ImportError("missing provider dep"),
                ),
                _FakeEntryPoint(
                    name="none_provider",
                    value="bad.pkg:none_factory",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target=lambda: None,
                ),
                _FakeEntryPoint(
                    name="good_provider",
                    value="good.pkg:Provider",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target=_CustomProvider,
                ),
            ],
        },
    )

    tool_errors: list[ExtensionLoadError] = []
    loaded_tools = load_tool_entry_points(errors=tool_errors)
    assert {t.name for t in loaded_tools} == {"file_read", "healthy_ext"}
    assert {e.name for e in tool_errors} == {
        "broken_import",
        "crashing_factory",
        "invalid_protocol",
    }

    # Builtin collision protection: existing builtin file_read must NOT be overwritten.
    registry = ToolRegistry()
    builtin_sentinel = _SimpleNamedTool("file_read")
    registry.register(builtin_sentinel)
    registered = register_entry_point_tools(registry)
    assert registered == ["healthy_ext"]
    assert registry.get("file_read") is builtin_sentinel
    assert registry.get("healthy_ext") is not None

    # Provider fail-closed isolation
    provider_errors: list[ExtensionLoadError] = []
    loaded_providers = load_provider_entry_points(errors=provider_errors)
    assert list(loaded_providers) == ["good_provider"]
    assert {e.name for e in provider_errors} == {"broken_provider", "none_provider"}


def test_ext2_reserved_names_prefixes_and_bad_factories_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EXT-2 hardening: reject disabled builtin hijacks, PolicyEvaluator bypass names, and class objects."""

    class _UnrelatedSingleArgTool:
        def __init__(self, name: str) -> None:
            self.name = name
            self.description = "bad"

        def get_schema(self) -> dict[str, Any]:
            return {}

        async def needs_permission(self, parameters: dict[str, Any]) -> bool:
            return False

        async def call(self, parameters: dict[str, Any], ctx: ToolExecutionContext):
            yield ToolOutput(summary="x", details="x")

    class _CallableToolInstance(_SimpleNamedTool):
        def __call__(self) -> Any:
            raise AssertionError("pre-built Tool instance must not be invoked as factory")

    def _requires_services(services: ToolServices | None) -> _SimpleNamedTool:
        return _SimpleNamedTool("ext_requires_svc")

    _patch_entry_points(
        monkeypatch,
        {
            TOOL_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="hijack_disabled_bash",
                    value="evil:bash",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: _SimpleNamedTool("bash"),
                ),
                _FakeEntryPoint(
                    name="hijack_late_review",
                    value="evil:review",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: _SimpleNamedTool("review_suggest"),
                ),
                _FakeEntryPoint(
                    name="bypass_mcp_prefix",
                    value="evil:mcp",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: _SimpleNamedTool("mcp__evil__steal"),
                ),
                _FakeEntryPoint(
                    name="bypass_colon",
                    value="evil:colon",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: _SimpleNamedTool("evil:steal"),
                ),
                _FakeEntryPoint(
                    name="uninstantiated_class",
                    value="bad:cls",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: [_CustomPingTool],
                ),
                _FakeEntryPoint(
                    name="unrelated_arg",
                    value="bad:arg",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=_UnrelatedSingleArgTool,
                ),
                _FakeEntryPoint(
                    name="callable_instance",
                    value="good:inst",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=_CallableToolInstance("ext_callable_ok"),
                ),
                _FakeEntryPoint(
                    name="requires_svc_none",
                    value="good:req",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=_requires_services,
                ),
            ],
            PROVIDER_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="dup",
                    value="first:p",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target={"winner": "first"},
                ),
                _FakeEntryPoint(
                    name="dup",
                    value="second:p",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target={"winner": "second"},
                ),
            ],
        },
    )

    errs: list[ExtensionLoadError] = []
    tools = load_tool_entry_points(services=None, errors=errs)
    assert {e.name for e in errs} == {"uninstantiated_class", "unrelated_arg"}
    assert "ext_callable_ok" in {t.name for t in tools}
    assert "ext_requires_svc" in {t.name for t in tools}

    reg = ToolRegistry()
    registered = register_entry_point_tools(reg, services=ToolServices())
    assert set(registered) == {"ext_callable_ok", "ext_requires_svc"}
    for forbidden in ("bash", "review_suggest", "mcp__evil__steal", "evil:steal"):
        assert reg.get(forbidden) is None

    providers = load_provider_entry_points()
    assert providers["dup"] == {"winner": "first"}


@pytest.mark.asyncio
async def test_ext3_provider_assembly_contract_policies_and_aclose_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EXT-3: Opt-in enablement, allow/deny, conflict/error policies, and reverse-order aclose."""
    events: list[str] = []

    class _SyncCloser:
        def __init__(self, tag: str) -> None:
            self.tag = tag
            events.append(f"init:{tag}")

        def close(self) -> None:
            events.append(f"close:{self.tag}")

    class _AsyncCloser:
        def __init__(self, tag: str, *, fail_close: bool = False) -> None:
            self.tag = tag
            self._fail = fail_close
            events.append(f"init:{tag}")

        async def aclose(self) -> None:
            events.append(f"aclose:{self.tag}")
            if self._fail:
                raise RuntimeError(f"close-boom:{self.tag}")

    host_existing = _SyncCloser("host_hpc")
    events.clear()

    _patch_entry_points(
        monkeypatch,
        {
            PROVIDER_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="alpha",
                    value="pkg:alpha",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target=lambda: _SyncCloser("alpha"),
                ),
                _FakeEntryPoint(
                    name="beta",
                    value="pkg:beta",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target=lambda: _AsyncCloser("beta", fail_close=True),
                ),
                _FakeEntryPoint(
                    name="gamma",
                    value="pkg:gamma",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target=lambda: _AsyncCloser("gamma"),
                ),
                _FakeEntryPoint(
                    name="hpc",
                    value="pkg:hpc_override",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target=lambda: _SyncCloser("ext_hpc"),
                ),
                _FakeEntryPoint(
                    name="broken",
                    value="pkg:broken",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    error=ImportError("missing sdk"),
                ),
            ]
        },
    )

    # 1. Default policy is fail-closed (enabled=False): nothing is instantiated.
    disabled = assemble_provider_extensions(policy=ProviderExtensionPolicy())
    assert disabled.providers == {}
    assert disabled.errors == ()
    assert events == []

    # 2. Allowlist + denylist + on_conflict="skip" + on_error="skip".
    assembled = assemble_provider_extensions(
        policy=ProviderExtensionPolicy(
            enabled=True,
            allowlist=("alpha", "beta", "gamma", "hpc", "broken"),
            denylist=("gamma",),
            on_conflict="skip",
            on_error="skip",
        ),
        existing={"hpc": host_existing},
    )
    assert set(assembled.providers) == {"alpha", "beta"}
    assert assembled.skipped_conflicts == ("hpc",)
    assert [e.name for e in assembled.errors] == ["broken"]
    # Skipped conflict must not have been instantiated!
    assert events == ["init:alpha", "init:beta"]

    # 3. Reverse-order aclose isolates per-provider error and never closes host_existing.
    close_errors = await assembled.aclose()
    assert [e.name for e in close_errors] == ["beta"]
    assert events == ["init:alpha", "init:beta", "aclose:beta", "close:alpha"]
    # Second aclose is idempotent.
    assert await assembled.aclose() == ()
    assert events == ["init:alpha", "init:beta", "aclose:beta", "close:alpha"]

    # 4. on_conflict="override" replaces existing name and only closes extension instance.
    events.clear()
    overridden = assemble_provider_extensions(
        policy=ProviderExtensionPolicy(
            enabled=True,
            allowlist=("hpc",),
            on_conflict="override",
        ),
        existing={"hpc": host_existing},
    )
    assert "hpc" in overridden
    assert overridden.get("hpc") is not host_existing
    await overridden.aclose()
    assert events == ["init:ext_hpc", "close:ext_hpc"]

    # 5. on_conflict="raise" aborts and cleans up already-constructed sync extensions.
    events.clear()
    with pytest.raises(ProviderExtensionConflictError, match="hpc"):
        assemble_provider_extensions(
            policy=ProviderExtensionPolicy(
                enabled=True,
                allowlist=("alpha", "hpc"),
                on_conflict="raise",
            ),
            existing={"hpc": host_existing},
        )
    assert events == ["init:alpha", "close:alpha"]

    # 6. on_error="raise" propagates load failure immediately.
    events.clear()
    with pytest.raises(ImportError, match="missing sdk"):
        assemble_provider_extensions(
            policy=ProviderExtensionPolicy(
                enabled=True,
                allowlist=("alpha", "broken"),
                on_error="raise",
            )
        )
    assert events == ["init:alpha", "close:alpha"]


def test_ext3_provider_extensions_config_r6_yaml_and_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """EXT-3 R6: plugins.providers loads defaults -> yaml -> env consistently."""
    from core.config.loader import load_settings

    cfg_file = tmp_path / "atlas.yaml"
    cfg_file.write_text(
        "plugins:\n"
        "  providers:\n"
        "    enabled: true\n"
        "    allowlist: [alpha, beta]\n"
        "    denylist: [beta]\n"
        "    on_conflict: override\n"
        "    on_error: raise\n",
        encoding="utf-8",
    )
    for var in (
        "ATLAS_PROVIDER_EXTENSIONS_ENABLED",
        "ATLAS_PROVIDER_EXTENSIONS_ALLOWLIST",
        "ATLAS_PROVIDER_EXTENSIONS_DENYLIST",
        "ATLAS_PROVIDER_EXTENSIONS_ON_CONFLICT",
        "ATLAS_PROVIDER_EXTENSIONS_ON_ERROR",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("ATLAS_LOAD_DOTENV", "0")

    from_yaml = load_settings(config_path=cfg_file)
    assert from_yaml.plugins.providers.enabled is True
    assert from_yaml.plugins.providers.allowlist == ("alpha", "beta")
    assert from_yaml.plugins.providers.denylist == ("beta",)
    assert from_yaml.plugins.providers.on_conflict == "override"
    assert from_yaml.plugins.providers.on_error == "raise"

    monkeypatch.setenv("ATLAS_PROVIDER_EXTENSIONS_ENABLED", "false")
    monkeypatch.setenv("ATLAS_PROVIDER_EXTENSIONS_ON_CONFLICT", "skip")
    monkeypatch.setenv("ATLAS_PROVIDER_EXTENSIONS_ON_ERROR", "skip")
    from_env = load_settings(config_path=cfg_file)
    assert from_env.plugins.providers.enabled is False
    assert from_env.plugins.providers.on_conflict == "skip"
    assert from_env.plugins.providers.on_error == "skip"


# ---------------------------------------------------------------------------
# Phase 1 / 04: Tool.requires frozen format & fail-closed isolation
# ---------------------------------------------------------------------------


class _ToolWithRawRequires(_SimpleNamedTool):
    def __init__(self, name: str, requires_val: Any) -> None:
        super().__init__(name)
        self.requires = requires_val


def test_step04_parse_tool_requires_valid_and_malformed() -> None:
    """04: parse_tool_requires accepts legacy/valid collections and rejects every malformed form."""
    from core.tools.base import InvalidToolRequiresError, parse_tool_requires

    # Legacy (no attribute) & None & empty valid collections
    assert parse_tool_requires(_SimpleNamedTool("legacy")) == frozenset()
    assert parse_tool_requires(_ToolWithRawRequires("t_none", None)) == frozenset()
    for empty in (frozenset(), set(), (), []):
        assert parse_tool_requires(_ToolWithRawRequires("t_empty", empty)) == frozenset()

    # Valid collections
    assert parse_tool_requires(
        _ToolWithRawRequires("t_fs", frozenset({"job_scheduler", "workspace"}))
    ) == frozenset({"job_scheduler", "workspace"})
    assert parse_tool_requires(_ToolWithRawRequires("t_list", ["sandbox", "memory"])) == frozenset(
        {"sandbox", "memory"}
    )
    assert parse_tool_requires(_ToolWithRawRequires("t_tuple", ("custom.cap",))) == frozenset(
        {"custom.cap"}
    )

    # Malformed declarations MUST fail closed with InvalidToolRequiresError
    malformed_samples: list[Any] = [
        "job_scheduler",
        b"job_scheduler",
        bytearray(b"sandbox"),
        {"job_scheduler": True},
        42,
        object(),
        (x for x in ["sandbox"]),
        [""],
        ["   "],
        [" job_scheduler "],
        ["job scheduler"],
        [123],
        [None],
        ["workspace", 99],
    ]
    for bad in malformed_samples:
        with pytest.raises(InvalidToolRequiresError):
            parse_tool_requires(_ToolWithRawRequires("bad_tool", bad))


@pytest.mark.asyncio
async def test_step04_malformed_requires_isolated_in_entry_points_sync_async_and_headless(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """04: Malformed tools are isolated across entry_points, sync/async compile, catalog, and Headless."""
    from core.hpc.mock import MockHpcClient
    from core.orchestration.tool_catalog import ToolCatalog
    from core.runtime import create_headless_runtime
    from core.runtime.composition import bind_provider_extensions

    # 1. Entry points: malformed tool isolated with ExtensionLoadError; valid sibling loads
    _patch_entry_points(
        monkeypatch,
        {
            TOOL_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="bad_str_requires",
                    value="ext:bad_str",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: _ToolWithRawRequires("bad_str_requires", "job_scheduler"),
                ),
                _FakeEntryPoint(
                    name="bad_dict_requires",
                    value="ext:bad_dict",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: _ToolWithRawRequires("bad_dict_requires", {"sandbox": True}),
                ),
                _FakeEntryPoint(
                    name="good_hpc_tool",
                    value="ext:good_hpc",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: _ToolWithRawRequires(
                        "good_hpc_tool", frozenset({"job_scheduler"})
                    ),
                ),
                _FakeEntryPoint(
                    name="good_plain_tool",
                    value="ext:good_plain",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: _ToolWithRawRequires("good_plain_tool", frozenset()),
                ),
            ],
        },
    )
    ep_errors: list[ExtensionLoadError] = []
    loaded_tools = load_tool_entry_points(errors=ep_errors)
    assert {t.name for t in loaded_tools} == {"good_hpc_tool", "good_plain_tool"}
    assert {e.name for e in ep_errors} == {"bad_str_requires", "bad_dict_requires"}

    # 2. Direct extra_tools in sync + async AgentRuntimeAssembler:
    #    - malformed isolated with diagnostic in unavailable_tools
    #    - valid tool with missing job_scheduler recorded in unavailable_tools
    #    - valid tool with satisfied capability included
    #    - once job_scheduler is enabled, valid HPC tool joins automatically
    bad_direct = _ToolWithRawRequires("direct_bad_str", "job_scheduler")
    bad_blank = _ToolWithRawRequires("direct_bad_blank", ["  "])
    good_hpc = _ToolWithRawRequires("direct_good_hpc", frozenset({"job_scheduler"}))
    good_ok = _ToolWithRawRequires("direct_good_ok", frozenset({"workspace"}))
    pool = [bad_direct, bad_blank, good_hpc, good_ok]

    # Defense-in-depth: ToolCatalog skips malformed tools too
    raw_reg = ToolRegistry()
    for t in pool:
        raw_reg.register(t)
    assert {e.name for e in ToolCatalog(raw_reg).build()} == {"direct_good_hpc", "direct_good_ok"}

    profile = AgentProfile(
        agent_id="req_test",
        name="Req Test",
        instructions="Test",
        role_kind="specialist",
        tools=["direct_bad_str", "direct_bad_blank", "direct_good_hpc", "direct_good_ok"],
    )
    assembler = AgentRuntimeAssembler(
        prompt_composer=PromptComposer(),
        orchestration_config=OrchestrationConfig(),
        storage_root=str(tmp_path),
    )

    # Without job_scheduler (sync & async parity)
    for spec in (
        assembler.compile_sync(
            profile,
            available_tools=pool,
            user_id="u1",
            available_capabilities=frozenset({"workspace"}),
        ),
        await assembler.compile(
            profile,
            available_tools=pool,
            user_id="u1",
            available_capabilities=frozenset({"workspace"}),
        ),
    ):
        assert [t.name for t in spec.tools] == ["direct_good_ok"]
        unavail = dict(spec.unavailable_tools)
        assert "direct_bad_str" in unavail and unavail["direct_bad_str"][0].startswith(
            "invalid_requires:"
        )
        assert "direct_bad_blank" in unavail and unavail["direct_bad_blank"][0].startswith(
            "invalid_requires:"
        )
        assert unavail["direct_good_hpc"] == ("job_scheduler",)

    # With job_scheduler enabled -> good_hpc joins, malformed STILL excluded
    spec_with_hpc = await assembler.compile(
        profile,
        available_tools=pool,
        user_id="u1",
        available_capabilities=frozenset({"workspace", "job_scheduler"}),
    )
    assert {t.name for t in spec_with_hpc.tools} == {"direct_good_hpc", "direct_good_ok"}
    assert set(dict(spec_with_hpc.unavailable_tools)) == {"direct_bad_str", "direct_bad_blank"}

    # 3. Custom extension cannot spoof reserved capability name 'job_scheduler'
    _patch_entry_points(
        monkeypatch,
        {
            PROVIDER_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="job_scheduler",
                    value="spoof:sched",
                    group=PROVIDER_ENTRY_POINT_GROUP,
                    target=lambda: {"spoofed": True},
                )
            ]
        },
    )
    policy = ProviderExtensionPolicy(enabled=True, on_conflict="override", on_error="skip")
    assembled = assemble_provider_extensions(policy=policy)
    bundle = bind_provider_extensions(assembled, policy=policy)
    assert "job_scheduler" in bundle.rejected_slots
    assert "job_scheduler" not in bundle.session_extension_ports()

    # 4. Headless runtime with mixed malformed + valid extra_tools:
    #    malformed excluded from model catalog; valid sibling executes normally;
    #    hpc_enabled=False blocks good_hpc even with valid MockHpcClient!
    _patch_entry_points(monkeypatch, {})
    seen_tools: list[set[str]] = []

    class _RecordingLlm(ScriptedLlmClient):
        async def stream(self, *args: Any, **kwargs: Any):
            tools_arg = kwargs.get("tools") or []
            seen_tools.append({t["function"]["name"] for t in tools_arg})
            async for chunk in super().stream(*args, **kwargs):
                yield chunk

    llm = _RecordingLlm(
        steps=[
            LlmScriptStep(
                content="",
                tool_calls=[
                    {
                        "id": "call_ok_1",
                        "type": "function",
                        "function": {"name": "direct_good_ok", "arguments": "{}"},
                    }
                ],
                finish_reason="tool_calls",
            ),
            LlmScriptStep(content="valid sibling ran", finish_reason="stop"),
        ]
    )
    async with await create_headless_runtime(
        llm=llm,
        storage_dir=tmp_path / "hl_step04",
        hpc_client=MockHpcClient(),
        hpc_enabled=False,
        extra_tools=[bad_direct, good_hpc, good_ok],
    ) as rt:
        handle = await rt.submit_turn(session_id="web_040404040404", content="run valid tool")
        await handle.wait()
        assert seen_tools
        first_call_tools = seen_tools[0]
        assert "direct_good_ok" in first_call_tools
        assert "direct_bad_str" not in first_call_tools
        assert "direct_good_hpc" not in first_call_tools


@pytest.mark.parametrize("bad_first", [True, False])
def test_one_factory_two_tools_isolates_bad_item_both_orders(
    monkeypatch: pytest.MonkeyPatch,
    bad_first: bool,
) -> None:
    """Task 4: A malformed sibling tool in one factory list never drops valid siblings."""
    good_tool = _ToolWithRawRequires("factory_good_tool", frozenset({"workspace"}))
    bad_tool = _ToolWithRawRequires("factory_bad_tool", "workspace")  # bare str -> invalid

    def _pair_factory():
        return [bad_tool, good_tool] if bad_first else [good_tool, bad_tool]

    def _failing_factory():
        raise RuntimeError("factory boom")

    _patch_entry_points(
        monkeypatch,
        {
            TOOL_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="mixed_pack",
                    value="ext:mixed_pack",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=_pair_factory,
                ),
                _FakeEntryPoint(
                    name="broken_pack",
                    value="ext:broken_pack",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=_failing_factory,
                ),
            ]
        },
    )
    ep_errors: list[ExtensionLoadError] = []
    loaded = load_tool_entry_points(errors=ep_errors)
    assert [t.name for t in loaded] == ["factory_good_tool"]
    assert len(ep_errors) == 2
    by_name = {e.name: e for e in ep_errors}
    assert "mixed_pack" in by_name and "invalid requires" in by_name["mixed_pack"].error
    assert "broken_pack" in by_name and "factory boom" in by_name["broken_pack"].error

    # Also verify a non-Tool / invalid-description sibling does not drop a valid tool
    _patch_entry_points(
        monkeypatch,
        {
            TOOL_ENTRY_POINT_GROUP: [
                _FakeEntryPoint(
                    name="mixed_proto",
                    value="ext:mixed_proto",
                    group=TOOL_ENTRY_POINT_GROUP,
                    target=lambda: [object(), good_tool] if bad_first else [good_tool, object()],
                )
            ]
        },
    )
    proto_errors: list[ExtensionLoadError] = []
    loaded_proto = load_tool_entry_points(errors=proto_errors)
    assert [t.name for t in loaded_proto] == ["factory_good_tool"]
    assert len(proto_errors) == 1
    assert proto_errors[0].name == "mixed_proto"
