"""M1 orchestration scenario — ORC-1/2/3."""

import json

import pytest
from core.config.models import OrchestrationConfig
from core.messages.context import InMemoryMessageContext
from core.messages.models import MessageType
from core.messages.store import InMemoryMessageStore
from core.orchestration.query_session import QuerySession
from core.tools.registry import ToolRegistry
from tests.fakes.echo_tool import EchoTool
from tests.fakes.scripted_llm import LlmScriptStep, ScriptedLlmClient


@pytest.mark.asyncio
async def test_simple_assistant_reply() -> None:
    llm = ScriptedLlmClient(steps=[LlmScriptStep(content="Hello from Atlas", finish_reason="stop")])
    registry = ToolRegistry()
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    session = QuerySession(
        llm=llm,
        model="test-model",
        tool_registry=registry,
        store=store,
        context=context,
        system_prompt="You are Atlas.",
        config=OrchestrationConfig(),
    )
    outputs = [message async for message in session.process_query(session_id="s1", user_input="Hi")]
    assert outputs[-1].display_content == "Hello from Atlas"
    indices = [message.message_index for message in outputs]
    assert indices == sorted(indices)
    assert len(set(indices)) == len(indices)


@pytest.mark.asyncio
async def test_tool_call_loop_orc_invariants() -> None:
    llm = ScriptedLlmClient(
        steps=[
            LlmScriptStep(
                content="",
                tool_calls=[
                    {
                        "id": "call_echo_1",
                        "type": "function",
                        "function": {
                            "name": "echo",
                            "arguments": json.dumps({"text": "planning"}),
                        },
                    }
                ],
                finish_reason="tool_calls",
            ),
            LlmScriptStep(content="Final answer", finish_reason="stop"),
        ]
    )
    registry = ToolRegistry()
    registry.register(EchoTool())
    store = InMemoryMessageStore()
    context = InMemoryMessageContext()
    session = QuerySession(
        llm=llm,
        model="test-model",
        tool_registry=registry,
        store=store,
        context=context,
        system_prompt="You are Atlas.",
        config=OrchestrationConfig(max_iterations=8, tool_calling_mode="openai"),
    )
    outputs = [
        message async for message in session.process_query(session_id="s2", user_input="Plan this")
    ]
    assert outputs[-1].display_content == "Final answer"

    persisted = await store.list_for_session("s2")
    tool_results = [m for m in persisted if m.message_type == MessageType.TOOL_RESULT]
    tool_calls = [m for m in persisted if m.tool_calls]
    assert tool_results
    assert tool_results[0].tool_call_id == "call_echo_1"
    assert tool_calls

    indices = [m.message_index for m in persisted]
    assert indices == sorted(indices)
    assert len(set(indices)) == len(indices)

    assert llm._index == len(llm.steps)


@pytest.mark.asyncio
async def test_process_query_hydrates_empty_context_from_store() -> None:
    """Opening a session no longer restores LLM context; first query must."""
    from core.messages.models import UnifiedMessage

    store = InMemoryMessageStore()
    await store.append(
        UnifiedMessage(
            session_id="s_hydrate",
            message_type=MessageType.USER_INPUT,
            content="yesterday",
            display_content="yesterday",
            message_index=0,
        )
    )
    await store.append(
        UnifiedMessage(
            session_id="s_hydrate",
            message_type=MessageType.ASSISTANT_RESPONSE,
            content="ok",
            display_content="ok",
            message_index=1,
        )
    )
    llm = ScriptedLlmClient(steps=[LlmScriptStep(content="later", finish_reason="stop")])
    context = InMemoryMessageContext()
    session = QuerySession(
        llm=llm,
        model="test-model",
        tool_registry=ToolRegistry(),
        store=store,
        context=context,
        system_prompt="You are Atlas.",
        config=OrchestrationConfig(),
    )
    assert context.get_all("s_hydrate") == []
    outputs = [
        message
        async for message in session.process_query(session_id="s_hydrate", user_input="again")
    ]
    assert outputs[-1].display_content == "later"
    types = [item.message_type for item in context.get_all("s_hydrate")]
    assert types[0] == MessageType.USER_INPUT
    assert types[1] == MessageType.ASSISTANT_RESPONSE
    assert MessageType.USER_INPUT in types[2:]


@pytest.mark.asyncio
async def test_process_query_keeps_client_user_message_id() -> None:
    llm = ScriptedLlmClient(steps=[LlmScriptStep(content="ok", finish_reason="stop")])
    store = InMemoryMessageStore()
    session = QuerySession(
        llm=llm,
        model="test-model",
        tool_registry=ToolRegistry(),
        store=store,
        context=InMemoryMessageContext(),
        system_prompt="You are Atlas.",
        config=OrchestrationConfig(),
    )
    async for _ in session.process_query(
        session_id="s_preset",
        user_input="Hi",
        preset_user_message_id="msg_clientid0001",
    ):
        pass
    users = [
        item
        for item in await store.list_for_session("s_preset")
        if item.message_type == MessageType.USER_INPUT
    ]
    assert users[0].id == "msg_clientid0001"
