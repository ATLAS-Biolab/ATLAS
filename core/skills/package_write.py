"""Atomic full-package filesystem writes for Atlas skills.

Writes stage into an external same-filesystem temp directory (``.tmp/``) and
serialize per logical skill key with an in-process ``RLock`` plus package-digest
CAS. Disk ``.locks/`` files are intentionally avoided because NFS ``nolock``
mounts do not enforce cross-host ``flock`` and lock directories pollute skill
roots.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock, RLock

from core.skills.loader import load_skill_file, parse_skill_document
from core.skills.models import SkillDocument
from core.skills.package_digest import (
    SkillPackageManifest,
    build_package_manifest,
    build_zip_package_manifest,
    iter_package_files,
)

_LOCKS_GUARD = Lock()
_PROCESS_LOCKS: dict[str, RLock] = {}


class SkillPackageWriteError(RuntimeError):
    """Raised when a full package cannot be safely installed."""


class SkillPackageConflictError(SkillPackageWriteError):
    """The active package changed after the caller prepared its update."""


@dataclass(frozen=True, slots=True)
class SkillPackageWriteResult:
    previous_manifest: SkillPackageManifest | None
    active_manifest: SkillPackageManifest
    revision_path: Path | None


@contextmanager
def skill_write_lock(lock_key: str | Path) -> Iterator[None]:
    """Serialize writes for one logical skill within this process (no disk lockfile)."""
    key = str(lock_key.expanduser().resolve()) if isinstance(lock_key, Path) else str(lock_key)
    with _LOCKS_GUARD:
        lock = _PROCESS_LOCKS.setdefault(key, RLock())
    with lock:
        yield


def _remove_revision_artifact(path: Path | None) -> None:
    if path is None:
        return
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _resolve_staging_parent(active: Path, staging_dir: Path | None) -> Path:
    if staging_dir is not None:
        root = Path(staging_dir)
    elif active.parent.parent != active.parent:
        root = active.parent.parent / ".tmp"
    else:
        root = active.parent
    root.mkdir(parents=True, exist_ok=True)
    return root


def ensure_sandbox_readable_tree(root: Path) -> None:
    """Normalize staged package modes so sandbox uid (e.g. 10001) can read RO mounts.

    ``tempfile.mkdtemp()`` always creates mode ``0700`` (owned by the API process,
    typically ``root`` in containers), and ``shutil.copy2()`` preserves restrictive
    source modes such as ``0600``. Running this before ``os.replace`` guarantees every
    non-symlink directory is ``0755`` and every regular file is world-readable
    (``0755`` if owner-executable, else ``0644``).
    """
    if root.is_symlink() or not root.is_dir():
        return
    os.chmod(root, 0o755)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        for name in dirnames:
            child = base / name
            if not child.is_symlink():
                os.chmod(child, 0o755)
        for name in filenames:
            child = base / name
            if child.is_symlink():
                continue
            mode = stat.S_IMODE(os.lstat(child).st_mode)
            os.chmod(child, 0o755 if (mode & 0o100) else 0o644)


def _copy_package(source: Path, destination: Path) -> SkillPackageManifest:
    destination.mkdir(parents=True, exist_ok=False)
    for relative, item in iter_package_files(source):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
    ensure_sandbox_readable_tree(destination)
    return build_package_manifest(destination)


def _stage_package(
    source: Path, staging_parent: Path, skill_id: str
) -> tuple[Path, SkillPackageManifest]:
    staging = Path(tempfile.mkdtemp(prefix=f".{skill_id}.staging-", dir=staging_parent))
    shutil.rmtree(staging)
    try:
        manifest = _copy_package(source, staging)
        return staging, manifest
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _snapshot_active_dir(active: Path, revision_path: Path) -> SkillPackageManifest:
    revision_path.parent.mkdir(parents=True, exist_ok=True)
    staged, manifest = _stage_package(active, revision_path.parent, revision_path.name)
    try:
        if revision_path.exists():
            raise SkillPackageWriteError(f"revision archive already exists: {revision_path.name}")
        os.replace(staged, revision_path)
    except Exception:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return manifest


def _snapshot_active_zip(active: Path, revision_path: Path) -> SkillPackageManifest:
    """Create a deterministic single-file ``.zip`` snapshot of *active*."""
    revision_path.parent.mkdir(parents=True, exist_ok=True)
    if revision_path.exists():
        raise SkillPackageWriteError(f"revision archive already exists: {revision_path.name}")
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{revision_path.stem}.",
        suffix=".zip.tmp",
        dir=revision_path.parent,
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for relative, item in iter_package_files(active):
                info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, item.read_bytes())
        manifest = build_zip_package_manifest(tmp_path)
        os.replace(tmp_path, revision_path)
        return manifest
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def snapshot_package_to_zip(active: Path, revision_path: Path) -> SkillPackageManifest:
    """Create a deterministic single-file ``.zip`` snapshot of *active*."""
    return _snapshot_active_zip(active, revision_path)


def _snapshot_active(active: Path, revision_path: Path) -> SkillPackageManifest:
    if revision_path.suffix.lower() == ".zip":
        return _snapshot_active_zip(active, revision_path)
    return _snapshot_active_dir(active, revision_path)


def read_revision_skill_text(revision_path: Path) -> str:
    """Read raw ``SKILL.md`` text from either a ``.zip`` revision archive or legacy directory."""
    target = Path(revision_path)
    if target.is_dir():
        skill_md = target / "SKILL.md"
        if not skill_md.is_file():
            raise SkillPackageWriteError(f"revision archive missing SKILL.md: {target}")
        return skill_md.read_text(encoding="utf-8", errors="replace")
    if target.is_file() and target.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(target, "r") as archive:
                return archive.read("SKILL.md").decode("utf-8", errors="replace")
        except (zipfile.BadZipFile, KeyError, OSError) as exc:
            raise SkillPackageWriteError(
                f"failed to read SKILL.md from revision archive {target}: {exc}"
            ) from exc
    raise SkillPackageWriteError(f"unsupported revision archive: {target}")


def list_revision_file_digests(revision_path: Path) -> dict[str, str]:
    """Return ``{relative_path: sha256}`` for all files in a revision archive."""
    target = Path(revision_path)
    if target.is_dir():
        manifest = build_package_manifest(target)
    elif target.is_file() and target.suffix.lower() == ".zip":
        try:
            manifest = build_zip_package_manifest(target)
        except (zipfile.BadZipFile, OSError) as exc:
            raise SkillPackageWriteError(
                f"failed to read revision archive manifest {target}: {exc}"
            ) from exc
    else:
        raise SkillPackageWriteError(f"unsupported revision archive: {target}")
    return {item.path: item.sha256 for item in manifest.files}


def extract_revision_archive(revision_path: Path, dest_dir: Path) -> None:
    """Safely materialize a ``.zip`` or legacy directory revision into *dest_dir*."""
    target = Path(revision_path)
    dest = Path(dest_dir)
    if target.is_dir():
        _copy_package(target, dest)
        return
    if target.is_file() and target.suffix.lower() == ".zip":
        dest.mkdir(parents=True, exist_ok=False)
        try:
            with zipfile.ZipFile(target, "r") as archive:
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    rel = info.filename.replace("\\", "/")
                    parts = Path(rel).parts
                    if rel.startswith("/") or not parts or any(p in {"..", ""} for p in parts):
                        raise SkillPackageWriteError(f"unsafe path in revision archive: {rel}")
                    out = (dest / rel).resolve()
                    if not out.is_relative_to(dest.resolve()):
                        raise SkillPackageWriteError(f"revision archive path escapes dest: {rel}")
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(archive.read(info))
        except (zipfile.BadZipFile, OSError) as exc:
            raise SkillPackageWriteError(
                f"failed to extract revision archive {target}: {exc}"
            ) from exc
        if not (dest / "SKILL.md").is_file():
            raise SkillPackageWriteError(f"revision archive missing SKILL.md: {target}")
        return
    raise SkillPackageWriteError(f"unsupported revision archive: {target}")


def load_revision_skill_document(revision_path: Path) -> SkillDocument:
    """Load ``SKILL.md`` from either a ``.zip`` revision archive or legacy directory."""
    target = Path(revision_path)
    try:
        if target.is_dir():
            skill_md = target / "SKILL.md"
            if not skill_md.is_file():
                raise SkillPackageWriteError(f"revision archive missing SKILL.md: {target}")
            return load_skill_file(skill_md)
        raw = read_revision_skill_text(target)
        # Parent directory name is the skill_id (skills/revisions/<skill_id>/<rev>.zip).
        return parse_skill_document(raw, path=target.parent / "SKILL.md")
    except SkillPackageWriteError:
        raise
    except Exception as exc:  # noqa: BLE001 — malformed YAML or encoding in archive
        raise SkillPackageWriteError(f"invalid revision SKILL.md in {target}: {exc}") from exc


def atomic_replace_skill_package(
    source: Path,
    active: Path,
    *,
    overwrite: bool = True,
    expected_source_digest: str | None = None,
    expected_runtime_digest: str | None = None,
    revision_path: Path | None = None,
    staging_dir: Path | None = None,
    lock_key: str | Path | None = None,
    previous_active: Path | None = None,
) -> SkillPackageWriteResult:
    """Install *source* as one atomic package, optionally snapshotting old active.

    When *previous_active* differs from *active* (e.g. a platform skill changing
    visibility between ``platform/`` and ``internal/``), pass a shared logical
    *lock_key* so both locations serialize on one lock and roll back atomically.
    """
    source = Path(source)
    active = Path(active)
    current = Path(previous_active) if previous_active is not None else active
    moving = current.resolve() != active.resolve()
    if source.resolve() in {active.resolve(), current.resolve()}:
        raise SkillPackageWriteError("source and active package paths must differ")
    if active.is_symlink() or current.is_symlink():
        raise SkillPackageWriteError("active package path must not be a symlink")

    active.parent.mkdir(parents=True, exist_ok=True)
    staging_parent = _resolve_staging_parent(active, staging_dir)
    staged, staged_manifest = _stage_package(source, staging_parent, active.name)
    if (
        expected_source_digest is not None
        and staged_manifest.package_digest != expected_source_digest
    ):
        shutil.rmtree(staged, ignore_errors=True)
        raise SkillPackageConflictError("source package digest changed before write")

    backup: Path | None = None
    target_backup: Path | None = None
    previous_manifest: SkillPackageManifest | None = None
    saved_revision: Path | None = None
    try:
        with skill_write_lock(lock_key if lock_key is not None else active):
            if active.is_symlink() or current.is_symlink():
                raise SkillPackageWriteError("active package path must not be a symlink")
            current_exists = current.exists()
            if current_exists and not current.is_dir():
                raise SkillPackageWriteError(f"active package is not a directory: {current}")
            if current_exists and not overwrite:
                raise SkillPackageWriteError(f"skill package already exists: {active.name}")
            if current_exists:
                previous_manifest = build_package_manifest(current)
                if (
                    expected_runtime_digest is not None
                    and previous_manifest.package_digest != expected_runtime_digest
                ):
                    raise SkillPackageConflictError("active package digest changed before write")
                if revision_path is not None:
                    revision_manifest = _snapshot_active(current, revision_path)
                    if revision_manifest.package_digest != previous_manifest.package_digest:
                        _remove_revision_artifact(revision_path)
                        raise SkillPackageWriteError("revision digest differs from active package")
                    saved_revision = revision_path
            elif expected_runtime_digest is not None:
                raise SkillPackageConflictError("active package is missing")

            if current_exists:
                backup = Path(
                    tempfile.mkdtemp(prefix=f".{current.name}.backup-", dir=staging_parent)
                )
                backup.rmdir()
                os.replace(current, backup)
            if moving and active.exists():
                target_backup = Path(
                    tempfile.mkdtemp(prefix=f".{active.name}.target-", dir=staging_parent)
                )
                target_backup.rmdir()
                os.replace(active, target_backup)
            try:
                os.replace(staged, active)
            except Exception:
                if target_backup is not None and target_backup.exists() and not active.exists():
                    os.replace(target_backup, active)
                    target_backup = None
                if backup is not None and backup.exists() and not current.exists():
                    os.replace(backup, current)
                    backup = None
                _remove_revision_artifact(saved_revision)
                saved_revision = None
                raise
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
                backup = None
            if target_backup is not None:
                shutil.rmtree(target_backup, ignore_errors=True)
                target_backup = None
        return SkillPackageWriteResult(
            previous_manifest=previous_manifest,
            active_manifest=staged_manifest,
            revision_path=saved_revision,
        )
    finally:
        shutil.rmtree(staged, ignore_errors=True)
        if target_backup is not None and target_backup.exists() and not active.exists():
            os.replace(target_backup, active)
        if backup is not None and backup.exists() and not current.exists():
            os.replace(backup, current)
