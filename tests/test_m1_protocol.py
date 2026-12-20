"""Protocol parser tests."""

from core.messages.parsed import RawResponse
from core.messages.protocol.anthropic import AnthropicParser
from core.messages.protocol.generic import GenericParser
from core.messages.protocol.openai import OpenAIParser


def test_generic_parser_parses_tool_block() -> None:
    raw = RawResponse(
        content=(
            'Answer <tool_call>{"name":"echo","arguments":{"text":"hi"},"id":"c1"}</tool_call>'
        ),
        finish_reason="tool_calls",
    )
    parsed = GenericParser().parse(session_id="s1", raw=raw)
    assert len(parsed.tool_calls) == 1
    assert parsed.tool_calls[0].tool_name == "echo"


def test_openai_parser_parses_wire_tool_calls() -> None:
    raw = RawResponse(
        content="",
        tool_calls=[
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "echo", "arguments": '{"text":"x"}'},
            }
        ],
        finish_reason="tool_calls",
    )
    parsed = OpenAIParser().parse(session_id="s1", raw=raw)
    assert parsed.tool_calls[0].tool_call_id == "call_1"


def test_anthropic_parser_parses_blocks() -> None:
    raw = RawResponse(
        content="ok",
        tool_calls=[{"id": "t1", "name": "echo", "input": {"text": "x"}}],
        finish_reason="tool_calls",
    )
    parsed = AnthropicParser().parse(session_id="s1", raw=raw)
    assert parsed.tool_calls[0].tool_name == "echo"


def test_parsers_persist_model_id_in_metadata() -> None:
    raw = RawResponse(content="hi", model_id="kimi-k3")
    for parser in (GenericParser(), OpenAIParser(), AnthropicParser()):
        parsed = parser.parse(session_id="s1", raw=raw)
        assert parsed.persist[0].metadata["model_id"] == "kimi-k3"


def test_parsers_omit_model_id_when_unknown() -> None:
    raw = RawResponse(content="hi")
    parsed = GenericParser().parse(session_id="s1", raw=raw)
    assert parsed.persist[0].metadata == {}


def test_openai_parser_persists_reasoning_content() -> None:
    raw = RawResponse(
        content="ok",
        model_id="deepseek-v4-pro",
        reasoning_content="need a tool next",
    )
    parsed = OpenAIParser().parse(session_id="s1", raw=raw)
    assert parsed.persist[0].metadata["model_id"] == "deepseek-v4-pro"
    assert parsed.persist[0].metadata["reasoning_content"] == "need a tool next"
