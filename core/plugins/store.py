"""Content-addressed immutable plugin pack store & ingest service.

Single canonical runtime store layout::

    {storage_root}/plugins/
      ├── index.json                      # {"packs": {"example-pack": "<digest>", ...}}
      └── <pack_id>/
          └── <sha256[:20]>/              # immutable validated pack contents
              ├── plugin.json
              ├── mcp.json                # optional
              ├── icon.*                  # optional
              └── skills/                 # optional

Both ``web_api`` and ``sandbox-runner`` read from this single shared CAS store.
Seed-directory sync at startup and future Admin ``.zip`` uploads / Marketplace
installs all run through ``PluginIngestService`` identically.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from core.plugins.mcp_pack_loader import load_mcp_skill_pack
from core.plugins.mcp_pack_models import McpSkillPackManifest, PluginLoadDiagnostic

log = logging.getLogger(__name__)

_INDEX_FILE = "index.json"
_LOCK_FILE = ".ingest.lock"
_SKIP_NAMES = {"__pycache__", ".DS_Store"}
_MAX_ARCHIVE_FILES = 2000
_MAX_ARCHIVE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MiB
_EXTRACT_CHUNK_BYTES = 64 * 1024
_PACK_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{20,64}$")


@dataclass(frozen=True)
class IngestedPluginPack:
    pack_id: str
    digest: str
    root_path: Path
    manifest: McpSkillPackManifest


def _is_ignored(rel: Path | PurePosixPath) -> bool:
    return any(part in _SKIP_NAMES or part.startswith(".") for part in rel.parts)


def compute_pack_digest(pack_dir: Path) -> str:
    """Deterministic 20-char SHA-256 digest over all non-hidden files in ``pack_dir``."""
    base = pack_dir.resolve()
    hasher = hashlib.sha256()
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(base)
        if _is_ignored(rel):
            continue
        if path.is_symlink():
            raise ValueError(f"{pack_dir}: symlinks are not allowed in plugin packs ({rel})")
        if not path.is_file():
            continue
        hasher.update(rel.as_posix().encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(path.read_bytes())
        hasher.update(b"\x00")
    return hasher.hexdigest()[:20]


def _copy_pack_tree(source: Path, dest: Path) -> None:
    """Copy a validated pack directory into ``dest``, rejecting symlinks & hidden junk."""
    base = source.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    for item in sorted(base.rglob("*")):
        rel = item.relative_to(base)
        if _is_ignored(rel):
            continue
        if item.is_symlink():
            raise ValueError(f"{source}: symlinks are not allowed in plugin packs ({rel})")
        target = dest / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            # Ensure sandbox non-root UIDs can read/execute mounted assets cleanly.
            mode = 0o755 if (item.stat().st_mode & 0o111) else 0o644
            os.chmod(target, mode)
    for root, dirs, _files in os.walk(dest):
        os.chmod(root, 0o755)
        for dirname in dirs:
            os.chmod(Path(root) / dirname, 0o755)


def is_valid_pack_id(value: str) -> bool:
    return bool(_PACK_ID_RE.match(value))


def is_valid_digest(value: str) -> bool:
    return bool(_DIGEST_RE.match(value))


class PluginPackStore:
    """Read/write immutable content-addressed plugin packs under ``{storage_root}/plugins/``."""

    def __init__(self, storage_root: Path | str) -> None:
        self._root = Path(storage_root).expanduser().resolve() / "plugins"

    @property
    def root(self) -> Path:
        return self._root

    @contextlib.contextmanager
    def index_lock(self) -> Iterator[None]:
        """Advisory file lock serializing ``index.json`` RMW and GC across processes."""
        self._root.mkdir(parents=True, exist_ok=True)
        lock_path = self._root / _LOCK_FILE
        with lock_path.open("a+", encoding="utf-8") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _read_index_raw(self) -> dict[str, object]:
        index_path = self._root / _INDEX_FILE
        if not index_path.is_file():
            return {}
        try:
            raw = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return raw if isinstance(raw, dict) else {}

    def active_digests(self) -> dict[str, str]:
        raw = self._read_index_raw()
        packs = raw.get("packs")
        if not isinstance(packs, dict):
            return {}
        return {
            str(pack_id): str(digest)
            for pack_id, digest in packs.items()
            if is_valid_pack_id(str(pack_id)) and is_valid_digest(str(digest))
        }

    def active_sources(self) -> dict[str, str]:
        raw = self._read_index_raw()
        sources = raw.get("sources")
        if not isinstance(sources, dict):
            return {}
        return {
            str(pack_id): str(src)
            for pack_id, src in sources.items()
            if is_valid_pack_id(str(pack_id)) and str(src).strip()
        }

    def pack_dir(self, pack_id: str, digest: str | None = None) -> Path | None:
        if not is_valid_pack_id(pack_id):
            return None
        resolved_digest = digest or self.active_digests().get(pack_id)
        if not resolved_digest or not is_valid_digest(resolved_digest):
            return None
        candidate = (self._root / pack_id / resolved_digest).resolve()
        if not candidate.is_relative_to(self._root.resolve()):
            return None
        return candidate if candidate.is_dir() else None

    def skills_dir(self, pack_id: str, digest: str | None = None) -> Path | None:
        root = self.pack_dir(pack_id, digest=digest)
        if root is None:
            return None
        skills = root / "skills"
        return skills if skills.is_dir() else None

    def load_all(self) -> tuple[list[IngestedPluginPack], list[PluginLoadDiagnostic]]:
        digests = self.active_digests()
        loaded: list[IngestedPluginPack] = []
        diagnostics: list[PluginLoadDiagnostic] = []
        for pack_id in sorted(digests):
            digest = digests[pack_id]
            target = self.pack_dir(pack_id, digest=digest)
            if target is None:
                diagnostics.append(
                    PluginLoadDiagnostic(
                        path=self._root / pack_id / digest,
                        error=f"missing CAS bundle for '{pack_id}' ({digest})",
                    )
                )
                continue
            try:
                manifest = load_mcp_skill_pack(target, expect_dir_name=False, digest=digest)
            except ValueError as exc:
                diagnostics.append(
                    PluginLoadDiagnostic(path=target / "plugin.json", error=str(exc))
                )
                continue
            loaded.append(
                IngestedPluginPack(
                    pack_id=manifest.pack_id,
                    digest=digest,
                    root_path=target,
                    manifest=manifest,
                )
            )
        return loaded, diagnostics

    def commit_pack_dir(self, pack_id: str, digest: str, source_dir: Path) -> Path:
        """Atomically place ``source_dir`` at ``{root}/{pack_id}/{digest}``."""
        if not is_valid_pack_id(pack_id) or not is_valid_digest(digest):
            raise ValueError(f"invalid pack id or digest: {pack_id!r}, {digest!r}")
        pack_parent = self._root / pack_id
        pack_parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self._root, 0o755)
        os.chmod(pack_parent, 0o755)
        dest = pack_parent / digest
        if dest.is_dir():
            return dest
        staging_parent = tempfile.mkdtemp(prefix=f".stage-{digest}-", dir=str(pack_parent))
        staging_dir = Path(staging_parent) / "bundle"
        try:
            _copy_pack_tree(source_dir, staging_dir)
            try:
                os.replace(staging_dir, dest)
            except OSError:
                if not dest.is_dir():
                    raise
        finally:
            shutil.rmtree(staging_parent, ignore_errors=True)
        return dest

    def write_index(
        self,
        digests: dict[str, str],
        *,
        sources: dict[str, str] | None = None,
    ) -> None:
        """Atomically persist ``index.json`` mapping ``pack_id -> active_digest``."""
        self._root.mkdir(parents=True, exist_ok=True)
        body: dict[str, object] = {"packs": dict(sorted(digests.items()))}
        if sources is not None:
            filtered_sources = {k: v for k, v in sorted(sources.items()) if k in digests}
            body["sources"] = filtered_sources
        payload = json.dumps(body, indent=2, sort_keys=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".index-", suffix=".tmp", dir=str(self._root))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.chmod(tmp_name, 0o644)
            os.replace(tmp_name, self._root / _INDEX_FILE)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def gc_stale(
        self,
        active: dict[str, str],
        *,
        keep_previous: bool = True,
        min_age_seconds: float = 0.0,
    ) -> list[Path]:
        """Delete unreferenced digest directories under ``{root}/<pack_id>/``.

        Defaults to ``keep_previous=True`` so rolling deploys and in-flight turns
        pinned to the immediately prior digest remain intact until superseded again.
        """
        removed: list[Path] = []
        if not self._root.is_dir():
            return removed
        now = time.time()
        for pack_dir in sorted(self._root.iterdir()):
            if not pack_dir.is_dir() or pack_dir.name.startswith("."):
                continue
            current_digest = active.get(pack_dir.name)
            entries = [
                child
                for child in sorted(
                    pack_dir.iterdir(),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if child.is_dir() and not child.name.startswith(".")
            ]
            kept_extra = 0
            for child in entries:
                if child.name == current_digest:
                    continue
                if keep_previous and kept_extra < 1:
                    kept_extra += 1
                    continue
                if min_age_seconds > 0:
                    try:
                        age = now - child.stat().st_mtime
                    except OSError:
                        age = min_age_seconds
                    if age < min_age_seconds:
                        continue
                shutil.rmtree(child, ignore_errors=True)
                removed.append(child)
            # Clean up empty parent pack directory if no digests remain.
            if current_digest is None:
                with contextlib.suppress(OSError):
                    remaining = [c for c in pack_dir.iterdir() if not c.name.startswith(".")]
                    if not remaining:
                        pack_dir.rmdir()
        return removed


class PluginIngestService:
    """Validate and ingest plugin packs from a seed directory or ``.zip`` archive into CAS."""

    def __init__(self, store: PluginPackStore) -> None:
        self._store = store

    @property
    def store(self) -> PluginPackStore:
        return self._store

    def ingest_pack_dir(
        self,
        pack_dir: Path | str,
        *,
        expect_dir_name: bool = True,
        update_index: bool = True,
        gc: bool = True,
        keep_previous: bool = True,
        source: str = "seed",
    ) -> IngestedPluginPack:
        src_path = Path(pack_dir).resolve()
        manifest = load_mcp_skill_pack(src_path, expect_dir_name=expect_dir_name)
        digest = compute_pack_digest(src_path)
        dest = self._store.commit_pack_dir(manifest.pack_id, digest, src_path)
        committed_manifest = load_mcp_skill_pack(dest, expect_dir_name=False, digest=digest)
        if update_index:
            with self._store.index_lock():
                index = self._store.active_digests()
                sources = self._store.active_sources()
                index[manifest.pack_id] = digest
                sources[manifest.pack_id] = source
                self._store.write_index(index, sources=sources)
                if gc:
                    self._store.gc_stale(index, keep_previous=keep_previous)
        return IngestedPluginPack(
            pack_id=committed_manifest.pack_id,
            digest=digest,
            root_path=dest,
            manifest=committed_manifest,
        )

    def ingest_from_dir(
        self,
        seed_dir: Path | str,
        *,
        prune_missing: bool = False,
        gc: bool = True,
        keep_previous: bool = True,
        source: str = "seed",
    ) -> tuple[list[IngestedPluginPack], list[PluginLoadDiagnostic]]:
        """Validate every ``*/plugin.json`` under ``seed_dir`` and commit into CAS."""
        base = Path(seed_dir).expanduser().resolve()
        ingested: list[IngestedPluginPack] = []
        diagnostics: list[PluginLoadDiagnostic] = []
        seen_seed_ids: set[str] = set()
        if base.is_dir():
            for plugin_json in sorted(base.glob("*/plugin.json")):
                try:
                    item = self.ingest_pack_dir(
                        plugin_json.parent,
                        expect_dir_name=True,
                        update_index=False,
                        gc=False,
                        source=source,
                    )
                except ValueError as exc:
                    diagnostics.append(PluginLoadDiagnostic(path=plugin_json, error=str(exc)))
                    continue
                ingested.append(item)
                seen_seed_ids.add(item.pack_id)
        with self._store.index_lock():
            existing_index = self._store.active_digests()
            existing_sources = self._store.active_sources()
            if prune_missing:
                index: dict[str, str] = {}
                sources: dict[str, str] = {}
                for pid, digest in existing_index.items():
                    prior_source = existing_sources.get(pid, "seed")
                    if prior_source != source:
                        index[pid] = digest
                        sources[pid] = prior_source
            else:
                index = dict(existing_index)
                sources = dict(existing_sources)
            for item in ingested:
                index[item.pack_id] = item.digest
                sources[item.pack_id] = source
            self._store.write_index(index, sources=sources)
            if gc:
                self._store.gc_stale(index, keep_previous=keep_previous)
        return ingested, diagnostics

    def ingest_from_archive(
        self,
        archive_path: Path | str,
        *,
        source: str = "archive",
    ) -> IngestedPluginPack:
        """Safely extract and ingest a single plugin pack ``.zip`` archive into CAS."""
        archive = Path(archive_path).expanduser().resolve()
        if not archive.is_file() or not zipfile.is_zipfile(archive):
            raise ValueError(f"{archive}: not a valid zip archive")
        with tempfile.TemporaryDirectory(prefix="atlas-plugin-zip-") as tmp:
            extract_root = (Path(tmp) / "extracted").resolve()
            extract_root.mkdir(parents=True, exist_ok=True)
            total_bytes = 0
            file_count = 0
            seen_targets: set[Path] = set()
            with zipfile.ZipFile(archive, "r") as zf:
                for info in zf.infolist():
                    name = info.filename
                    if not name or name.endswith("/"):
                        continue
                    if "\\" in name or "\x00" in name:
                        raise ValueError(f"{archive}: unsafe zip path '{name}'")
                    rel = PurePosixPath(name)
                    if rel.is_absolute() or any(part in {"", ".", ".."} for part in rel.parts):
                        raise ValueError(f"{archive}: unsafe zip path '{name}'")
                    if _is_ignored(rel):
                        continue
                    # Reject symlinks encoded in Unix external attributes (0o120000).
                    if (info.external_attr >> 16) & 0o170000 == 0o120000:
                        raise ValueError(f"{archive}: symlinks are not allowed ('{name}')")
                    file_count += 1
                    if file_count > _MAX_ARCHIVE_FILES:
                        raise ValueError(f"{archive}: archive exceeds {_MAX_ARCHIVE_FILES} files")
                    target = (extract_root / Path(*rel.parts)).resolve()
                    if not target.is_relative_to(extract_root):
                        raise ValueError(f"{archive}: zip path escapes staging dir ('{name}')")
                    if target in seen_targets or target.exists():
                        raise ValueError(f"{archive}: duplicate or colliding zip path '{name}'")
                    seen_targets.add(target)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        while True:
                            chunk = src.read(_EXTRACT_CHUNK_BYTES)
                            if not chunk:
                                break
                            total_bytes += len(chunk)
                            if total_bytes > _MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                                raise ValueError(
                                    f"{archive}: archive exceeds "
                                    f"{_MAX_ARCHIVE_UNCOMPRESSED_BYTES} bytes"
                                )
                            dst.write(chunk)
            pack_root = _locate_extracted_pack_root(extract_root, archive)
            return self.ingest_pack_dir(pack_root, expect_dir_name=False, source=source)


def _locate_extracted_pack_root(extract_root: Path, archive: Path) -> Path:
    if (extract_root / "plugin.json").is_file():
        return extract_root
    candidates = [p.parent for p in sorted(extract_root.glob("*/plugin.json"))]
    if len(candidates) == 1:
        return candidates[0]
    raise ValueError(f"{archive}: archive must contain a single plugin.json at root or top folder")
