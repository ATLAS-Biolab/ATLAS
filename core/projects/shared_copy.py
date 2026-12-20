"""Copy files and folders from the project shared area into a member's ``/workspace``.

与 ``shared_files.py`` 的发布方向相反：任意可写项目成员（不限共享文件所有者）都可以把
``/shared`` 下的单文件或目录复制为自己 ``/workspace`` 中的独立副本。共享区原件永不修改，
两份此后互不同步；若目标路径已有文件，必须显式 ``overwrite=True`` 才覆盖。

Markdown 文件（及目录内的 Markdown）在 ``include_assets=True`` 时一并收拢共享区内的本地图片，
仅改写工作区副本中的图片链接。复制到个人工作区计入本人存储配额。
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from uuid import uuid4

from core.filesystem.quota import StorageQuotaService
from core.filesystem.safe_open import open_dir_nofollow
from core.filesystem.sandbox_owner import mkdir_sandbox, sandbox_owner
from core.filesystem.service import INTERNAL_WORKSPACE_DIRS
from core.projects.markdown_assets import (
    MAX_MARKDOWN_PLAN_BYTES,
    AssetWarning,
    ImageLookup,
    MarkdownAssetCollision,
    MarkdownAssetPlan,
    PlannedAsset,
    is_markdown_name,
    merge_assets,
    plan_markdown_assets,
)
from core.projects.models import ProjectAccessPolicy, ProjectMember
from core.projects.repository import ProjectRepository
from core.projects.shared_files import (
    _O_NOFOLLOW,
    _SYMLINK_ERRNOS,
    PublishPreview,
    SharedFileConflictError,
    SharedFileForbiddenError,
    SharedFileLimitError,
    SharedFileNotFoundError,
    _contains_symlink,
    _hash_file,
    _open_regular_or_escape,
    _regular_size,
    shared_relative_path,
    shared_virtual_path,
)
from core.tools.paths import SHARED_ROOT, PathEscapeError, shared_root, workspace_root

WORKSPACE_ROOT = "/workspace"
_COPY_CHUNK = 1024 * 1024
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


@dataclass(frozen=True)
class WorkspaceCopyFile:
    source: str
    path: str
    size_bytes: int
    created: bool


@dataclass
class WorkspaceCopyResult:
    source: str
    target: str
    is_dir: bool
    files: list[WorkspaceCopyFile]
    assets: list[WorkspaceCopyFile] = field(default_factory=list)
    warnings: list[AssetWarning] = field(default_factory=list)
    planned: list[PlannedAsset] = field(default_factory=list)


@dataclass(frozen=True)
class _CopyOp:
    source_virtual: str
    target_relative: str
    dest: Path
    src: Path | None
    content: bytes | None
    size: int
    existing_size: int
    created: bool
    is_asset: bool


def workspace_relative_path(path: str) -> str:
    """``/workspace/a/b.md`` 或 ``a/b.md`` → ``a/b.md``；拒绝越界、其他虚拟根与内部目录。"""
    normalized = str(path or "").replace("\\", "/").strip()
    if normalized == WORKSPACE_ROOT or normalized.startswith(f"{WORKSPACE_ROOT}/"):
        normalized = normalized.removeprefix(WORKSPACE_ROOT)
    elif normalized.startswith("/"):
        raise PathEscapeError(f"workspace path must be under {WORKSPACE_ROOT}: {path}")
    parts = [part for part in normalized.split("/") if part not in {"", "."}]
    if not parts:
        raise PathEscapeError("workspace path must name a file or folder")
    if any(part == ".." or part in INTERNAL_WORKSPACE_DIRS for part in parts):
        raise PathEscapeError(f"invalid workspace path: {path}")
    return "/".join(parts)


def workspace_virtual_path(relative: str) -> str:
    return f"{WORKSPACE_ROOT}/{relative}"


def _require_writer(member: ProjectMember) -> None:
    if not ProjectAccessPolicy.can_write(member):
        raise SharedFileForbiddenError("project membership does not allow writing to workspace")


def _resolve_shared_source(
    storage_root: str, project_id: str, source: str
) -> tuple[Path, str, bool]:
    """Return ``(host_path, virtual_path, is_dir)`` under ``/shared``."""
    relative = shared_relative_path(source)
    root = shared_root(storage_root, project_id).resolve()
    if _contains_symlink(root, relative):
        raise PathEscapeError(f"shared path is a symlink: {source}")
    src = (root / relative).resolve()
    if src != root and root not in src.parents:
        raise PathEscapeError(f"shared path escapes the shared area: {source}")
    virtual = shared_virtual_path(relative)
    if not src.exists():
        raise SharedFileNotFoundError(f"{virtual} not found")
    if src.is_dir():
        return src, virtual, True
    if src.is_file():
        return src, virtual, False
    raise SharedFileNotFoundError(f"{virtual} is not a file or folder")


def _shared_folder_entries(
    src_dir: Path, source_virtual: str, base_relative: str
) -> list[tuple[Path, str, str]]:
    """``(host_src, src_virtual, dest_relative)`` per file; skips internal dirs & symlinks."""
    entries: list[tuple[Path, str, str]] = []
    for dirpath, dirnames, filenames in os.walk(src_dir):
        here = Path(dirpath)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in INTERNAL_WORKSPACE_DIRS and not (here / name).is_symlink()
        )
        for name in sorted(filenames):
            candidate = here / name
            if candidate.is_symlink() or not candidate.is_file():
                continue
            rel = candidate.relative_to(src_dir).as_posix()
            entries.append(
                (
                    candidate,
                    f"{source_virtual}/{rel}",
                    workspace_relative_path(f"{base_relative}/{rel}"),
                )
            )
    if not entries:
        raise SharedFileNotFoundError(f"{source_virtual} has no files to copy")
    return entries


def _lookup_shared_image(storage_root: str, project_id: str, virtual: str) -> ImageLookup:
    try:
        relative = shared_relative_path(virtual)
    except PathEscapeError:
        return ImageLookup("escape")
    root = shared_root(storage_root, project_id).resolve()
    if _contains_symlink(root, relative):
        return ImageLookup("symlink")
    path = (root / relative).resolve()
    if path != root and root not in path.parents:
        return ImageLookup("escape")
    if not path.exists():
        return ImageLookup("not_found")
    if not path.is_file():
        return ImageLookup("not_file")
    try:
        digest, size = _hash_file(root, path)
    except PathEscapeError:
        return ImageLookup("symlink")
    except (SharedFileNotFoundError, OSError):
        return ImageLookup("not_found")
    return ImageLookup("ok", digest, size)


def _plan_shared_markdown(
    storage_root: str,
    project_id: str,
    src: Path,
    source_virtual: str,
    target_virtual: str,
) -> MarkdownAssetPlan:
    s_root = shared_root(storage_root, project_id).resolve()
    reader, st = _open_regular_or_escape(s_root, src)
    with reader:
        if st.st_size > MAX_MARKDOWN_PLAN_BYTES:
            return MarkdownAssetPlan("", (), (AssetWarning(source_virtual, "too_large"),), False)
        data = reader.read(MAX_MARKDOWN_PLAN_BYTES + 1)
    if len(data) > MAX_MARKDOWN_PLAN_BYTES:
        return MarkdownAssetPlan("", (), (AssetWarning(source_virtual, "too_large"),), False)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return MarkdownAssetPlan("", (), (AssetWarning(source_virtual, "not_utf8"),), False)
    try:
        return plan_markdown_assets(
            text,
            source_virtual=source_virtual,
            target_virtual=target_virtual,
            lookup=lambda path: _lookup_shared_image(storage_root, project_id, path),
            source_root=SHARED_ROOT,
            target_root=WORKSPACE_ROOT,
        )
    except MarkdownAssetCollision as exc:
        raise SharedFileConflictError(str(exc)) from exc


def _enforce_asset_limits(
    assets: list[PlannedAsset] | tuple[PlannedAsset, ...],
    *,
    max_files: int,
    max_bytes: int,
) -> None:
    total = sum(asset.size for asset in assets)
    if len(assets) > max_files or total > max_bytes:
        raise SharedFileLimitError(
            "markdown images exceed the copy limit "
            f"({len(assets)} files, {total} bytes; max {max_files} files, {max_bytes} bytes)"
        )


def _resolve_workspace_dest(w_root: Path, relative: str) -> Path:
    """Resolve ``relative`` under ``w_root`` without following symlinks along the path."""
    if _contains_symlink(w_root, relative):
        raise PathEscapeError(f"workspace path is a symlink: {workspace_virtual_path(relative)}")
    parts = PurePosixPath(relative).parts
    current = w_root
    for part in parts[:-1]:
        current = current / part
        if current.exists():
            if not current.is_dir():
                raise SharedFileConflictError(
                    f"{workspace_virtual_path(relative)} parent is a file"
                )
            resolved = current.resolve()
            if resolved != w_root and w_root not in resolved.parents:
                raise PathEscapeError(f"workspace path escapes workspace: {relative}")
    return current / parts[-1]


def _check_copyable(w_root: Path, relative: str, *, overwrite: bool) -> tuple[Path, int, bool]:
    """Validate target file path; return ``(dest, existing_bytes, created)``."""
    dest = _resolve_workspace_dest(w_root, relative)
    virtual = workspace_virtual_path(relative)
    if dest.is_dir():
        raise SharedFileConflictError(f"{virtual} is a directory")
    if dest.exists():
        if not overwrite:
            raise SharedFileConflictError(f"{virtual} already exists")
        return dest, _regular_size(w_root, dest), False
    return dest, 0, True


def _assert_no_path_prefix_collisions(relatives: list[str]) -> None:
    """Reject a batch where one target path would be both a file and a parent directory."""
    parents: set[str] = set()
    for rel in relatives:
        parts = PurePosixPath(rel).parts
        for depth in range(1, len(parts)):
            parents.add("/".join(parts[:depth]))
    for rel in relatives:
        if rel in parents:
            raise SharedFileConflictError(
                f"{workspace_virtual_path(rel)} conflicts with a nested destination path"
            )


def _folder_closures(
    storage_root: str,
    project_id: str,
    entries: list[tuple[Path, str, str]],
) -> tuple[dict[str, str], list[AssetWarning], list[tuple[PlannedAsset, ...]]]:
    rewrites: dict[str, str] = {}
    warnings: list[AssetWarning] = []
    groups: list[tuple[PlannedAsset, ...]] = []
    for src, src_virtual, dest_rel in entries:
        if not is_markdown_name(src_virtual):
            continue
        sub = _plan_shared_markdown(
            storage_root, project_id, src, src_virtual, workspace_virtual_path(dest_rel)
        )
        if sub.changed:
            rewrites[src_virtual] = sub.rewritten
        warnings.extend(sub.warnings)
        groups.append(sub.assets)
    return rewrites, warnings, groups


def _extra_folder_assets(
    s_root: Path,
    entries: list[tuple[Path, str, str]],
    planned: list[PlannedAsset],
) -> list[tuple[PlannedAsset, str]]:
    by_rel = {dest_rel: (src, src_virtual) for src, src_virtual, dest_rel in entries}
    seen: set[str] = set()
    extras: list[tuple[PlannedAsset, str]] = []
    for asset in planned:
        rel = workspace_relative_path(asset.target)
        if rel in by_rel:
            existing_src, existing_virtual = by_rel[rel]
            if existing_virtual != asset.source:
                digest, _ = _hash_file(s_root, existing_src)
                if digest != asset.sha256:
                    raise SharedFileConflictError(
                        f"{asset.target} would receive different files "
                        f"{existing_virtual} and {asset.source}"
                    )
            continue
        if rel in seen:
            continue
        seen.add(rel)
        extras.append((asset, rel))
    return extras


def _preview_sync(
    *,
    storage_root: str,
    member: ProjectMember,
    source: str,
    target: str | None,
    max_files: int,
    max_bytes: int,
) -> PublishPreview:
    src, src_virtual, is_dir = _resolve_shared_source(storage_root, member.project_id, source)
    base_rel = workspace_relative_path(target or src.name)
    target_virtual = workspace_virtual_path(base_rel)
    if not is_dir:
        if not is_markdown_name(src_virtual):
            return PublishPreview(src_virtual, target_virtual, False)
        plan = _plan_shared_markdown(
            storage_root, member.project_id, src, src_virtual, target_virtual
        )
        _enforce_asset_limits(plan.assets, max_files=max_files, max_bytes=max_bytes)
        return PublishPreview(src_virtual, target_virtual, True, plan.assets, plan.warnings)
    entries = _shared_folder_entries(src, src_virtual, base_rel)
    _, warnings, groups = _folder_closures(storage_root, member.project_id, entries)
    try:
        planned = merge_assets(groups)
    except MarkdownAssetCollision as exc:
        raise SharedFileConflictError(str(exc)) from exc
    _enforce_asset_limits(planned, max_files=max_files, max_bytes=max_bytes)
    markdown = any(is_markdown_name(item[1]) for item in entries)
    return PublishPreview(src_virtual, target_virtual, markdown, tuple(planned), tuple(warnings))


def _plan_copy_ops(
    *,
    storage_root: str,
    member: ProjectMember,
    source: str,
    target: str | None,
    overwrite: bool,
    include_assets: bool,
    max_files: int,
    max_bytes: int,
) -> tuple[str, str, bool, list[_CopyOp], list[AssetWarning], list[PlannedAsset]]:
    src, src_virtual, is_dir = _resolve_shared_source(storage_root, member.project_id, source)
    base_rel = workspace_relative_path(target or src.name)
    target_virtual = workspace_virtual_path(base_rel)
    w_root = workspace_root(storage_root, member.workspace_scope()).resolve()
    s_root = shared_root(storage_root, member.project_id).resolve()

    if not is_dir:
        return _plan_single_copy(
            storage_root=storage_root,
            project_id=member.project_id,
            s_root=s_root,
            w_root=w_root,
            src=src,
            src_virtual=src_virtual,
            target_rel=base_rel,
            target_virtual=target_virtual,
            overwrite=overwrite,
            include_assets=include_assets,
            max_files=max_files,
            max_bytes=max_bytes,
        )
    return _plan_folder_copy(
        storage_root=storage_root,
        project_id=member.project_id,
        s_root=s_root,
        w_root=w_root,
        src_dir=src,
        src_virtual=src_virtual,
        base_rel=base_rel,
        target_virtual=target_virtual,
        overwrite=overwrite,
        include_assets=include_assets,
        max_files=max_files,
        max_bytes=max_bytes,
    )


def _plan_single_copy(
    *,
    storage_root: str,
    project_id: str,
    s_root: Path,
    w_root: Path,
    src: Path,
    src_virtual: str,
    target_rel: str,
    target_virtual: str,
    overwrite: bool,
    include_assets: bool,
    max_files: int,
    max_bytes: int,
) -> tuple[str, str, bool, list[_CopyOp], list[AssetWarning], list[PlannedAsset]]:
    ops: list[_CopyOp] = []
    warnings: list[AssetWarning] = []
    planned: list[PlannedAsset] = []
    content: bytes | None = None
    if include_assets and is_markdown_name(src_virtual):
        plan = _plan_shared_markdown(storage_root, project_id, src, src_virtual, target_virtual)
        _enforce_asset_limits(plan.assets, max_files=max_files, max_bytes=max_bytes)
        warnings = list(plan.warnings)
        planned = list(plan.assets)
        asset_rels = [workspace_relative_path(asset.target) for asset in plan.assets]
        if target_rel in asset_rels:
            raise SharedFileConflictError(f"{target_virtual} cannot also be one of its images")
        seen = {target_rel}
        for asset, asset_rel in zip(plan.assets, asset_rels, strict=True):
            if asset_rel in seen:
                continue
            seen.add(asset_rel)
            dest, existing_size, created = _check_copyable(w_root, asset_rel, overwrite=overwrite)
            asset_src = (s_root / shared_relative_path(asset.source)).resolve()
            ops.append(
                _CopyOp(
                    source_virtual=asset.source,
                    target_relative=asset_rel,
                    dest=dest,
                    src=asset_src,
                    content=None,
                    size=asset.size,
                    existing_size=existing_size,
                    created=created,
                    is_asset=True,
                )
            )
        if plan.changed:
            content = plan.rewritten.encode("utf-8")

    dest, existing_size, created = _check_copyable(w_root, target_rel, overwrite=overwrite)
    size = len(content) if content is not None else _regular_size(s_root, src)
    ops.append(
        _CopyOp(
            source_virtual=src_virtual,
            target_relative=target_rel,
            dest=dest,
            src=None if content is not None else src,
            content=content,
            size=size,
            existing_size=existing_size,
            created=created,
            is_asset=False,
        )
    )
    _assert_no_path_prefix_collisions([op.target_relative for op in ops])
    return src_virtual, target_virtual, False, ops, warnings, planned


def _plan_folder_copy(
    *,
    storage_root: str,
    project_id: str,
    s_root: Path,
    w_root: Path,
    src_dir: Path,
    src_virtual: str,
    base_rel: str,
    target_virtual: str,
    overwrite: bool,
    include_assets: bool,
    max_files: int,
    max_bytes: int,
) -> tuple[str, str, bool, list[_CopyOp], list[AssetWarning], list[PlannedAsset]]:
    entries = _shared_folder_entries(src_dir, src_virtual, base_rel)
    rewrites: dict[str, str] = {}
    warnings: list[AssetWarning] = []
    planned: list[PlannedAsset] = []
    extras: list[tuple[PlannedAsset, str]] = []
    if include_assets:
        rewrites, warnings, groups = _folder_closures(storage_root, project_id, entries)
        try:
            planned = merge_assets(groups)
        except MarkdownAssetCollision as exc:
            raise SharedFileConflictError(str(exc)) from exc
        _enforce_asset_limits(planned, max_files=max_files, max_bytes=max_bytes)
        extras = _extra_folder_assets(s_root, entries, planned)

    ops: list[_CopyOp] = []
    for src, entry_virtual, dest_rel in entries:
        dest, existing_size, created = _check_copyable(w_root, dest_rel, overwrite=overwrite)
        content = rewrites[entry_virtual].encode("utf-8") if entry_virtual in rewrites else None
        size = len(content) if content is not None else _regular_size(s_root, src)
        ops.append(
            _CopyOp(
                source_virtual=entry_virtual,
                target_relative=dest_rel,
                dest=dest,
                src=None if content is not None else src,
                content=content,
                size=size,
                existing_size=existing_size,
                created=created,
                is_asset=False,
            )
        )
    for asset, asset_rel in extras:
        dest, existing_size, created = _check_copyable(w_root, asset_rel, overwrite=overwrite)
        asset_src = (s_root / shared_relative_path(asset.source)).resolve()
        ops.append(
            _CopyOp(
                source_virtual=asset.source,
                target_relative=asset_rel,
                dest=dest,
                src=asset_src,
                content=None,
                size=asset.size,
                existing_size=existing_size,
                created=created,
                is_asset=True,
            )
        )
    _assert_no_path_prefix_collisions([op.target_relative for op in ops])
    return src_virtual, target_virtual, True, ops, warnings, planned


def _mkdirs_sandbox_nofollow(w_root: Path, rel_parts: tuple[str, ...]) -> int:
    """Create missing directories under ``w_root`` via ``dir_fd`` without following symlinks."""
    owner = sandbox_owner()
    fd = open_dir_nofollow(w_root)
    try:
        for seg in rel_parts:
            if not seg or seg in {".", ".."} or "/" in seg or "\\" in seg or "\x00" in seg:
                raise PathEscapeError(f"invalid workspace path segment: {seg!r}")
            created = False
            try:
                next_fd = os.open(seg, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(seg, 0o755, dir_fd=fd)
                    created = True
                except FileExistsError:
                    pass
                try:
                    next_fd = os.open(seg, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, dir_fd=fd)
                except NotADirectoryError as exc:
                    raise SharedFileConflictError(f"workspace parent is a file: {seg}") from exc
                except OSError as exc:
                    if exc.errno in _SYMLINK_ERRNOS:
                        raise PathEscapeError(f"workspace path is a symlink: {seg}") from exc
                    raise
            except NotADirectoryError as exc:
                raise SharedFileConflictError(f"workspace parent is a file: {seg}") from exc
            except OSError as exc:
                if exc.errno in _SYMLINK_ERRNOS:
                    raise PathEscapeError(f"workspace path is a symlink: {seg}") from exc
                raise
            if created and owner is not None:
                with suppress(OSError):
                    os.fchown(next_fd, owner[0], owner[1])
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def _write_copy_ops(
    s_root: Path, w_root: Path, ops: list[_CopyOp]
) -> tuple[list[WorkspaceCopyFile], list[WorkspaceCopyFile]]:
    s_root = s_root.resolve()
    w_root = w_root.resolve()
    mkdir_sandbox(w_root)
    owner = sandbox_owner()
    files: list[WorkspaceCopyFile] = []
    assets: list[WorkspaceCopyFile] = []
    for op in ops:
        parts = PurePosixPath(op.target_relative).parts
        leaf = parts[-1]
        parent_fd = _mkdirs_sandbox_nofollow(w_root, parts[:-1])
        # Keep temp name independent of leaf so a 255-byte target never hits ENAMETOOLONG.
        tmp_name = f".copy-{uuid4().hex[:12]}.tmp"
        replaced = False
        try:
            tmp_fd = os.open(
                tmp_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW,
                0o644,
                dir_fd=parent_fd,
            )
            try:
                writer = os.fdopen(tmp_fd, "wb")
            except BaseException:
                os.close(tmp_fd)
                raise
            with writer:
                written = _write_single_tmp(s_root, op, writer)
                if owner is not None:
                    with suppress(OSError):
                        os.fchown(writer.fileno(), owner[0], owner[1])
            os.replace(tmp_name, leaf, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            replaced = True
        finally:
            if not replaced:
                with suppress(FileNotFoundError, OSError):
                    os.unlink(tmp_name, dir_fd=parent_fd)
            os.close(parent_fd)
        record = WorkspaceCopyFile(
            source=op.source_virtual,
            path=workspace_virtual_path(op.target_relative),
            size_bytes=written,
            created=op.created,
        )
        if op.is_asset:
            assets.append(record)
        else:
            files.append(record)
    return files, assets


def _write_single_tmp(s_root: Path, op: _CopyOp, writer) -> int:
    if op.content is not None:
        writer.write(op.content)
        return len(op.content)
    assert op.src is not None
    total = 0
    reader, _st = _open_regular_or_escape(s_root, op.src)
    with reader:
        while chunk := reader.read(_COPY_CHUNK):
            writer.write(chunk)
            total += len(chunk)
    return total


async def preview_copy_to_workspace(
    *,
    storage_root: str,
    member: ProjectMember,
    source: str,
    target: str | None = None,
    asset_max_files: Callable[[], int],
    asset_max_bytes: Callable[[], int],
) -> PublishPreview:
    """只读预检：检查共享区 Markdown/文件夹复制到工作区时将一并带回的本地图片。"""
    _require_writer(member)
    return await asyncio.to_thread(
        _preview_sync,
        storage_root=storage_root,
        member=member,
        source=source,
        target=target,
        max_files=asset_max_files(),
        max_bytes=asset_max_bytes(),
    )


async def copy_to_workspace(
    *,
    storage_root: str,
    member: ProjectMember,
    source: str,
    target: str | None = None,
    overwrite: bool = False,
    include_assets: bool = False,
    quota: StorageQuotaService | None = None,
    asset_max_files: Callable[[], int],
    asset_max_bytes: Callable[[], int],
    require_active_account: Callable[[ProjectMember], Awaitable[None]],
    projects: ProjectRepository | None = None,
) -> WorkspaceCopyResult:
    """把 ``/shared`` 下的单文件或目录复制到成员 ``/workspace``，并按需带回 Markdown 配图。"""
    _require_writer(member)
    await require_active_account(member)
    src_virtual, target_virtual, is_dir, ops, warnings, planned = await asyncio.to_thread(
        _plan_copy_ops,
        storage_root=storage_root,
        member=member,
        source=source,
        target=target,
        overwrite=overwrite,
        include_assets=include_assets,
        max_files=asset_max_files(),
        max_bytes=asset_max_bytes(),
    )
    if projects is not None:
        async with projects.guard_membership(member.project_id, member.user_id) as current:
            if current is None or not ProjectAccessPolicy.can_write(current):
                raise SharedFileForbiddenError(
                    "project membership does not allow writing to workspace"
                )
    scope = member.workspace_scope()
    s_root = shared_root(storage_root, member.project_id)
    w_root = workspace_root(storage_root, scope)
    delta = sum(op.size - op.existing_size for op in ops)
    reserved = False
    if quota is not None and delta > 0:
        await quota.reserve(scope, delta)
        reserved = True
    try:
        files, assets = await asyncio.to_thread(_write_copy_ops, s_root, w_root, ops)
    except BaseException:
        if quota is not None and reserved:
            await quota.mark_dirty(scope)
        raise
    if quota is not None:
        planned_total = sum(op.size for op in ops)
        written_total = sum(item.size_bytes for item in (*files, *assets))
        if written_total != planned_total:
            await quota.mark_dirty(scope)
        elif delta < 0:
            await quota.record(scope, delta)
    return WorkspaceCopyResult(
        source=src_virtual,
        target=target_virtual,
        is_dir=is_dir,
        files=files,
        assets=assets,
        warnings=warnings,
        planned=planned,
    )
