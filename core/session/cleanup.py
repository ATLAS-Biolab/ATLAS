"""会话工作目录清理（删除会话时级联）。

会话工作目录 ``<storage_root>/users/<user_id>/sessions/<session_id>`` 容纳
``.todos``/``.artifacts``/``.hpc``/``.memory`` 以及团队运行的
``.atlas/team_runs/<run>/worktrees/*``。删除会话时整目录回收，连同存储根下
``.retrieval/`` 里该会话作用域的检索索引；并对所在 git 仓 best-effort
``worktree prune``，清理 team run 创建的 git worktree 行政残留（不触碰 team
域业务逻辑）。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from core.retrieval.unified import purge_scope_indexes
from core.tools.paths import session_scope


def session_workspace_path(storage_root: str, user_id: str, session_id: str) -> Path:
    """会话工作目录绝对路径（不创建）；严格校验不逃逸 ``users/<user_id>/sessions``。"""
    if (
        not user_id
        or user_id in {".", ".."}
        or "/" in user_id
        or "\\" in user_id
        or ".." in user_id
        or "\x00" in user_id
    ):
        raise ValueError(f"invalid user_id for session workspace: {user_id!r}")
    if (
        not session_id
        or session_id in {".", ".."}
        or "/" in session_id
        or "\\" in session_id
        or ".." in session_id
        or "\x00" in session_id
    ):
        raise ValueError(f"invalid session_id for session workspace: {session_id!r}")
    base = Path(storage_root).expanduser().resolve()
    users_dir = base / "users"
    user_dir = users_dir / user_id
    sessions_dir = user_dir / "sessions"
    candidate = sessions_dir / session_id
    for node in (users_dir, user_dir, sessions_dir, candidate):
        if node.is_symlink():
            raise ValueError("session workspace path contains symbolic link")
    sessions_root = sessions_dir.resolve()
    if not sessions_root.is_relative_to(base):
        raise ValueError("session workspace root escapes storage root")
    target = candidate.resolve()
    if target == sessions_root or not target.is_relative_to(sessions_root):
        raise ValueError("session workspace path escapes sessions directory")
    return target


def delete_session_workspace(storage_root: str, user_id: str, session_id: str) -> bool:
    """递归删除会话工作目录；返回是否删除了内容。"""
    target = session_workspace_path(storage_root, user_id, session_id)
    purge_scope_indexes(storage_root, session_scope(user_id, session_id))
    if not target.exists():
        return False
    shutil.rmtree(target, ignore_errors=True)
    return not target.exists()


def prune_git_worktrees(storage_root: str) -> None:
    """Best-effort 清理 team run 留下的 git worktree 行政残留。

    team run 的 worktree 可能注册在 storage_root 所属 git 仓的 ``.git/worktrees``
    下；目录被 rmtree 后这些行政条目变 stale。``git -C <root> worktree prune``
    只清 stale 行政、不动任何活跃 worktree，安全无副作用。失败静默（非 git 仓
    或无 git 可执行时 no-op）。
    """
    root = Path(storage_root).expanduser().resolve()
    try:
        subprocess.run(
            ["git", "-C", str(root), "worktree", "prune"],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return
