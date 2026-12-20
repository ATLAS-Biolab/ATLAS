"""Tool registry tests."""

import pytest
from core.messages.parsed import ToolCall
from core.tools.base import ToolExecutionContext
from core.tools.paths import user_scope
from core.tools.registry import ToolRegistry
from tests.fakes.echo_tool import EchoTool


@pytest.mark.asyncio
async def test_echo_tool_yields_output() -> None:
    tool = EchoTool()
    registry = ToolRegistry()
    registry.register(tool)
    ctx = ToolExecutionContext(
        user_id="u1",
        username="user",
        session_id="s1",
        storage_root="/tmp",
        workspace_scope=user_scope("u1"),
        connection_id=None,
        container_name=None,
        registry=registry,
    )
    result = await registry.execute(
        ToolCall(tool_name="echo", parameters={"text": "plan step"}, tool_call_id="c1"),
        ctx,
    )
    assert result.summary
    assert not result.is_error


def test_registry_lists_registered_tools() -> None:
    registry = ToolRegistry()
    registry.register(EchoTool())
    names = {tool.name for tool in registry.list()}
    assert names == {"echo"}
