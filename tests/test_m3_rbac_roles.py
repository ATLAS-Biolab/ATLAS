"""Unified 2-role + 2-level permission defaults."""

from __future__ import annotations

from core.auth.models import PermissionValue, Role, is_admin_role
from core.auth.permissions import PermissionManager


def test_roles_are_strictly_user_and_admin() -> None:
    assert {r.value for r in Role} == {"user", "admin"}
    assert is_admin_role(Role.ADMIN) is True
    assert is_admin_role("admin") is True
    assert is_admin_role(Role.USER) is False
    assert is_admin_role("platform_admin") is False


def test_auto_mode_approves_sandbox_and_external_tools_except_always_confirm() -> None:
    manager = PermissionManager(level="auto")
    for role in (Role.USER, Role.ADMIN):
        assert manager.decide(role=role, tool_name="file_read") == PermissionValue.AUTO_APPROVE
        assert manager.decide(role=role, tool_name="bash") == PermissionValue.AUTO_APPROVE
        assert manager.decide(role=role, tool_name="hpc_submit") == PermissionValue.AUTO_APPROVE
        assert manager.decide(role=role, tool_name="project_create") == PermissionValue.ASK
        assert manager.decide(role=role, tool_name="project_dispatch") == PermissionValue.ASK


def test_confirm_mode_asks_only_for_external_high_risk_and_always_confirm() -> None:
    manager = PermissionManager(level="confirm")
    for role in (Role.USER, Role.ADMIN):
        # Sandbox-contained tools run without friction
        assert manager.decide(role=role, tool_name="file_read") == PermissionValue.AUTO_APPROVE
        assert manager.decide(role=role, tool_name="file_write") == PermissionValue.AUTO_APPROVE
        assert manager.decide(role=role, tool_name="bash") == PermissionValue.AUTO_APPROVE
        assert manager.decide(role=role, tool_name="python") == PermissionValue.AUTO_APPROVE
        assert manager.decide(role=role, tool_name="ask_user") == PermissionValue.AUTO_APPROVE
        # External escaping / irreversible tools prompt
        assert manager.decide(role=role, tool_name="hpc_submit") == PermissionValue.ASK
        assert manager.decide(role=role, tool_name="ssh_exec") == PermissionValue.ASK
        assert manager.decide(role=role, tool_name="shared_publish") == PermissionValue.ASK
        assert manager.decide(role=role, tool_name="project_dispatch") == PermissionValue.ASK
