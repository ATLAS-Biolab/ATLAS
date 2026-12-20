"""Agent configuration REST routes (unified AgentProfile SSOT)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from core.agents.models import (
    INHERIT_TOOLS_WILDCARD,
    MAIN_AGENT_CATEGORY,
    MAIN_AGENT_ID,
    AgentConfig,
    AgentLimits,
    McpBindingSpec,
    PermissionRule,
    SkillBindingSpec,
    can_bind_private_agent_skills,
    category_to_role_kind,
    role_kind_to_category,
)
from core.agents.repository import AgentConfigRepository
from core.agents.tool_groups import (
    SUBAGENT_EXCLUDED_TOOLS,
    TOOL_GROUP_DESCRIPTIONS,
    TOOL_GROUPS,
    forbidden_user_agent_tools,
)
from core.auth.models import is_admin_role
from core.resources.models import ResourceScope, ResourceScopeType
from core.skills import load_skills
from core.skills.agent_skills import list_agent_skills, load_agent_skills_by_ids
from core.skills.models import SkillRef
from core.tools.manifest_loader import list_builtin_tool_names
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from apps.web_api.auth_deps import require_user

router = APIRouter(prefix="/api/agents", tags=["agents"])

_PUBLIC_SELECTABLE_GROUPS = (
    "group:workspace_read",
    "group:workspace_write",
    "group:compute_light",
    "group:compute_shell",
    "group:web_research",
)


# ── Tool & capability options ───────────────────────────────────────────────


def _collect_tool_options(container: Any) -> tuple[list[dict[str, str]], list[str]]:
    builtin_names = set(list_builtin_tool_names())
    tools: list[dict[str, str]] = []
    seen: set[str] = set()
    for tool in container.tool_registry.list():
        name = tool.name
        if name in SUBAGENT_EXCLUDED_TOOLS or name in seen:
            continue
        seen.add(name)
        tools.append(
            {
                "value": name,
                "label": name,
                "description": getattr(tool, "description", "") or "",
                "source": "builtin",
            }
        )
    return tools, sorted(builtin_names)


def _tool_group_options() -> list[dict[str, Any]]:
    return [
        {
            "value": gid,
            "label": gid,
            "description": TOOL_GROUP_DESCRIPTIONS.get(gid, ""),
            "members": sorted(TOOL_GROUPS[gid]),
        }
        for gid in _PUBLIC_SELECTABLE_GROUPS
        if gid in TOOL_GROUPS
    ]


@router.get("/tools/options")
async def list_tool_options(
    request: Request,
    user=Depends(require_user),
):
    """Return available tools & tool groups for agent configuration."""
    del user
    container = request.app.state.container
    tools, builtin_names = _collect_tool_options(container)
    return {
        "tools": tools,
        "builtin_names": builtin_names,
        "tool_groups": _tool_group_options(),
    }


@router.get("/capabilities/options")
async def list_capability_options(
    request: Request,
    user=Depends(require_user),
):
    """Unified capability picker options: tool_groups, tools, skills, and MCP servers."""
    _, user_obj = user
    user_id = str(user_obj.id)
    container = request.app.state.container
    tools, builtin_names = _collect_tool_options(container)

    from apps.web_api.skill_io import run_skill_io

    root = str(container.filesystem.storage_root)
    if getattr(container, "skill_catalog", None) is not None:
        from core.skills.visibility import resolve_user_visible_skills

        visible_skills = await resolve_user_visible_skills(
            root,
            catalog_repo=container.skill_catalog,
            prefs_repo=getattr(container, "user_skill_prefs", None),
            community_repo=getattr(container, "community_skills", None),
            user_id=user_id,
        )
    else:
        visible_skills = await run_skill_io(load_skills, root, user_id=user_id)
    skills: list[dict[str, str]] = []
    seen_skill_ids: set[str] = set()
    public_visible_ids = {s.skill_id for s in visible_skills}
    if is_admin_role(user_obj.role):
        agent_only = await run_skill_io(list_agent_skills, root)
        for s in agent_only:
            if s.skill_id in public_visible_ids:
                continue
            seen_skill_ids.add(s.skill_id)
            skills.append(
                {
                    "value": s.skill_id,
                    "label": s.name,
                    "description": s.description,
                    "layer": "agent",
                }
            )
    for s in visible_skills:
        if s.skill_id in seen_skill_ids:
            continue
        seen_skill_ids.add(s.skill_id)
        skills.append(
            {
                "value": s.skill_id,
                "label": s.name,
                "description": s.description,
                "layer": str(getattr(s, "layer", "") or "platform"),
            }
        )

    from core.resources.mcp_spec import resolve_mcp_binding

    mcp_servers: list[dict[str, Any]] = []
    seen_slugs: set[str] = set()
    for scope in (
        ResourceScope(type=ResourceScopeType.PUBLIC),
        ResourceScope(type=ResourceScopeType.USER, user_id=user_id),
    ):
        for binding in await container.resources.list_for_scope(scope, enabled_only=True):
            mcp_binding = resolve_mcp_binding(binding)
            if mcp_binding is None or mcp_binding.slug in seen_slugs:
                continue
            seen_slugs.add(mcp_binding.slug)
            mcp_servers.append(
                {
                    "value": mcp_binding.slug,
                    "label": mcp_binding.name,
                    "description": str(
                        (binding.config or {}).get("description")
                        or (mcp_binding.config or {}).get("description")
                        or ""
                    ),
                    "scope": mcp_binding.scope.type.value,
                }
            )

    return {
        "tool_groups": _tool_group_options(),
        "tools": tools,
        "builtin_names": builtin_names,
        "skills": skills,
        "mcp_servers": mcp_servers,
    }


# ── Pydantic DTOs ──────────────────────────────────────────────────────────

_PUBLIC_AGENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def _resolve_public_agent_id(explicit_id: str | None, name: str) -> str:
    cleaned = (explicit_id or "").strip()
    if cleaned:
        if ".." in cleaned or not _PUBLIC_AGENT_ID_RE.match(cleaned):
            raise HTTPException(
                status_code=400,
                detail=(
                    "invalid agent_id: must start with an alphanumeric character and "
                    "contain only letters, digits, '.', '_', '-' without '..'"
                ),
            )
        return cleaned
    slug = re.sub(r"[^a-z0-9._-]+", "_", name.strip().lower()).strip("._-")
    while ".." in slug:
        slug = slug.replace("..", "_")
    slug = slug[:100].strip("._-")
    if slug and _PUBLIC_AGENT_ID_RE.match(slug):
        return slug
    return f"agent_{uuid4().hex[:8]}"


class AgentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    instructions: str = Field(min_length=1, max_length=64_000)
    description: str = Field(default="", max_length=500)
    tools: list[str] = Field(default_factory=list, max_length=128)
    skills: list[str] = Field(default_factory=list, max_length=128)
    scope: str = Field(default="user", pattern="^(public|user)$")
    category: str = Field(
        default="worker",
        pattern="^(worker|team_member|team_orchestration)$",
    )
    role_kind: str | None = Field(
        default=None,
        pattern="^(specialist|generic|team_member|internal)$",
    )
    runtime_kind: str = Field(default="local", pattern="^(local|remote_a2a)$")
    remote_config: dict[str, Any] = Field(default_factory=dict)
    approval_policy: str = Field(default="bubble", pattern="^(bubble|auto_deny)$")
    memory_access: str | None = Field(default=None, pattern="^(none|read_only|read_write)$")
    skill_binding: dict[str, Any] | None = None
    mcp_binding: dict[str, Any] | None = None
    permission_rules: list[dict[str, Any]] = Field(default_factory=list, max_length=128)
    agent_id: str | None = Field(default=None, max_length=100)
    model: str | None = Field(default=None, description="锁定模型 id；None 走自动路由")
    thinking_enabled: bool | None = Field(
        default=None, description="锁定模型的思考开关；None 跟随目录默认"
    )
    thinking_effort: str | None = Field(
        default=None, description="锁定模型的思考强度；空/None 跟随目录默认"
    )


class AgentUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    instructions: str | None = Field(default=None, min_length=1, max_length=64_000)
    tools: list[str] | None = Field(default=None, max_length=128)
    skills: list[str] | None = Field(default=None, max_length=128)
    is_active: bool | None = None
    role_kind: str | None = Field(
        default=None,
        pattern="^(primary|specialist|generic|team_member|internal)$",
    )
    runtime_kind: str | None = Field(default=None, pattern="^(local|remote_a2a)$")
    remote_config: dict[str, Any] | None = None
    approval_policy: str | None = Field(default=None, pattern="^(bubble|auto_deny)$")
    memory_access: str | None = Field(default=None, pattern="^(none|read_only|read_write)$")
    skill_binding: dict[str, Any] | None = None
    mcp_binding: dict[str, Any] | None = None
    permission_rules: list[dict[str, Any]] | None = Field(default=None, max_length=128)
    model: str | None = Field(default=None, description="锁定模型 id；空字符串恢复自动路由")
    thinking_enabled: bool | None = Field(default=None, description="思考开关；null 恢复目录默认")
    thinking_effort: str | None = Field(default=None, description="思考强度；空字符串恢复目录默认")


# ── Helpers ─────────────────────────────────────────────────────────────────


def _get_repo(request: Request) -> AgentConfigRepository:
    return request.app.state.container.agent_repo


def _normalize_tool_list(tools: list[str]) -> list[str]:
    return [str(item).strip() for item in tools if str(item).strip()]


def _normalize_skill_list(skills: list[str]) -> list[str]:
    return [str(item).strip() for item in skills if str(item).strip()]


async def _assert_no_private_agent_skills(request: Request, skill_ids: Any) -> None:
    """Reject binding private ``skills/agents/`` packages on user agents or the main agent."""
    from core.skills.paths import locate_platform_skill_dir

    from apps.web_api.skill_io import run_skill_io

    wanted = [rid for raw in skill_ids if (rid := SkillRef.parse(str(raw)).resource_id)]
    if not wanted:
        return
    root = str(request.app.state.container.filesystem.storage_root)

    def _find_private_only() -> list[str]:
        hits = load_agent_skills_by_ids(root, wanted)
        # Never block a legitimate public platform skill if a manual folder shares its id.
        return [sid for sid in hits if locate_platform_skill_dir(root, sid) is None]

    if await run_skill_io(_find_private_only):
        raise HTTPException(
            status_code=400,
            detail="private agent skills can only be bound to admin-managed subagents",
        )


def _normalize_agent_llm(
    model: str | None,
    thinking_enabled: bool | None,
    thinking_effort: str | None,
) -> tuple[str | None, bool | None, str | None]:
    locked = (model or "").strip() or None
    if not locked:
        return None, None, None
    effort = (thinking_effort or "").strip().lower() or None
    return locked, thinking_enabled, effort


def _write_thinking_fields(fields: dict[str, Any], body: AgentUpdateRequest) -> None:
    if "thinking_enabled" in body.model_fields_set:
        fields["thinking_enabled"] = (
            None if body.thinking_enabled is None else int(body.thinking_enabled)
        )
    if "thinking_effort" in body.model_fields_set:
        fields["thinking_effort"] = (body.thinking_effort or "").strip().lower() or None


def _normalize_main_extra_tools(tools: list[str]) -> list[str]:
    builtins = list_builtin_tool_names()
    cleaned: list[str] = []
    for name in _normalize_tool_list(tools):
        if name == INHERIT_TOOLS_WILDCARD or name in builtins or name in SUBAGENT_EXCLUDED_TOOLS:
            continue
        if name not in cleaned:
            cleaned.append(name)
    return cleaned


async def _resolved_main_system_prompt(
    request: Request,
    agent: AgentConfig,
    *,
    user_id: str | None = None,
) -> str:
    """Final main-session prompt (code + live tenant-safe catalog + skills + platform rules)."""
    from apps.web_api.skill_io import run_skill_io

    container = request.app.state.container
    workers = await container.agent_catalog.list_visible(user_id, delegatable_only=True)
    root = str(container.filesystem.storage_root)
    catalog_kw = {}
    if hasattr(container, "_skills_catalog_kwargs"):
        catalog_kw = container._skills_catalog_kwargs()
    preloaded_skills = None
    if getattr(container, "skill_catalog", None) is not None:
        from core.skills.visibility import resolve_user_visible_skills

        preloaded_skills = await resolve_user_visible_skills(
            root,
            catalog_repo=container.skill_catalog,
            prefs_repo=getattr(container, "user_skill_prefs", None),
            community_repo=getattr(container, "community_skills", None),
            user_id=user_id,
        )

    def _build_main_prompt_sync() -> str:
        from core.prompts import (
            PromptCapabilities,
            PromptCatalogs,
            PromptSpec,
            compile_system_prompt,
            format_worker_agent_catalog,
        )
        from core.skills.catalog import resolve_skills_prompt

        skills_digest = resolve_skills_prompt(
            root,
            user_id=user_id,
            bound_specs=agent.skills,
            skills=preloaded_skills,
            **catalog_kw,
        )
        caps = (
            container.build_main_prompt_capabilities()
            if hasattr(container, "build_main_prompt_capabilities")
            else PromptCapabilities.full_default()
        )
        catalogs = PromptCatalogs(
            worker_catalog=format_worker_agent_catalog(workers),
            skills_catalog=(skills_digest or "").strip(),
        )
        return compile_system_prompt(PromptSpec.main(), caps, catalogs).render()

    return await run_skill_io(_build_main_prompt_sync)


async def _agent_to_dict(
    agent: AgentConfig,
    request: Request | None = None,
    *,
    user_id: str | None = None,
    is_admin: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "agent_id": agent.agent_id,
        "name": agent.name,
        "description": agent.description,
        "instructions": "" if agent.is_main else agent.instructions,
        "tools": agent.tools,
        "skills": agent.skills,
        "category": agent.category,
        "role_kind": agent.role_kind,
        "runtime_kind": agent.runtime_kind,
        "remote_config": dict(agent.remote_config),
        "approval_policy": agent.approval_policy,
        "memory_access": agent.memory_access,
        "skill_binding": agent.skill_binding.to_dict() if agent.skill_binding else None,
        "mcp_binding": agent.mcp_binding.to_dict(),
        "permission_rules": [rule.to_dict() for rule in agent.permission_rules],
        "scope": agent.scope,
        "model": agent.model,
        "thinking_enabled": agent.thinking_enabled,
        "thinking_effort": agent.thinking_effort,
        "created_by": agent.created_by,
        "is_active": agent.is_active,
        "created_at": agent.created_at.isoformat() if agent.created_at else None,
        "updated_at": agent.updated_at.isoformat() if agent.updated_at else None,
        "is_main": agent.is_main,
        "resolved_system_prompt": None,
    }
    if request is not None and agent.is_main and is_admin:
        payload["resolved_system_prompt"] = await _resolved_main_system_prompt(
            request, agent, user_id=user_id
        )
    return payload


def _parse_permission_rules(raw: list[dict[str, Any]]) -> tuple[PermissionRule, ...]:
    rules: list[PermissionRule] = []
    for item in raw:
        parsed = PermissionRule.from_raw(item)
        if parsed is None:
            raise HTTPException(status_code=400, detail=f"invalid permission rule: {item}")
        rules.append(parsed)
    return tuple(rules)


def _sync_public_cache(
    request: Request, agent: AgentConfig | None, *, deleted_id: str = ""
) -> None:
    """Update shared catalog cache ONLY for public profiles (TENANT-1)."""
    catalog = getattr(request.app.state.container, "agent_catalog", None)
    if catalog is None:
        return
    if deleted_id:
        catalog.remove_public(deleted_id)
        return
    if agent is not None and agent.scope == "public":
        if agent.is_active:
            catalog.upsert_public(agent)
        else:
            catalog.remove_public(agent.agent_id)


# ── Routes ──────────────────────────────────────────────────────────────────


@router.get("")
async def list_agents(
    request: Request,
    category: str | None = Query(
        None,
        description="Filter by legacy category: worker | team_member | team_orchestration | main | all",
    ),
    role_kind: str | None = Query(
        None,
        description="Filter by unified role_kind: primary | specialist | generic | team_member | internal | all",
    ),
    repo: AgentConfigRepository = Depends(_get_repo),
    user=Depends(require_user),
):
    """List visible agents (public + user's own).

    By default returns only directly delegatable agents (specialist + generic).
    Pass ``?category=all`` or ``?role_kind=all`` for Admin management views.
    """
    _, user_obj = user
    user_id = str(user_obj.id)
    is_admin = is_admin_role(user_obj.role)
    want_all = category == "all" or role_kind == "all"
    include_inactive = bool(is_admin and want_all)
    catalog = getattr(request.app.state.container, "agent_catalog", None)
    if catalog is not None:
        agents = await catalog.list_visible(user_id, include_inactive=include_inactive)
    else:
        agents = await repo.list_visible(user_id, include_inactive=include_inactive)
    if role_kind and role_kind != "all":
        agents = [a for a in agents if a.role_kind == role_kind]
    elif category and category != "all":
        agents = [a for a in agents if a.category == category]
    elif not want_all:
        agents = [a for a in agents if a.is_directly_delegatable]
    return {
        "agents": [
            await _agent_to_dict(a, request, user_id=user_id, is_admin=is_admin) for a in agents
        ],
    }


@router.get("/{agent_id}")
async def get_agent(
    agent_id: str,
    request: Request,
    repo: AgentConfigRepository = Depends(_get_repo),
    user=Depends(require_user),
):
    """Get a single agent by ID."""
    agent = await repo.find_by_id(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="agent not found")
    _, user_obj = user
    user_id = str(user_obj.id)
    is_admin = is_admin_role(user_obj.role)
    if agent.scope == "user" and agent.created_by != user_id:
        raise HTTPException(status_code=404, detail="agent not found")
    if agent.scope == "public" and not agent.is_active and not is_admin:
        raise HTTPException(status_code=404, detail="agent not found")
    return await _agent_to_dict(agent, request, user_id=user_id, is_admin=is_admin)


@router.post("", status_code=201)
async def create_agent(
    body: AgentCreateRequest,
    request: Request,
    repo: AgentConfigRepository = Depends(_get_repo),
    user=Depends(require_user),
):
    """Create a new agent profile (public for admin, user-scoped for regular users)."""
    _, user_obj = user
    user_id = str(user_obj.id)
    is_admin = is_admin_role(user_obj.role)

    if body.scope == "public" and not is_admin:
        raise HTTPException(status_code=403, detail="only admins can create public agents")

    effective_role = body.role_kind or category_to_role_kind(body.category)
    if effective_role in {"team_member", "internal"}:
        raise HTTPException(
            status_code=400,
            detail=f"role_kind='{effective_role}' is reserved for v1.5/v2 and not enabled yet",
        )

    if body.runtime_kind == "remote_a2a":
        raise HTTPException(
            status_code=400,
            detail="runtime_kind='remote_a2a' is reserved for v1.5/v2 and not enabled yet",
        )

    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="name must not be blank")
    instructions = body.instructions.strip()
    if not instructions:
        raise HTTPException(status_code=400, detail="instructions must not be blank")

    limits = AgentLimits()
    forbidden = forbidden_user_agent_tools(body.tools, role_kind=effective_role)
    if forbidden:
        raise HTTPException(status_code=400, detail=f"forbidden tools: {forbidden}")

    if body.scope == "public":
        agent_id = _resolve_public_agent_id(body.agent_id, name)
    else:
        agent_id = repo.new_user_agent_id(user_id, name)

    if agent_id == MAIN_AGENT_ID or body.category == MAIN_AGENT_CATEGORY:
        raise HTTPException(
            status_code=400,
            detail="main agent is system-seeded; edit the existing atlas agent instead",
        )

    if await repo.find_by_id(agent_id) is not None:
        raise HTTPException(status_code=409, detail=f"agent_id already exists: {agent_id}")

    now = datetime.now(UTC)
    model, thinking_enabled, thinking_effort = _normalize_agent_llm(
        body.model, body.thinking_enabled, body.thinking_effort
    )
    skill_binding = (
        SkillBindingSpec.from_raw(body.skill_binding)
        if body.skill_binding is not None
        else (
            SkillBindingSpec(mode="explicit", ids=tuple(_normalize_skill_list(body.skills)))
            if body.skills
            else SkillBindingSpec(mode="none", ids=())
        )
    )
    if skill_binding.mode == "catalog":
        raise HTTPException(
            status_code=400,
            detail="skill_binding.mode='catalog' is reserved for the primary agent",
        )
    if skill_binding.ids and not can_bind_private_agent_skills(
        scope=body.scope,
        is_primary=False,
        is_admin=is_admin_role(user_obj.role),
    ):
        await _assert_no_private_agent_skills(request, skill_binding.ids)
    mcp_binding = (
        McpBindingSpec.from_raw(body.mcp_binding)
        if body.mcp_binding is not None
        else McpBindingSpec()
    )
    rules = _parse_permission_rules(body.permission_rules)

    config = AgentConfig(
        agent_id=agent_id,
        name=name,
        instructions=instructions,
        description=body.description.strip(),
        tools=_normalize_tool_list(body.tools),
        skills=list(skill_binding.ids),
        category=body.category,
        role_kind=effective_role,  # type: ignore[arg-type]
        runtime_kind=body.runtime_kind,  # type: ignore[arg-type]
        remote_config=dict(body.remote_config),
        approval_policy=body.approval_policy,  # type: ignore[arg-type]
        memory_access=body.memory_access,  # type: ignore[arg-type]
        skill_binding=skill_binding,
        mcp_binding=mcp_binding,
        permission_rules=rules,
        limits=limits,
        scope=body.scope,
        model=model,
        thinking_enabled=thinking_enabled,
        thinking_effort=thinking_effort,
        created_by=None if body.scope == "public" else user_id,
        created_at=now,
        updated_at=now,
    )
    await repo.create(config)
    _sync_public_cache(request, config)
    return await _agent_to_dict(config, request, user_id=user_id, is_admin=is_admin)


@router.patch("/{agent_id}")
async def update_agent(
    agent_id: str,
    body: AgentUpdateRequest,
    request: Request,
    repo: AgentConfigRepository = Depends(_get_repo),
    user=Depends(require_user),
):
    """Update an agent profile. User agents stay strictly out of shared process cache."""
    _, user_obj = user
    user_id = str(user_obj.id)
    is_admin = is_admin_role(user_obj.role)
    existing = await repo.find_by_id(agent_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="agent not found")
    if not is_admin and (existing.scope != "user" or existing.created_by != user_id):
        raise HTTPException(status_code=404, detail="agent not found or not owned")
    if existing.is_main and not is_admin:
        raise HTTPException(status_code=403, detail="only admins can update the main agent")

    fields: dict[str, Any] = {}
    if body.name is not None:
        cleaned_name = body.name.strip()
        if not cleaned_name:
            raise HTTPException(status_code=400, detail="name must not be blank")
        fields["name"] = cleaned_name
    if body.description is not None:
        fields["description"] = body.description.strip()
    if body.instructions is not None:
        if existing.is_main:
            raise HTTPException(
                status_code=400,
                detail="main agent prompt is code-owned and cannot be updated",
            )
        cleaned_instructions = body.instructions.strip()
        if not cleaned_instructions:
            raise HTTPException(status_code=400, detail="instructions must not be blank")
        fields["instructions"] = cleaned_instructions

    target_role = body.role_kind or existing.role_kind or "specialist"
    if body.role_kind is not None:
        if existing.is_main and body.role_kind != "primary":
            raise HTTPException(status_code=400, detail="main agent role_kind cannot be changed")
        if not existing.is_main and body.role_kind == "primary":
            raise HTTPException(
                status_code=400,
                detail="only the system-seeded atlas agent can have role_kind=primary",
            )
        if body.role_kind in {"team_member", "internal"}:
            raise HTTPException(
                status_code=400,
                detail=f"role_kind='{body.role_kind}' is reserved for v1.5/v2 and not enabled yet",
            )
        fields["role_kind"] = body.role_kind
        fields["category"] = role_kind_to_category(body.role_kind)

    if body.tools is None and not existing.is_main and body.role_kind is not None:
        existing_forbidden = forbidden_user_agent_tools(existing.tools, role_kind=target_role)
        if existing_forbidden:
            raise HTTPException(
                status_code=400,
                detail=f"existing tools forbidden for updated policy: {existing_forbidden}",
            )

    if body.tools is not None:
        forbidden = (
            []
            if existing.is_main
            else forbidden_user_agent_tools(body.tools, role_kind=target_role)
        )
        if forbidden:
            raise HTTPException(status_code=400, detail=f"forbidden tools: {forbidden}")
        tools = (
            _normalize_main_extra_tools(body.tools)
            if existing.is_main
            else _normalize_tool_list(body.tools)
        )
        fields["tools"] = json.dumps(tools)
    if body.skill_binding is not None:
        sb = SkillBindingSpec.from_raw(body.skill_binding)
        if existing.is_main and sb.mode != "catalog":
            raise HTTPException(
                status_code=400, detail="main agent skill_binding.mode must remain 'catalog'"
            )
        if not existing.is_main and sb.mode == "catalog":
            raise HTTPException(
                status_code=400,
                detail="skill_binding.mode='catalog' is reserved for the primary agent",
            )
        if sb.ids and not can_bind_private_agent_skills(
            scope=existing.scope,
            is_primary=existing.is_main,
            is_admin=is_admin_role(user_obj.role),
        ):
            await _assert_no_private_agent_skills(request, sb.ids)
        fields["skill_binding"] = json.dumps(sb.to_dict())
        fields["skills"] = json.dumps(list(sb.ids))
    elif body.skills is not None:
        normalized_skills = _normalize_skill_list(body.skills)
        if normalized_skills and not can_bind_private_agent_skills(
            scope=existing.scope,
            is_primary=existing.is_main,
            is_admin=is_admin_role(user_obj.role),
        ):
            await _assert_no_private_agent_skills(request, normalized_skills)
        fields["skills"] = json.dumps(normalized_skills)
        cur_mode = existing.skill_binding.mode if existing.skill_binding is not None else "none"
        new_mode = (
            "catalog"
            if existing.is_main
            else (
                "explicit"
                if normalized_skills
                else ("none" if cur_mode != "catalog" else "catalog")
            )
        )
        sb = SkillBindingSpec(
            mode=new_mode,  # type: ignore[arg-type]
            ids=tuple(normalized_skills),
            preload=existing.skill_binding.preload if existing.skill_binding else False,
        )
        fields["skill_binding"] = json.dumps(sb.to_dict())
    if body.mcp_binding is not None:
        if existing.is_main:
            raise HTTPException(status_code=400, detail="main agent mcp_binding is session-managed")
        fields["mcp_binding"] = json.dumps(McpBindingSpec.from_raw(body.mcp_binding).to_dict())
    if body.permission_rules is not None:
        parsed_rules = _parse_permission_rules(body.permission_rules)
        fields["permission_rules"] = json.dumps([r.to_dict() for r in parsed_rules])
    if body.runtime_kind is not None:
        if body.runtime_kind == "remote_a2a":
            raise HTTPException(
                status_code=400,
                detail="runtime_kind='remote_a2a' is reserved for v1.5/v2 and not enabled yet",
            )
        fields["runtime_kind"] = body.runtime_kind
    if body.remote_config is not None:
        fields["remote_config"] = json.dumps(body.remote_config)
    if body.approval_policy is not None:
        if existing.is_main:
            raise HTTPException(status_code=400, detail="main agent approval_policy is fixed")
        fields["approval_policy"] = body.approval_policy
    if "memory_access" in body.model_fields_set:
        fields["memory_access"] = body.memory_access
    if body.is_active is not None:
        if existing.is_main and not body.is_active:
            raise HTTPException(status_code=400, detail="main agent cannot be deactivated")
        fields["is_active"] = int(body.is_active)
    if body.model is not None:
        if existing.is_main:
            raise HTTPException(status_code=400, detail="main agent model is session-managed")
        model = (body.model or "").strip() or None
        fields["model"] = model
        thinking_in_payload = (
            "thinking_enabled" in body.model_fields_set
            or "thinking_effort" in body.model_fields_set
        )
        if model is None or (model != existing.model and not thinking_in_payload):
            fields["thinking_enabled"] = None
            fields["thinking_effort"] = None
        elif thinking_in_payload:
            _write_thinking_fields(fields, body)
    elif "thinking_enabled" in body.model_fields_set or "thinking_effort" in body.model_fields_set:
        if existing.is_main:
            raise HTTPException(status_code=400, detail="main agent thinking is session-managed")
        if existing.model is None:
            fields["thinking_enabled"] = None
            fields["thinking_effort"] = None
        else:
            _write_thinking_fields(fields, body)

    if not fields:
        raise HTTPException(status_code=400, detail="no fields to update")
    updated = await repo.update(agent_id, **fields)
    _sync_public_cache(request, updated)
    return await _agent_to_dict(updated, request, user_id=user_id, is_admin=is_admin)


@router.delete("/{agent_id}", status_code=204)
async def delete_agent(
    agent_id: str,
    request: Request,
    repo: AgentConfigRepository = Depends(_get_repo),
    user=Depends(require_user),
):
    """Soft-delete (deactivate) an agent."""
    _, user_obj = user
    user_id = str(user_obj.id)
    is_admin = is_admin_role(user_obj.role)
    existing = await repo.find_by_id(agent_id)
    if existing is not None and existing.is_main:
        raise HTTPException(status_code=400, detail="main agent cannot be deleted")
    if is_admin:
        ok = await repo.deactivate_any(agent_id)
    else:
        ok = await repo.deactivate(agent_id, user_id=user_id)
    if not ok:
        raise HTTPException(status_code=404, detail="agent not found or not owned")
    _sync_public_cache(request, None, deleted_id=agent_id)
    return None
