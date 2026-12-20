"""Filesystem service — core logic without HTTP."""

from __future__ import annotations

import errno
import os
import shutil
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from core.filesystem.access import assert_path_writable, is_public_virtual_path
from core.filesystem.sandbox_owner import chown_sandbox, mkdir_sandbox
from core.tools.paths import (
    DATA_ROOT,
    SHARED_ROOT,
    PathEscapeError,
    WorkspaceScope,
    data_root,
    normalize_workspace_path,
    public_root,
    resolve_workspace_path,
    scope_project_id,
    scope_user_id,
    shared_root,
    workspace_root,
)


def _move_root(path: str) -> str | None:
    """Writable root a virtual path belongs to, or ``None`` when it cannot be moved."""
    if path == "/workspace" or path.startswith("/workspace/"):
        return "/workspace"
    if path == DATA_ROOT or path.startswith(f"{DATA_ROOT}/"):
        return DATA_ROOT
    return None


def _remove_path(path: Path) -> int:
    """One walk: unlink files (counting bytes) then remove directories. Does not follow links."""
    if path.is_symlink() or path.is_file():
        size = path.lstat().st_size
        path.unlink()
        return size
    total = 0
    for root, dirs, files in os.walk(path, topdown=False, followlinks=False):
        for name in files:
            child = Path(root) / name
            try:
                total += child.lstat().st_size
                child.unlink()
            except OSError:
                continue
        for name in dirs:
            child = Path(root) / name
            try:
                if child.is_symlink():
                    child.unlink()
                else:
                    child.rmdir()
            except OSError:
                continue
    shutil.rmtree(path, ignore_errors=True)
    return total


# 大于这两个上限就停，不再把整棵子树扫完。1GB 用 1024 进制，和文件面板一致。
FOLDER_SIZE_CAP_BYTES = 1024 * 1024 * 1024
FOLDER_FILE_CAP = 100

INTERNAL_WORKSPACE_DIRS = {
    ".atlas",  # platform metadata: event_log, team_runs
    ".memory",
    ".artifacts",
    ".todos",
    ".plans",
    ".team_reports",
    ".team_kb",
    ".hpc",
    ".jobs",
    ".git",
    ".locks",
    ".tmp",
    ".skill-upload-staging",
    ".skill-change-staging",
}


class InternalPathError(ValueError):
    """Path points into a platform-internal directory; callers report it as not found."""


@dataclass(frozen=True)
class FileEntry:
    name: str
    path: str
    is_dir: bool
    # None when a folder crossed a cap; the flags say which cap.
    size: int | None
    # ISO-8601 UTC from disk mtime (no separate DB / sidecar store).
    updated_at: str
    size_exceeds_limit: bool = False
    file_count_exceeds_limit: bool = False


