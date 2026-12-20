"""Regression tests confirming project ``/shared/skills`` is NOT a skill layer."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest
from apps.web_api.app_factory import create_app
from core.resources import ResourceScopeType
from core.resources.models import ComposerMention
from core.skills.catalog_repo import SkillCatalogRepository
from core.skills.loader import discover_skill_roots, load_skills
from core.skills.visibility import resolve_user_visible_skills
from core.tools.base import ToolExecutionContext
from core.tools.builtin.skill_tools import SkillGetTool
from core.tools.paths import member_scope, shared_root, user_scope, workspace_root
from fastapi.testclient import TestClient
from tests.conftest import register_and_login, tmp_storage_settings

SKILL_MD = (
    "---\nname: Team how-to\ndescription: Team conventions\n---\nFollow the team conventions.\n"
)


def _write_shared_skill(storage_root: str, project_id: str) -> Path:
    skill_dir = shared_root(storage_root, project_id) / "skills" / "team-howto"
    (skill_dir / "scripts").mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(SKILL_MD)
    (skill_dir / "scripts" / "run.py").write_text("print('ok')\n")
    return skill_dir


def test_shared_skills_are_not_discovered_or_loaded(tmp_path) -> None:
    storage = str(tmp_path)
    _write_shared_skill(storage, "p1")
    member = member_scope("p1", "bob")

    roots = discover_skill_roots(storage, member, user_id="bob")
    assert all("/shared/skills" not in str(r) for r in roots)
    assert "team-howto" not in {s.skill_id for s in load_skills(storage, member, user_id="bob")}

    # 个人盘 /workspace/skills 同样不作为技能层。
    own = workspace_root(storage, member) / "skills" / "mine" / "SKILL.md"
    own.parent.mkdir(parents=True)
    own.write_text("---\nname: mine\n---\nbody\n")
    assert "mine" not in {s.skill_id for s in load_skills(storage, member, user_id="bob")}

    # 用户个人层技能在项目内照常生效。
    personal = workspace_root(storage, user_scope("bob")) / "skills" / "my-skill" / "SKILL.md"
    personal.parent.mkdir(parents=True)
    personal.write_text("---\nname: My skill\n---\nmine\n")
    assert "my-skill" in {s.skill_id for s in load_skills(storage, member, user_id="bob")}


async def test_shared_skills_not_in_visibility_or_skill_get(tmp_path) -> None:
    storage = str(tmp_path)
    _write_shared_skill(storage, "p1")
    member = member_scope("p1", "bob")

    class _EmptyCatalog(SkillCatalogRepository):
        def __init__(self) -> None:
            pass

        async def list_visible_for_user(self, **_kwargs):
            return []

        async def list_entries(self, **_kwargs):
            return []

        async def list_by_layer(self, *_args, **_kwargs):
            return []

        async def list_by_ids(self, *_args, **_kwargs):
            return {}

    visible = await resolve_user_visible_skills(
        storage, catalog_repo=_EmptyCatalog(), scope=member, user_id="bob"
    )
    assert all(item.skill_id != "team-howto" for item in visible)

    ctx = ToolExecutionContext(
        user_id="bob",
        username="bob",
        session_id="s1",
        storage_root=storage,
        workspace_scope=member,
        connection_id=None,
        container_name=None,
        registry=None,
    )
    outputs = [out async for out in SkillGetTool().call({"skill_id": "team-howto"}, ctx)]
    assert outputs[-1].is_error is True
    assert outputs[-1].summary == "skill not found"
    assert not hasattr(ResourceScopeType, "PROJECT")


@pytest.fixture
def client(tmp_path):
    app = create_app(
        tmp_storage_settings(tmp_path), dsn=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    )
    with TestClient(app) as test_client:
        yield test_client


def _user_id(client: TestClient, headers: dict) -> str:
    return client.get("/api/auth/me", headers=headers).json()["user"]["id"]


def test_folder_publish_still_works_without_exposing_project_skill_in_composer(
    client: TestClient,
) -> None:
    owner = register_and_login(client, "psk-own")
    member = register_and_login(client, "psk-mem")
    stranger = register_and_login(client, "psk-str")
    owner_id, member_id = _user_id(client, owner), _user_id(client, member)
    container = client.app.state.container
    pid = client.post("/api/projects", headers=owner, json={"name": "T"}).json()["project"]["id"]
    client.portal.call(container.projects.add_member, pid, member_id, "editor")

    for rel, content in {"SKILL.md": SKILL_MD, "scripts/run.py": "print('ok')\n"}.items():
        write = client.post(
            "/api/filesystem/write",
            headers=member,
            json={"project_id": pid, "path": f"/workspace/team-howto/{rel}", "content": content},
        )
        assert write.status_code == 200
    body = {"source": "/workspace/team-howto", "target": "/shared/skills/team-howto"}
    published = client.post(f"/api/projects/{pid}/shared/publish-folder", headers=member, json=body)
    assert published.status_code == 200, published.text
    assert published.json()["created"] == 2
    assert (
        client.post(
            f"/api/projects/{pid}/shared/publish-folder", headers=stranger, json=body
        ).status_code
        == 403
    )

    for headers in (owner, member):
        resp = client.get(
            "/api/composer/mentions/suggest",
            headers=headers,
            params={"resource_kinds": "skill", "project_id": pid},
        )
        assert resp.status_code == 200
        assert all(item.get("slug") != "team-howto" for item in resp.json()["items"])

    resolver = container.resource_resolver
    owner_disk = client.portal.call(container.projects.get_member, pid, owner_id).workspace_scope()
    assert (
        client.portal.call(
            partial(
                resolver.find_accessible_by_slug,
                "team-howto",
                user_id=owner_id,
                workspace_scope=owner_disk,
            )
        )
        is None
    )
    mention = ComposerMention(
        kind="resource", id=f"project:{pid}:team-howto", label="team-howto", intent="invoke"
    )
    resolved = client.portal.call(
        partial(resolver.resolve, mention, workspace_scope=owner_disk, user_id=owner_id)
    )
    assert resolved.denied
