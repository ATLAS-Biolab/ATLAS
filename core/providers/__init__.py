"""External-world ports (Protocol definitions). Implementations live in adapters / plugins."""

from core.providers.extensions import (
    PROVIDER_ENTRY_POINT_GROUP,
    TOOL_ENTRY_POINT_GROUP,
    AssembledProviderExtensions,
    ConflictPolicy,
    ErrorPolicy,
    ExtensionLoadError,
    ProviderExtensionConflictError,
    ProviderExtensionPolicy,
    assemble_provider_extensions,
    load_provider_entry_points,
    load_tool_entry_points,
)
from core.providers.hpc import HpcClient
from core.providers.llm import LlmClient, MessageParser, MessageRenderer
from core.providers.mcp import (
    McpCallResult,
    McpClientError,
    McpClientPort,
    McpDiscoveryResult,
    McpServerSpec,
    McpToolDescriptor,
)
from core.providers.memory import MemoryPort
from core.providers.storage import DatabaseAdapter
from core.providers.web_search import SearchHit, WebSearchClient
from core.providers.workspace import (
    LocalDirectoryWorkspaceResolver,
    ManagedStorageWorkspaceResolver,
    WorkspaceResolver,
)

__all__ = [
    "PROVIDER_ENTRY_POINT_GROUP",
    "TOOL_ENTRY_POINT_GROUP",
    "AssembledProviderExtensions",
    "ConflictPolicy",
    "DatabaseAdapter",
    "ErrorPolicy",
    "ExtensionLoadError",
    "HpcClient",
    "LlmClient",
    "LocalDirectoryWorkspaceResolver",
    "ManagedStorageWorkspaceResolver",
    "McpCallResult",
    "McpClientError",
    "McpClientPort",
    "McpDiscoveryResult",
    "McpServerSpec",
    "McpToolDescriptor",
    "MemoryPort",
    "MessageParser",
    "MessageRenderer",
    "ProviderExtensionConflictError",
    "ProviderExtensionPolicy",
    "SearchHit",
    "WebSearchClient",
    "WorkspaceResolver",
    "assemble_provider_extensions",
    "load_provider_entry_points",
    "load_tool_entry_points",
]
