"""RT-2.1 unified AgentRuntimeAssembler invariants (ASM-1, ASM-2, ASM-3)."""

from __future__ import annotations

from typing import Any

import pytest
from core.agents.assembler import AgentRuntimeAssembler
from core.agents.models import AgentProfile, PermissionRule, SkillBindingSpec
from core.agents.profiles import (
    ASSISTANT_AGENT_ID,
    REVIEW_AGENT_ID,
    assistant_profile,
    default_primary_profile,
    review_profile,
)
from core.agents.prompt import PromptComposer
from core.config.models import OrchestrationConfig
from core.messages.context import InMemoryMessageContext
from core.messages.store import InMemoryMessageStore
from core.orchestration.query_session import QuerySession
from core.providers.scripted_llm import LlmScriptStep, ScriptedLlmClient
from core.session.review import REVIEW_FILE_TOOLS, REVIEW_OWN_TOOLS
from core.tools.builtin.review_tools import build_review_own_tools
from core.tools.manifest_loader import (
    ASSISTANT_EXCLUDED_TOOL_NAMES,
    register_assistant_tools,
    register_builtin_tools,
)
from core.tools.registry import ToolRegistry


def _full_tool_pool() -> list[Any]:
    from core.tools.builtin.message_tools import ExpandToolResultTool

    reg = ToolRegistry()
    register_builtin_tools(reg, hpc_enabled=True, hpc_client=object(), remote_compute_enabled=True)  # type: ignore[arg-type]
    register_assistant_tools(reg)
    reg.register(ExpandToolResultTool())
    for tool in build_review_own_tools():
        if reg.get(tool.name) is None:
            reg.register(tool)
    return list(reg.list())


def test_asm1_all_surface_roles_compile_through_agent_runtime_assembler(tmp_path) -> None:
    pool = _full_tool_pool()
    assembler = AgentRuntimeAssembler(
        prompt_composer=PromptComposer(),
        orchestration_config=OrchestrationConfig(),
        storage_root=str(tmp_path),
    )

    primary_spec = assembler.compile_sync(
        default_primary_profile(), available_tools=pool, user_id="u1", depth=0
    )
    primary_names = {t.name for t in primary_spec.tools}
    assert primary_spec.prompt_spec is not None and primary_spec.prompt_spec.surface == "main"
    assert {"file_read", "bash", "delegate", "expand_tool_result"} <= primary_names

    asst_spec = assembler.compile_sync(
        assistant_profile(), available_tools=pool, user_id="u1", depth=0
    )
    asst_names = {t.name for t in asst_spec.tools}
    assert asst_spec.profile.agent_id == ASSISTANT_AGENT_ID
    assert asst_spec.prompt_spec is not None and asst_spec.prompt_spec.surface == "assistant"
    assert asst_names.isdisjoint(ASSISTANT_EXCLUDED_TOOL_NAMES)
    assert {"project_list", "project_dispatch", "delegate", "file_read"} <= asst_names

    rev_spec = assembler.compile_sync(review_profile(), available_tools=pool, user_id="u1", depth=0)
    rev_names = {t.name for t in rev_spec.tools}
    assert rev_spec.profile.agent_id == REVIEW_AGENT_ID
    assert rev_spec.prompt_spec is not None and rev_spec.prompt_spec.surface == "dedicated"
    assert rev_spec.skills_mode == "none"
    assert rev_names == set(REVIEW_FILE_TOOLS) | set(REVIEW_OWN_TOOLS)
    assert "file_write" not in rev_names
    assert "bash" not in rev_names
    assert "delegate" not in rev_names


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["review", "personal", "project"])
async def test_asm2_preview_resolved_model_matches_execution_spec_tools(tmp_path, surface) -> None:
    pool = _full_tool_pool()
    assembler = AgentRuntimeAssembler(
        prompt_composer=PromptComposer(),
        orchestration_config=OrchestrationConfig(),
        storage_root=str(tmp_path),
    )
    from core.tools.paths import member_scope

    profile = review_profile() if surface == "review" else default_primary_profile()
    ctx = {"user_id": "u1"}
    if surface == "project":
        ctx["workspace_scope"] = member_scope("p1", "u1")
    sid = "web_review_000000000001" if surface == "review" else "web_000000000001"
    spec = assembler.compile_sync(profile, available_tools=pool, user_id="u1", depth=0)

    captured_preview_tools: list[list[str]] = []
    captured_llm_tools: list[list[str]] = []

    class _SpyRouter:
        def __getattr__(self, name: str) -> Any:
            return getattr(real_router, name)

        async def resolve_for(self, ctx, built, pool_arg):
            del pool_arg
            captured_preview_tools.append(sorted(t.name for t in ctx.tools))
            captured_preview_tools.append(sorted(item["function"]["name"] for item in built.tools))
            return await real_router.resolve_for(ctx, built, real_pool)

    class _SpyLlm(ScriptedLlmClient):
        async def stream(self, **kwargs):
            tools_arg = kwargs.get("tools") or []
            captured_llm_tools.append(sorted(item["function"]["name"] for item in tools_arg))
            async for chunk in super().stream(**kwargs):
                yield chunk

    from core.llm.bootstrap import build_llm_stack

    llm = _SpyLlm(steps=[LlmScriptStep(content="audit complete", finish_reason="stop")])
    real_pool, real_router, catalog = build_llm_stack(fallback=llm, default_model="fake-model")

    qs = QuerySession(
        llm=llm,
        model="fake-model",
        tool_registry=ToolRegistry(),
        store=InMemoryMessageStore(),
        context=InMemoryMessageContext(),
        config=OrchestrationConfig(),
        storage_root=str(tmp_path),
        llm_pool=real_pool,
        model_router=_SpyRouter(),  # type: ignore[arg-type]
        model_catalog=catalog,
        execution_spec=spec,
    )

    resolved = await qs.preview_resolved_model(
        session_id=sid,
        user_input="check report",
        user_context=ctx,
    )
    async for _ in qs.process_query(
        session_id=sid,
        user_input="check report",
        user_context=ctx,
        resolved_model=resolved,
    ):
        pass

    expected = sorted(t.name for t in spec.tools)
    if surface == "personal":
        expected.remove("shared_publish")
    assert captured_preview_tools[0] == expected
    assert captured_preview_tools[1] == expected
    assert captured_llm_tools[0] == expected


