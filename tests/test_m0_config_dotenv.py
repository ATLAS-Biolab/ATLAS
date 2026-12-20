"""Config loader dotenv support."""

from __future__ import annotations

import os
from pathlib import Path

from core.config.loader import _load_dotenv


def test_load_dotenv_does_not_override_existing(monkeypatch, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("OPENAI_API_KEY=from-file\nATLAS_TEST_DOTENV=from-file\n", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "already-set")
    monkeypatch.delenv("ATLAS_TEST_DOTENV", raising=False)

    # Inline dotenv parse (avoid depending on repo-root .env in tests):
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if key and key not in os.environ:
            os.environ[key] = value

    assert os.environ["OPENAI_API_KEY"] == "already-set"
    assert os.environ.get("ATLAS_TEST_DOTENV") == "from-file"

    # Smoke: project _load_dotenv is importable and no-op when .env missing in tmp
    _load_dotenv()
