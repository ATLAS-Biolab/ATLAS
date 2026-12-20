"""Export bundled read-only packs to a Docker-host-visible storage location."""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from pathlib import Path


def prepare_plugin_assets(source_root: Path, storage_root: Path, host_storage_root: Path):
    source = source_root / "plugins" / "official-connectors"
    if not source.is_dir():
        return source_root, source_root
    digest = hashlib.sha256()
    for path in sorted(source.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(source).as_posix().encode())
            digest.update(path.read_bytes())
    relative = Path(".runtime-assets") / digest.hexdigest()[:20]
    destination = storage_root / relative
    if not destination.exists():
        # No credentials are stored here. Agent containers mount individual packs read-only.
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
            prepared = Path(temporary) / "bundle"
            shutil.copytree(source, prepared / "plugins" / "official-connectors")
            try:
                prepared.rename(destination)
            except OSError:
                if not destination.is_dir():
                    raise
    return destination, host_storage_root / relative