def test_asm3_custom_profile_compiles_without_core_branching(tmp_path) -> None:
    pool = _full_tool_pool()
    assembler = AgentRuntimeAssembler(
        prompt_composer=PromptComposer(),
        orchestration_config=OrchestrationConfig(),
        storage_root=str(tmp_path),
    )
    custom = AgentProfile(
        agent_id="lit-reviewer",
        name="Literature Reviewer",
        role="worker",
        role_kind="specialist",
        instructions="Only search web and read files.",
        tools=["group:workspace_read", "group:web_research"],
        skill_binding=SkillBindingSpec(mode="none"),
        permission_rules=(PermissionRule(domain="tool", pattern="url_fetch", effect="deny"),),
    )
    spec = assembler.compile_sync(custom, available_tools=pool, user_id="u1", depth=1)
    names = {t.name for t in spec.tools}
    assert names == {"file_read", "ls", "grep", "glob", "web_search", "expand_tool_result"}
    assert "url_fetch" not in names
    assert "bash" not in names


@pytest.mark.asyncio
async def test_asm2_review_spec_never_leaks_mcp_meta_tools(tmp_path) -> None:
    """Review profile with mcp_binding=none never registers tool_search/tool_call even with mcp_invoker."""

    class _EnabledMcpInvoker:
        available = True

    pool = _full_tool_pool()
    assembler = AgentRuntimeAssembler(
        prompt_composer=PromptComposer(),
        orchestration_config=OrchestrationConfig(),
        storage_root=str(tmp_path),
    )
    rev_spec = assembler.compile_sync(review_profile(), available_tools=pool, user_id="u1", depth=0)
    captured_tools: list[list[str]] = []

    class _CaptureLlm(ScriptedLlmClient):
        async def stream(self, *, messages, tools=None, model=None, **kwargs):
            captured_tools.append(sorted(t["function"]["name"] for t in (tools or [])))
            async for ev in super().stream(messages=messages, tools=tools, model=model, **kwargs):
                yield ev

    qs = QuerySession(
        llm=_CaptureLlm(steps=[LlmScriptStep(content="clean review", finish_reason="stop")]),
        model="scripted",
        tool_registry=ToolRegistry(),
        store=InMemoryMessageStore(),
        context=InMemoryMessageContext(),
        config=OrchestrationConfig(),
        storage_root=str(tmp_path),
        execution_spec=rev_spec,
        mcp_invoker=_EnabledMcpInvoker(),
    )
    async for _ in qs.process_query(
        session_id="web_review_222222222222",
        user_input="review",
        user_context={"user_id": "u1", "review_mode": True},
    ):
        pass
    assert captured_tools
    assert "tool_search" not in captured_tools[0]
    assert "tool_call" not in captured_tools[0]


