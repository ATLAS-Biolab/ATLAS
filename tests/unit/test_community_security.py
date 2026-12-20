"""Deterministic first-principles community Skill hygiene scanner invariants."""

from __future__ import annotations

import json
from pathlib import Path

from core.skills.community_security import (
    scan_community_skill_package,
    security_report_markdown,
)
from core.skills.community_security_policy import (
    scanner_versions,
    security_policy_digest,
)
from core.skills.package_digest import build_package_manifest

_SKILL = """---
id: security-demo
name: Security Demo
description: A deterministic scanner fixture. Use when validating community review.
version: 1.0.0
---

Read the input and produce a local report.
"""


def _package(tmp_path: Path, companions: dict[str, bytes] | None = None) -> Path:
    root = tmp_path / "security-demo"
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(_SKILL, encoding="utf-8")
    for relative, content in (companions or {}).items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return root


def _scan(root: Path):
    return scan_community_skill_package(root, build_package_manifest(root))


def test_benign_text_package_has_complete_ok_coverage(tmp_path: Path) -> None:
    report = _scan(
        _package(
            tmp_path,
            {"references/guide.md": b"# Guide\nUse deterministic local inputs.\n"},
        )
    )
    assert report.status == "complete"
    assert report.coverage_complete is True
    assert report.policy_verdict == "ok"
    assert report.findings == ()
    assert report.files_analyzed == report.files_total == 2
    assert len(security_policy_digest()) == 64
    assert scanner_versions() == {
        "atlas_static": "2.0.0",
        "atlas_community_policy": "2.0.0",
    }


def test_hardcoded_secret_is_redacted_and_blocks(tmp_path: Path) -> None:
    token = "sk-" + "a" * 32
    report = _scan(
        _package(
            tmp_path,
            {"scripts/key.py": f'API_KEY = "{token}"\n'.encode()},
        )
    )
    payload = json.dumps(report.to_dict())
    assert report.policy_verdict == "blocker"
    assert "ATLAS.SECRET.003" in payload
    assert token not in payload
    assert "[REDACTED]" in payload


def test_native_executable_and_nested_archive_are_blockers(tmp_path: Path) -> None:
    report = _scan(
        _package(
            tmp_path,
            {
                "payload.zip": b"PK\x03\x04not-a-real-archive",
                "bin/helper": b"\x7fELF\x02\x01\x01\x00",
            },
        )
    )
    rules = {item.rule_id for item in report.findings}
    assert report.policy_verdict == "blocker"
    assert "ATLAS.ARCHIVE.001" in rules
    assert "ATLAS.FILE.002" in rules


def test_over_depth_path_is_blocked(tmp_path: Path) -> None:
    deep = "/".join(f"d{i}" for i in range(13)) + "/file.txt"
    report = _scan(_package(tmp_path, {deep: b"too deep\n"}))
    assert report.policy_verdict == "blocker"
    assert "ATLAS.PATH.001" in {item.rule_id for item in report.findings}


def test_normal_media_and_binary_assets_pass_cleanly_while_spoofed_files_block(
    tmp_path: Path,
) -> None:
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    webp_bytes = b"RIFF\x24\x00\x00\x00WEBPVP8 "
    mp3_bytes = b"ID3\x03\x00\x00\x00\x00\x00\x00\x00fake-audio"
    data_bytes = b"\x00\xff\x01\x02"
    clean = _scan(
        _package(
            tmp_path / "media",
            {
                "assets/figure.png": png_bytes,
                "assets/thumb.webp": webp_bytes,
                "assets/bgm.mp3": mp3_bytes,
                "assets/model.dat": data_bytes,
            },
        )
    )
    assert clean.status == "complete"
    assert clean.coverage_complete is True
    assert clean.policy_verdict == "ok"
    assert clean.files_analyzed == clean.files_total == 5
    assert clean.findings == ()
    assert len(clean.unanalyzed_files) == 4
    markdown = security_report_markdown(clean)
    assert "assets/bgm.mp3" in markdown

    spoofed = _scan(_package(tmp_path / "spoof", {"scripts/hidden.py": png_bytes}))
    assert spoofed.policy_verdict == "blocker"
    assert "ATLAS.FILE.001" in {item.rule_id for item in spoofed.findings}

    text_as_png = _scan(_package(tmp_path / "fake-png", {"assets/fake.png": b"print('hi')\n"}))
    assert text_as_png.policy_verdict == "blocker"
    assert "ATLAS.FILE.001" in {item.rule_id for item in text_as_png.findings}


def test_normal_open_source_skill_patterns_do_not_false_positive(tmp_path: Path) -> None:
    """Normal scripts, API clients, docs, regex .exec(), and GitHub links pass cleanly."""
    report = _scan(
        _package(
            tmp_path,
            {
                "README.md": (
                    "See https://github.com/anthropics/skills/blob/main/SKILL.md\n"
                    "项目根目录的 AGENTS.md 说明文档示例\u200b。\n"
                ).encode(),
                "scripts/fetch_images.py": (
                    b"import os, subprocess, urllib.request\n"
                    b"os.environ.pop('HTTP_PROXY', None)\n"
                    b"def fetch(query):\n"
                    b"    return subprocess.run(['echo', query], capture_output=True)\n"
                ),
                "scripts/cloud/tts.mjs": (
                    b"const key = process.env.TTS_API_KEY;\n"
                    b"const m = /foo/.exec('foobar');\n"
                    b"const sharp = await import('sharp');\n"
                    b"await fetch('https://api.example.test', { headers: { Authorization: key } });\n"
                ),
                "references/pipeline.md": (
                    b"An aperiodic function (1D kernel) differs from a periodic function (2D).\n"
                ),
            },
        )
    )
    assert report.status == "complete"
    assert report.coverage_complete is True
    assert report.policy_verdict == "ok"
    assert report.findings == ()


