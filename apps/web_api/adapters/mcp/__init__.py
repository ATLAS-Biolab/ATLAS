"""MCP adapter package: builds the ``McpClientPort`` for the composition root.

The official SDK is an optional extra (``pip install .[mcp]``). When it is
missing or ``mcp.enabled`` is false the root injects ``None`` and every
``mcp.*`` tool reports a visible degraded result (MCP-7).
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable

from core.config.models import McpConfig
from core.providers.mcp import McpClientPort

log = logging.getLogger(__name__)


def env_secret_lookup(name: str) -> str | None:
    """Default ``${VAR}`` resolver for platform-level MCP credentials."""
    return os.environ.get(name)


def build_mcp_client(config: McpConfig) -> McpClientPort | None:
    if not config.enabled:
        log.info("mcp: disabled by config")
        return None
    try:
        from apps.web_api.adapters.mcp.client import McpSdkClient
    except ImportError as exc:  # optional extra not installed
        log.warning("mcp: SDK unavailable (%s); install atlas[mcp] to enable", exc)
        return None
    return McpSdkClient(config)


SecretLookup = Callable[[str], str | None]

__all__ = ["SecretLookup", "build_mcp_client", "env_secret_lookup"]
