"""Single source of truth for agent tool groups and delegated hard-deny guards."""

from __future__ import annotations

from collections.abc import Iterable

# Reusable tool groups for declarative AgentProfile.tools configuration.
TOOL_GROUPS: dict[str, frozenset[str]] = {
    "group:workspace_read": frozenset({"file_read", "ls", "grep", "glob"}),
    "group:workspace_write": frozenset({"file_write", "file_edit"}),
    "group:compute_light": frozenset({"python", "package_list"}),
    "group:compute_shell": frozenset({"bash"}),
    "group:web_research": frozenset({"web_search", "url_fetch"}),
    "group:assistant_read": frozenset(
        {"project_list", "project_overview", "session_turns", "turn_read", "project_files"}
    ),
}

TOOL_GROUP_DESCRIPTIONS: dict[str, str] = {
    "group:workspace_read": "只读工作区检索（file_read, ls, grep, glob）",
    "group:workspace_write": "工作区文件编辑（file_write, file_edit）",
    "group:compute_light": "轻量 Python 计算与环境查询（python, package_list）",
    "group:compute_shell": "沙箱命令行执行（bash）",
    "group:web_research": "公网搜索与网页读取（web_search, url_fetch）",
    "group:assistant_read": (
        "个人助手跨项目只读查询（project_list, project_overview, session_turns, "
        "turn_read, project_files）"
    ),
}

# Delegation tools are strictly reserved for primary (depth 0) agents; nested delegation is retired.
NESTED_DELEGATION_TOOLS: frozenset[str] = frozenset(
    {"delegate", "list_agents", "call_agent", "call_subagent"}
)

# Tools always blocked for non-primary agents (single source of truth across runtime, API & UI).
DELEGATED_HARD_DENY_TOOLS: frozenset[str] = frozenset(
    {
        # Delegation
        "delegate",
        "list_agents",
        # Main-session interactive / UI tools
        "ask_user",
        "emit_artifact",
        # Main-session todo / personal memory / project write / shared publish / scaffold
        "todo_write",
        "memory_remember",
        "dream_loops",
        "project_create",
        "project_dispatch",
        "shared_publish",
        "skill_publish",
        # Heavy external compute (HPC / remote SSH) & image generation stay on primary agent
        "hpc_list",
        "hpc_detail",
        "hpc_submit",
        "hpc_status",
        "hpc_cancel",
        "ssh_hosts",
        "ssh_exec",
        "ssh_submit",
        "ssh_job",
        "ssh_sync",
        "generate_image",
    }
)

# Skill tools controlled by SkillBindingSpec (not blindly hardcoded into DELEGATED_HARD_DENY_TOOLS).
SKILL_SURFACE_TOOLS: frozenset[str] = frozenset({"skill_get", "skill_search"})

# Unified exclusion set for non-primary agent specs and Admin/user tool pickers.
SUBAGENT_EXCLUDED_TOOLS: frozenset[str] = DELEGATED_HARD_DENY_TOOLS | SKILL_SURFACE_TOOLS


def expand_tool_specs(specs: Iterable[str]) -> set[str]:
    """Expand tool declarations into bare tool names.

    Supported spec formats:
    - ``*``                   → inherit-caller wildcard (handled by assembler, skipped here)
    - ``group:<name>``        → expands via ``TOOL_GROUPS``
    - ``<tool_name>``         → bare platform tool name
    """
    tool_names: set[str] = set()
    for raw in specs:
        token = str(raw or "").strip()
        if not token or token == "*":
            continue
        if token in TOOL_GROUPS:
            tool_names.update(TOOL_GROUPS[token])
            continue
        tool_names.add(token)
    return tool_names


def is_hard_denied_for_delegated(
    tool_name: str,
    *,
    role_kind: str,
    depth: int = 1,
    in_team_run: bool = False,
) -> bool:
    """Return True if *tool_name* is hard-denied by platform governance for this role/depth."""
    del in_team_run
    # Single-level delegation is unconditional: no non-primary or depth >= 1 agent may delegate.
    if tool_name in NESTED_DELEGATION_TOOLS and (role_kind != "primary" or depth >= 1):
        return True
    if role_kind in {"primary", "internal"}:
        return False
    return tool_name in DELEGATED_HARD_DENY_TOOLS


def forbidden_user_agent_tools(
    tools: Iterable[str],
    *,
    role_kind: str = "specialist",
) -> list[str]:
    """Return tools forbidden in user/Admin-configured non-primary agent specs."""
    expanded = expand_tool_specs(tools)
    forbidden: list[str] = []
    for name in sorted(expanded):
        if name in SKILL_SURFACE_TOOLS:
            forbidden.append(name)
            continue
        if is_hard_denied_for_delegated(name, role_kind=role_kind, depth=1):
            forbidden.append(name)
    return forbidden
