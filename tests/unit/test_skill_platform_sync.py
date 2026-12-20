"""Platform skill runtime packaging, publish version formula, and system templates."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from core.skills.change_requests import apply_approved_content_package
from core.skills.install import install_platform_skill_package
from core.skills.loader import load_skill_file
from core.skills.package_write import load_revision_skill_document
from core.skills.paths import (
    SYSTEM_TEMPLATE_SKILL_IDS,
    internal_skills_root,
    platform_skills_root,
    skill_revisions_root,
)
from core.skills.sync import (
    SkillPackageNotFoundError,
    ensure_system_template_skills,
    is_system_template,
    list_system_template_ids,
    pack_platform_skill_zip,
    reset_system_template_skill,
    resolve_platform_publish_version,
)


def _md(skill_id: str, version: str, body: str = "Do it.", extra: str = "") -> str:
    return (
        f"---\nid: {skill_id}\nname: {skill_id}\n"
        f"description: A skill named {skill_id} for tests\n"
        f"version: {version}\n{extra}---\n\n{body}\n"
    )


def test_resolve_platform_publish_version_max() -> None:
    assert resolve_platform_publish_version("2.0.0", "1.3.0") == "2.0.0"
    assert resolve_platform_publish_version("1.0.0", "1.3.0") == "1.4.0"
    assert resolve_platform_publish_version(None, "1.3.0") == "1.4.0"
    assert resolve_platform_publish_version("not-semver", "1.3.0") == "1.4.0"
    assert resolve_platform_publish_version("1.4.0", "1.3.0") == "1.4.0"


def test_install_overwrite_keeps_higher_uploaded_version(tmp_path: Path) -> None:
    root = str(tmp_path)
    first = install_platform_skill_package(root, _md("plat-a", "1.3.0"), companions=[]).skill
    assert first.version == "1.3.0"
    again = install_platform_skill_package(
        root, _md("plat-a", "2.0.0", "Updated."), companions=[], overwrite=True
    ).skill
    assert again.version == "2.0.0"
    bumped = install_platform_skill_package(
        root, _md("plat-a", "1.0.0", "Older zip."), companions=[], overwrite=True
    ).skill
    assert bumped.version == "2.1.0"


def test_apply_approved_content_uses_publish_formula(tmp_path: Path) -> None:
    skill_dir = platform_skills_root(str(tmp_path)) / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(_md("demo", "1.3.0", "orig"), encoding="utf-8")
    version, _installed = apply_approved_content_package(
        str(tmp_path), "demo", _md("demo", "2.0.0", "new")
    )
    assert version == "2.0.0"
    text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert "version: 2.0.0" in text
    assert "forked_from" not in text


def test_system_templates_catalog_and_once_init(tmp_path: Path) -> None:
    assert set(list_system_template_ids()) == SYSTEM_TEMPLATE_SKILL_IDS
    assert set(list_system_template_ids()) == {"skill-creator"}
    assert is_system_template("skill-creator") is True
    assert is_system_template("skill-reviewer") is False
    assert is_system_template("community-reviewer") is False
    assert is_system_template("onboarding") is False
    assert is_system_template("agent-builder") is False

    ws = str(tmp_path / "ws")
    install_platform_skill_package(ws, _md("local-only", "1.0.0"), companions=[])
    initialized = ensure_system_template_skills(ws)
    assert set(initialized) == SYSTEM_TEMPLATE_SKILL_IDS
    assert (platform_skills_root(ws) / "local-only" / "SKILL.md").is_file()
    assert not (internal_skills_root(ws) / "community-reviewer").exists()

    # Admin edit stays untouched on subsequent restarts regardless of version.
    dest = platform_skills_root(ws) / "skill-creator" / "SKILL.md"
    dest.write_text(_md("skill-creator", "0.0.1", "custom runtime body"), encoding="utf-8")
    assert ensure_system_template_skills(ws) == []
    assert "custom runtime body" in dest.read_text(encoding="utf-8")


def test_reset_system_template_archives_previous_and_restores_default(tmp_path: Path) -> None:
    ws = str(tmp_path / "ws")
    ensure_system_template_skills(ws)
    dest = platform_skills_root(ws) / "skill-creator" / "SKILL.md"
    dest.write_text(_md("skill-creator", "9.9.9", "custom hotfix"), encoding="utf-8")

    result = reset_system_template_skill(ws, "skill-creator")
    assert result.skill_id == "skill-creator"
    assert result.revision_id is not None
    assert result.revision_archive_path is not None
    assert str(result.revision_archive_path).endswith(".zip")
    revision = skill_revisions_root(ws) / str(result.revision_archive_path)
    assert revision.is_file()
    assert "custom hotfix" in load_revision_skill_document(revision).body
    assert "custom hotfix" not in dest.read_text(encoding="utf-8")

    with pytest.raises(SkillPackageNotFoundError):
        reset_system_template_skill(ws, "not-a-template")

    # Medium #1: corrupted YAML in runtime SKILL.md still resets cleanly instead of crashing.
    dest.write_text("---\nname: [corrupted\n---\n\nbroken\n", encoding="utf-8")
    recovered = reset_system_template_skill(ws, "skill-creator")
    assert recovered.revision_id is not None
    assert recovered.revision_version == "0.1.0"
    assert "技能创建器" in dest.read_text(encoding="utf-8")


def test_pack_zip_layout_and_no_bump(tmp_path: Path) -> None:
    root = str(tmp_path)
    install_platform_skill_package(root, _md("open-targets", "1.0.1"), companions=[])
    script = platform_skills_root(root) / "open-targets" / "scripts" / "run.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_bytes(b"print(1)\n")
    before = load_skill_file(platform_skills_root(root) / "open-targets" / "SKILL.md").version
    data, filename, version = pack_platform_skill_zip(root, "open-targets")
    assert filename == "open-targets-1.0.1.zip"
    assert version == before
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = set(archive.namelist())
    assert "open-targets/SKILL.md" in names
    assert "open-targets/scripts/run.py" in names
    after = load_skill_file(platform_skills_root(root) / "open-targets" / "SKILL.md").version
    assert after == before

    with pytest.raises(SkillPackageNotFoundError):
        pack_platform_skill_zip(root, "missing-skill")
