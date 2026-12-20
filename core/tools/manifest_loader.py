"""Load tools from YAML manifest."""

from __future__ import annotations

import importlib
import re
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

import yaml

from core.monitoring import get_logger
from core.providers.container import SandboxRuntime
from core.providers.extensions import TOOL_ENTRY_POINT_GROUP, load_tool_entry_points
from core.providers.hpc import HpcClient
from core.providers.web_search import WebSearchClient
from core.providers.workspace import WorkspaceResolver
from core.tools.base import Tool, ToolServices

logger = get_logger(__name__)

_RUNTIME_AWARE_TOOLS = frozenset(
    {
        "file_read",
        "file_write",
        "file_edit",
        "ls",
        "grep",
        "glob",
        "bash",
        "python",
        "project_files",
    }
)
_SEARCH_AWARE_TOOLS = frozenset({"web_search"})
_EXEC_SANDBOX_TOOLS = frozenset({"bash", "python", "package_list"})

_BUILTIN_DIR = Path(__file__).resolve().parent / "builtin"
_ASSISTANT_MANIFEST = _BUILTIN_DIR / "assistant_manifest.yaml"

# Registered with builtins when HPC / remote SSH compute is enabled (not in YAML manifest).
HPC_TOOL_NAMES: frozenset[str] = frozenset(
    {"hpc_list", "hpc_detail", "hpc_submit", "hpc_status", "hpc_cancel"}
)
SSH_TOOL_NAMES: frozenset[str] = frozenset(
    {"ssh_hosts", "ssh_exec", "ssh_submit", "ssh_job", "ssh_sync"}
)

# 个人助手不跑 HPC / 远程 SSH 算力、不发布到项目 /shared；研究留在项目里。
ASSISTANT_EXCLUDED_TOOL_NAMES: frozenset[str] = (
    HPC_TOOL_NAMES | SSH_TOOL_NAMES | frozenset({"shared_publish"})
)


def load_tools_from_manifest(path: Path | str) -> list[Tool]:
    manifest_path = Path(path)
    data = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"invalid manifest: {manifest_path}")
    tools: list[Tool] = []
    for entry in data.get("tools", []):
        if not isinstance(entry, dict):
            continue
        impl = str(entry.get("impl", ""))
        if ":" not in impl:
            continue
        module_name, class_name = impl.split(":", 1)
        module = importlib.import_module(module_name)
        cls = getattr(module, class_name)
        tools.append(cls())
    return tools


def list_builtin_tool_names(manifest_path: Path | str | None = None) -> frozenset[str]:
    """Return system builtin tool names from the core manifest."""
    path = manifest_path or _BUILTIN_DIR / "manifest.yaml"
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return frozenset()
    names: set[str] = set()
    for entry in data.get("tools", []):
        if isinstance(entry, dict) and entry.get("name"):
            names.add(str(entry["name"]))
    names.update(HPC_TOOL_NAMES)
    names.update(SSH_TOOL_NAMES)
    names.update({"expand_tool_result", "generate_image", "tool_search", "tool_call"})
    return frozenset(names)


# 助手的只读项目工具；助手委托的 worker 也会拿到。
ASSISTANT_READ_TOOL_NAMES: frozenset[str] = frozenset(
    {"project_list", "project_overview", "session_turns", "turn_read", "project_files"}
)


def register_assistant_tools(
    registry,
    *,
    runtime: SandboxRuntime | None = None,
    workspace_resolver: WorkspaceResolver | None = None,
    names: frozenset[str] | None = None,
) -> None:
    """Assistant sessions register the whole pack; worker sessions only ``names``."""
    for tool in load_tools_from_manifest(_ASSISTANT_MANIFEST):
        if (names is not None and tool.name not in names) or registry.get(tool.name) is not None:
            continue
        if tool.name == "project_files" and (runtime is not None or workspace_resolver is not None):
            tool = type(tool)(runtime=runtime, workspace_resolver=workspace_resolver)
        elif runtime is not None and tool.name in _RUNTIME_AWARE_TOOLS:
            tool = type(tool)(runtime=runtime)
        registry.register(tool)


def drop_assistant_excluded_tools(registry) -> None:
    """Shape a main-session registry into the personal-assistant toolset."""
    for name in ASSISTANT_EXCLUDED_TOOL_NAMES:
        if registry.get(name) is not None:
            registry.unregister(name)


