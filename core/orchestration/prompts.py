"""Compatibility facade for built-in orchestration prompts.

The unified prompt compiler and section definitions live in :mod:`core.prompts`.
This module preserves existing imports and static baseline constants while
delegating all compilation to :func:`core.prompts.compile_system_prompt`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from core.prompts import (
    ASSISTANT_SYSTEM_PROMPT,
    BASE_PLATFORM_RULES,
    DEFAULT_LANGUAGE,
    DEFERRED_TOOLS_DIRECTIVE,
    MAIN_SYSTEM_PROMPT,
    MUST_GET_SKILLS_DIRECTIVE,
    SUBAGENT_PLATFORM_RULES,
    VISION_CAPABILITY_NOTE,
    CompiledPrompt,
    PromptCapabilities,
    PromptCatalogs,
    PromptSpec,
    apply_vision_capability_note,
    assistant_default_capabilities,
    compaction_display_notice,
    compile_system_prompt,
    derive_capabilities,
    format_worker_agent_catalog,
    language_directive,
    max_iterations_directive,
    max_iterations_notice,
    render_runtime_context,
    session_context_directive,
    time_directive,
    title_prompt,
    wrap_system_reminder,
)
from core.prompts.directives import _CatalogAgent


def build_main_system_prompt(
    agents: Sequence[_CatalogAgent] | Iterable[_CatalogAgent] | None = None,
    *,
    skills_digest: str | None = None,
    capabilities: PromptCapabilities | None = None,
) -> str:
    """Assemble the main-session prompt via the unified STATIC -> DYNAMIC compiler."""
    caps = capabilities or PromptCapabilities.full_default()
    catalogs = PromptCatalogs(
        worker_catalog=format_worker_agent_catalog(agents or []),
        skills_catalog=(skills_digest or "").strip(),
    )
    return compile_system_prompt(PromptSpec.main(), caps, catalogs).render()


def build_assistant_system_prompt(
    agents: Sequence[_CatalogAgent] | Iterable[_CatalogAgent] | None = None,
    *,
    skills_digest: str | None = None,
    capabilities: PromptCapabilities | None = None,
) -> str:
    """Assemble the personal-assistant prompt via the unified STATIC -> DYNAMIC compiler."""
    caps = capabilities or assistant_default_capabilities()
    catalogs = PromptCatalogs(
        worker_catalog=format_worker_agent_catalog(agents or []),
        skills_catalog=(skills_digest or "").strip(),
    )
    return compile_system_prompt(PromptSpec.assistant(), caps, catalogs).render()


# Static baseline (no live catalog). Prefer PromptSpec + compile_system_prompt at runtime.
M4_AGENT_SYSTEM_PROMPT = build_main_system_prompt()

__all__ = [
    "ASSISTANT_SYSTEM_PROMPT",
    "BASE_PLATFORM_RULES",
    "CompiledPrompt",
    "DEFAULT_LANGUAGE",
    "DEFERRED_TOOLS_DIRECTIVE",
    "M4_AGENT_SYSTEM_PROMPT",
    "MAIN_SYSTEM_PROMPT",
    "MUST_GET_SKILLS_DIRECTIVE",
    "PromptCapabilities",
    "PromptCatalogs",
    "PromptSpec",
    "SUBAGENT_PLATFORM_RULES",
    "VISION_CAPABILITY_NOTE",
    "apply_vision_capability_note",
    "build_assistant_system_prompt",
    "build_main_system_prompt",
    "compaction_display_notice",
    "compile_system_prompt",
    "derive_capabilities",
    "format_worker_agent_catalog",
    "language_directive",
    "max_iterations_directive",
    "max_iterations_notice",
    "render_runtime_context",
    "session_context_directive",
    "time_directive",
    "title_prompt",
    "wrap_system_reminder",
]
