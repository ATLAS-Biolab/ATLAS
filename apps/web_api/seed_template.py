"""Reuse one system-template seed across pytest app startups.

Production boots initialize missing built-in system templates once on an empty
disk. Under pytest the session fixture builds that migrated DB + template tree
once, then later ``create_app`` calls copy the DB and hardlink the skill tree.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path

from core.config.models import AtlasSettings, PluginsConfig

_READY_ROOTS: set[str] = set()


def template_root() -> Path | None:
    raw = os.environ.get("ATLAS_TEST_SEED_TEMPLATE")
    if not raw:
        return None
    return Path(raw)


def mark_test_seed_ready(storage_root: str) -> None:
    if template_root() is None:
        return
    _READY_ROOTS.add(str(Path(storage_root).expanduser().resolve()))


def apply_test_seed_template(settings: AtlasSettings) -> bool:
    """Clone the session template into this app. True means skip seed and baseline."""
    template = template_root()
    if template is None:
        return False
    # The shared pytest template is built with the default plugin seed_dir;
    # tests overriding or disabling plugins.seed_dir must boot from a clean DB/storage.
    if str(settings.plugins.seed_dir).strip() != PluginsConfig().seed_dir:
        return False
    root = Path(settings.storage.root).expanduser().resolve()
    _copy_database_if_absent(settings.database.url, template / "app.db")
    if str(root) in _READY_ROOTS:
        return True
    if _storage_has_entries(root):
        return False
    _link_tree(template / "storage", root)
    _READY_ROOTS.add(str(root))
    return True


def checkpoint_sqlite(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()


def _copy_database_if_absent(url: str, source: Path) -> None:
    target = _sqlite_file(url)
    if target is None or target.exists() or not source.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _sqlite_file(url: str) -> Path | None:
    if not url.startswith("sqlite"):
        return None
    path = url.replace("sqlite+aiosqlite:///", "")
    if path.startswith("./"):
        path = path[2:]
    if path in {"", ":memory:"}:
        return None
    return Path(path)


def _storage_has_entries(root: Path) -> bool:
    if not root.exists():
        return False
    return any(root.iterdir())


def _link_tree(source: Path, dest: Path) -> None:
    if not source.is_dir():
        return
    shutil.copytree(source, dest, copy_function=_link_or_copy, dirs_exist_ok=True)


def _link_or_copy(source: str, dest: str) -> None:
    try:
        os.link(source, dest)
    except OSError:
        shutil.copy2(source, dest)