class FilesystemService:
    def __init__(self, *, storage_root: str) -> None:
        self._storage_root = storage_root

    @property
    def storage_root(self) -> str:
        return self._storage_root

    def list_dir(self, scope: WorkspaceScope, path: str = "/workspace") -> list[FileEntry]:
        target = self.safe_resolve(scope, path)
        if not target.is_dir():
            return []
        base, prefix = self._virtual_root(scope, path)
        entries: list[FileEntry] = []
        try:
            children = list(target.iterdir())
        except OSError:
            return []
        for child in children:
            if child.name in INTERNAL_WORKSPACE_DIRS or not self._is_visible(child):
                continue
            try:
                st = child.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                continue
            is_dir = stat.S_ISDIR(st.st_mode)
            if not is_dir and not stat.S_ISREG(st.st_mode):
                continue
            rel = str(child.relative_to(base)).replace("\\", "/")
            # Always prefix. A child named like the root (`data`) is `/data/data`,
            # not the root itself.
            virtual = f"{prefix}/{rel}".replace("//", "/")
            size: int | None = st.st_size
            size_over = False
            count_over = False
            if is_dir:
                size, size_over, count_over = self._folder_usage(child)
            entries.append(
                FileEntry(
                    name=child.name,
                    path=virtual,
                    is_dir=is_dir,
                    size=size,
                    updated_at=datetime.fromtimestamp(st.st_mtime, UTC).isoformat(
                        timespec="seconds"
                    ),
                    size_exceeds_limit=size_over,
                    file_count_exceeds_limit=count_over,
                )
            )
        # Newest mtime first; name as stable tiebreaker.
        entries.sort(key=lambda e: (-_mtime_sort_key(e.updated_at), e.name.lower()))
        return entries

    def _has_internal_part(self, *paths: Path, base: Path | None = None) -> bool:
        """Check internal directory names strictly under ``base`` / ``storage_root``.

        Host ancestor segments above the storage root (such as ``.tmp`` in a checkout
        path) must not reject valid user workspace files.
        """
        storage = Path(self._storage_root).expanduser()
        roots: list[Path] = []
        for candidate_root in (base, storage):
            if candidate_root is None:
                continue
            roots.append(candidate_root)
            roots.append(candidate_root.resolve())
        for candidate in paths:
            parts = candidate.parts
            for root in roots:
                try:
                    parts = candidate.relative_to(root).parts
                    break
                except ValueError:
                    continue
            else:
                try:
                    resolved = candidate.resolve()
                except OSError:
                    resolved = candidate
                for root in roots:
                    try:
                        parts = resolved.relative_to(root).parts
                        break
                    except ValueError:
                        continue
            if any(part in INTERNAL_WORKSPACE_DIRS for part in parts):
                return True
        return False

    def write_file(self, scope: WorkspaceScope, path: str, content: str) -> None:
        assert_path_writable(path)
        target = resolve_workspace_path(self._storage_root, scope, path)
        if self._has_internal_part(target):
            raise ValueError(f"path is internal: {path}")
        mkdir_sandbox(target.parent)
        target.write_text(content, encoding="utf-8")
        chown_sandbox(target)

    def mkdir(self, scope: WorkspaceScope, path: str) -> None:
        """Create an empty directory. No placeholder file."""
        assert_path_writable(path)
        target = resolve_workspace_path(self._storage_root, scope, path)
        if self._has_internal_part(target):
            raise ValueError(f"path is internal: {path}")
        if target.exists() and not target.is_dir():
            raise ValueError(f"path exists and is not a directory: {path}")
        mkdir_sandbox(target)

    def remove(self, scope: WorkspaceScope, path: str) -> int:
        """Delete a file or directory under the writable workspace. Returns bytes removed.

        The named path is unlinked as itself: a symlink is removed, not the target it
        points at. The workspace root itself is refused.
        """
        assert_path_writable(path)
        target = self._lexical_workspace_path(scope, path)
        root = workspace_root(self._storage_root, scope)
        owner = scope_user_id(scope)
        data = data_root(self._storage_root, owner) if owner else None
        if target == root or (data is not None and target == data):
            raise ValueError("cannot delete the workspace root")
        if not target.exists() and not target.is_symlink():
            raise FileNotFoundError(path)
        return _remove_path(target)

    def move(self, scope: WorkspaceScope, path: str, destination: str) -> str:
        """Move a file or directory into an existing directory. Returns the new virtual path.

        Source and destination stay on the same writable root (``/workspace`` or ``/data``).
        A symlink is renamed as itself. Moving onto the current parent is a no-op.
        """
        assert_path_writable(path)
        assert_path_writable(destination)
        try:
            source_virtual = normalize_workspace_path(self._storage_root, scope, path)
            dest_virtual = normalize_workspace_path(self._storage_root, scope, destination)
        except PathEscapeError as exc:
            raise ValueError(str(exc)) from exc
        source_root = _move_root(source_virtual)
        if source_root is None or source_root != _move_root(dest_virtual):
            raise ValueError("move must stay on the workspace or cloud disk")
        if source_virtual in {"/workspace", DATA_ROOT}:
            raise ValueError("cannot move the workspace root")
        source = self._lexical_workspace_path(scope, source_virtual)
        if not source.exists() and not source.is_symlink():
            raise FileNotFoundError(path)
        try:
            dest = resolve_workspace_path(self._storage_root, scope, dest_virtual)
        except PathEscapeError as exc:
            raise ValueError(str(exc)) from exc
        if self._has_internal_part(dest):
            raise ValueError(f"path is internal: {destination}")
        if not dest.is_dir():
            raise ValueError("destination is not a directory")
        if source.parent.resolve() == dest.resolve():
            return source_virtual
        if not source.is_symlink():
            source_real = source.resolve()
            dest_real = dest.resolve()
            if dest_real == source_real or source_real in dest_real.parents:
                raise ValueError("cannot move a directory into itself")
        target = dest / source.name
        if target.exists() or target.is_symlink():
            raise ValueError("destination already exists")
        try:
            source.rename(target)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            shutil.move(str(source), str(target))
        return f"{dest_virtual.rstrip('/')}/{source.name}"

    def _lexical_workspace_path(self, scope: WorkspaceScope, path: str) -> Path:
        """Workspace path with ``..`` and parent links checked, final name not followed."""
        try:
            normalized = normalize_workspace_path(self._storage_root, scope, path)
        except PathEscapeError as exc:
            raise ValueError(str(exc)) from exc
        if normalized == "/workspace":
            rel = ""
            base = workspace_root(self._storage_root, scope)
        elif normalized.startswith("/workspace/"):
            rel = normalized.removeprefix("/workspace/")
            base = workspace_root(self._storage_root, scope)
        elif normalized == DATA_ROOT or normalized.startswith(f"{DATA_ROOT}/"):
            owner = scope_user_id(scope)
            if owner is None:
                raise ValueError(f"personal data path requires a user: {path}")
            rel = normalized.removeprefix(DATA_ROOT).lstrip("/")
            base = data_root(self._storage_root, owner)
        else:
            raise ValueError(f"path is not writable: {path}")
        if ".." in Path(rel).parts:
            raise ValueError(f"path escapes workspace: {path}")
        if not rel:
            raise ValueError("cannot delete the workspace root")
        target = base.joinpath(*Path(rel).parts)
        resolved_base = base.resolve()
        parent = target.parent.resolve()
        if parent != resolved_base and resolved_base not in parent.parents:
            raise ValueError(f"path escapes workspace: {path}")
        if self._has_internal_part(target, parent, base=base):
            raise InternalPathError(f"path is internal: {path}")
        return target

    def tree(
        self,
        scope: WorkspaceScope,
        path: str = "/workspace",
        *,
        max_depth: int = 4,
    ) -> list[dict]:
        root = self.safe_resolve(scope, path)
        base, prefix = self._virtual_root(scope, path)

        def node(path_obj: Path, depth: int) -> dict:
            rel = path_obj.relative_to(base).as_posix()
            virtual = prefix if rel in {"", "."} else f"{prefix}/{rel}"
            try:
                st = path_obj.lstat()
                is_dir = stat.S_ISDIR(st.st_mode)
            except OSError:
                is_dir = False
            item = {
                "name": path_obj.name,
                "path": virtual,
                "is_dir": is_dir,
            }
            if is_dir and depth < max_depth:
                try:
                    raw_children = sorted(path_obj.iterdir(), key=lambda p: p.name.lower())
                except OSError:
                    raw_children = []
                children: list[dict] = []
                for child in raw_children:
                    if child.name in INTERNAL_WORKSPACE_DIRS or not self._is_visible(child):
                        continue
                    try:
                        cst = child.lstat()
                    except OSError:
                        continue
                    if stat.S_ISLNK(cst.st_mode):
                        continue
                    if not (stat.S_ISDIR(cst.st_mode) or stat.S_ISREG(cst.st_mode)):
                        continue
                    children.append(node(child, depth + 1))
                item["children"] = children
            return item

        return [node(root, 0)]

    def virtual_root(self, scope: WorkspaceScope, path: str) -> tuple[Path, str]:
        return self._virtual_root(scope, path)

    def safe_resolve(self, scope: WorkspaceScope, path: str) -> Path:
        try:
            target = resolve_workspace_path(self._storage_root, scope, path)
        except PathEscapeError as exc:
            raise ValueError(str(exc)) from exc
        if self._has_internal_part(target):
            raise InternalPathError(f"path is internal: {path}")
        return target

    def _virtual_root(self, scope: WorkspaceScope, path: str) -> tuple[Path, str]:
        normalized = str(path or "").replace("\\", "/")
        if is_public_virtual_path(normalized):
            return public_root(self._storage_root), "/public"
        if normalized == SHARED_ROOT or normalized.startswith(f"{SHARED_ROOT}/"):
            return shared_root(self._storage_root, scope_project_id(scope) or ""), SHARED_ROOT
        if normalized == DATA_ROOT or normalized.startswith(f"{DATA_ROOT}/"):
            owner = scope_user_id(scope)
            if owner is None:
                raise ValueError(f"personal data path requires a user: {path}")
            return data_root(self._storage_root, owner), DATA_ROOT
        return workspace_root(self._storage_root, scope), "/workspace"

    def is_visible(self, path: Path) -> bool:
        """Return whether *path* may be listed, zipped, or resolved via the filesystem API."""
        from core.skills.mounts import is_internal_platform_skill_target

        return not is_internal_platform_skill_target(self._storage_root, path)

    def _is_visible(self, path: Path) -> bool:
        return self.is_visible(path)

    def _folder_usage(self, directory: Path) -> tuple[int | None, bool, bool]:
        """Sum visible file bytes until a cap. Returns (exact size, size cap, count cap).

        Exact size is only present when neither cap tripped. Crossing either cap
        stops the walk, so a later cap that was not reached yet stays false.
        """
        total = 0
        files = 0
        stack = [directory]
        while stack:
            current = stack.pop()
            try:
                scanned = os.scandir(current)
            except OSError:
                continue
            with scanned:
                for child in scanned:
                    try:
                        capped = self._consume_folder_child(child, stack)
                    except OSError:
                        continue
                    if capped is None:
                        continue
                    files += capped[0]
                    total += capped[1]
                    size_over = total > FOLDER_SIZE_CAP_BYTES
                    count_over = files > FOLDER_FILE_CAP
                    if size_over or count_over:
                        return None, size_over, count_over
        return total, False, False

    def _consume_folder_child(
        self, child: os.DirEntry[str], stack: list[Path]
    ) -> tuple[int, int] | None:
        """Return (file_count, bytes) for one visible file, or None to skip."""
        if child.name in INTERNAL_WORKSPACE_DIRS or child.is_symlink():
            return None
        child_path = Path(child.path)
        if not self._is_visible(child_path):
            return None
        if child.is_dir(follow_symlinks=False):
            stack.append(child_path)
            return None
        if not child.is_file(follow_symlinks=False):
            return None
        return 1, child.stat(follow_symlinks=False).st_size


def _mtime_sort_key(value: str) -> float:
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return 0.0
