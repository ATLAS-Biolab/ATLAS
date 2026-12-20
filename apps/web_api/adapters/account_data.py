"""Account data IO and local runtime retirement effects at the composition boundary."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
from pathlib import Path

from apps.web_api.adapters.account_archive import AccountArchive, checked_id, disk
from apps.web_api.adapters.avatar import trusted_avatar_key
from core.config.models import DEFAULT_AVATAR_PREFIX
from core.hpc.jobs import HpcJobRecord
from core.providers.account_data import ExportScope
from core.skills.community_snapshots import delete_community_review_snapshot


def remove_tree(path: Path) -> None:
    if path.is_symlink():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)
    if path.exists() or path.is_symlink():
        raise OSError("private data cleanup incomplete")


class AccountDataAdapter:
    def __init__(self, container):
        self.container = container
        self.archive = AccountArchive(
            container.settings.storage.root, container.settings.account_data
        )

    async def build_archive(self, identifier, scope: ExportScope, entries):
        return await self.archive.build(identifier, scope, entries)

    def stream_archive(self, identifier, user_id):
        return self.archive.stream(identifier, user_id)

    async def remove_archive(self, identifier, user_id):
        await self.archive.remove(identifier, user_id)

    async def stop_user(self, user_id: str) -> None:
        tasks = []
        for entry in self.container.active_queries.list_for_user(user_id):
            self.container.active_queries.cancel(entry.chat_id, force=True)
            if entry.task and entry.task is not asyncio.current_task():
                tasks.append(entry.task)
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=10)
            if pending:
                raise RuntimeError("account work has not stopped")

    async def active_work(self, user_id: str) -> int:
        root = self.archive.base / "users" / checked_id(user_id) / "sessions"

        def pointers():
            count = 0
            for index, path in enumerate(root.glob("*/.hpc/jobs.json")):
                if index >= self.container.settings.account_data.export_max_files:
                    return count + 1
                try:
                    if (
                        path.is_symlink()
                        or path.stat().st_size
                        > self.container.settings.account_data.export_max_file_bytes
                    ):
                        count += 1
                        continue
                    payload = json.loads(path.read_text())
                    raw = payload.get("jobs") if isinstance(payload, dict) else payload
                    if not isinstance(raw, list):
                        count += 1
                        continue
                    count += sum(
                        not HpcJobRecord.from_dict(item).is_terminal
                        for item in raw
                        if isinstance(item, dict)
                    )
                except (OSError, ValueError, TypeError):
                    count += 1
            return count

        return await disk(pointers) + sum(
            entry.is_running() for entry in self.container.active_queries.list_for_user(user_id)
        )

    async def erase_private(self, user_id: str, avatar_key: str | None) -> None:
        c, base = self.container, self.archive.base
        checked_id(user_id)
        if c.memory:
            await c.memory.erase(user_id)
        if c.dream_backups is not None:
            with contextlib.suppress(ValueError, OSError):
                c.dream_backups.erase(user_id)
        offset = 0
        while True:
            rows = await c.db.fetch_all(
                "SELECT id FROM conversation_snapshots WHERE created_by = ? O"
                "RDER BY id LIMIT 100 OFFSET ?",
                {"user": user_id, "offset": offset},
            )
            if not rows:
                break
            for row in rows:
                if c.snapshots:
                    await c.snapshots.revoke(row["id"], user_id)
                await disk(remove_tree, base / "snapshots" / checked_id(row["id"]))
            offset += len(rows)
        rows = await c.db.fetch_all(
            "SELECT snapshot_relpath FROM community_publish_requests WHERE user_id = ?",
            {"user": user_id},
        )
        for row in rows:
            if row["snapshot_relpath"]:
                await disk(delete_community_review_snapshot, str(base), row["snapshot_relpath"])
        if isinstance(avatar_key, str) and avatar_key:
            current = await c.users.find_by_id(user_id)
            prefix = DEFAULT_AVATAR_PREFIX
            if current and avatar_key == trusted_avatar_key(current, prefix):
                await c.object_store.delete(key=avatar_key)

        def erase_folders():
            from core.skills.paths import user_skill_revisions_root

            for path in (base / "projects").glob("*/members/" + user_id):
                if path.parent.parent.is_symlink() or path.parent.is_symlink():
                    raise OSError("unexpected member folder link")
                remove_tree(path)
            remove_tree(base / "users" / user_id)
            remove_tree(user_skill_revisions_root(base) / user_id)
            remove_tree(base / ".account-data" / "exports" / user_id)

        await disk(erase_folders)
