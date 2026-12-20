"""Bounded ZIP I/O. Source traversal uses directory FDs and never follows links."""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import time
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path, PurePosixPath

from core.auth.errors import AuthError
from core.config.models import AccountDataConfig
from core.providers.account_data import ExportEntry, ExportScope

_INTERNAL = {
    ".git",
    ".atlas",
    ".internal",
    ".secrets",
    ".hpc",
    ".retrieval",
    ".memory",
    ".account-data",
    "exports",
    "credentials",
    "credentials.json",
}


def checked_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,150}", value):
        raise AuthError("export_unavailable")
    return value


async def disk(function, *args):
    # A cancelled request must wait for its active writer before closing the ZIP.
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


class ArchiveWriter:
    def __init__(self, archive: zipfile.ZipFile, config: AccountDataConfig):
        self.archive, self.config = archive, config
        self.bytes = 0
        self.names: set[str] = set()
        self.skipped: list[str] = []
        self.visited = 0

    def reserve(self, name: str, size: int) -> bool:
        parts = name.split("/")
        if (
            PurePosixPath(name).is_absolute()
            or any(p in {"", ".", ".."} for p in parts)
            or "\\" in name
        ):
            raise AuthError("export_unavailable")
        if name in self.names:
            return False
        if (
            len(self.names) >= self.config.export_max_files
            or size > self.config.export_max_file_bytes
            or self.bytes + size > self.config.export_max_bytes
        ):
            raise AuthError("export_limit_exceeded")
        self.names.add(name)
        return True

    def add(self, name: str, data: bytes) -> None:
        if self.reserve(name, len(data)):
            self.archive.writestr(name, data)
            self.bytes += len(data)

    def tree(self, base: Path, parts: tuple[str, ...], prefix: str) -> None:
        descriptor = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in parts:
                next_fd = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor
                )
                os.close(descriptor)
                descriptor = next_fd
            self.walk(descriptor, prefix)
        except FileNotFoundError:
            return
        except OSError:
            self.skipped.append(prefix + "/[unavailable-or-link]")
        finally:
            os.close(descriptor)

    def walk(self, directory: int, prefix: str) -> None:
        with os.scandir(directory) as entries:
            for entry in entries:
                self.visited += 1
                if self.visited > self.config.export_max_files * 5:
                    raise AuthError("export_limit_exceeded")
                name = prefix + "/" + entry.name
                if entry.name in _INTERNAL or entry.name.startswith(".env") or "\\" in entry.name:
                    self.skipped.append(name)
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        child = os.open(
                            entry.name,
                            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=directory,
                        )
                        try:
                            self.walk(child, name)
                        finally:
                            os.close(child)
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        source = os.open(
                            entry.name,
                            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                            dir_fd=directory,
                        )
                        try:
                            actual = os.fstat(source)
                            if not stat.S_ISREG(actual.st_mode) or actual.st_nlink != 1:
                                self.skipped.append(name)
                                continue
                            if self.reserve(name, actual.st_size):
                                self.copy(source, name)
                        finally:
                            os.close(source)
                    else:
                        self.skipped.append(name)
                except FileNotFoundError:
                    self.skipped.append(name)

    def copy(self, descriptor: int, name: str) -> None:
        count = 0
        with self.archive.open(name, "w") as target:
            while chunk := os.read(descriptor, 65536):
                count += len(chunk)
                self.bytes += len(chunk)
                if (
                    count > self.config.export_max_file_bytes
                    or self.bytes > self.config.export_max_bytes
                ):
                    raise AuthError("export_limit_exceeded")
                target.write(chunk)


class AccountArchive:
    def __init__(self, root: str, config: AccountDataConfig):
        self.base = Path(root).expanduser().resolve()
        self.config = config

    def path(self, identifier: str, user_id: str) -> Path:
        return (
            self.base
            / ".account-data"
            / "exports"
            / checked_id(user_id)
            / (checked_id(identifier) + ".zip")
        )

    async def build(
        self, identifier: str, scope: ExportScope, entries: AsyncIterator[ExportEntry]
    ) -> dict:
        target = self.path(identifier, scope.user_id)
        await disk(target.parent.mkdir, 0o700, True, True)
        temporary = target.with_suffix(".building")
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        file = os.fdopen(descriptor, "wb")
        archive = zipfile.ZipFile(file, "w", compression=zipfile.ZIP_DEFLATED)
        writer = ArchiveWriter(archive, self.config)
        try:
            async for entry in entries:
                await disk(writer.add, entry.name, entry.data)
            roots = [(("users", checked_id(scope.user_id)), "private-workspace")]
            roots.extend(
                (
                    ("projects", checked_id(pid), "members", scope.user_id, "workspace"),
                    "projects/" + pid,
                )
                for pid in scope.project_ids
            )
            roots.extend(
                (("snapshots", checked_id(sid)), "snapshots/" + sid) for sid in scope.snapshot_ids
            )
            for parts, prefix in roots:
                await disk(writer.tree, self.base, parts, prefix)
            manifest = {
                "format_version": 1,
                "created_at": int(time.time()),
                "user_id": scope.user_id,
                "project_ids": scope.project_ids,
                "skipped": writer.skipped,
                "scope": [
                    "profile",
                    "visible_conversations",
                    "attachments",
                    "personal_memory",
                    "private_workspaces",
                    "personal_resource_registration",
                    "own_snapshots",
                ],
                "excluded": [
                    "credentials",
                    "system_prompts",
                    "tool_arguments_and_internal_traces",
                    "other_members_private_data",
                    "project_shared_disk",
                    "platform_audit",
                    "notifications",
                    "public_catalog_copies",
                ],
                "notes": [
                    "Files can contain secrets entered by their owner.",
                    "Files and messages are read progressively, not as one atomic point-in-time backup.",
                ],
            }
            await disk(
                writer.add,
                "manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2).encode(),
            )
            await disk(archive.close)
            await disk(file.close)
            await disk(os.replace, temporary, target)
            return {"size_bytes": target.stat().st_size, "file_count": len(writer.names)}
        except BaseException:
            archive.close()
            file.close()
            temporary.unlink(missing_ok=True)
            target.unlink(missing_ok=True)
            raise

    async def stream(self, identifier: str, user_id: str) -> AsyncIterator[bytes]:
        try:
            descriptor = os.open(self.path(identifier, user_id), os.O_RDONLY | os.O_NOFOLLOW)
        except OSError as exc:
            raise AuthError("export_unavailable") from exc
        try:
            while chunk := await disk(os.read, descriptor, 1024 * 1024):
                yield chunk
        finally:
            os.close(descriptor)

    async def remove(self, identifier: str, user_id: str) -> None:
        path = self.path(identifier, user_id)
        await disk(path.unlink, True)
        await disk(path.with_suffix(".building").unlink, True)
