"""App startups in pytest reuse one bundled-skill seed."""

from __future__ import annotations

import os
from pathlib import Path

from apps.web_api.app_factory import create_app
from core.config.models import AtlasSettings, AuthConfig, DatabaseConfig, StorageConfig
from core.skills import sync as skill_sync
from fastapi.testclient import TestClient


def test_later_app_startup_hardlinks_seed_template(tmp_path, monkeypatch) -> None:
    calls = {"n": 0}
    real = skill_sync.ensure_system_template_skills

    def spy(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(skill_sync, "ensure_system_template_skills", spy)
    storage = tmp_path / "ws"
    settings = AtlasSettings(
        database=DatabaseConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"),
        storage=StorageConfig(root=str(storage)),
        auth=AuthConfig(),
    )
    with TestClient(create_app(settings)):
        pass

    template = Path(os.environ["ATLAS_TEST_SEED_TEMPLATE"])
    source = template / "storage" / "skills" / "platform" / "skill-creator" / "SKILL.md"
    cloned = storage / "skills" / "platform" / "skill-creator" / "SKILL.md"
    assert calls["n"] == 0
    assert cloned.is_file()
    assert source.stat().st_ino == cloned.stat().st_ino
