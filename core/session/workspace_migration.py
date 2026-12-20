"""Startup migration of legacy session workspaces to ``sessions/<sid>/workspace/``.

非项目会话（如个人助手）原先直接把 ``users/<uid>/sessions/<sid>/`` 整目录挂成
``/workspace:rw``，导致宿主机控制面索引（``.hpc``/``.todos``/``.artifacts``）暴露给
容器内不可信代码。本迁移在服务启动时幂等执行：把存量会话根下除控制面目录与
``workspace`` 本身之外的用户文件与运行副产物（含 ``.jobs``/``.home`` 等）移入
``users/<uid>/sessions/<sid>/workspace/``，同名冲突原地保留不覆盖。

安全不变量：
- 绝不跟随指向宿主机/他租户的 ``workspace`` 符号链接（直接 unlink 清除）；
- 若旧会话存在同名普通文件 ``workspace``，先避让建目录再移入 ``workspace/workspace``；
- ``workspace/`` 以沙箱属主创建，并清理遗留 ``.atlas_sandbox_owner`` 标记，确保迁移后容器仍可写；
- 单会话失败仅告警跳过，绝不阻断其余用户迁移。
"""

from __future__ import annotations

import contextlib
import logging
import shutil
from pathlib import Path
from uuid import uuid4

from core.filesystem.sandbox_owner import chown_sandbox, mkdir_sandbox
from core.tools.paths import storage_base

logger = logging.getLogger(__name__)

# 控制面元数据目录与目标子目录本身：绝不迁入容器可读写的 workspace/。
_SESSION_CONTROL_ENTRIES = frozenset(
    {
        "workspace",
        ".atlas_sandbox_owner",
        ".hpc",
        ".todos",
        ".artifacts",
        ".memory",
        ".plans",
        ".team_reports",
        ".team_kb",
        ".locks",
        ".tmp",
        ".skill-upload-staging",
        ".skill-change-staging",
    }
)


class SessionWorkspaceMigration:
    """Idempotently relocate legacy session workspace files under ``workspace/``."""

    def __init__(self, storage_root: str) -> None:
        self._base = storage_base(storage_root)

    def run(self) -> int:
        """Migrate all legacy session directories under ``users/*/sessions/*``.

        Returns the number of relocated top-level entries.
        """
        users_dir = self._base / "users"
        if not users_dir.is_dir():
            return 0
        moved = 0
        for user_dir in sorted(users_dir.iterdir()):
            if user_dir.is_symlink() or not user_dir.is_dir():
                continue
            sessions_dir = user_dir / "sessions"
            if sessions_dir.is_symlink() or not sessions_dir.is_dir():
                continue
            for session_dir in sorted(sessions_dir.iterdir()):
                if session_dir.is_symlink() or not session_dir.is_dir():
                    continue
                try:
                    moved += self._migrate_session_dir(session_dir)
                except OSError:
                    logger.warning(
                        "session workspace migration failed for %s",
                        session_dir,
                        exc_info=True,
                    )
        return moved

    def _migrate_session_dir(self, session_dir: Path) -> int:
        entries = sorted(session_dir.iterdir(), key=lambda p: p.name)
        target_root = session_dir / "workspace"

        # 1. Defuse pre-migration attacker symlink at ``sessions/<sid>/workspace``.
        if target_root.is_symlink():
            logger.warning("removing unsafe workspace symlink during migration: %s", target_root)
            target_root.unlink()

        # 2. If a legacy regular file was literally named ``workspace``, relocate it safely inside.
        stashed_workspace_file: Path | None = None
        if target_root.exists() and not target_root.is_dir():
            stashed = session_dir / f".atlas_mig_ws_{uuid4().hex[:8]}"
            target_root.rename(stashed)
            stashed_workspace_file = stashed

        # 3. Drop stale owner marker so runner re-verifies ``workspace/`` ownership.
        stale_marker = session_dir / ".atlas_sandbox_owner"
        if stale_marker.is_file() or stale_marker.is_symlink():
            with contextlib.suppress(OSError):
                stale_marker.unlink()

        candidates = [
            entry
            for entry in entries
            if entry.name not in _SESSION_CONTROL_ENTRIES
            and (stashed_workspace_file is None or entry != target_root)
        ]
        if not candidates and stashed_workspace_file is None:
            return 0

        mkdir_sandbox(target_root)
        chown_sandbox(target_root)
        moved = 0

        if stashed_workspace_file is not None:
            dest = target_root / "workspace"
            if not dest.exists() and not dest.is_symlink():
                shutil.move(str(stashed_workspace_file), str(dest))
                moved += 1
            else:
                logger.warning(
                    "session workspace migration kept stashed file due to collision: %s",
                    stashed_workspace_file,
                )

        for entry in candidates:
            if not entry.exists() and not entry.is_symlink():
                continue
            dest = target_root / entry.name
            if dest.exists() or dest.is_symlink():
                logger.warning(
                    "session workspace migration skipped collision: %s -> %s",
                    entry,
                    dest,
                )
                continue
            try:
                shutil.move(str(entry), str(dest))
                moved += 1
            except OSError:
                logger.warning(
                    "session workspace migration failed to move %s -> %s",
                    entry,
                    dest,
                    exc_info=True,
                )
        return moved
