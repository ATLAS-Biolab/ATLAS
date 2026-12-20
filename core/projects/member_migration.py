"""Startup migration of pre-collaboration project storage to member disks.

从团队协作之前的旧服务升级时，服务启动自动执行；幂等、不留标记：每一步都只处理仍是
旧布局的数据，处理完即不再命中。

1. 旧项目根 ``projects/<pid>/`` 下的文件移入项目所有者的个人盘
   ``projects/<pid>/members/<owner>/workspace/``（旧项目只有所有者一个成员）；
2. ``team_runs`` 与 HPC 作业索引里记录的宿主路径、``project`` 工作区 scope 随之改写；
3. 删除已下线的工作区全文索引目录 ``<root>/.atlas``。

旧用户级记忆 JSONL 不处理：记忆已改为账号级 ``memory/users/<uid>.md``，旧文件不再读取。

同名冲突的旧条目原地保留并记日志，不覆盖成员盘里已有的文件。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from pathlib import Path

from core.providers.storage import DatabaseAdapter
from core.tools.paths import member_scope, storage_base

logger = logging.getLogger(__name__)

_RESERVED_ENTRIES = frozenset({"members", "shared"})
_TEAM_RUN_TEXT_COLUMNS = (
    "worktree_root",
    "agent_states",
    "tasks",
    "artifacts",
    "coordinator_state",
    "metadata",
)


def rewrite_project_paths(text: str, *, base: Path, project_id: str, owner_id: str) -> str:
    """把旧项目根下的宿主路径改写为所有者成员盘路径（幂等）。"""
    old = f"{base}/projects/{project_id}/"
    return re.sub(
        re.escape(old) + r"(?!members/|shared/)",
        lambda _m: f"{old}members/{owner_id}/workspace/",
        text,
    )


class MemberWorkspaceMigration:
    def __init__(self, db: DatabaseAdapter, storage_root: str) -> None:
        self._db = db
        self._base = storage_base(storage_root)

    async def run(self) -> None:
        rows = await self._db.fetch_all("SELECT id, owner_id FROM projects")
        owners = {str(row["id"]): str(row["owner_id"]) for row in rows}
        for project_id, owner_id in sorted(owners.items()):
            self._migrate_project_dir(project_id, owner_id)
        await self._migrate_team_runs(owners)
        self._migrate_hpc_indexes(owners)
        shutil.rmtree(self._base / ".atlas", ignore_errors=True)

    def _migrate_project_dir(self, project_id: str, owner_id: str) -> None:
        root = self._base / "projects" / project_id
        if not root.is_dir():
            return
        legacy = sorted(p.name for p in root.iterdir() if p.name not in _RESERVED_ENTRIES)
        if not legacy:
            return
        target = root / "members" / owner_id / "workspace"
        target.mkdir(parents=True, exist_ok=True)
        for name in legacy:
            if (target / name).exists():
                logger.warning("member migration: %s/%s already in owner disk", project_id, name)
                continue
            os.rename(root / name, target / name)

    async def _migrate_team_runs(self, owners: dict[str, str]) -> None:
        rows = await self._db.fetch_all(
            "SELECT id, project_id, created_by, worktree_root, agent_states, tasks, artifacts, "
            "coordinator_state, metadata FROM team_runs WHERE project_id IS NOT NULL"
        )
        for row in rows:
            project_id = str(row["project_id"])
            owner_id = owners.get(project_id)
            if owner_id is None:
                continue
            updates = {
                column: rewrite_project_paths(
                    str(row[column] or ""),
                    base=self._base,
                    project_id=project_id,
                    owner_id=owner_id,
                )
                for column in _TEAM_RUN_TEXT_COLUMNS
            }
            metadata = json.loads(updates["metadata"] or "{}")
            scope = metadata.get("workspace_scope")
            if not isinstance(scope, dict) or scope.get("kind") == "project":
                # 旧 run 的 scope 是项目根或未记录：改为发起人成员盘。
                scope_id = member_scope(project_id, str(row["created_by"])).id
                metadata["workspace_scope"] = {"kind": "member", "id": scope_id}
                updates["metadata"] = json.dumps(metadata, ensure_ascii=False)
            if all(updates[c] == str(row[c] or "") for c in _TEAM_RUN_TEXT_COLUMNS):
                continue
            sets = ", ".join(f"{column} = ?" for column in _TEAM_RUN_TEXT_COLUMNS)
            await self._db.execute(
                f"UPDATE team_runs SET {sets} WHERE id = ?", {**updates, "id": row["id"]}
            )

    def _migrate_hpc_indexes(self, owners: dict[str, str]) -> None:
        for path in sorted((self._base / "users").glob("*/sessions/*/.hpc/jobs.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            jobs = data.get("jobs") if isinstance(data, dict) else None
            if not isinstance(jobs, list):
                continue
            changed = False
            for job in jobs:
                if not isinstance(job, dict):
                    continue
                project_id = str(job.get("workspace_id"))
                owner_id = owners.get(project_id)
                if job.get("workspace_kind") != "project" or owner_id is None:
                    continue
                job["workspace_kind"] = "member"
                job["workspace_id"] = member_scope(project_id, owner_id).id
                for key, value in list(job.items()):
                    if isinstance(value, str):
                        job[key] = rewrite_project_paths(
                            value, base=self._base, project_id=project_id, owner_id=owner_id
                        )
                changed = True
            if changed:
                path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
