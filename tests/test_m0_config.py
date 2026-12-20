"""M0 configuration layering tests."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from core.config import load_settings


def test_load_settings_defaults() -> None:
    settings = load_settings()
    assert settings.app_name == "atlas"
    assert settings.debug is False
    assert settings.orchestration.max_iterations == 1024
    assert settings.orchestration.subagent_max_iterations == 512
    assert settings.orchestration.tool_calling_mode == "generic"


def test_yaml_overrides_deploy_defaults_not_platform_managed(tmp_path: Path) -> None:
    config = tmp_path / "atlas.yaml"
    config.write_text(
        yaml.dump(
            {
                "app": {"name": "atlas-test", "debug": True},
                "orchestration": {"max_iterations": 10, "default_model": "test-model"},
            }
        ),
        encoding="utf-8",
    )
    settings = load_settings(config_path=config)
    assert settings.app_name == "atlas-test"
    assert settings.debug is True
    # Platform-managed & retired keys do not load from YAML anymore.
    assert settings.orchestration.max_iterations == 1024
    assert not hasattr(settings.orchestration, "default_model")


def test_env_ignores_removed_platform_vars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "atlas.yaml"
    config.write_text(
        yaml.dump({"orchestration": {"max_iterations": 10}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ATLAS_ORCHESTRATION_MAX_ITERATIONS", "5")
    monkeypatch.setenv("ATLAS_ORCHESTRATION_MODEL", "env-model")
    settings = load_settings(config_path=config)
    assert settings.orchestration.max_iterations == 1024


def test_env_debug_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATLAS_DEBUG", "true")
    settings = load_settings()
    assert settings.debug is True
    monkeypatch.delenv("ATLAS_DEBUG", raising=False)


def test_relative_storage_root_anchors_at_repo_not_cwd(tmp_path, monkeypatch) -> None:
    from core.paths import project_root

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ATLAS_STORAGE_ROOT", "./data/workspace")
    settings = load_settings()
    assert settings.storage.root == str((project_root() / "data" / "workspace").resolve())

    absolute = tmp_path / "nas"
    monkeypatch.setenv("ATLAS_STORAGE_ROOT", str(absolute))
    assert load_settings().storage.root == str(absolute.resolve())


def test_draft_enhancement_config_uses_builtin_defaults(tmp_path, monkeypatch):
    config = tmp_path / "draft.yaml"
    config.write_text("draft_enhancement:\n  timeout_seconds: 15\n  max_context_chars: 3000\n")
    monkeypatch.setenv("ATLAS_DRAFT_ENHANCEMENT_TIMEOUT_SECONDS", "20")
    settings = load_settings(config_path=config)
    assert settings.draft_enhancement.timeout_seconds == 120
    assert settings.draft_enhancement.max_context_chars == 6000
    assert settings.draft_enhancement.max_parts == 128
