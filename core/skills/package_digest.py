"""Canonical full-package manifests and digests for Atlas skills."""

from __future__ import annotations

import contextlib
import hashlib
import unicodedata
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

_HASH_CHUNK_BYTES = 1024 * 1024
# 既有磁盘目录与冻结快照的兼容过滤（不可随意扩大，否则会导致历史已落库 digest 失效）。
_SKIP_DIR_NAMES = frozenset({"versions", "__pycache__", ".git", ".memory"})
_SKIP_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db"})
# 入库/新建快照阶段的结构性过滤：忽略任意 "." 开头隐藏路径段及打包缓存目录。
_INGESTION_IGNORED_DIRS = frozenset({"versions", "__pycache__", "__macosx", "node_modules"})
_INGESTION_IGNORED_FILES = frozenset({"thumbs.db", "desktop.ini"})


def is_ignored_package_path(parts: Sequence[str]) -> bool:
    """Return True when a relative skill-package path is hidden or packaging junk.

    Applied at ingestion (ZIP install / companion write / new snapshot creation /
    AI prompt sampling) without changing digest calculation of already-frozen
    snapshots.
    """
    if not parts:
        return True
    if any(part.startswith(".") for part in parts):
        return True
    if any(part.lower() in _INGESTION_IGNORED_DIRS for part in parts[:-1]):
        return True
    return parts[-1].lower() in _INGESTION_IGNORED_FILES


def _is_canonical_skip(parts: Sequence[str]) -> bool:
    if not parts:
        return True
    if any(part in _SKIP_DIR_NAMES for part in parts[:-1]):
        return True
    return parts[-1] in _SKIP_FILE_NAMES


class SkillPackageDigestError(ValueError):
    """Raised when a package cannot produce an unambiguous canonical manifest."""


@dataclass(frozen=True, slots=True)
class SkillPackageFile:
    path: str
    size: int
    sha256: str

    def to_dict(self) -> dict[str, str | int]:
        return {"path": self.path, "size": self.size, "sha256": self.sha256}


@dataclass(frozen=True, slots=True)
class SkillPackageManifest:
    files: tuple[SkillPackageFile, ...]
    package_digest: str

    def to_dict(self) -> dict[str, object]:
        return {
            "files": [item.to_dict() for item in self.files],
            "package_digest": self.package_digest,
        }


def normalize_package_path(path: str) -> str:
    """Return an NFC-normalized package-relative POSIX path."""
    raw = str(path or "")
    if not raw or "\x00" in raw or "\\" in raw:
        raise SkillPackageDigestError(f"invalid package path: {path!r}")
    normalized = unicodedata.normalize("NFC", raw)
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise SkillPackageDigestError(f"invalid package path: {path!r}")
    canonical = pure.as_posix()
    if canonical in {"", "."}:
        raise SkillPackageDigestError(f"invalid package path: {path!r}")
    return canonical


def iter_package_files(
    root: Path,
    *,
    exclude_ingestion_junk: bool = False,
) -> tuple[tuple[str, Path], ...]:
    """Return canonical path/file pairs, excluding snapshots, junk, and links."""
    package_root = Path(root)
    if not package_root.is_dir():
        raise SkillPackageDigestError(f"package root is not a directory: {package_root}")

    found: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for candidate in package_root.rglob("*"):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        relative = candidate.relative_to(package_root)
        if _is_canonical_skip(relative.parts):
            continue
        if exclude_ingestion_junk and is_ignored_package_path(relative.parts):
            continue
        canonical = normalize_package_path(relative.as_posix())
        if canonical in seen:
            raise SkillPackageDigestError(
                f"duplicate canonical package path after normalization: {canonical}"
            )
        seen.add(canonical)
        found.append((canonical, candidate))
    return tuple(sorted(found, key=lambda item: item[0]))


def _hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(_HASH_CHUNK_BYTES):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def build_package_manifest(
    root: Path,
    *,
    exclude_ingestion_junk: bool = False,
) -> SkillPackageManifest:
    """Hash every package file and return the canonical manifest and digest."""
    files: list[SkillPackageFile] = []
    package_hasher = hashlib.sha256()
    for canonical_path, disk_path in iter_package_files(
        root,
        exclude_ingestion_junk=exclude_ingestion_junk,
    ):
        size, file_digest = _hash_file(disk_path)
        item = SkillPackageFile(path=canonical_path, size=size, sha256=file_digest)
        files.append(item)
        package_hasher.update(canonical_path.encode("utf-8"))
        package_hasher.update(b"\0")
        package_hasher.update(str(size).encode("ascii"))
        package_hasher.update(b"\0")
        package_hasher.update(file_digest.encode("ascii"))
        package_hasher.update(b"\n")
    return SkillPackageManifest(files=tuple(files), package_digest=package_hasher.hexdigest())