@pytest.mark.asyncio
async def test_p1_1_primary_and_assistant_allow_dynamic_mcp_while_review_denies(
    tmp_path,
) -> None:
    """P1-1: Static mcp_binding.mode='none' means no pre-bound MCP, NOT forbidding dynamic session MCP.
    Primary & personal assistant MUST expose dynamically mounted MCP tools (docs), while review denies MCP.
    """
    import json

    from core.resources.models import ResolvedToolBinding
    from core.tools.builtin.deferred_tools import DEFERRED_POOL_PORT

    class _DocsMcpInvoker:
        available = True

        async def call(self, *args, **kwargs):
            return {"ok": True}

    docs_binding = ResolvedToolBinding(
        kind="mcp_server",
        name="mcp_docs_search",
        description="Search docs via MCP",
        parameters={"type": "object", "properties": {"q": {"type": "string"}}},
        metadata={"slug": "docs", "server_id": "docs", "tool_name": "search"},
    )

    pool = _full_tool_pool()
    assembler = AgentRuntimeAssembler(
        prompt_composer=PromptComposer(),
        orchestration_config=OrchestrationConfig(),
        storage_root=str(tmp_path),
    )

    primary_spec = assembler.compile_sync(
        default_primary_profile(), available_tools=pool, user_id="u1", depth=0
    )
    assistant_spec = assembler.compile_sync(
        assistant_profile(), available_tools=pool, user_id="u1", depth=0
    )
    review_spec = assembler.compile_sync(
        review_profile(), available_tools=pool, user_id="u1", depth=0
    )

    assert primary_spec.profile.mcp_binding.mode == "none"
    assert primary_spec.policy.allows_dynamic_mcp() is True
    assert assistant_spec.profile.mcp_binding.mode == "none"
    assert assistant_spec.policy.allows_dynamic_mcp() is True
    assert review_spec.policy.allows_dynamic_mcp() is False

    for label, spec in (("primary", primary_spec), ("assistant", assistant_spec)):
        captured_tools: list[list[str]] = []
        observed_messages: list[Any] = []

        class _CaptureLlm(ScriptedLlmClient):
            async def stream(
                self,
                *,
                messages,
                tools=None,
                model=None,
                _tools_log=captured_tools,
                _msgs_log=observed_messages,
                **kwargs,
            ):
                _tools_log.append(sorted(t["function"]["name"] for t in (tools or [])))
                _msgs_log.append(messages)
                async for ev in super().stream(
                    messages=messages, tools=tools, model=model, **kwargs
                ):
                    yield ev

        qs = QuerySession(
            llm=_CaptureLlm(
                steps=[
                    LlmScriptStep(
                        content="",
                        tool_calls=[
                            {
                                "id": f"tc_{label}",
                                "type": "function",
                                "function": {
                                    "name": "tool_search",
                                    "arguments": json.dumps({"query": "docs"}),
                                },
                            }
                        ],
                        finish_reason="tool_calls",
                    ),
                    LlmScriptStep(content=f"{label} found docs", finish_reason="stop"),
                ]
            ),
            model="scripted",
            tool_registry=ToolRegistry(),
            store=InMemoryMessageStore(),
            context=InMemoryMessageContext(),
            config=OrchestrationConfig(),
            storage_root=str(tmp_path),
            execution_spec=spec,
            mcp_invoker=_DocsMcpInvoker(),
        )
        qs.mount_resource_tools("docs", [docs_binding], name="Docs")
        sid = f"web_{label}_mcp0001"
        outputs = []
        async for dm in qs.process_query(
            session_id=sid,
            user_input="search docs",
            user_context={"user_id": "u1"},
        ):
            outputs.append(dm)
        assert captured_tools, f"{label} did not call LLM"
        assert "tool_search" in captured_tools[0], f"{label} missing tool_search for dynamic MCP"
        assert "tool_call" in captured_tools[0], f"{label} missing tool_call for dynamic MCP"
        # tool_search MUST actually return the mounted docs MCP tool to the model!
        assert len(observed_messages) >= 2, f"{label} did not run second LLM step after tool_search"
        tool_role_msgs = [m for m in observed_messages[1] if m.get("role") == "tool"]
        assert any("mcp_docs_search" in str(m.get("content", "")) for m in tool_role_msgs), (
            f"{label} dynamic MCP pool unexpectedly empty: {tool_role_msgs}"
        )

    # Review session: even if a resource was mounted, policy denies dynamic MCP!
    rev_tools: list[list[str]] = []

    class _RevCaptureLlm(ScriptedLlmClient):
        async def stream(self, *, messages, tools=None, model=None, **kwargs):
            rev_tools.append(sorted(t["function"]["name"] for t in (tools or [])))
            async for ev in super().stream(messages=messages, tools=tools, model=model, **kwargs):
                yield ev

    rev_qs = QuerySession(
        llm=_RevCaptureLlm(steps=[LlmScriptStep(content="review ok", finish_reason="stop")]),
        model="scripted",
        tool_registry=ToolRegistry(),
        store=InMemoryMessageStore(),
        context=InMemoryMessageContext(),
        config=OrchestrationConfig(),
        storage_root=str(tmp_path),
        execution_spec=review_spec,
        mcp_invoker=_DocsMcpInvoker(),
    )
    rev_qs.mount_resource_tools("docs", [docs_binding], name="Docs")
    rev_ctx: dict[str, Any] = {"user_id": "u1", "review_mode": True, "_ports": {}}
    async for _ in rev_qs.process_query(
        session_id="web_review_mcp0001",
        user_input="review",
        user_context=rev_ctx,
    ):
        pass
    assert rev_tools
    assert "tool_search" not in rev_tools[0]
    assert "tool_call" not in rev_tools[0]
    assert (
        DEFERRED_POOL_PORT not in rev_ctx["_ports"]
        or len(rev_ctx["_ports"][DEFERRED_POOL_PORT].entries()) == 0
    )
