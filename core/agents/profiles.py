"""Platform built-in surface AgentProfiles (atlas, assistant, review).

Single source of truth so main chat, personal assistant, companion review, and
delegated sub-agents all compile through ``AgentRuntimeAssembler``.
"""

from __future__ import annotations

from core.agents.models import (
    MAIN_AGENT_ID,
    AgentProfile,
    McpBindingSpec,
    PermissionRule,
    SkillBindingSpec,
)
from core.session.review import REVIEW_FILE_TOOLS, REVIEW_OWN_TOOLS, REVIEW_SYSTEM_PROMPT
from core.tools.manifest_loader import ASSISTANT_EXCLUDED_TOOL_NAMES

ASSISTANT_AGENT_ID = "atlas_assistant"
REVIEW_AGENT_ID = "atlas_review"


def default_primary_profile(base: AgentProfile | None = None) -> AgentProfile:
    """Return the platform primary ``atlas`` profile, with a safe default fallback."""
    if base is not None:
        return base
    return AgentProfile(
        agent_id=MAIN_AGENT_ID,
        name="Atlas",
        role="main",
        role_kind="primary",
        category="main",
        instructions="",
        skill_binding=SkillBindingSpec(mode="catalog"),
    )


def assistant_profile(base: AgentProfile | None = None) -> AgentProfile:
    """Personal assistant surface profile: primary capabilities minus project-only compute tools."""
    primary = default_primary_profile(base)
    deny_rules = tuple(
        PermissionRule(
            domain="tool",
            pattern=name,
            effect="deny",
            reason="excluded on personal assistant surface",
        )
        for name in sorted(ASSISTANT_EXCLUDED_TOOL_NAMES)
    )
    return AgentProfile(
        agent_id=ASSISTANT_AGENT_ID,
        name="Personal Assistant",
        role="main",
        role_kind="primary",
        category="main",
        instructions="",
        tools=list(primary.tools),
        skills=list(primary.skills),
        skill_binding=primary.skill_binding or SkillBindingSpec(mode="catalog"),
        mcp_binding=primary.mcp_binding,
        permission_rules=(*primary.permission_rules, *deny_rules),
        approval_policy=primary.approval_policy,
        memory_access=primary.memory_access,
        limits=primary.limits,
    )


def review_profile() -> AgentProfile:
    """Companion review session profile: strict read-only tool allowlist, zero skills/MCP."""
    return AgentProfile(
        agent_id=REVIEW_AGENT_ID,
        name="Review Companion",
        role="internal",
        role_kind="internal",
        category="team_orchestration",
        instructions=REVIEW_SYSTEM_PROMPT,
        tools=[*REVIEW_FILE_TOOLS, *REVIEW_OWN_TOOLS],
        memory_access="none",
        skill_binding=SkillBindingSpec(mode="none"),
        mcp_binding=McpBindingSpec(mode="none"),
        permission_rules=(
            PermissionRule(
                domain="mcp",
                pattern="*",
                effect="deny",
                reason="companion review sessions cannot access MCP tools",
            ),
        ),
    )
