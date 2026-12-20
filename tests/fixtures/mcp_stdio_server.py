"""Tiny MCP server over stdio for adapter round-trip tests.

Run as ``python tests/fixtures/mcp_stdio_server.py``. Exposes one read-only
tool and one undeclared (side-effecting) tool so tests can assert both the
transport and the permission-derivation path. Requires the ``mcp`` extra.
"""

from __future__ import annotations

import os

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

server = MCPServer(name="atlas-test-mcp", version="0.0.1")


@server.tool(annotations=ToolAnnotations(read_only_hint=True))
def echo(text: str) -> str:
    """Echo the input back."""
    return f"echo:{text}"


@server.tool()
def secret_env(name: str) -> str:
    """Return an environment variable — proves env reached the child process."""
    return os.environ.get(name, "<unset>")


@server.tool()
def fail(message: str = "boom") -> str:
    """Always raises, so clients see isError."""
    raise RuntimeError(message)


if __name__ == "__main__":
    server.run("stdio")