def build_zip_package_manifest(zip_path: Path) -> SkillPackageManifest:
    """Compute the identical canonical manifest for a single-file ``.zip`` revision."""
    archive_path = Path(zip_path)
    if not archive_path.is_file():
        raise SkillPackageDigestError(f"package archive is not a file: {archive_path}")
    entries: list[tuple[str, zipfile.ZipInfo]] = []
    seen: set[str] = set()
    with zipfile.ZipFile(archive_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            canonical = normalize_package_path(info.filename)
            if canonical in seen:
                raise SkillPackageDigestError(f"duplicate canonical archive path: {canonical}")
            seen.add(canonical)
            entries.append((canonical, info))
        entries.sort(key=lambda item: item[0])
        files: list[SkillPackageFile] = []
        package_hasher = hashlib.sha256()
        for canonical_path, info in entries:
            digest = hashlib.sha256()
            size = 0
            with zf.open(info, "r") as stream:
                while chunk := stream.read(_HASH_CHUNK_BYTES):
                    size += len(chunk)
                    digest.update(chunk)
            file_digest = digest.hexdigest()
            files.append(SkillPackageFile(path=canonical_path, size=size, sha256=file_digest))
            package_hasher.update(canonical_path.encode("utf-8"))
            package_hasher.update(b"\0")
            package_hasher.update(str(size).encode("ascii"))
            package_hasher.update(b"\0")
            package_hasher.update(file_digest.encode("ascii"))
            package_hasher.update(b"\n")
    return SkillPackageManifest(files=tuple(files), package_digest=package_hasher.hexdigest())


def build_package_manifest_from_bytes(
    entries: Iterable[tuple[str, bytes]],
) -> SkillPackageManifest:
    """Compute the identical canonical manifest purely in memory (zero disk/NFS IO)."""
    normalized: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    for raw_path, payload in entries:
        canonical = normalize_package_path(raw_path)
        parts = PurePosixPath(canonical).parts
        if _is_canonical_skip(parts):
            continue
        if canonical in seen:
            raise SkillPackageDigestError(
                f"duplicate canonical package path after normalization: {canonical}"
            )
        seen.add(canonical)
        normalized.append((canonical, payload))
    normalized.sort(key=lambda item: item[0])
    files: list[SkillPackageFile] = []
    package_hasher = hashlib.sha256()
    for canonical_path, payload in normalized:
        size = len(payload)
        file_digest = hashlib.sha256(payload).hexdigest()
        files.append(SkillPackageFile(path=canonical_path, size=size, sha256=file_digest))
        package_hasher.update(canonical_path.encode("utf-8"))
        package_hasher.update(b"\0")
        package_hasher.update(str(size).encode("ascii"))
        package_hasher.update(b"\0")
        package_hasher.update(file_digest.encode("ascii"))
        package_hasher.update(b"\n")
    return SkillPackageManifest(files=tuple(files), package_digest=package_hasher.hexdigest())


def canonical_package_digest(root: Path) -> str:
    """Return the canonical SHA-256 digest for a complete skill package."""
    return build_package_manifest(root).package_digest


def inspect_skill_package(root: Path) -> tuple[str, bool, str | None]:
    """Single-pass package scan returning ``(package_digest, has_companions, updated_at)``."""
    try:
        pairs = iter_package_files(root)
    except (OSError, SkillPackageDigestError):
        skill_md = Path(root) / "SKILL.md"
        if not skill_md.is_file():
            return "", False, None
        try:
            mtime = skill_md.stat().st_mtime
        except OSError:
            return "", False, None
        ts = datetime.fromtimestamp(mtime, UTC).isoformat(timespec="seconds") if mtime > 0 else None
        return "", False, ts

    package_hasher = hashlib.sha256()
    has_companions = False
    latest = 0.0
    digest_ok = True
    for canonical_path, disk_path in pairs:
        if canonical_path != "SKILL.md":
            has_companions = True
        with contextlib.suppress(OSError):
            latest = max(latest, disk_path.stat().st_mtime)
        if digest_ok:
            try:
                size, file_digest = _hash_file(disk_path)
            except OSError:
                digest_ok = False
                continue
            package_hasher.update(canonical_path.encode("utf-8"))
            package_hasher.update(b"\0")
            package_hasher.update(str(size).encode("ascii"))
            package_hasher.update(b"\0")
            package_hasher.update(file_digest.encode("ascii"))
            package_hasher.update(b"\n")
    updated_at = (
        datetime.fromtimestamp(latest, UTC).isoformat(timespec="seconds") if latest > 0 else None
    )
    return (package_hasher.hexdigest() if digest_ok else ""), has_companions, updated_at


def package_updated_at(root: Path) -> str | None:
    """Newest package-file mtime as UTC ISO-8601 seconds, or None if unreadable."""
    latest = 0.0
    skill_md = Path(root) / "SKILL.md"
    try:
        pairs = iter_package_files(root)
    except (OSError, SkillPackageDigestError):
        pairs = ()
        if skill_md.is_file():
            try:
                latest = skill_md.stat().st_mtime
            except OSError:
                return None
    for _, disk_path in pairs:
        try:
            latest = max(latest, disk_path.stat().st_mtime)
        except OSError:
            continue
    if latest <= 0:
        return None
    return datetime.fromtimestamp(latest, UTC).isoformat(timespec="seconds")
