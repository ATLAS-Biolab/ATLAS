"""Deterministic prompt adapter for AgentProfile roles.

Delegates all assembly to :mod:`core.prompts.compiler` so primary, delegated,
and internal agents share one canonical ``STATIC -> DYNAMIC`` compiler with zero
duplicate assembly logic. Dynamic per-run task instructions live in the first
user message to keep system prompts stable for KV-cache sharing across siblings.
"""

from __future__ import annotations

from typing import Any

from core.agents.models import AgentProfile
from core.prompts import (
    PromptCapabilities,
    PromptCatalogs,
    PromptSpec,
    compile_system_prompt,
)

_DEFAULT_SUBAGENT_CAPABILITIES = PromptCapabilities(
    tool_names=frozenset({"file_read"}),
    is_member_workspace=True,
    is_user_chat=False,
)

_DEFAULT_INTERNAL_CAPABILITIES = PromptCapabilities(
    tool_names=frozenset(),
    is_member_workspace=False,
    is_user_chat=False,
)


def prompt_spec_for_profile(
    agent: AgentProfile,
    *,
    preloaded_skills: str = "",
) -> PromptSpec:
    """Map an ``AgentProfile`` cleanly onto a declarative ``PromptSpec``."""
    if agent.agent_id == "atlas_assistant":
        return PromptSpec.assistant()
    if agent.is_primary:
        return PromptSpec.main()
    if agent.role_kind == "internal":
        return PromptSpec.dedicated(agent.instructions.strip())
    return PromptSpec.subagent(
        agent.name,
        agent.instructions.strip(),
        preloaded_skills=preloaded_skills.strip(),
    )


class PromptComposer:
    """Deterministic system prompt assembly for every AgentProfile."""

    def compose(
        self,
        agent: AgentProfile,
        role: Any = None,
        *,
        worker_catalog: str = "",
        skills_digest: str | None = None,
        preloaded_skills: str = "",
        skills_mode: str | None = None,
        capabilities: PromptCapabilities | None = None,
    ) -> str:
        """Assemble the stable system prompt for *agent* via ``compile_system_prompt``.

        *role* is kept as an optional ignored parameter solely so legacy test
        callers do not raise TypeError; instructions are NEVER duplicated.
        """
        del role
        effective_skills_mode = (
            skills_mode
            if skills_mode is not None
            else (agent.skill_binding.mode if agent.skill_binding is not None else "none")
        )
        effective_preloaded = ""
        effective_digest = ""
        if agent.is_primary:
            effective_digest = (skills_digest or "").strip()
        elif effective_skills_mode != "none":
            if preloaded_skills.strip():
                effective_preloaded = preloaded_skills.strip()
            elif skills_digest and skills_digest.strip():
                effective_digest = skills_digest.strip()

        spec = prompt_spec_for_profile(agent, preloaded_skills=effective_preloaded)
        if capabilities is not None:
            caps = capabilities
        elif agent.is_primary:
            caps = PromptCapabilities.full_default()
        elif agent.role_kind == "internal":
            caps = _DEFAULT_INTERNAL_CAPABILITIES
        else:
            caps = _DEFAULT_SUBAGENT_CAPABILITIES

        catalogs = PromptCatalogs(
            worker_catalog=worker_catalog.strip(),
            skills_catalog=effective_digest,
        )
        return compile_system_prompt(spec, caps, catalogs).render()


def build_delegated_user_message(
    task: str,
    *,
    runtime_context: str = "",
) -> str:
    """Build the first user turn for a delegated run (keeps system_prompt cacheable)."""
    body = task.strip()
    rt = runtime_context.strip()
    if not rt:
        return body
    return f"{body}\n\n{rt}"
