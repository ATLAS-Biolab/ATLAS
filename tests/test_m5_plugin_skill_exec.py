from __future__ import annotations

import json

import pytest
from core.skills import load_skills
from core.tools.base import ToolExecutionContext
from core.tools.builtin.skill_tools import SkillGetTool
from core.tools.paths import user_scope
from core.tools.registry import ToolRegistry


@pytest.mark.asyncio
async def test_skill_get_loads_system_template_skill(tmp_path) -> None:
    from core.skills.sync import ensure_system_template_skills

    ensure_system_template_skills(str(tmp_path))
    tool = SkillGetTool()
    ctx = ToolExecutionContext(
        user_id="u1",
        username="u1",
        session_id="web_test",
        storage_root=str(tmp_path),
        workspace_scope=user_scope("u1"),
        connection_id=None,
        container_name=None,
        registry=ToolRegistry(),
    )
    outputs = [item async for item in tool.call({"skill_id": "skill-creator"}, ctx)]
    assert outputs
    payload = json.loads(outputs[0].details)
    assert payload["skill_id"] == "skill-creator"
    assert "技能创建器" in payload["body"]


def test_system_template_skills_are_discoverable(tmp_path) -> None:
    from core.skills.sync import ensure_system_template_skills

    ensure_system_template_skills(str(tmp_path))
    skills = load_skills(str(tmp_path), user_scope("u1"))
    ids = {skill.skill_id for skill in skills}
    assert ids == {"skill-creator"}
