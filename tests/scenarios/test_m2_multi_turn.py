"""M2 multi-turn tool iteration scenario."""

import json

import pytest
from core.config.models import CompressionConfig, OrchestrationConfig, ToolPolicyConfig
from core.messages.context import InMemoryMessageContext
from core.messages.store import InMemoryMessageStore
from core.orchestration.query_session import QuerySession
from core.tools.registry import ToolRegistry
from tests.fakes.echo_tool import EchoTool
from tests.fakes.scripted_llm import LlmScriptStep, ScriptedLlmClient


@pytest.mark.asyncio
async def test_multi_turn_tool_iterations() -> None:
    llm = ScriptedLlmClient(
        steps=[
            LlmScriptStep(
                content="",
                tool_calls=[
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "echo",
                            "arguments": json.dumps({"text": "step1"}),
                        },
                    }
                ],
                finish_reason="tool_calls",
            ),
            LlmScriptStep(
                content="",
                tool_calls=[
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {
                            "name": "echo",
                            "arguments": json.dumps({"text": "step2"}),
                        },
                    }
                ],
                finish_reason="tool_calls",
            ),
            LlmScriptStep(content="done", finish_reason="stop"),
        ]
    )
    registry = ToolRegistry()
    registry.register(EchoTool())
    session = QuerySession(
        llm=llm,
        model="test",
        tool_registry=registry,
        store=InMemoryMessageStore(),
        context=InMemoryMessageContext(),
        system_prompt="sys",
        config=OrchestrationConfig(
            max_iterations=5,
            tool_calling_mode="openai",
            tool_policy=ToolPolicyConfig(readonly_tools=frozenset({"echo"})),
            compression=CompressionConfig(context_window=8192),
        ),
    )
    outputs = [
        message async for message in session.process_query(session_id="m2", user_input="start")
    ]
    assert outputs[-1].display_content == "done"
    assert llm._index == 3
