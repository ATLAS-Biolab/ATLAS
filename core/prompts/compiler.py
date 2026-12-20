"""Unified deterministic system-prompt compiler (Single Source of Truth).

Compiles Main, Personal Assistant, Delegated Subagent, and Dedicated (Review /
internal / raw) prompts through ONE sequential pure function with strict
``Zone 1 STATIC -> Zone 2 DYNAMIC`` prefix-cache ordering and truthful
``(Surface x Capabilities)`` gating.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from core.prompts.assistant_rules import (
    ASSISTANT_DISPATCH,
    ASSISTANT_SOUL_AND_VALUES,
    ASSISTANT_VOICE,
    render_assistant_evidence_deliverables,
    render_assistant_partnership,
    render_assistant_projects,
    render_assistant_scope_and_triage,
    render_assistant_workspace_tools_safety,
)
from core.prompts.directives import (
    DEFERRED_TOOLS_DIRECTIVE,
    MUST_GET_SKILLS_DIRECTIVE,
    VISION_CAPABILITY_NOTE,
    render_runtime_context,
)
from core.prompts.shared_rules import (
    MAIN_IDENTITY,
    render_core_principles,
    render_output_deliverables,
    render_tools_workflow,
    render_workspace_env,
)
from core.prompts.subagent_rules import (
    SUBAGENT_PLATFORM_RULES,
    render_subagent_platform_rules,
)

PromptSurface = Literal["main", "assistant", "subagent", "dedicated"]

_SANDBOX_TOOLS = frozenset({"bash", "python"})
_WORKSPACE_FILE_TOOLS = frozenset({"file_read", "file_write", "file_edit", "ls", "grep", "glob"})
_SHARED_READ_TOOLS = frozenset({"file_read", "ls", "grep", "glob", "bash", "python"})
_WEB_TOOLS = frozenset({"web_search", "url_fetch"})
_ASSISTANT_READ_TOOLS = frozenset(
    {"project_list", "project_overview", "session_turns", "turn_read", "project_files"}
)


@dataclass(frozen=True)
class PromptSpec:
    """Declarative prompt recipe — zero boolean flags, zero dual truth."""

    surface: PromptSurface
    agent_name: str = ""
    instructions: str = ""
    preloaded_skills: str = ""
    raw_prompt: str = ""

    @classmethod
    def main(cls) -> PromptSpec:
        return cls(surface="main")

    @classmethod
    def assistant(cls) -> PromptSpec:
        return cls(surface="assistant")

    @classmethod
    def subagent(
        cls,
        name: str,
        instructions: str,
        *,
        preloaded_skills: str = "",
    ) -> PromptSpec:
        return cls(
            surface="subagent",
            agent_name=name,
            instructions=instructions,
            preloaded_skills=preloaded_skills,
        )

    @classmethod
    def dedicated(cls, raw_prompt: str) -> PromptSpec:
        return cls(surface="dedicated", raw_prompt=raw_prompt)


@dataclass(frozen=True)
class PromptCapabilities:
    """Truthful runtime capabilities derived from final tools + scope + ports + model."""

    tool_names: frozenset[str]
    has_background_bash: bool = False
    is_member_workspace: bool = False
    is_user_chat: bool = True
    memory_enabled: bool = False
    memory_writable: bool = True
    image_gen_enabled: bool = False
    must_get_skills: bool = False
    accepts_images: bool = False

    @classmethod
    def full_default(cls) -> PromptCapabilities:
        """All-enabled baseline for static preview/compat constants."""
        return cls(
            tool_names=frozenset(
                {
                    "bash",
                    "python",
                    "package_list",
                    "file_read",
                    "file_write",
                    "file_edit",
                    "ls",
                    "grep",
                    "glob",
                    "web_search",
                    "url_fetch",
                    "delegate",
                    "hpc_list",
                    "hpc_detail",
                    "hpc_submit",
                    "shared_publish",
                    "todo_write",
                    "memory_remember",
                    "generate_image",
                    "emit_artifact",
                    "ask_user",
                    "skill_get",
                    "project_list",
                    "project_overview",
                    "session_turns",
                    "turn_read",
                    "project_files",
                    "project_create",
                    "project_dispatch",
                    "dream_loops",
                }
            ),
            has_background_bash=True,
            is_member_workspace=True,
            is_user_chat=True,
            memory_enabled=True,
            image_gen_enabled=True,
            must_get_skills=False,
            accepts_images=False,
        )

    @property
    def has_sandbox(self) -> bool:
        return bool(self.tool_names & _SANDBOX_TOOLS)

    @property
    def has_workspace_file_tools(self) -> bool:
        return bool(self.tool_names & _WORKSPACE_FILE_TOOLS)

    @property
    def has_web_tools(self) -> bool:
        return bool(self.tool_names & _WEB_TOOLS)

    @property
    def has_package_list(self) -> bool:
        return "package_list" in self.tool_names

    @property
    def has_hpc_submit(self) -> bool:
        return "hpc_submit" in self.tool_names

    @property
    def can_read_shared(self) -> bool:
        return self.is_member_workspace and bool(self.tool_names & _SHARED_READ_TOOLS)

    @property
    def can_publish_shared(self) -> bool:
        return self.is_member_workspace and "shared_publish" in self.tool_names

    @property
    def has_delegate(self) -> bool:
        return "delegate" in self.tool_names

    @property
    def has_todo(self) -> bool:
        return self.is_user_chat and "todo_write" in self.tool_names

    @property
    def has_memory(self) -> bool:
        return self.is_user_chat and self.memory_enabled and "memory_remember" in self.tool_names

    @property
    def can_write_memory(self) -> bool:
        return self.has_memory and self.memory_writable

    @property
    def has_image_gen(self) -> bool:
        return self.image_gen_enabled and "generate_image" in self.tool_names

    @property
    def has_emit_artifact(self) -> bool:
        return "emit_artifact" in self.tool_names

    @property
    def has_ask_user(self) -> bool:
        return "ask_user" in self.tool_names

    @property
    def has_skill_get(self) -> bool:
        return "skill_get" in self.tool_names

    @property
    def has_deferred_tools(self) -> bool:
        return "tool_search" in self.tool_names and "tool_call" in self.tool_names

    @property
    def has_assistant_read(self) -> bool:
        return bool(self.tool_names & _ASSISTANT_READ_TOOLS)

    @property
    def has_assistant_dispatch(self) -> bool:
        return "project_dispatch" in self.tool_names

    @property
    def has_dream_loops(self) -> bool:
        return "dream_loops" in self.tool_names

    @property
    def can_view_images(self) -> bool:
        return self.accepts_images and "file_read" in self.tool_names


@dataclass(frozen=True)
class PromptCatalogs:
    """Turn-level dynamic catalogs & locale (Zone 2 DYNAMIC)."""

    language: str | None = None
    include_session_titles: bool = True
    current_date: str = ""
    weekday: str = ""
    worker_catalog: str = ""
    installed_plugins: str = ""
    skills_catalog: str = ""


@dataclass(frozen=True)
class CompiledPrompt:
    """Immutable compiled system prompt with explicit STATIC / DYNAMIC split."""

    static_sections: tuple[tuple[str, str], ...]
    dynamic_sections: tuple[tuple[str, str], ...]
    vision_note_enabled: bool = False

    @property
    def static_text(self) -> str:
        return "\n\n".join(text for _, text in self.static_sections if text)

    @property
    def dynamic_text(self) -> str:
        return "\n\n".join(text for _, text in self.dynamic_sections if text)

    def render(self) -> str:
        parts = [text for _, text in (*self.static_sections, *self.dynamic_sections) if text]
        return "\n\n".join(parts)

    def with_vision(self, enabled: bool) -> CompiledPrompt:
        """Re-project the trailing vision capability note cleanly without string slicing."""
        if bool(enabled) == self.vision_note_enabled:
            return self
        filtered = tuple(
            (sid, text) for sid, text in self.dynamic_sections if sid != "vision_capability_note"
        )
        if enabled:
            filtered = (*filtered, ("vision_capability_note", VISION_CAPABILITY_NOTE))
        return CompiledPrompt(
            static_sections=self.static_sections,
            dynamic_sections=filtered,
            vision_note_enabled=bool(enabled),
        )

    def with_installed_plugins(self, installed_plugins: str) -> CompiledPrompt:
        """Re-project the ``installed_plugins`` section cleanly (e.g. after compaction)."""
        return self._with_dynamic_section(
            "installed_plugins",
            installed_plugins.strip(),
            after=frozenset({"runtime_context", "worker_catalog"}),
        )

    def with_skills_catalog(self, skills_catalog: str) -> CompiledPrompt:
        """Re-project the ``skills_catalog`` section cleanly (e.g. after compaction)."""
        return self._with_dynamic_section(
            "skills_catalog",
            skills_catalog.strip(),
            after=frozenset({"runtime_context", "worker_catalog", "installed_plugins"}),
        )

    def _with_dynamic_section(
        self,
        section_id: str,
        cleaned: str,
        *,
        after: frozenset[str],
    ) -> CompiledPrompt:
        without = [(sid, text) for sid, text in self.dynamic_sections if sid != section_id]
        if cleaned:
            insert_at = 0
            for idx, (sid, _) in enumerate(without):
                if sid in after:
                    insert_at = idx + 1
            without.insert(insert_at, (section_id, cleaned))
        return CompiledPrompt(
            static_sections=self.static_sections,
            dynamic_sections=tuple(without),
            vision_note_enabled=self.vision_note_enabled,
        )


def _tool_supports_background_bash(tool: Any) -> bool:
    """Inspect a mounted bash tool instance/schema for run_in_background support."""
    flag = getattr(tool, "_allow_background", None)
    if isinstance(flag, bool):
        return flag
    get_schema = getattr(tool, "get_schema", None)
    if callable(get_schema):
        try:
            schema = get_schema() or {}
            props = schema.get("properties") if isinstance(schema, dict) else None
            if isinstance(props, dict):
                return "run_in_background" in props
        except Exception:
            return False
    return False


def derive_capabilities(
    tools: Iterable[Any],
    *,
    surface: PromptSurface,
    workspace_scope: Any = None,
    is_user_chat: bool = True,
    user_id: str = "",
    memory_port: Any = None,
    memory_access: str | None = None,
    image_gen_client: Any = None,
    image_catalog: Any = None,
    must_get_skills: bool = False,
    accepts_images: bool = False,
    images_rejected: bool = False,
) -> PromptCapabilities:
    """Derive truthful PromptCapabilities from actual mounted tools + scope + runtime ports."""
    tool_list = list(tools)
    names = frozenset(getattr(tool, "name", "") for tool in tool_list if getattr(tool, "name", ""))
    bash_tool = next((tool for tool in tool_list if getattr(tool, "name", "") == "bash"), None)
    has_bg_bash = (
        surface in {"main", "assistant"}
        and bash_tool is not None
        and _tool_supports_background_bash(bash_tool)
    )
    scope_kind = getattr(workspace_scope, "kind", None)
    is_member = scope_kind == "member"
    memory_ready = bool(
        memory_port is not None
        and str(user_id or "").strip()
        and is_user_chat
        and memory_access != "none"
    )
    memory_writable = memory_ready and memory_access != "read_only"
    image_gen_ready = bool(image_gen_client is not None and image_catalog is not None)
    return PromptCapabilities(
        tool_names=names,
        has_background_bash=has_bg_bash,
        is_member_workspace=is_member,
        is_user_chat=is_user_chat,
        memory_enabled=memory_ready,
        memory_writable=memory_writable,
        image_gen_enabled=image_gen_ready,
        must_get_skills=bool(must_get_skills),
        accepts_images=bool(accepts_images and not images_rejected),
    )


def _add(target: list[tuple[str, str]], section_id: str, text: str) -> None:
    cleaned = text.strip()
    if cleaned:
        target.append((section_id, cleaned))


def _compile_main_static(
    static: list[tuple[str, str]],
    caps: PromptCapabilities,
    *,
    include_must_get_skills: bool = False,
) -> None:
    """Compile Main Zone 1 STATIC into 5 clean blocks (1 identity + 4 macro chapters)."""
    _add(static, "identity", MAIN_IDENTITY)
    _add(static, "core_principles", render_core_principles(caps))
    _add(static, "workspace_env", render_workspace_env(caps))
    _add(
        static,
        "tools_workflow",
        render_tools_workflow(caps, include_must_get_skills=include_must_get_skills),
    )
    _add(static, "output_deliverables", render_output_deliverables(caps))


def _compile_assistant_static(
    static: list[tuple[str, str]],
    caps: PromptCapabilities,
    *,
    include_must_get_skills: bool = False,
) -> None:
    """Compile Personal Assistant Zone 1 STATIC (3 Soul + 3 Chief-of-Staff + 2 Base)."""
    _add(static, "soul_and_values", ASSISTANT_SOUL_AND_VALUES)
    _add(static, "partnership_memory_reach", render_assistant_partnership(caps))
    _add(static, "voice", ASSISTANT_VOICE)
    _add(static, "scope_and_triage", render_assistant_scope_and_triage(caps))
    if caps.has_assistant_read:
        _add(static, "reading_projects", render_assistant_projects(caps))
    if caps.has_assistant_dispatch:
        _add(static, "dispatching_projects", ASSISTANT_DISPATCH)
    _add(
        static,
        "workspace_tools_safety",
        render_assistant_workspace_tools_safety(
            caps, include_must_get_skills=include_must_get_skills
        ),
    )
    _add(static, "evidence_deliverables", render_assistant_evidence_deliverables(caps))


def _compile_subagent_static(
    static: list[tuple[str, str]],
    spec: PromptSpec,
    caps: PromptCapabilities,
    *,
    include_must_get_skills: bool = False,
) -> None:
    if spec.agent_name.strip():
        _add(static, "identity", f"You are {spec.agent_name.strip()}.")
    if spec.instructions.strip():
        _add(static, "instructions", spec.instructions)
    _add(
        static,
        "platform_rules",
        render_subagent_platform_rules(
            can_read_shared=caps.can_read_shared,
            has_assistant_read=caps.has_assistant_read,
            has_sandbox=caps.has_sandbox,
            has_package_list=caps.has_package_list,
            has_workspace_file_tools=caps.has_workspace_file_tools,
            has_skill_get=caps.has_skill_get,
            has_deferred_tools=caps.has_deferred_tools,
            include_must_get_skills=include_must_get_skills,
            has_web_tools=caps.has_web_tools,
        ),
    )
    if spec.preloaded_skills.strip():
        _add(static, "preloaded_skills", spec.preloaded_skills)


def compile_system_prompt(
    spec: PromptSpec,
    capabilities: PromptCapabilities,
    catalogs: PromptCatalogs | None = None,
) -> CompiledPrompt:
    """Compile any ATLAS agent surface into a structured STATIC -> DYNAMIC prompt."""
    cats = catalogs or PromptCatalogs()
    static: list[tuple[str, str]] = []
    dynamic: list[tuple[str, str]] = []

    want_must_get_skills = (
        capabilities.must_get_skills
        and capabilities.has_skill_get
        and not spec.preloaded_skills.strip()
    )

    # --- Zone 1: STATIC (globally stable prefix; zero per-turn / per-user churn) ---
    if spec.surface == "main":
        _compile_main_static(
            static,
            capabilities,
            include_must_get_skills=want_must_get_skills,
        )
    elif spec.surface == "assistant":
        _compile_assistant_static(
            static,
            capabilities,
            include_must_get_skills=want_must_get_skills,
        )
    elif spec.surface == "subagent":
        _compile_subagent_static(
            static,
            spec,
            capabilities,
            include_must_get_skills=want_must_get_skills,
        )
    else:
        _add(static, "dedicated", spec.raw_prompt)

    # Dedicated surfaces emit protocol directives at the end of STATIC;
    # main, assistant, and subagent fold them inside their tools/boundaries chapter.
    if spec.surface == "dedicated":
        if capabilities.has_deferred_tools:
            _add(static, "deferred_tools", DEFERRED_TOOLS_DIRECTIVE)
        if want_must_get_skills:
            _add(static, "must_get_skills", MUST_GET_SKILLS_DIRECTIVE)

    # --- Zone 2: DYNAMIC (strictly monotonic stability gradient: most stable -> most volatile) ---
    runtime_ctx = render_runtime_context(
        language=cats.language,
        include_session_titles=cats.include_session_titles,
        current_date=cats.current_date,
        weekday=cats.weekday,
    )
    if runtime_ctx:
        _add(dynamic, "runtime_context", runtime_ctx)
    if capabilities.has_delegate and cats.worker_catalog.strip():
        _add(dynamic, "worker_catalog", cats.worker_catalog)
    if cats.installed_plugins.strip():
        _add(dynamic, "installed_plugins", cats.installed_plugins)
    if cats.skills_catalog.strip():
        _add(dynamic, "skills_catalog", cats.skills_catalog)

    vision_enabled = capabilities.can_view_images
    if vision_enabled:
        _add(dynamic, "vision_capability_note", VISION_CAPABILITY_NOTE)

    return CompiledPrompt(
        static_sections=tuple(static),
        dynamic_sections=tuple(dynamic),
        vision_note_enabled=vision_enabled,
    )


# Canonical static baselines derived directly from the compiler SSOT.
_ASSISTANT_EXCLUDED_STATIC = frozenset(
    {"hpc_list", "hpc_detail", "hpc_submit", "hpc_status", "hpc_cancel", "shared_publish"}
)


def assistant_default_capabilities() -> PromptCapabilities:
    """Full-featured default capabilities for Personal Assistant (never HPC/shared)."""
    base = PromptCapabilities.full_default()
    return PromptCapabilities(
        tool_names=base.tool_names - _ASSISTANT_EXCLUDED_STATIC,
        has_background_bash=True,
        is_member_workspace=False,
        is_user_chat=True,
        memory_enabled=True,
        image_gen_enabled=True,
        must_get_skills=False,
        accepts_images=False,
    )


MAIN_SYSTEM_PROMPT = compile_system_prompt(
    PromptSpec.main(),
    PromptCapabilities.full_default(),
).static_text

ASSISTANT_SYSTEM_PROMPT = compile_system_prompt(
    PromptSpec.assistant(),
    assistant_default_capabilities(),
).static_text

# Compatibility view of user-facing workspace + routing rules (excludes /shared & image_gen).
BASE_PLATFORM_RULES = "\n\n".join(
    (
        render_workspace_env(PromptCapabilities.full_default(), include_shared=False),
        render_tools_workflow(
            PromptCapabilities(
                tool_names=frozenset(
                    {
                        "bash",
                        "python",
                        "file_read",
                        "file_write",
                        "file_edit",
                        "ls",
                        "grep",
                        "glob",
                        "web_search",
                        "url_fetch",
                        "skill_get",
                    }
                ),
                has_background_bash=True,
                is_member_workspace=False,
                is_user_chat=True,
            )
        ),
    )
)

__all__ = [
    "ASSISTANT_SYSTEM_PROMPT",
    "BASE_PLATFORM_RULES",
    "CompiledPrompt",
    "MAIN_SYSTEM_PROMPT",
    "PromptCapabilities",
    "PromptCatalogs",
    "PromptSpec",
    "PromptSurface",
    "SUBAGENT_PLATFORM_RULES",
    "assistant_default_capabilities",
    "compile_system_prompt",
    "derive_capabilities",
]
