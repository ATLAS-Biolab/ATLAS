"""Regression suite for unified platform AuthZ + agent permission model."""

from __future__ import annotations

import asyncio
import inspect
from pathlib import Path

import pytest
from apps.web_api.app_factory import create_app
from apps.web_api.ws.active_queries import ActiveQueryRegistry
from core.agents.models import PermissionRule
from core.agents.policy import PolicyEvaluator
from core.auth.models import PermissionRequest, Role
from core.auth.permissions import PermissionManager, PolicyDeniedDecision
from core.config.models import AtlasSettings, AuthConfig, StorageConfig
from core.orchestration.permission_hook import RbacPermissionHook
from core.projects.models import ProjectRole, ProjectState
from core.projects.shared_files import SharedFileForbiddenError
from core.tools.base import CancelSignal
from core.tools.builtin.exec_tools import BashTool, PythonTool
from core.tools.builtin.filesystem import FileEditTool, FileReadTool, FileWriteTool
from core.tools.builtin.hpc_tools import HpcSubmitTool
from core.tools.builtin.image_gen_tools import GenerateImageTool
from core.tools.builtin.shared_tools import SharedPublishTool
from core.tools.builtin.skill_publish_tool import SkillPublishTool
from core.tools.builtin.web_tools import UrlFetchTool, WebSearchTool
from fastapi.testclient import TestClient
from tests.conftest import create_test_project, csrf_headers, register_and_login, register_payload
from tests.fixtures.sse_client import open_session_sse, post_replace_turn


def _app_client(tmp_path: Path):
    settings = AtlasSettings(
        storage=StorageConfig(root=str(tmp_path / "storage")),
        auth=AuthConfig(),
    )
    return TestClient(create_app(settings, dsn=f"sqlite+aiosqlite:///{tmp_path / 'perm.db'}"))


def _make_admin(client: TestClient, username: str = "perm-admin") -> dict[str, str]:
    client.portal.call(
        lambda: client.app.state.container.auth.register(
            username=username,
            password="secret123",
            email=f"{username}@example.test",
            nickname=username,
            role=Role.ADMIN,
        )
    )
    login = client.post("/api/auth/login", json=register_payload(username))
    assert login.status_code == 200
    return csrf_headers(login.json()["auth_session_id"])


# ── Platform AuthZ Security Vulnerability Regressions ────────────────────────


def test_billing_usage_blocks_cross_user_idor(tmp_path: Path) -> None:
    with _app_client(tmp_path) as client:
        alice = register_and_login(client, "bill-alice")
        bob = register_and_login(client, "bill-bob")
        project_id = create_test_project(client, alice)
        session = client.post(
            "/api/sessions",
            headers=alice,
            json={"title": "Alice Private", "project_id": project_id},
        )
        assert session.status_code == 200
        session_id = session.json()["id"]

        # Alice can query her own session & project usage
        assert client.get(f"/api/usage/session/{session_id}", headers=alice).status_code == 200
        assert client.get(f"/api/usage/project/{project_id}", headers=alice).status_code == 200

        # Bob MUST NOT read Alice's session or project usage
        assert client.get(f"/api/usage/session/{session_id}", headers=bob).status_code == 404
        assert client.get(f"/api/usage/project/{project_id}", headers=bob).status_code == 403


def test_media_upload_blocks_project_viewer_and_foreign_session(tmp_path: Path) -> None:
    with _app_client(tmp_path) as client:
        alice = register_and_login(client, "media-alice")
        bob = register_and_login(client, "media-bob")
        project_id = create_test_project(client, alice)
        bob_me = client.get("/api/auth/me", headers=bob).json()["user"]
        session = client.post(
            "/api/sessions",
            headers=alice,
            json={"title": "Alice Session", "project_id": project_id},
        ).json()
        # Add Bob as project VIEWER
        client.portal.call(
            lambda: client.app.state.container.projects.add_member(
                project_id, bob_me["id"], ProjectRole.VIEWER
            )
        )
        # Minimal 1x1 PNG bytes
        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
            b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        # Viewer cannot upload to project scope (unified /api/filesystem/uploads/init)
        resp_viewer = client.post(
            "/api/filesystem/uploads/init",
            headers=bob,
            json={
                "filename": "dot.png",
                "directory": "/workspace",
                "total_size": len(png_bytes),
                "chunk_size": len(png_bytes),
                "total_chunks": 1,
                "project_id": project_id,
            },
        )
        assert resp_viewer.status_code == 403

        # Promote Bob to EDITOR, then try attaching Alice's session_id -> 404
        client.portal.call(
            lambda: client.app.state.container.projects.add_member(
                project_id, bob_me["id"], ProjectRole.EDITOR
            )
        )
        resp_foreign_sess = client.post(
            "/api/filesystem/uploads/init",
            headers=bob,
            json={
                "filename": "dot.png",
                "directory": "/workspace",
                "total_size": len(png_bytes),
                "chunk_size": len(png_bytes),
                "total_chunks": 1,
                "project_id": project_id,
                "session_id": session["id"],
            },
        )
        assert resp_foreign_sess.status_code == 404


