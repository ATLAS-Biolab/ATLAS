"""Contract tests for vertical-business decoupling and the community preset.

Proves that ATLAS can boot and serve a completely domain-neutral community
distribution with zero bundled biomedical resource templates, zero vertical
connector packs, and zero domain-locked core prompts.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from apps.web_api.app_factory import create_app
from apps.web_api.di import _build_resource_catalog
from apps.web_api.wiring.plugin_packs import resolve_plugin_seed_dir
from core.config.loader import load_settings
from core.config.models import (
    AtlasSettings,
    DatabaseConfig,
    PluginsConfig,
    ResourcesConfig,
    StorageConfig,
)
from core.dream.consolidator import _DREAM_SYSTEM_PROMPT
from core.orchestration.draft_enhancer import DRAFT_SYSTEM_PROMPT
from core.paths import project_root
from core.prompts.assistant_rules import _PROJECTS_LINKS
from core.prompts.shared_rules import MAIN_IDENTITY
from core.resources import OfficialResourceCatalog, ResourceScope, ResourceScopeType
from core.resources.official_catalog import is_disabled_catalog_path
from fastapi.testclient import TestClient

_VERTICAL_TERMS = (
    "aidd",
    "drug discovery",
    "药物研发",
    "docking",
    "kinase",
    "uniprot",
    "chembl",
)


def test_official_catalog_explicit_opt_out_returns_empty(tmp_path: Path, monkeypatch) -> None:
    assert is_disabled_catalog_path("")
    assert is_disabled_catalog_path("none")
    assert is_disabled_catalog_path(" NONE ")
    assert not is_disabled_catalog_path(None)
    assert not is_disabled_catalog_path("config/resources.catalog.yaml")

    assert OfficialResourceCatalog(path="none").list() == []
    assert OfficialResourceCatalog(path="").list() == []
    assert OfficialResourceCatalog(path="NONE").list() == []

    monkeypatch.setenv("ATLAS_RESOURCES_CATALOG", "")
    assert OfficialResourceCatalog().list() == []

    monkeypatch.setenv("ATLAS_RESOURCES_CATALOG", "none")
    assert OfficialResourceCatalog().list() == []

    # Explicit local overlay still works even when built-in templates are disabled.
    overlay = tmp_path / "local.yaml"
    overlay.write_text(
        "resources:\n"
        "  - ref: acme/only-local\n"
        "    kind: http_api\n"
        "    name: Local Only\n"
        "    slug: only-local\n"
        "    version: 1.0.0\n"
        "    description: Custom local entry.\n"
        "    config:\n"
        "      base_url: https://example.com\n"
        "    tags: [api]\n"
        "    category: other\n",
        encoding="utf-8",
    )
    catalog = OfficialResourceCatalog(path="none", local_path=overlay)
    assert [item.ref for item in catalog.list()] == ["acme/only-local"]


def _default_community_config_path() -> Path:
    cfg_dir = project_root() / "config"
    preset = cfg_dir / "atlas.community.yaml"
    return preset if preset.is_file() else cfg_dir / "atlas.default.yaml"


def test_loader_preserves_empty_env_and_yaml_opt_out(tmp_path: Path, monkeypatch) -> None:
    community_yaml = _default_community_config_path()
    assert community_yaml.is_file()

    monkeypatch.delenv("ATLAS_RESOURCES_CATALOG", raising=False)
    monkeypatch.delenv("ATLAS_PLUGINS_SEED_DIR", raising=False)
    settings = load_settings(config_path=community_yaml)
    assert settings.edition.product == "community"
    assert settings.edition.org_model == "single"
    assert settings.resources.catalog_path == "none"
    assert settings.plugins.seed_dir == "plugins/official-connectors"
    assert settings.hpc.enabled is False
    assert settings.container.runtime == "sandbox"
    assert settings.container.secret_egress.enabled is True
    assert settings.remote_compute.enabled is True
    assert settings.remote_compute.allow_private_hosts is False
    resolved_seed = resolve_plugin_seed_dir(settings)
    assert resolved_seed is not None and resolved_seed.name == "official-connectors"

    # Explicit "none" env opt-out disables startup plugin-pack seeding cleanly.
    monkeypatch.setenv("ATLAS_PLUGINS_SEED_DIR", "none")
    assert resolve_plugin_seed_dir(load_settings(config_path=community_yaml)) is None

    # Empty env overrides must take effect rather than being ignored as falsy.
    monkeypatch.setenv("ATLAS_RESOURCES_CATALOG", "")
    monkeypatch.setenv("ATLAS_PLUGINS_SEED_DIR", "")
    env_disabled = load_settings(config_path=project_root() / "config" / "atlas.default.yaml")
    assert env_disabled.resources.catalog_path == ""
    assert env_disabled.plugins.seed_dir == ""
    assert resolve_plugin_seed_dir(env_disabled) is None

    # Explicit YAML null also normalizes to "" rather than "None".
    null_yaml = tmp_path / "null.yaml"
    null_yaml.write_text("resources:\n  catalog_path: null\nplugins:\n  seed_dir: null\n")
    monkeypatch.delenv("ATLAS_RESOURCES_CATALOG", raising=False)
    monkeypatch.delenv("ATLAS_PLUGINS_SEED_DIR", raising=False)
    null_settings = load_settings(config_path=null_yaml)
    assert null_settings.resources.catalog_path == ""
    assert null_settings.plugins.seed_dir == ""
    assert resolve_plugin_seed_dir(null_settings) is None


def test_resolve_plugin_seed_dir_default_preserved() -> None:
    default_settings = AtlasSettings(plugins=PluginsConfig(seed_dir="plugins/official-connectors"))
    resolved = resolve_plugin_seed_dir(default_settings)
    assert resolved is not None
    assert resolved.name == "official-connectors"


def test_core_prompts_are_domain_neutral() -> None:
    combined = "\n".join(
        [MAIN_IDENTITY, _PROJECTS_LINKS, _DREAM_SYSTEM_PROMPT, DRAFT_SYSTEM_PROMPT]
    ).lower()
    for term in _VERTICAL_TERMS:
        assert term not in combined, f"found vertical term {term!r} in core prompt"


def test_community_missing_catalog_does_not_seed_builtin_templates(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("ATLAS_RESOURCES_CATALOG", raising=False)
    monkeypatch.delenv("ATLAS_RESOURCES_LOCAL", raising=False)
    missing = tmp_path / "does-not-exist.yaml"
    settings = AtlasSettings(resources=ResourcesConfig(catalog_path=str(missing)))
    assert _build_resource_catalog(settings).list() == []

    custom = tmp_path / "custom.yaml"
    custom.write_text(
        "resources:\n"
        "  - ref: acme/custom-api\n"
        "    kind: http_api\n"
        "    name: Custom API\n"
        "    slug: custom-api\n"
        "    version: 1.0.0\n"
        "    description: Explicit custom catalog entry.\n"
        "    config:\n"
        "      base_url: https://example.org\n"
        "    tags: [api]\n"
        "    category: other\n",
        encoding="utf-8",
    )
    custom_settings = AtlasSettings(resources=ResourcesConfig(catalog_path=str(custom)))
    assert [item.ref for item in _build_resource_catalog(custom_settings).list()] == [
        "acme/custom-api"
    ]


def test_community_preset_boots_without_vertical_resources_or_packs(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("ATLAS_RESOURCES_CATALOG", raising=False)
    monkeypatch.setenv("ATLAS_PLUGINS_SEED_DIR", "none")
    community_yaml = _default_community_config_path()
    base = load_settings(config_path=community_yaml)
    settings = replace(
        base,
        database=DatabaseConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'community.db'}"),
        storage=StorageConfig(root=str(tmp_path / "storage")),
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        container = app.state.container
        assert container.resource_catalog.list() == []
        assert container.plugin_pack_registry is not None
        assert container.plugin_pack_registry.is_loaded is True
        assert container.plugin_pack_registry.list_all() == []

        reg = client.post(
            "/api/auth/register",
            json={
                "username": "commuser",
                "password": "secret123",
                "password_confirm": "secret123",
                "email": "commuser@example.test",
                "nickname": "Community User",
            },
        )
        assert reg.status_code in (200, 201), reg.text
        login = client.post(
            "/api/auth/login",
            json={"username": "commuser", "password": "secret123"},
        )
        assert login.status_code == 200, login.text
        token = login.json()["auth_session_id"]
        headers = {"Authorization": f"Bearer {token}"}

        resp = client.get("/api/resources?scope_type=public", headers=headers)
        assert resp.status_code == 200, resp.text
        items = resp.json()["items"]
        slugs = {item["slug"] for item in items}
        kinds = {item["kind"] for item in items}
        assert "plugin" not in kinds
        assert "database" not in kinds
        assert "software_package" not in kinds
        assert kinds <= {"agent_profile", "skill"}
        assert slugs.isdisjoint({"uniprot", "chembl", "pubchem", "pdb"})

        # Resolver and MCP discovery share the same empty catalog (cannot resolve pharma refs).
        assert (
            container.resource_resolver._catalog().list() == []  # noqa: SLF001
        )
        # DB public scope also has zero plugin-pack rows seeded.
        import asyncio

        public_rows = asyncio.run(
            container.resources.list_for_scope(ResourceScope(type=ResourceScopeType.PUBLIC))
        )
        assert all(row.kind != "plugin" for row in public_rows)