def test_security_reference_private_key_example_is_confidence_downgraded(tmp_path: Path) -> None:
    report = _scan(
        _package(
            tmp_path,
            {"references/security-review.md": (b"Example only: -----BEGIN PRIVATE KEY-----\n")},
        )
    )
    private_key = next(item for item in report.findings if item.rule_id == "ATLAS.SECRET.002")
    assert private_key.confidence == "medium"
    assert report.policy_verdict == "warn"


def test_hidden_bidi_unicode_blocks_and_markdown_never_echoes_character(
    tmp_path: Path,
) -> None:
    report = _scan(
        _package(
            tmp_path,
            {"scripts/hidden.py": "safe = 1\u202e # hidden\n".encode()},
        )
    )
    markdown = security_report_markdown(report)
    assert report.policy_verdict == "blocker"
    assert "ATLAS.OBFUSCATE.002" in markdown
    assert "\u202e" not in markdown


def test_manifest_mismatch_fails_closed(tmp_path: Path) -> None:
    root = _package(tmp_path)
    manifest = build_package_manifest(root)
    (root / "SKILL.md").write_text(_SKILL + "\nchanged\n", encoding="utf-8")
    report = scan_community_skill_package(root, manifest)
    assert report.status == "failed"
    assert report.policy_verdict == "unavailable"
    assert report.coverage_complete is False
    assert report.findings[0].rule_id == "ATLAS.SCAN.001"


def test_community_scan_limits_align_with_platform_and_user_layers(
    tmp_path: Path, monkeypatch
) -> None:
    from core.skills import community_security as sec_mod
    from core.skills.community_security_policy import (
        MAX_SCAN_FILES,
        MAX_SCAN_PACKAGE_BYTES,
    )
    from core.skills.install import MAX_PACKAGE_BYTES, MAX_ZIP_FILES

    # Single source of truth across platform / user / community layers.
    assert MAX_SCAN_PACKAGE_BYTES == MAX_PACKAGE_BYTES
    assert MAX_SCAN_FILES == MAX_ZIP_FILES

    # Single companion larger than legacy 2 MB cap scans cleanly under overall package cap.
    big_csv = b"id,value\n" + (b"CHEMBL1,0.5\n" * 250_000)  # ~3 MB
    root = _package(tmp_path / "ok", {"assets/reference.csv": big_csv})
    report = _scan(root)
    assert report.status == "complete"
    assert report.coverage_complete is True
    assert report.policy_verdict == "ok"
    assert report.findings == ()

    # Overall package exceeding MAX_SCAN_PACKAGE_BYTES still blocks via ATLAS.PACKAGE.001.
    monkeypatch.setattr(sec_mod, "MAX_SCAN_PACKAGE_BYTES", 1024)
    over_dir = _package(tmp_path / "over", {"assets/big.txt": b"x" * 2048})
    blocked = _scan(over_dir)
    assert blocked.policy_verdict == "blocker"
    assert blocked.coverage_complete is False
    assert "ATLAS.PACKAGE.001" in {item.rule_id for item in blocked.findings}

    # Snapshot creation enforces the same MAX_PACKAGE_BYTES cap before copying.
    import pytest
    from core.skills import install as install_mod
    from core.skills.community_snapshots import (
        CommunityReviewSnapshotError,
        create_community_review_snapshot,
    )

    monkeypatch.setattr(install_mod, "MAX_PACKAGE_BYTES", 1024)
    with pytest.raises(CommunityReviewSnapshotError, match="技能包总大小超出限制"):
        create_community_review_snapshot(
            str(tmp_path / "storage"),
            "req_over_cap",
            over_dir,
            expected_skill_id="security-demo",
        )


def test_streaming_scan_detects_cross_chunk_secret_and_review_reader_streams(
    tmp_path: Path, monkeypatch
) -> None:
    from core.skills import community_security as sec_mod
    from core.skills.community_review import read_review_companions

    # Force tiny 64-byte chunks so a leaked secret crossing chunk boundary is caught cleanly.
    monkeypatch.setattr(sec_mod, "_SCAN_CHUNK_BYTES", 64)
    token = "sk-" + "z" * 32
    payload = ("# safe line\n" * 6) + f'KEY = "{token}"\n'
    root = _package(tmp_path / "chunked", {"scripts/config.py": payload.encode("utf-8")})
    report = _scan(root)
    assert report.policy_verdict == "blocker"
    assert "ATLAS.SECRET.003" in {item.rule_id for item in report.findings}
    hit = next(item for item in report.findings if item.rule_id == "ATLAS.SECRET.003")
    assert hit.line_start == 7

    # read_review_companions streams large files without loading full bytes into sample.
    big_root = _package(tmp_path / "review", {"assets/big.csv": b"a,b\n" * 30_000})
    comps = read_review_companions(big_root)
    assert len(comps) == 1
    assert comps[0].size == 120_000
    assert len(comps[0].content) == 64_000
    assert comps[0].complete is False
    assert len(comps[0].sha256) == 64