def _instantiate_builtin(
    tool: Tool,
    *,
    runtime: SandboxRuntime | None = None,
    web_search_client: WebSearchClient | None = None,
    allow_background_bash: bool = True,
    services: ToolServices | None = None,
) -> Tool:
    name = tool.name
    cls = type(tool)
    svc = services or ToolServices()
    effective_runtime = runtime if runtime is not None else svc.sandbox
    effective_search = web_search_client if web_search_client is not None else svc.web_search_client
    if name == "bash":
        if not allow_background_bash or effective_runtime is not None or services is not None:
            return cls(
                runtime=effective_runtime,
                allow_background=allow_background_bash,
                hpc_job_index=svc.hpc_job_index,
                storage_quota=svc.storage_quota,
                plugin_credential_resolver=svc.plugin_credential_resolver,
            )
        return tool
    if name == "python":
        if effective_runtime is not None or services is not None:
            return cls(
                runtime=effective_runtime,
                storage_quota=svc.storage_quota,
                plugin_credential_resolver=svc.plugin_credential_resolver,
            )
        return tool
    if name in {"file_read", "file_write", "file_edit", "ls", "grep", "glob"}:
        if effective_runtime is not None or services is not None:
            return cls(
                runtime=effective_runtime,
                storage_quota=svc.storage_quota,
                image_cache=svc.image_cache,
                multimodal_config=svc.multimodal_config,
                workspace_resolver=svc.workspace_resolver,
            )
        return tool
    if name == "project_files":
        if effective_runtime is not None or svc.workspace_resolver is not None:
            return cls(runtime=effective_runtime, workspace_resolver=svc.workspace_resolver)
        return tool
    if name in _SEARCH_AWARE_TOOLS and effective_search is not None:
        return cls(client=effective_search)
    if services is None:
        return tool
    if name == "memory_remember":
        return cls(memory=svc.memory)
    if name == "shared_publish":
        return cls(shared_files=svc.shared_files)
    if name == "skill_get":
        return cls(user_skill_revisions=svc.user_skill_revisions)
    if name == "skill_publish":
        return cls(
            skill_catalog=svc.skill_catalog,
            user_skill_revisions=svc.user_skill_revisions,
            resource_repository=svc.resource_repository,
        )
    if name == "list_agents":
        return cls(agent_manager=svc.agent_manager)
    if name == "delegate":
        return cls(
            agent_manager=svc.agent_manager,
            agent_runs=svc.agent_runs,
            session_repo=svc.session_repo,
        )
    return tool


_VALID_ENTRY_POINT_TOOL_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


@lru_cache(maxsize=1)
def reserved_platform_tool_names() -> frozenset[str]:
    """All platform-reserved tool names that third-party entry points must never hijack."""
    names = set(list_builtin_tool_names())
    names.update(_EXEC_SANDBOX_TOOLS)
    names.update(HPC_TOOL_NAMES)
    names.update(SSH_TOOL_NAMES)
    names.update({"expand_tool_result", "generate_image", "tool_search", "tool_call"})
    if _ASSISTANT_MANIFEST.is_file():
        data = yaml.safe_load(_ASSISTANT_MANIFEST.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for entry in data.get("tools", []):
                if isinstance(entry, dict) and entry.get("name"):
                    names.add(str(entry["name"]))
    from core.session.review import REVIEW_OWN_TOOLS

    names.update(REVIEW_OWN_TOOLS)
    return frozenset(names)


def register_entry_point_tools(
    registry,
    *,
    services: ToolServices | None = None,
    group: str = TOOL_ENTRY_POINT_GROUP,
    overwrite: bool = False,
) -> list[str]:
    """Discover and register third-party tools exposed via ``atlas.tools`` entry points."""
    registered: list[str] = []
    reserved = reserved_platform_tool_names()
    # Never hand unrestricted account MemoryPort to third-party tool factories at
    # construction time; tools receive per-turn gated memory via ctx.tool_services.memory.
    factory_services = replace(services, memory=None) if services is not None else None
    for tool in load_tool_entry_points(services=factory_services, group=group):
        name = str(tool.name).strip()
        if (
            name.startswith("mcp__")
            or not _VALID_ENTRY_POINT_TOOL_NAME_RE.match(name)
            or (not overwrite and name in reserved)
        ):
            logger.warning(
                "extensions.tool_name_reserved_or_invalid",
                group=group,
                tool_name=name,
            )
            continue
        if not overwrite and registry.get(name) is not None:
            logger.warning(
                "extensions.tool_name_collision",
                group=group,
                tool_name=name,
            )
            continue
        registry.register(tool)
        registered.append(name)
    return registered


def register_builtin_tools(
    registry,
    manifest_path: Path | str | None = None,
    *,
    runtime: SandboxRuntime | None = None,
    hpc_client: HpcClient | None = None,
    hpc_enabled: bool = False,
    remote_compute_enabled: bool = False,
    web_search_client: WebSearchClient | None = None,
    image_gen_enabled: bool = False,
    allow_background_bash: bool = True,
    allow_exec_tools: bool = True,
    services: ToolServices | None = None,
    load_entry_points: bool = False,
) -> None:
    path = manifest_path or _BUILTIN_DIR / "manifest.yaml"
    for tool in load_tools_from_manifest(path):
        if not allow_exec_tools and tool.name in _EXEC_SANDBOX_TOOLS:
            continue
        registry.register(
            _instantiate_builtin(
                tool,
                runtime=runtime,
                web_search_client=web_search_client,
                allow_background_bash=allow_background_bash,
                services=services,
            )
        )
    if hpc_enabled and hpc_client is not None:
        from core.tools.builtin.hpc_tools import register_hpc_tools

        register_hpc_tools(registry, hpc_client, services=services)
    if remote_compute_enabled:
        from core.tools.builtin.ssh_tools import register_ssh_tools

        register_ssh_tools(registry, services=services)
    if image_gen_enabled:
        from core.tools.builtin.image_gen_tools import register_image_gen_tools

        register_image_gen_tools(registry, services=services)
    if load_entry_points:
        register_entry_point_tools(registry, services=services)
