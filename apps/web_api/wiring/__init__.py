"""Modular composition-root wiring helpers for ``apps.web_api.di``."""

from apps.web_api.wiring.hpc import ComputeStack, build_compute_stack
from apps.web_api.wiring.plugin_packs import (
    PluginPackStack,
    build_plugin_pack_stack,
    sync_plugin_packs_on_startup,
    teardown_plugin_packs,
)
from apps.web_api.wiring.tools import ToolRegistryBuilder

__all__ = [
    "ComputeStack",
    "PluginPackStack",
    "ToolRegistryBuilder",
    "build_compute_stack",
    "build_plugin_pack_stack",
    "sync_plugin_packs_on_startup",
    "teardown_plugin_packs",
]
