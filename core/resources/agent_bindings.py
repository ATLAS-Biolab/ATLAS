"""Project callable workers from ``agent_configs`` as resource-center bindings.

``agent_profile`` is a first-class catalog kind, but the
live roster lives in ``agent_configs`` (seeded workers), not
``resources.catalog.yaml``. Composer ``@`` and the resource center both
project the same workers so experts stay visible without a second SSOT.
"""

from __future__ import annotations

from collections.abc import Iterable

from core.agents.models import AgentConfig
from core.resources.models import ResourceBinding, ResourceScope, ResourceScopeType
from core.resources.official_catalog import (
    OfficialResourceTemplate,
    official_resource_id,
    official_template_to_binding,
)

AGENT_REF_PREFIX = "atlas-platform/agent:"


def platform_agent_ref(agent_id: str) -> str:
    return f"{AGENT_REF_PREFIX}{agent_id}"


def callable_workers(agents: Iterable[AgentConfig]) -> list[AgentConfig]:
    return [agent for agent in agents if agent.is_directly_delegatable]


def agent_config_to_template(agent: AgentConfig) -> OfficialResourceTemplate:
    blurb = (agent.description or agent.name).strip()
    return OfficialResourceTemplate(
        ref=platform_agent_ref(agent.agent_id),
        kind="agent_profile",
        name=agent.name,
        slug=agent.agent_id,
        version="1.0.0",
        description=blurb,
        config={
            "profile_id": agent.agent_id,
            "role_kind": agent.role_kind,
            "instructions": blurb,
            "tools": list(agent.tools),
            "skills": list(agent.skills),
        },
        tags=["agent"],
        category="agent",
    )


def agent_config_to_binding(agent: AgentConfig) -> ResourceBinding:
    binding = official_template_to_binding(agent_config_to_template(agent))
    if agent.scope == "user" and agent.created_by:
        return binding.model_copy(
            update={
                "scope": ResourceScope(
                    type=ResourceScopeType.USER,
                    user_id=agent.created_by,
                ),
                "origin": "local",
            }
        )
    return binding


def merge_agent_bindings(
    existing: list[ResourceBinding],
    agents: Iterable[AgentConfig],
    *,
    scope: ResourceScopeType,
) -> list[ResourceBinding]:
    """Prepend callable workers not already represented by slug."""
    wanted = "public" if scope == ResourceScopeType.PUBLIC else "user"
    covered = {binding.slug for binding in existing if binding.kind == "agent_profile"}
    extra: list[ResourceBinding] = []
    for agent in callable_workers(agents):
        if agent.scope != wanted or agent.agent_id in covered:
            continue
        extra.append(agent_config_to_binding(agent))
        covered.add(agent.agent_id)
    return [*extra, *existing]


def find_agent_binding(
    agents: Iterable[AgentConfig],
    resource_id: str,
) -> ResourceBinding | None:
    needle = resource_id.strip()
    if not needle:
        return None
    for agent in callable_workers(agents):
        ref_id = official_resource_id(platform_agent_ref(agent.agent_id))
        if agent.agent_id == needle or ref_id == needle:
            return agent_config_to_binding(agent)
    return None
