"""Compatibility re-export of core.runtime.permissions.RuntimeToolAllowlist (RT-3.1)."""

from core.runtime.permissions import RuntimeToolAllowlist

BffToolAllowlist = RuntimeToolAllowlist

__all__ = ["BffToolAllowlist", "RuntimeToolAllowlist"]
