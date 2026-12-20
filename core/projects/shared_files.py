"""Publishing member files into the project shared area.

``/shared`` 对通用文件工具只读；发布、覆盖更新、删除只经本服务。发布是复制：
个人盘原件保留，两份此后互不同步。首次同名发布返回冲突；只有当前文件所有者能
覆盖更新，文件所有者或项目所有者可删除。无元数据记录的存量文件视为项目所有者所有。
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from uuid import uuid4

from core.filesystem.quota import StorageQuotaExceededError, StorageQuotaService
from core.filesystem.safe_open import open_regular_nofollow
from core.filesystem.service import INTERNAL_WORKSPACE_DIRS
from core.projects.markdown_assets import (
    DEFAULT_ASSET_MAX_FILES,
    DEFAULT_ASSET_MAX_TOTAL_BYTES,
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
from core.projects.models import ProjectAccessPolicy, ProjectMember, ProjectRole, SharedFile
from core.projects.repository import ProjectRepository, SharedFileRepository
from core.tools.paths import (
    SHARED_ROOT,
    PathEscapeError,
    normalize_workspace_path,
    resolve_workspace_path,
    shared_root,
    workspace_root,
)

_COPY_CHUNK = 1024 * 1024
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_SYMLINK_ERRNOS = frozenset(
    {errno.ELOOP, getattr(errno, "EMLINK", -1), getattr(errno, "EFTYPE", -1)}
)


class SharedFileError(Exception):
    """Base for publish/edit/delete failures; ``code`` maps to REST/tool error codes."""

    code = "shared_file_error"


class SharedFileConflictError(SharedFileError):
    code = "conflict"


class SharedFileForbiddenError(SharedFileError):
    code = "forbidden"


class SharedFileNotFoundError(SharedFileError):
    code = "not_found"


class SharedFileVersionError(SharedFileError):
    code = "version_mismatch"


class SharedFileLimitError(SharedFileError):
    code = "limit_exceeded"


@dataclass(frozen=True)
class PublishPreview:
    source: str
    target: str
    markdown: bool
    assets: tuple[PlannedAsset, ...] = ()
    warnings: tuple[AssetWarning, ...] = ()


@dataclass
class DocumentPublishResult:
    file: SharedFile
    created: bool
    assets: list[tuple[SharedFile, bool]]
    warnings: list[AssetWarning]
    planned: list[PlannedAsset]


@dataclass
class FolderPublishResult:
    files: list[tuple[SharedFile, bool]]
    warnings: list[AssetWarning] = field(default_factory=list)
    planned: list[PlannedAsset] = field(default_factory=list)

    def __iter__(self):
        return iter(self.files)


def shared_relative_path(path: str) -> str:
    """``/shared/a/b.md`` 或 ``a/b.md`` → ``a/b.md``；拒绝越界与平台内部目录。"""
    normalized = str(path or "").replace("\\", "/").strip()
    if normalized == SHARED_ROOT or normalized.startswith(f"{SHARED_ROOT}/"):
        normalized = normalized.removeprefix(SHARED_ROOT)
    elif normalized.startswith("/"):
        raise PathEscapeError(f"shared path must be under {SHARED_ROOT}: {path}")
    parts = [part for part in normalized.split("/") if part not in {"", "."}]
    if not parts:
        raise PathEscapeError("shared path must name a file")
    if any(part == ".." or part in INTERNAL_WORKSPACE_DIRS for part in parts):
        raise PathEscapeError(f"invalid shared path: {path}")
    return "/".join(parts)


def shared_virtual_path(relative: str) -> str:
    return f"{SHARED_ROOT}/{relative}"


def _folder_targets(
    plan: list[tuple[str, str]], planned: list[PlannedAsset]
) -> tuple[list[str], list[tuple[PlannedAsset, str]]]:
    relatives = [relative for _, relative in plan]
    known = set(relatives)
    extras: list[tuple[PlannedAsset, str]] = []
    for asset in planned:
        relative = shared_relative_path(asset.target)
        if relative in known:
            continue
        known.add(relative)
        extras.append((asset, relative))
        relatives.append(relative)
    return relatives, extras


def _contains_symlink(base: Path, relative: str) -> bool:
    current = base
    for part in PurePosixPath(relative).parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _open_regular_or_escape(root: Path, path: Path) -> tuple[BinaryIO, os.stat_result]:
    """Open ``path`` under ``root`` via ``O_NOFOLLOW``, mapping escapes to ``PathEscapeError``."""
    try:
        return open_regular_nofollow(root, path)
    except ValueError as exc:
        raise PathEscapeError(f"path escapes root: {path.name}") from exc
    except OSError as exc:
        if exc.errno in _SYMLINK_ERRNOS:
            raise PathEscapeError(f"path is a symlink or non-regular file: {path.name}") from exc
        if exc.errno == errno.ENOENT:
            raise SharedFileNotFoundError(f"{path.name} not found") from exc
        raise


def _regular_size(root: Path, path: Path) -> int:
    reader, st = _open_regular_or_escape(root, path)
    with reader:
        return st.st_size


def _hash_file(root: Path, path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    reader, _st = _open_regular_or_escape(root, path)
    with reader:
        while chunk := reader.read(_COPY_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _open_exclusive_tmp(dest: Path) -> BinaryIO:
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o644)
    try:
        return os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        raise


class _CopyLimitExceeded(Exception):
    def __init__(self, size: int) -> None:
        super().__init__(f"copy exceeded {size} bytes")
        self.size = size


def _copy_with_hash(
    root: Path, src: Path, dest: Path, *, max_bytes: int | None = None
) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    reader, _st = _open_regular_or_escape(root, src)
    with reader, _open_exclusive_tmp(dest) as writer:
        while chunk := reader.read(_COPY_CHUNK):
            size += len(chunk)
            if max_bytes is not None and size > max_bytes:
                raise _CopyLimitExceeded(size)
            digest.update(chunk)
            writer.write(chunk)
    return digest.hexdigest(), size


def _folder_publish_plan(src_dir: Path, source_virtual: str, base: str) -> list[tuple[str, str]]:
    """``(source virtual, shared relative)`` per file; skips internal dirs and symlinks."""
    plan: list[tuple[str, str]] = []
    for dirpath, dirnames, filenames in os.walk(src_dir):
        here = Path(dirpath)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if name not in INTERNAL_WORKSPACE_DIRS and not (here / name).is_symlink()
        )
        for name in sorted(filenames):
            if (here / name).is_symlink():
                continue
            rel = (here / name).relative_to(src_dir).as_posix()
            plan.append((f"{source_virtual}/{rel}", shared_relative_path(f"{base}/{rel}")))
    return plan


class SharedFileService:
    def __init__(
        self,
        storage_root: str,
        repo: SharedFileRepository,
        projects: ProjectRepository,
        quota: StorageQuotaService | None = None,
        *,
        asset_max_files: Callable[[], int] | None = None,
        asset_max_bytes: Callable[[], int] | None = None,
    ) -> None:
        self._storage_root = storage_root
        self._repo = repo
        self._projects = projects
        self._quota = quota
        self._asset_max_files = asset_max_files or (lambda: DEFAULT_ASSET_MAX_FILES)
        self._asset_max_bytes = asset_max_bytes or (lambda: DEFAULT_ASSET_MAX_TOTAL_BYTES)

    async def list(self, project_id: str) -> list[SharedFile]:
        return await self._repo.list_for_project(project_id)

    async def publish(
        self,
        member: ProjectMember,
        *,
        source: str,
        target: str | None = None,
        overwrite: bool = False,
        expected_version: int | None = None,
        include_assets: bool = False,
    ) -> tuple[SharedFile, bool]:
        """复制本人 ``/workspace`` 下的文件到 ``/shared``；返回 (记录, 是否首次发布)。"""
        result = await self.publish_document(
            member,
            source=source,
            target=target,
            overwrite=overwrite,
            expected_version=expected_version,
            include_assets=include_assets,
        )
        return result.file, result.created

    async def publish_document(
        self,
        member: ProjectMember,
        *,
        source: str,
        target: str | None = None,
        overwrite: bool = False,
        expected_version: int | None = None,
        include_assets: bool = False,
    ) -> DocumentPublishResult:
        """发布单个文件。Markdown 且 ``include_assets`` 时一并复制本地图片。"""
        self._require_writer(member)
        await self._require_active_account(member)
        src, virtual = await asyncio.to_thread(self._resolve_source, member, source)
        relative = shared_relative_path(target or src.name)
        if not include_assets or not is_markdown_name(virtual):
            _, entry = await self._check_publishable(
                member, relative, overwrite=overwrite, expected_version=expected_version
            )
            await self._check_quota(member, [(src, entry)])
            copied, created = await self._copy_workspace_file(
                member, src, relative, overwrite, expected_version
            )
            return DocumentPublishResult(copied, created, [], [], [])
        target_virtual = shared_virtual_path(relative)
        plan = await asyncio.to_thread(self._plan_file, member, src, virtual, target_virtual)
        return await self._publish_plan(
            member, src, relative, plan, overwrite=overwrite, expected_version=expected_version
        )

    async def preview_publish(
        self,
        member: ProjectMember,
        *,
        source: str,
        target: str | None = None,
    ) -> PublishPreview:
        """只读预检。不写入共享区，个人盘原件也不改。"""
        self._require_writer(member)
        if await asyncio.to_thread(self.is_folder_source, member, source):
            return await asyncio.to_thread(self._preview_folder, member, source, target)
        src, virtual = await asyncio.to_thread(self._resolve_source, member, source)
        relative = shared_relative_path(target or src.name)
        target_virtual = shared_virtual_path(relative)
        if not is_markdown_name(virtual):
            return PublishPreview(virtual, target_virtual, False)
        plan = await asyncio.to_thread(self._plan_file, member, src, virtual, target_virtual)
        self._enforce_asset_limits(plan.assets)
        return PublishPreview(virtual, target_virtual, True, plan.assets, plan.warnings)

    async def publish_folder(
        self,
        member: ProjectMember,
        *,
        source: str,
        target: str | None = None,
        overwrite: bool = False,
        include_assets: bool = False,
    ) -> FolderPublishResult:
        """逐文件发布本人 ``/workspace`` 下的目录（如技能包）到 ``/shared``。

        先整体预检冲突与所有权，全部通过才开始复制；每个文件仍是独立的共享文件记录。
        ``include_assets`` 时，目录里每篇 Markdown 的本地图片一并发布，并只改共享副本里的链接。
        """
        self._require_writer(member)
        await self._require_active_account(member)
        plan = await asyncio.to_thread(self._folder_entries, member, source, target)
        rewrites: dict[str, str] = {}
        warnings: list[AssetWarning] = []
        planned: list[PlannedAsset] = []
        if include_assets:
            rewrites, warnings, planned = await self._plan_folder_assets(member, plan)
        relatives, extras = _folder_targets(plan, planned)
        plan_entries: list[tuple[str, SharedFile | None]] = []
        for src_virtual, relative in plan:
            _, entry = await self._check_publishable(member, relative, overwrite=overwrite)
            plan_entries.append((src_virtual, entry))
        ws_root = workspace_root(self._storage_root, member.workspace_scope())
        raw_sources = [
            src_virtual for src_virtual, _ in plan_entries if src_virtual not in rewrites
        ]
        measured = (
            await asyncio.to_thread(
                lambda: {
                    sv: _regular_size(ws_root, self._workspace_file(member, sv))
                    for sv in raw_sources
                }
            )
            if raw_sources
            else {}
        )
        quota_items: list[tuple[int, SharedFile | None]] = [
            (
                len(rewrites[src_virtual].encode("utf-8"))
                if src_virtual in rewrites
                else measured[src_virtual],
                entry,
            )
            for src_virtual, entry in plan_entries
        ]
        for asset, relative in extras:
            _, entry = await self._check_publishable(member, relative, overwrite=overwrite)
            quota_items.append((asset.size, entry))
        await self._check_quota_sizes(member.user_id, quota_items)
        files = await self._copy_folder(member, plan, rewrites, extras, overwrite)
        return FolderPublishResult(files, warnings, planned)

    async def preview_copy_to_workspace(
        self,
        member: ProjectMember,
        *,
        source: str,
        target: str | None = None,
    ) -> PublishPreview:
        """只读预检：检查 ``/shared`` 复制到本人 ``/workspace`` 时的 Markdown 配图。"""
        from core.projects.shared_copy import preview_copy_to_workspace

        return await preview_copy_to_workspace(
            storage_root=self._storage_root,
            member=member,
            source=source,
            target=target,
            asset_max_files=self._asset_max_files,
            asset_max_bytes=self._asset_max_bytes,
        )

    async def copy_to_workspace(
        self,
        member: ProjectMember,
        *,
        source: str,
        target: str | None = None,
        overwrite: bool = False,
        include_assets: bool = False,
    ):
        """把 ``/shared`` 下的文件或目录复制为本人 ``/workspace`` 的独立副本。"""
        from core.projects.shared_copy import copy_to_workspace

        return await copy_to_workspace(
            storage_root=self._storage_root,
            member=member,
            source=source,
            target=target,
            overwrite=overwrite,
            include_assets=include_assets,
            quota=self._quota,
            asset_max_files=self._asset_max_files,
            asset_max_bytes=self._asset_max_bytes,
            require_active_account=self._require_active_account,
            projects=self._projects,
        )

    def is_folder_source(self, member: ProjectMember, source: str) -> bool:
        try:
            self._resolve_source(member, source, folder=True)
        except (SharedFileError, PathEscapeError):
            return False
        return True

    async def _publish_plan(
        self,
        member: ProjectMember,
        src: Path,
        relative: str,
        plan: MarkdownAssetPlan,
        *,
        overwrite: bool,
        expected_version: int | None,
    ) -> DocumentPublishResult:
        self._enforce_asset_limits(plan.assets)
        asset_rels = [shared_relative_path(asset.target) for asset in plan.assets]
        if relative in asset_rels:
            raise SharedFileConflictError(
                f"{shared_virtual_path(relative)} cannot also be one of its images"
            )
        _, markdown_entry = await self._check_publishable(
            member, relative, overwrite=overwrite, expected_version=expected_version
        )
        ws_root = workspace_root(self._storage_root, member.workspace_scope())
        markdown_size = (
            len(plan.rewritten.encode("utf-8"))
            if plan.changed
            else await asyncio.to_thread(_regular_size, ws_root, src)
        )
        quota_items: list[tuple[int, SharedFile | None]] = [(markdown_size, markdown_entry)]
        seen = {relative}
        pending: list[tuple[PlannedAsset, str]] = []
        for asset, asset_rel in zip(plan.assets, asset_rels, strict=True):
            if asset_rel in seen:
                continue
            seen.add(asset_rel)
            _, asset_entry = await self._check_publishable(member, asset_rel, overwrite=overwrite)
            quota_items.append((asset.size, asset_entry))
            pending.append((asset, asset_rel))
        await self._check_quota_sizes(member.user_id, quota_items)
        rows: list[tuple[SharedFile, bool]] = []
        for asset, asset_rel in pending:
            copied = await self._copy_workspace_file(
                member,
                self._workspace_file(member, asset.source),
                asset_rel,
                overwrite,
                None,
            )
            rows.append(copied)
        if plan.changed:
            entry, created = await self._copy_bytes(
                member, plan.rewritten.encode("utf-8"), relative, overwrite, expected_version
            )
        else:
            entry, created = await self._copy_workspace_file(
                member, src, relative, overwrite, expected_version
            )
        return DocumentPublishResult(entry, created, rows, list(plan.warnings), list(plan.assets))

    async def _copy_folder(
        self,
        member: ProjectMember,
        plan: list[tuple[str, str]],
        rewrites: dict[str, str],
        extras: list[tuple[PlannedAsset, str]],
        overwrite: bool,
    ) -> list[tuple[SharedFile, bool]]:
        files: list[tuple[SharedFile, bool]] = []
        for src, relative in plan:
            if src in rewrites:
                files.append(
                    await self._copy_bytes(
                        member, rewrites[src].encode("utf-8"), relative, overwrite, None
                    )
                )
            else:
                files.append(
                    await self.publish(member, source=src, target=relative, overwrite=overwrite)
                )
        for asset, relative in extras:
            files.append(
                await self.publish(
                    member, source=asset.source, target=relative, overwrite=overwrite
                )
            )
        return files

    async def _plan_folder_assets(
        self, member: ProjectMember, plan: list[tuple[str, str]]
    ) -> tuple[dict[str, str], list[AssetWarning], list[PlannedAsset]]:
        rewrites, warnings, groups = await asyncio.to_thread(self._folder_closures, member, plan)
        try:
            planned = merge_assets(groups)
        except MarkdownAssetCollision as exc:
            raise SharedFileConflictError(str(exc)) from exc
        self._enforce_asset_limits(planned)
        return rewrites, warnings, planned

    def _folder_entries(
        self, member: ProjectMember, source: str, target: str | None
    ) -> list[tuple[str, str]]:
        src_dir, source_virtual = self._resolve_source(member, source, folder=True)
        base = shared_relative_path(target or src_dir.name)
        plan: list[tuple[str, str]] = []
        for dirpath, dirnames, filenames in os.walk(src_dir):
            here = Path(dirpath)
            dirnames[:] = sorted(
                name
                for name in dirnames
                if name not in INTERNAL_WORKSPACE_DIRS and not (here / name).is_symlink()
            )
            for name in sorted(filenames):
                if (here / name).is_symlink():
                    continue
                rel = (here / name).relative_to(src_dir).as_posix()
                plan.append((f"{source_virtual}/{rel}", shared_relative_path(f"{base}/{rel}")))
        if not plan:
            raise SharedFileNotFoundError(f"{source_virtual} has no files to publish")
        return plan

    def _preview_folder(
        self, member: ProjectMember, source: str, target: str | None
    ) -> PublishPreview:
        src_dir, source_virtual = self._resolve_source(member, source, folder=True)
        base = shared_relative_path(target or src_dir.name)
        plan = self._folder_entries(member, source, target)
        _, warnings, groups = self._folder_closures(member, plan)
        try:
            planned = merge_assets(groups)
        except MarkdownAssetCollision as exc:
            raise SharedFileConflictError(str(exc)) from exc
        self._enforce_asset_limits(planned)
        markdown = any(is_markdown_name(src) for src, _ in plan)
        return PublishPreview(
            source_virtual,
            shared_virtual_path(base),
            markdown,
            tuple(planned),
            tuple(warnings),
        )

    def _folder_closures(
        self, member: ProjectMember, plan: list[tuple[str, str]]
    ) -> tuple[dict[str, str], list[AssetWarning], list[tuple[PlannedAsset, ...]]]:
        rewrites: dict[str, str] = {}
        warnings: list[AssetWarning] = []
        groups: list[tuple[PlannedAsset, ...]] = []
        for src_virtual, relative in plan:
            if not is_markdown_name(src_virtual):
                continue
            sub = self._plan_file(
                member,
                self._workspace_file(member, src_virtual),
                src_virtual,
                shared_virtual_path(relative),
            )
            if sub.changed:
                rewrites[src_virtual] = sub.rewritten
            warnings.extend(sub.warnings)
            groups.append(sub.assets)
        return rewrites, warnings, groups

    def _plan_file(
        self, member: ProjectMember, src: Path, virtual: str, target_virtual: str
    ) -> MarkdownAssetPlan:
        ws_root = workspace_root(self._storage_root, member.workspace_scope())
        reader, st = _open_regular_or_escape(ws_root, src)
        with reader:
            if st.st_size > MAX_MARKDOWN_PLAN_BYTES:
                return MarkdownAssetPlan("", (), (AssetWarning(virtual, "too_large"),), False)
            data = reader.read(MAX_MARKDOWN_PLAN_BYTES + 1)
        if len(data) > MAX_MARKDOWN_PLAN_BYTES:
            return MarkdownAssetPlan("", (), (AssetWarning(virtual, "too_large"),), False)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            return MarkdownAssetPlan("", (), (AssetWarning(virtual, "not_utf8"),), False)
        try:
            return plan_markdown_assets(
                text,
                source_virtual=virtual,
                target_virtual=target_virtual,
                lookup=lambda path: self._lookup_image(member, path),
            )
        except MarkdownAssetCollision as exc:
            raise SharedFileConflictError(str(exc)) from exc

    def _lookup_image(self, member: ProjectMember, virtual: str) -> ImageLookup:
        scope = member.workspace_scope()
        try:
            normalized = normalize_workspace_path(self._storage_root, scope, virtual)
        except PathEscapeError:
            return ImageLookup("escape")
        if not normalized.startswith("/workspace/"):
            return ImageLookup("outside_workspace")
        rel = normalized.removeprefix("/workspace/")
        if any(part in INTERNAL_WORKSPACE_DIRS for part in PurePosixPath(rel).parts):
            return ImageLookup("internal")
        base = workspace_root(self._storage_root, scope)
        if _contains_symlink(base, rel):
            return ImageLookup("symlink")
        try:
            path = resolve_workspace_path(self._storage_root, scope, normalized)
        except PathEscapeError:
            return ImageLookup("escape")
        if not path.exists():
            return ImageLookup("not_found")
        if not path.is_file():
            return ImageLookup("not_file")
        try:
            digest, size = _hash_file(base, path)
        except PathEscapeError:
            return ImageLookup("symlink")
        except (SharedFileNotFoundError, OSError):
            return ImageLookup("not_found")
        return ImageLookup("ok", digest, size)

    def _enforce_asset_limits(self, assets: list[PlannedAsset] | tuple[PlannedAsset, ...]) -> None:
        max_files = self._asset_max_files()
        max_bytes = self._asset_max_bytes()
        total = sum(asset.size for asset in assets)
        if len(assets) > max_files or total > max_bytes:
            raise SharedFileLimitError(
                "markdown images exceed the publish limit "
                f"({len(assets)} files, {total} bytes; max {max_files} files, {max_bytes} bytes)"
            )

    async def _copy_workspace_file(
        self,
        member: ProjectMember,
        src: Path,
        relative: str,
        overwrite: bool,
        expected_version: int | None,
    ) -> tuple[SharedFile, bool]:
        ws_root = workspace_root(self._storage_root, member.workspace_scope())
        return await self._commit(
            member,
            relative,
            lambda tmp, max_bytes: _copy_with_hash(ws_root, src, tmp, max_bytes=max_bytes),
            overwrite,
            expected_version,
        )

    async def _copy_bytes(
        self,
        member: ProjectMember,
        data: bytes,
        relative: str,
        overwrite: bool,
        expected_version: int | None,
    ) -> tuple[SharedFile, bool]:
        def produce(tmp: Path, max_bytes: int | None) -> tuple[str, int]:
            if max_bytes is not None and len(data) > max_bytes:
                raise _CopyLimitExceeded(len(data))
            with _open_exclusive_tmp(tmp) as writer:
                writer.write(data)
            return hashlib.sha256(data).hexdigest(), len(data)

        return await self._commit(member, relative, produce, overwrite, expected_version)

    async def _commit(
        self,
        member: ProjectMember,
        relative: str,
        produce: Callable[[Path, int | None], tuple[str, int]],
        overwrite: bool,
        expected_version: int | None,
    ) -> tuple[SharedFile, bool]:
        dest, entry = await self._check_publishable(
            member, relative, overwrite=overwrite, expected_version=expected_version
        )
        prior_bytes = entry.size_bytes if entry is not None else 0
        max_bytes: int | None = None
        quota_snapshot: tuple[int, int] | None = None
        if self._quota is not None:
            status = await self._quota.status(member.user_id)
            if status.quota_bytes is not None:
                max_bytes = max(0, status.quota_bytes - status.used_bytes + prior_bytes)
                quota_snapshot = (status.used_bytes, status.quota_bytes)
        await asyncio.to_thread(dest.parent.mkdir, parents=True, exist_ok=True)
        # Keep temp name independent of dest.name so a 255-byte target never hits ENAMETOOLONG.
        tmp = dest.parent / f".publish-{uuid4().hex[:12]}.tmp"
        try:
            try:
                sha256, size = await asyncio.to_thread(produce, tmp, max_bytes)
            except _CopyLimitExceeded as exc:
                assert quota_snapshot is not None
                raise StorageQuotaExceededError(
                    used_bytes=quota_snapshot[0],
                    quota_bytes=quota_snapshot[1],
                    incoming_bytes=max(1, exc.size - prior_bytes),
                ) from exc
            if self._quota is not None and size > prior_bytes:
                await self._quota.check(member.user_id, size - prior_bytes)
            now = datetime.now(UTC)
            async with self._projects.guard_membership(
                member.project_id, member.user_id
            ) as current:
                if current is None or not ProjectAccessPolicy.can_write(current):
                    raise SharedFileForbiddenError("project membership does not allow publishing")
                latest = await self._repo.get(member.project_id, relative)
                if entry is None:
                    if latest is not None:
                        raise SharedFileConflictError(
                            f"{shared_virtual_path(relative)} already exists"
                        )
                    if await asyncio.to_thread(dest.exists):
                        owner_id = await self._project_owner(member.project_id)
                        if not overwrite:
                            raise SharedFileConflictError(
                                f"{shared_virtual_path(relative)} already exists"
                            )
                        if owner_id != member.user_id:
                            raise SharedFileForbiddenError("only the file owner can replace it")
                    entry = SharedFile(
                        id=f"shf_{uuid4().hex[:12]}",
                        project_id=member.project_id,
                        path=relative,
                        published_by_user_id=member.user_id,
                        owner_user_id=member.user_id,
                        sha256=sha256,
                        size_bytes=size,
                        created_at=now,
                        updated_at=now,
                    )
                    if not await self._repo.create_if_absent(entry):
                        raise SharedFileConflictError(
                            f"{shared_virtual_path(relative)} already exists"
                        )
                    created = True
                else:
                    if latest is None or latest.id != entry.id:
                        raise SharedFileVersionError("shared file changed concurrently")
                    if latest.owner_user_id != member.user_id:
                        raise SharedFileForbiddenError("only the file owner can replace it")
                    if latest.version != entry.version or not await self._repo.bump_version(
                        latest, sha256=sha256, size_bytes=size, at=now
                    ):
                        raise SharedFileVersionError("shared file changed concurrently")
                    created = False
                # 同目录原子 rename；走 to_thread 避免阻塞事件循环，失败时回滚新增/版本递增。
                try:
                    await asyncio.to_thread(os.replace, tmp, dest)
                except IsADirectoryError as exc:
                    raise SharedFileConflictError(
                        f"{shared_virtual_path(relative)} is a directory"
                    ) from exc
                stored = await self._repo.get(member.project_id, relative)
                return (stored or entry), created
        finally:
            await asyncio.to_thread(tmp.unlink, missing_ok=True)

    def _workspace_file(self, member: ProjectMember, virtual: str) -> Path:
        return resolve_workspace_path(self._storage_root, member.workspace_scope(), virtual)

    def _require_writer(self, member: ProjectMember) -> None:
        if not ProjectAccessPolicy.can_write(member):
            raise SharedFileForbiddenError("project membership does not allow publishing")

    async def _require_active_account(self, member: ProjectMember) -> None:
        """Stale membership must not publish after account retirement or revocation."""
        async with self._projects.guard_membership(member.project_id, member.user_id) as current:
            if current is None or not ProjectAccessPolicy.can_write(current):
                raise SharedFileForbiddenError("project membership does not allow this action")

    async def delete(self, member: ProjectMember, path: str) -> SharedFile | None:
        """删除本人拥有的共享文件（项目所有者可删任意文件）；返回被删记录。"""
        relative = shared_relative_path(path)
        dest = await asyncio.to_thread(self._resolve_dest, member.project_id, relative)

        # Phase 1: short DB tx to authorize membership and read metadata (no NAS IO inside tx).
        async with self._projects.guard_membership(member.project_id, member.user_id) as current:
            if current is None:
                raise SharedFileForbiddenError("project membership no longer exists")
            if not ProjectAccessPolicy.can_write(current):
                raise SharedFileForbiddenError("project membership does not allow deleting files")
            is_project_owner = current.role == ProjectRole.OWNER
            entry = await self._repo.get(member.project_id, relative)
            owner_id = (
                entry.owner_user_id
                if entry is not None
                else await self._project_owner(member.project_id)
            )

        # Validate file type / existence outside the DB tx before checking ownership,
        # matching the exact 404 / 409 / 403 precedence without holding DB locks on NAS IO.
        is_dir, is_file = await asyncio.to_thread(lambda: (dest.is_dir(), dest.is_file()))
        if entry is None and not is_file:
            raise SharedFileNotFoundError(f"{shared_virtual_path(relative)} not found")
        if is_dir:
            raise SharedFileConflictError("only files can be deleted from the shared area")
        if owner_id != member.user_id and not is_project_owner:
            raise SharedFileForbiddenError("only the file owner can delete it")

        # Phase 2: move target to a unique hidden tombstone outside any DB tx while the
        # DB row still blocks concurrent non-owner publishes on the same path.
        tombstone = await asyncio.to_thread(
            self._stage_delete_tombstone, dest, require_file=entry is None
        )

        # Phase 3: short DB tx to commit deletion of the exact authorized record;
        # restore the tombstone if membership/ownership/version changed in the interim.
        try:
            async with self._projects.guard_membership(
                member.project_id, member.user_id
            ) as current:
                if current is None:
                    raise SharedFileForbiddenError("project membership no longer exists")
                if not ProjectAccessPolicy.can_write(current):
                    raise SharedFileForbiddenError(
                        "project membership does not allow deleting files"
                    )
                if entry is not None:
                    latest = await self._repo.get(member.project_id, relative)
                    if latest is None or latest.id != entry.id:
                        raise SharedFileNotFoundError(f"{shared_virtual_path(relative)} not found")
                    if latest.owner_user_id != member.user_id and current.role != ProjectRole.OWNER:
                        raise SharedFileForbiddenError("only the file owner can delete it")
                    if latest.version != entry.version:
                        raise SharedFileVersionError("shared file changed concurrently")
                    if not await self._repo.delete_version(
                        entry.id,
                        version=entry.version,
                        owner_user_id=None if current.role == ProjectRole.OWNER else member.user_id,
                    ):
                        after = await self._repo.get(member.project_id, relative)
                        if after is None or after.id != entry.id:
                            raise SharedFileNotFoundError(
                                f"{shared_virtual_path(relative)} not found"
                            )
                        if (
                            after.owner_user_id != member.user_id
                            and current.role != ProjectRole.OWNER
                        ):
                            raise SharedFileForbiddenError("only the file owner can delete it")
                        raise SharedFileVersionError("shared file changed concurrently")
                elif current.role != ProjectRole.OWNER:
                    raise SharedFileForbiddenError("only the file owner can delete it")
        except BaseException:
            if tombstone is not None:
                await asyncio.to_thread(self._restore_tombstone, tombstone, dest)
            raise

        # Phase 4: unlink only the private tombstone (never a newly published dest) and
        # prune empty parent directories outside the DB transaction.
        await asyncio.to_thread(self._finalize_delete_tombstone, member.project_id, tombstone, dest)
        return entry

    @staticmethod
    def _stage_delete_tombstone(dest: Path, *, require_file: bool) -> Path | None:
        if dest.is_dir():
            raise SharedFileConflictError("only files can be deleted from the shared area")
        if not dest.is_file():
            if require_file:
                raise SharedFileNotFoundError(f"{dest.name} not found")
            return None
        tombstone = dest.with_name(f".atlas-del-{uuid4().hex}-{dest.name}")
        try:
            os.replace(dest, tombstone)
        except FileNotFoundError:
            if require_file:
                raise SharedFileNotFoundError(f"{dest.name} not found") from None
            return None
        return tombstone

    @staticmethod
    def _restore_tombstone(tombstone: Path, dest: Path) -> None:
        if not tombstone.exists():
            return
        if not dest.exists():
            os.replace(tombstone, dest)
        else:
            tombstone.unlink(missing_ok=True)

    def _finalize_delete_tombstone(
        self, project_id: str, tombstone: Path | None, orig_dest: Path
    ) -> None:
        if tombstone is not None:
            tombstone.unlink(missing_ok=True)
        self._prune_empty_parents(project_id, orig_dest)

    async def _check_quota(
        self, member: ProjectMember, files: list[tuple[Path, SharedFile | None]]
    ) -> None:
        """共享文件计入当前所有者的配额：新增量 = 源大小 − 被覆盖的本人旧版本大小。"""
        if self._quota is None:
            return
        ws_root = workspace_root(self._storage_root, member.workspace_scope())
        incoming = await asyncio.to_thread(
            lambda: sum(
                _regular_size(ws_root, src) - (entry.size_bytes if entry is not None else 0)
                for src, entry in files
            )
        )
        await self._quota.check(member.user_id, incoming)

    async def _check_quota_sizes(
        self, user_id: str, files: list[tuple[int, SharedFile | None]]
    ) -> None:
        """同 ``_check_quota``，但大小已经算好（改写后的 Markdown 不能再 stat 源文件）。"""
        if self._quota is None:
            return
        incoming = sum(
            size - (entry.size_bytes if entry is not None else 0) for size, entry in files
        )
        await self._quota.check(user_id, incoming)

    def _probe_dest(self, project_id: str, relative: str) -> tuple[Path, bool, bool]:
        dest = self._resolve_dest(project_id, relative)
        is_dir = dest.is_dir()
        return dest, is_dir, (not is_dir and dest.exists())

    async def _check_publishable(
        self,
        member: ProjectMember,
        relative: str,
        *,
        overwrite: bool,
        expected_version: int | None = None,
    ) -> tuple[Path, SharedFile | None]:
        """首次同名冲突、非所有者覆盖、版本不符都在复制前拒绝；返回 (目标路径, 现有记录)。"""
        dest, is_dir, exists = await asyncio.to_thread(
            self._probe_dest, member.project_id, relative
        )
        if is_dir:
            raise SharedFileConflictError(f"{shared_virtual_path(relative)} is a directory")
        entry = await self._repo.get(member.project_id, relative)
        if entry is None and exists:
            owner_id = await self._project_owner(member.project_id)
            if not overwrite:
                raise SharedFileConflictError(f"{shared_virtual_path(relative)} already exists")
            if owner_id != member.user_id:
                raise SharedFileForbiddenError("only the file owner can replace it")
        if entry is not None:
            if not overwrite:
                raise SharedFileConflictError(f"{shared_virtual_path(relative)} already exists")
            if entry.owner_user_id != member.user_id:
                raise SharedFileForbiddenError("only the file owner can replace it")
            if expected_version is not None and expected_version != entry.version:
                raise SharedFileVersionError(
                    f"shared file is at version {entry.version}, expected {expected_version}"
                )
        return dest, entry

    def _resolve_source(
        self, member: ProjectMember, source: str, *, folder: bool = False
    ) -> tuple[Path, str]:
        scope = member.workspace_scope()
        normalized = normalize_workspace_path(self._storage_root, scope, source)
        if not normalized.startswith("/workspace/"):
            raise PathEscapeError("only files in your /workspace can be published")
        rel_parts = PurePosixPath(normalized.removeprefix("/workspace")).parts
        if any(part in INTERNAL_WORKSPACE_DIRS for part in rel_parts):
            raise PathEscapeError(f"path is not available: {source}")
        src = resolve_workspace_path(self._storage_root, scope, normalized)
        if folder and not src.is_dir():
            raise SharedFileNotFoundError(f"{normalized} is not a folder")
        if not folder and not src.is_file():
            raise SharedFileNotFoundError(f"{normalized} is not a file")
        return src, normalized

    def _resolve_dest(self, project_id: str, relative: str) -> Path:
        root = shared_root(self._storage_root, project_id).resolve()
        dest = root / relative
        parent = dest.parent.resolve()
        if parent != root and root not in parent.parents:
            raise PathEscapeError(f"shared path escapes the shared area: {relative}")
        if dest.is_symlink():
            raise PathEscapeError(f"shared path is a symlink: {relative}")
        return parent / dest.name

    def _prune_empty_parents(self, project_id: str, dest: Path) -> None:
        root = shared_root(self._storage_root, project_id).resolve()
        current = dest.parent
        while current != root and root in current.parents:
            try:
                current.rmdir()
            except OSError:
                return
            current = current.parent

    async def _project_owner(self, project_id: str) -> str | None:
        project = await self._projects.find_by_id(project_id)
        return project.owner_id if project is not None else None