def test_terminal_rest_retired_and_admin_config_requires_admin(tmp_path: Path) -> None:
    with _app_client(tmp_path) as client:
        user_headers = register_and_login(client, "term-user")
        admin_headers = _make_admin(client, "term-admin")

        assert client.get("/api/terminal/sessions", headers=user_headers).status_code == 404
        assert client.get("/api/terminal/sessions", headers=admin_headers).status_code == 404
        assert client.get("/api/auth/admin/config", headers=user_headers).status_code == 403
        assert (
            client.patch(
                "/api/auth/admin/config",
                headers=user_headers,
                json={"values": {"search.provider": "duckduckgo"}},
            ).status_code
            == 403
        )
        assert client.get("/api/auth/admin/config", headers=admin_headers).status_code == 200


def test_inactive_public_agent_hidden_from_non_admin(tmp_path: Path) -> None:
    with _app_client(tmp_path) as client:
        user_headers = register_and_login(client, "ag-viewer")
        admin_headers = _make_admin(client, "ag-admin")
        # Deactivate a public specialist agent
        patch = client.patch(
            "/api/agents/general",
            headers=admin_headers,
            json={"is_active": False},
        )
        assert patch.status_code == 200
        # Non-admin cannot fetch inactive public agent directly by ID
        assert client.get("/api/agents/general", headers=user_headers).status_code == 404
        # Admin can still inspect it
        assert client.get("/api/agents/general", headers=admin_headers).status_code == 200


def test_ws_replace_turn_blocks_closing_project(tmp_path: Path) -> None:
    with _app_client(tmp_path) as client:
        alice = register_and_login(client, "rep-alice")
        token = alice["Authorization"].split()[1]
        project_id = create_test_project(client, alice)
        session_id = client.post(
            "/api/sessions",
            headers=alice,
            json={"title": "Replace Check", "project_id": project_id},
        ).json()["id"]

        # Mark project CLOSING so writes are forbidden while read-only SSE stays accessible
        client.portal.call(
            lambda: client.app.state.container.projects.update(
                project_id, state=ProjectState.CLOSING.value
            )
        )
        with open_session_sse(
            client, session_id, auth_session_id=token, project_id=project_id
        ) as stream:
            assert stream.status_code == 403
        err = post_replace_turn(client, session_id, "msg_fake0001", token, content="hijack")
        assert err.status_code == 403


@pytest.mark.asyncio
async def test_shared_file_delete_blocks_viewer(tmp_path: Path) -> None:
    with _app_client(tmp_path) as client:
        alice = register_and_login(client, "sf-alice")
        bob = register_and_login(client, "sf-bob")
        project_id = create_test_project(client, alice)
        bob_id = client.get("/api/auth/me", headers=bob).json()["user"]["id"]
        container = client.app.state.container

        await container.projects.add_member(project_id, bob_id, ProjectRole.VIEWER)
        viewer_member = await container.projects.get_member(project_id, bob_id)
        assert viewer_member is not None
        with pytest.raises(SharedFileForbiddenError):
            await container.shared_files.delete(viewer_member, "/shared/any.txt")


@pytest.mark.asyncio
async def test_active_queries_cancel_for_user() -> None:
    # ActiveQueryRegistry.cancel_for_user cancels all active turns for a banned/disabled user
    registry = ActiveQueryRegistry()
    sig1, sig2, sig_other = CancelSignal(), CancelSignal(), CancelSignal()
    t1 = asyncio.create_task(asyncio.sleep(10))
    t2 = asyncio.create_task(asyncio.sleep(10))
    t_other = asyncio.create_task(asyncio.sleep(10))
    registry.bind("web_u1_a", task=t1, cancel_signal=sig1, user_id="u1")
    registry.bind("web_u1_b", task=t2, cancel_signal=sig2, user_id="u1")
    registry.bind("web_u2_a", task=t_other, cancel_signal=sig_other, user_id="u2")
    cancelled = registry.cancel_for_user("u1")
    assert set(cancelled) == {"web_u1_a", "web_u1_b"}
    assert sig1.cancelled and sig2.cancelled
    assert not sig_other.cancelled
    t_other.cancel()
    await asyncio.gather(t1, t2, t_other, return_exceptions=True)


# ── 3. Agent Capability & Approval Unification Invariants ────────────────────


def test_explicit_tool_allowlist_and_deny_rules_enforced_by_policy_evaluator() -> None:
    from core.tools.builtin.ssh_tools import SshExecTool, SshJobTool

    # Specialist allowlist grants bash/python/file_read/web tools while omitting file_write/file_edit
    policy = PolicyEvaluator(
        role_kind="specialist",
        explicit_tool_names=frozenset(
            {"file_read", "web_search", "url_fetch", "python", "bash", "ssh_job"}
        ),
        rules=(PermissionRule(domain="tool", pattern="ssh_job", effect="deny"),),
    )

    # Tools outside explicit allowlist (or explicitly denied) are rejected
    for tool_cls in (
        FileWriteTool,
        FileEditTool,
        SkillPublishTool,
        GenerateImageTool,
        HpcSubmitTool,
        SharedPublishTool,
        SshExecTool,
        SshJobTool,
    ):
        tool = tool_cls()
        assert policy.evaluate("tool", tool.name, metadata=tool.metadata) == "deny", (
            f"explicit allowlist must deny {tool.name}"
        )

    # Explicitly allowlisted tools (including bash & python) remain allowed
    for tool_cls in (FileReadTool, WebSearchTool, UrlFetchTool, PythonTool, BashTool):
        tool = tool_cls()
        assert policy.evaluate("tool", tool.name, metadata=tool.metadata) != "deny", (
            f"explicit allowlist must allow {tool.name}"
        )

    visible_names = {
        t.name
        for t in policy.filter_tools([PythonTool(), BashTool(), FileWriteTool(), FileReadTool()])
    }
    assert visible_names == {"python", "bash", "file_read"}


@pytest.mark.asyncio
async def test_declarative_allow_rule_skips_confirm_but_respects_deny_and_always_confirm() -> None:
    prompted: list[str] = []

    class _ConfirmPort:
        async def request_confirm(self, request: PermissionRequest) -> bool:
            prompted.append(request.tool_name)
            return True

    manager = PermissionManager(confirm_port=_ConfirmPort(), level="confirm")
    # Single timeout SSOT: PermissionManager no longer accepts outer ask_timeout_seconds
    assert "ask_timeout_seconds" not in inspect.signature(PermissionManager.__init__).parameters
    assert "overrides" not in inspect.signature(PermissionManager.__init__).parameters

    hook = RbacPermissionHook(manager)

    # 1. Declarative allow skips confirmation for confirm-tier external tool
    allow_policy = PolicyEvaluator(
        role_kind="primary",
        rules=(PermissionRule(domain="tool", pattern="hpc_submit", effect="allow"),),
    )
    assert (
        await hook.allow_execution(
            tool_name="hpc_submit",
            params={"script": "job.sh"},
            user_context={
                "user_id": "u1",
                "role": Role.USER.value,
                "tool_permission_level": "confirm",
                "policy_evaluator": allow_policy,
            },
        )
        is True
    )
    assert prompted == []

    # 2. Declarative allow NEVER bypasses always_confirm tools (project_dispatch)
    always_policy = PolicyEvaluator(
        role_kind="primary",
        rules=(PermissionRule(domain="tool", pattern="project_dispatch", effect="allow"),),
    )
    assert (
        await hook.allow_execution(
            tool_name="project_dispatch",
            params={"project_id": "p1", "instruction": "go"},
            user_context={
                "user_id": "u1",
                "role": Role.USER.value,
                "tool_permission_level": "confirm",
                "policy_evaluator": always_policy,
            },
        )
        is True
    )
    assert prompted == ["project_dispatch"]

    # 3. Monotonic deny always beats allow
    deny_and_allow = PolicyEvaluator(
        role_kind="primary",
        rules=(
            PermissionRule(domain="tool", pattern="hpc_submit", effect="allow"),
            PermissionRule(domain="tool", pattern="hpc_submit", effect="deny"),
        ),
    )
    decision = await hook.allow_execution(
        tool_name="hpc_submit",
        params={"script": "job.sh"},
        user_context={
            "user_id": "u1",
            "role": Role.USER.value,
            "tool_permission_level": "auto",
            "policy_evaluator": deny_and_allow,
        },
    )
    assert isinstance(decision, PolicyDeniedDecision)
    assert not decision
