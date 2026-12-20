"""Per-user storage quota.

上限 = 用户例外（自定义字节数 / 明确不限）> 平台默认容量（``storage.default_quota_bytes``）。
用量按工作区一行记账（会话目录、成员盘、个人盘），用户总量 = 各行之和 + 本人拥有的共享文件
（由组合根注入的实时汇总）。

请求路径只读表、从不扫盘；扫描由 leader 的队列逐个工作区执行，只读磁盘、不跟随符号链接。
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from core.config.models import MAX_QUOTA_BYTES, StorageConfig
from core.providers.storage import DatabaseAdapter
from core.tools.paths import WorkspaceScope

logger = logging.getLogger(__name__)

GIB = 1024**3
QuotaMode = Literal["inherit", "custom", "unlimited"]
QuotaSource = Literal["default", "custom", "unlimited"]
UsageKind = Literal["session", "member", "user"]

DIRTY_WRITE = 1
"""写入 / 本轮沙箱触发的重扫，优先于校准。"""
DIRTY_CALIBRATION = 2


class StorageQuotaExceededError(Exception):
    def __init__(self, *, used_bytes: int, quota_bytes: int, incoming_bytes: int) -> None:
        super().__init__(
            f"Storage quota exceeded: {format_bytes(used_bytes)} of {format_bytes(quota_bytes)} "
            f"used, this write needs {format_bytes(incoming_bytes)} more. Nothing was written; "
            "free up space (delete files) or ask an administrator for a larger quota."
        )
        self.used_bytes = used_bytes
        self.quota_bytes = quota_bytes
        self.incoming_bytes = incoming_bytes

    def to_detail(self) -> dict[str, Any]:
        return {
            "code": "quota_exceeded",
            "used_bytes": self.used_bytes,
            "quota_bytes": self.quota_bytes,
            "incoming_bytes": self.incoming_bytes,
        }


@dataclass(frozen=True)
class UsageKey:
    """``workspace_storage_usage`` 的一行；``user_id`` 是被统计的工作区所有者。"""

    kind: UsageKind
    scope_id: str
    user_id: str


@dataclass(frozen=True)
class QuotaAssignment:
    mode: QuotaMode
    quota_bytes: int | None = None


@dataclass(frozen=True)
class UsageTotals:
    used_bytes: int = 0
    file_count: int = 0
    oldest_scan: datetime | None = None
    pending: bool = False


@dataclass(frozen=True)
class QuotaStatus:
    used_bytes: int
    quota_bytes: int | None
    quota_source: QuotaSource
    file_count: int
    scanned_at: datetime | None
    pending: bool
    quota_mode: QuotaMode = "inherit"
    custom_quota_bytes: int | None = None

    def to_payload(self) -> dict[str, Any]:
        return {
            "used_bytes": self.used_bytes,
            "quota_bytes": self.quota_bytes,
            "quota_source": self.quota_source,
            "file_count": self.file_count,
            "scanned_at": self.scanned_at.isoformat() if self.scanned_at else None,
            "pending": self.pending,
            "quota_mode": self.quota_mode,
            "custom_quota_bytes": self.custom_quota_bytes,
        }


class WorkspaceWriteMarker:
    """本轮是否调用过沙箱；工具只置位，轮末由 BFF 据此决定是否排队重扫。

    ``personal`` 表示本轮可能写过云盘 ``/data``。那棵目录记在 user 行，
    不在当前会话或成员盘那一行。
    """

    __slots__ = ("personal", "written")

    def __init__(self) -> None:
        self.written = False
        self.personal = False


def note_workspace_write(ports: Mapping[str, Any] | None, *, personal: bool = False) -> None:
    marker = ports.get("workspace_writes") if ports else None
    if isinstance(marker, WorkspaceWriteMarker):
        marker.written = True
        if personal:
            marker.personal = True


def format_bytes(value: int) -> str:
    size = float(max(0, value))
    for unit in ("B", "KiB", "MiB"):
        if size < 1024:
            return f"{size:.0f} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GiB"


def resolve_quota(
    assignment: QuotaAssignment | None, storage: StorageConfig
) -> tuple[int | None, QuotaSource]:
    """Resolve ``(effective_quota_bytes, quota_source)`` from assignment and platform default."""
    if assignment is not None:
        if assignment.mode == "unlimited":
            return None, "unlimited"
        if assignment.mode == "custom" and assignment.quota_bytes is not None:
            return max(0, int(assignment.quota_bytes)), "custom"
    default_bytes = storage.default_quota_bytes
    if default_bytes is None:
        return None, "default"
    return max(0, int(default_bytes)), "default"


def usage_key(scope: WorkspaceScope) -> UsageKey | None:
    """工作区 → 记账行；``project`` 是平台内部的项目根，不计入任何人。"""
    parts = scope.id.split("/")
    if any(not _valid_component(part) for part in parts):
        return None
    if scope.kind == "session" and len(parts) == 2:
        return UsageKey("session", scope.id, parts[0])
    if scope.kind == "member" and len(parts) == 2:
        return UsageKey("member", scope.id, parts[1])
    if scope.kind == "user" and len(parts) == 1:
        return UsageKey("user", scope.id, scope.id)
    return None


def usage_root(storage_root: str | Path, key: UsageKey) -> tuple[Path, frozenset[str]]:
    """``(扫描根, 根下跳过的子目录名)``。个人盘不含 ``sessions/``，那里每个会话各有一行。"""
    base = Path(storage_root).expanduser().resolve()
    if key.kind == "session":
        user_id, session_id = key.scope_id.split("/", 1)
        return base / "users" / user_id / "sessions" / session_id, frozenset()
    if key.kind == "member":
        project_id, user_id = key.scope_id.split("/")
        return base / "projects" / project_id / "members" / user_id, frozenset()
    return base / "users" / key.scope_id, frozenset({"sessions"})


def scan_tree(root: Path, skip: frozenset[str] = frozenset()) -> tuple[int, int] | None:
    """``(bytes, files)``：普通文件 ``st_size`` 之和；根不存在返回 ``None``。

    符号链接与扫描中消失的条目跳过；``skip`` 只作用于根下第一层。
    """
    if not root.is_dir():
        return None
    total = files = 0
    stack: list[tuple[Path, bool]] = [(root, True)]
    while stack:
        current, at_root = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if not (at_root and entry.name in skip):
                        stack.append((Path(entry.path), False))
                elif entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
                    files += 1
            except OSError:
                continue
    return total, files


def discover_usage_keys(storage_root: str | Path, user_id: str | None = None) -> list[UsageKey]:
    """列出磁盘上已有的工作区（每日校准、管理员重扫补行用）。

    代价是每个用户、每个项目各一次目录列表；限定 ``user_id`` 时成员盘只做存在性检查。
    """
    if user_id is not None and not _valid_component(user_id):
        raise ValueError(f"invalid user id: {user_id!r}")
    base = Path(storage_root).expanduser().resolve()
    keys: list[UsageKey] = []
    user_ids = [user_id] if user_id else _child_dirs(base / "users")
    for uid in user_ids:
        if not (base / "users" / uid).is_dir():
            continue
        keys.append(UsageKey("user", uid, uid))
        keys.extend(
            UsageKey("session", f"{uid}/{sid}", uid)
            for sid in _child_dirs(base / "users" / uid / "sessions")
        )
    for project_id in _child_dirs(base / "projects"):
        members = base / "projects" / project_id / "members"
        if user_id:
            member_ids = [user_id] if (members / user_id).is_dir() else []
        else:
            member_ids = _child_dirs(members)
        keys.extend(UsageKey("member", f"{project_id}/{uid}", uid) for uid in member_ids)
    return keys


class StorageQuotaRepository:
    quotas = "user_storage_quotas"
    usage = "workspace_storage_usage"

    def __init__(self, db: DatabaseAdapter) -> None:
        self._db = db

    async def get_assignment(self, user_id: str) -> QuotaAssignment | None:
        row = await self._db.fetch_one(
            f"SELECT quota_bytes FROM {self.quotas} WHERE user_id = ?", {"user_id": user_id}
        )
        return _assignment(row) if row else None

    async def list_assignments(self) -> dict[str, QuotaAssignment]:
        rows = await self._db.fetch_all(f"SELECT user_id, quota_bytes FROM {self.quotas}", {})
        return {str(dict(row)["user_id"]): _assignment(row) for row in rows}

    async def set_assignment(self, user_id: str, assignment: QuotaAssignment) -> None:
        if assignment.mode == "inherit":
            await self._db.execute(
                f"DELETE FROM {self.quotas} WHERE user_id = ?", {"user_id": user_id}
            )
            return
        value = None if assignment.mode == "unlimited" else int(assignment.quota_bytes or 0)
        await self._db.execute(
            f"INSERT INTO {self.quotas} (user_id, quota_bytes, updated_at) "
            "VALUES (?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
            "quota_bytes = excluded.quota_bytes, updated_at = excluded.updated_at",
            {
                "user_id": user_id,
                "quota_bytes": value,
                "updated_at": _now(),
            },
        )

    async def totals(self, user_id: str) -> UsageTotals:
        rows = await self._db.fetch_all(
            f"{_TOTALS_SELECT} FROM {self.usage} WHERE user_id = ? GROUP BY user_id",
            {"user_id": user_id},
        )
        return _totals(rows[0]) if rows else UsageTotals()

    async def all_totals(self) -> dict[str, UsageTotals]:
        rows = await self._db.fetch_all(f"{_TOTALS_SELECT} FROM {self.usage} GROUP BY user_id", {})
        return {str(dict(row)["user_id"]): _totals(row) for row in rows}

    async def ensure(self, key: UsageKey, *, dirty: int = DIRTY_WRITE) -> None:
        """首次触达即建行并排队：已有内容尚未计入，必须先扫一次。"""
        await self._db.execute(
            f"INSERT INTO {self.usage} (kind, scope_id, user_id, dirty, updated_at) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(kind, scope_id) DO NOTHING",
            {
                "kind": key.kind,
                "scope_id": key.scope_id,
                "user_id": key.user_id,
                "dirty": dirty,
                "updated_at": _now(),
            },
        )

    async def add_used(self, key: UsageKey, delta: int) -> None:
        """扫描进行中到来的记账会让行重新变脏，扫完再扫一次，不会被这次结果抹掉。"""
        await self.ensure(key)
        await self._db.execute(
            f"UPDATE {self.usage} SET "
            "used_bytes = CASE WHEN used_bytes + ? < 0 THEN 0 ELSE used_bytes + ? END, "
            f"dirty = CASE WHEN scanning = 1 THEN {DIRTY_WRITE} ELSE dirty END, updated_at = ? "
            "WHERE kind = ? AND scope_id = ?",
            {
                "delta_check": int(delta),
                "delta": int(delta),
                "updated_at": _now(),
                "kind": key.kind,
                "scope_id": key.scope_id,
            },
        )

    async def mark_dirty(self, key: UsageKey) -> None:
        await self.ensure(key)
        await self._db.execute(
            f"UPDATE {self.usage} SET dirty = {DIRTY_WRITE}, updated_at = ? "
            "WHERE kind = ? AND scope_id = ?",
            {"updated_at": _now(), "kind": key.kind, "scope_id": key.scope_id},
        )

    async def mark_user_dirty(self, user_id: str) -> None:
        await self._db.execute(
            f"UPDATE {self.usage} SET dirty = {DIRTY_WRITE}, updated_at = ? WHERE user_id = ?",
            {"updated_at": _now(), "user_id": user_id},
        )

    async def mark_all_for_calibration(self) -> None:
        await self._db.execute(
            f"UPDATE {self.usage} SET dirty = {DIRTY_CALIBRATION} WHERE dirty = 0", {}
        )

    async def next_dirty(self, limit: int) -> list[UsageKey]:
        rows = await self._db.fetch_all(
            f"SELECT kind, scope_id, user_id FROM {self.usage} WHERE dirty > 0 "
            f"ORDER BY dirty, updated_at LIMIT {int(limit)}",
            {},
        )
        return [_key(row) for row in rows]

    async def begin_scan(self, key: UsageKey) -> None:
        await self._db.execute(
            f"UPDATE {self.usage} SET dirty = 0, scanning = 1 WHERE kind = ? AND scope_id = ?",
            {"kind": key.kind, "scope_id": key.scope_id},
        )

    async def save_scan(self, key: UsageKey, *, used_bytes: int, file_count: int) -> None:
        now = _now()
        await self._db.execute(
            f"UPDATE {self.usage} SET used_bytes = ?, file_count = ?, scanned_at = ?, "
            "scanning = 0, updated_at = ? WHERE kind = ? AND scope_id = ?",
            {
                "used_bytes": int(used_bytes),
                "file_count": int(file_count),
                "scanned_at": now,
                "updated_at": now,
                "kind": key.kind,
                "scope_id": key.scope_id,
            },
        )

    async def delete(self, key: UsageKey) -> None:
        await self._db.execute(
            f"DELETE FROM {self.usage} WHERE kind = ? AND scope_id = ?",
            {"kind": key.kind, "scope_id": key.scope_id},
        )

    async def delete_project(self, project_id: str) -> None:
        await self._db.execute(
            f"DELETE FROM {self.usage} WHERE kind = 'member' AND scope_id LIKE ?",
            {"prefix": f"{project_id}/%"},
        )


class StorageQuotaService:
    """检查、记账与扫描队列；每次查询刷新 ``storage_config``，默认容量改动跨实例热生效。"""

    def __init__(
        self,
        *,
        storage_root: str,
        repo: StorageQuotaRepository,
        storage_config: Callable[[], StorageConfig],
        shared_bytes: Callable[[str], Awaitable[int]] | None = None,
        snapshot_bytes: Callable[[str], Awaitable[int]] | None = None,
        refresh_config: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self._storage_root = storage_root
        self._repo = repo
        self._storage_config = storage_config
        self._shared_bytes = shared_bytes
        self._snapshot_bytes = snapshot_bytes
        self._refresh_config = refresh_config
        self._inflight: dict[UsageKey, asyncio.Task[None]] = {}

    async def _maybe_refresh(self) -> None:
        if self._refresh_config is not None:
            await self._refresh_config()

    # ── 查询（只读表）────────────────────────────────────────────────────

    async def status(self, user_id: str) -> QuotaStatus:
        await self._maybe_refresh()
        totals = await self._repo.totals(user_id)
        return await self._status(await self._repo.get_assignment(user_id), totals, user_id)

    async def statuses(self, user_ids: list[str]) -> dict[str, QuotaStatus]:
        """管理列表用：两次汇总查询 + 每人一次共享文件汇总。"""
        await self._maybe_refresh()
        assignments = await self._repo.list_assignments()
        totals = await self._repo.all_totals()
        return {
            uid: await self._status(assignments.get(uid), totals.get(uid) or UsageTotals(), uid)
            for uid in user_ids
        }

    # ── 拦截与记账 ───────────────────────────────────────────────────────

    async def check(self, user_id: str, incoming_bytes: int) -> None:
        """超额抛 ``StorageQuotaExceededError``；``incoming ≤ 0`` 永远放行。"""
        if incoming_bytes <= 0:
            return
        status = await self.status(user_id)
        quota = status.quota_bytes
        if quota is not None and status.used_bytes + incoming_bytes > quota:
            raise StorageQuotaExceededError(
                used_bytes=status.used_bytes, quota_bytes=quota, incoming_bytes=incoming_bytes
            )

    async def reserve(self, scope: WorkspaceScope, incoming_bytes: int) -> None:
        """按工作区所有者检查，通过后把 ``incoming_bytes`` 计入该工作区行。"""
        key = usage_key(scope)
        if key is None:
            return
        await self.check(key.user_id, incoming_bytes)
        if incoming_bytes > 0:
            await self._repo.add_used(key, incoming_bytes)

    async def record(self, scope: WorkspaceScope, delta_bytes: int) -> None:
        """已知增量的事后记账（不检查）；失败只记日志，不影响已完成的写入。"""
        key = usage_key(scope)
        if key is None or not delta_bytes:
            return
        try:
            await self._repo.add_used(key, delta_bytes)
        except Exception:
            logger.warning("storage usage record failed", extra={"scope": scope.id})

    async def record_pointer(
        self, workspace_kind: str, workspace_id: str, delta_bytes: int
    ) -> None:
        """按作业指针里的工作区字段记账（HPC 结果拉回）。"""
        if scope := _pointer_scope(workspace_kind, workspace_id):
            await self.record(scope, delta_bytes)

    async def mark_pointer_dirty(self, workspace_kind: str, workspace_id: str) -> None:
        """按作业指针里的工作区字段排队重扫（沙箱后台作业结束）。"""
        if scope := _pointer_scope(workspace_kind, workspace_id):
            await self.mark_dirty(scope)

    async def mark_dirty(self, scope: WorkspaceScope) -> None:
        """排队重扫该工作区；失败只记日志。"""
        key = usage_key(scope)
        if key is None:
            return
        try:
            await self._repo.mark_dirty(key)
        except Exception:
            logger.warning("storage usage mark_dirty failed", extra={"scope": scope.id})

    async def forget(self, scope: WorkspaceScope) -> None:
        """工作区目录已删除（会话删除、成员离开）。"""
        key = usage_key(scope)
        if key is None:
            return
        try:
            await self._repo.delete(key)
        except Exception:
            logger.warning("storage usage forget failed", extra={"scope": scope.id})

    async def forget_project(self, project_id: str) -> None:
        try:
            await self._repo.delete_project(project_id)
        except Exception:
            logger.warning("storage usage forget failed", extra={"project_id": project_id})

    # ── 扫描队列 ─────────────────────────────────────────────────────────

    async def request_rescan(self, user_id: str) -> QuotaStatus:
        """管理员手动重扫：补建该用户缺失的行并全部排队，立即返回。"""
        for key in await asyncio.to_thread(discover_usage_keys, self._storage_root, user_id):
            await self._repo.ensure(key)
        await self._repo.mark_user_dirty(user_id)
        return await self.status(user_id)

    async def calibrate(self) -> int:
        """每日校准：补建磁盘上已有但没有行的工作区，再把所有空闲行排进低优先级队列。"""
        keys = await asyncio.to_thread(discover_usage_keys, self._storage_root)
        for key in keys:
            await self._repo.ensure(key, dirty=DIRTY_CALIBRATION)
        await self._repo.mark_all_for_calibration()
        return len(keys)

    async def pump(self) -> int:
        """补满并发槽位，返回新启动的扫描数；同一工作区不会同时扫两次。"""
        concurrency = max(1, int(self._storage_config().quota_scan_concurrency))
        free = concurrency - len(self._inflight)
        if free <= 0:
            return 0
        started = 0
        for key in await self._repo.next_dirty(free + len(self._inflight)):
            if started >= free:
                break
            if key in self._inflight:
                continue
            task = asyncio.create_task(self._scan_logged(key))
            self._inflight[key] = task
            task.add_done_callback(lambda _t, k=key: self._inflight.pop(k, None))
            started += 1
        return started

    async def wait_for_slot(self, timeout: float) -> None:
        """有扫描在跑就等到其中一个结束；空闲时睡满 ``timeout``（空闲轮询间隔）。"""
        pending = [task for task in self._inflight.values() if not task.done()]
        if not pending:
            await asyncio.sleep(timeout)
            return
        await asyncio.wait(pending, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)

    async def drain(self) -> None:
        """跑完队列（测试与关停前用）。"""
        while await self.pump() or self._inflight:
            await asyncio.gather(*list(self._inflight.values()), return_exceptions=True)

    async def close(self) -> None:
        tasks = list(self._inflight.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def scan(self, key: UsageKey) -> None:
        await self._repo.begin_scan(key)
        root, skip = usage_root(self._storage_root, key)
        result = await asyncio.to_thread(scan_tree, root, skip)
        if result is None:
            await self._repo.delete(key)
            return
        await self._repo.save_scan(key, used_bytes=result[0], file_count=result[1])

    async def set_assignment(
        self, user_id: str, *, mode: QuotaMode, quota_bytes: int | None = None
    ) -> QuotaStatus:
        if mode not in {"inherit", "custom", "unlimited"}:
            raise ValueError(f"invalid quota mode: {mode!r}")
        if mode == "custom":
            if isinstance(quota_bytes, bool) or not isinstance(quota_bytes, int):
                raise ValueError("custom quota_bytes must be a non-negative integer")
            if quota_bytes < 0 or quota_bytes > MAX_QUOTA_BYTES:
                raise ValueError(f"quota_bytes must be in [0, {MAX_QUOTA_BYTES}]")
        elif quota_bytes is not None:
            raise ValueError(f"quota_bytes must be null when mode is {mode!r}")
        await self._repo.set_assignment(
            user_id,
            QuotaAssignment(mode=mode, quota_bytes=quota_bytes if mode == "custom" else None),
        )
        return await self.status(user_id)

    async def _status(
        self, assignment: QuotaAssignment | None, totals: UsageTotals, user_id: str
    ) -> QuotaStatus:
        shared = int(await self._shared_bytes(user_id)) if self._shared_bytes else 0
        snapshots = int(await self._snapshot_bytes(user_id)) if self._snapshot_bytes else 0
        quota, source = resolve_quota(assignment, self._storage_config())
        mode: QuotaMode = assignment.mode if assignment is not None else "inherit"
        custom_bytes = (
            assignment.quota_bytes if (assignment and assignment.mode == "custom") else None
        )
        return QuotaStatus(
            used_bytes=totals.used_bytes + shared + snapshots,
            quota_bytes=quota,
            quota_source=source,
            file_count=totals.file_count,
            scanned_at=totals.oldest_scan,
            pending=totals.pending,
            quota_mode=mode,
            custom_quota_bytes=custom_bytes,
        )

    async def _scan_logged(self, key: UsageKey) -> None:
        try:
            await self.scan(key)
        except Exception:
            logger.exception("storage usage scan failed", extra={"scope": key.scope_id})


_TOTALS_SELECT = (
    "SELECT user_id, COALESCE(SUM(used_bytes), 0) AS used_bytes, "
    "COALESCE(SUM(file_count), 0) AS file_count, MIN(scanned_at) AS oldest_scan, "
    "SUM(CASE WHEN dirty > 0 OR scanned_at IS NULL THEN 1 ELSE 0 END) AS pending"
)


def _pointer_scope(workspace_kind: str, workspace_id: str) -> WorkspaceScope | None:
    try:
        return WorkspaceScope(kind=workspace_kind, id=workspace_id)  # type: ignore[arg-type]
    except ValueError:
        return None


def _valid_component(value: str) -> bool:
    return bool(value) and "/" not in value and "\\" not in value and value not in {".", ".."}


def _child_dirs(path: Path) -> list[str]:
    try:
        with os.scandir(path) as entries:
            return [
                entry.name
                for entry in entries
                if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False)
            ]
    except (FileNotFoundError, NotADirectoryError):
        return []


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _assignment(raw: Any) -> QuotaAssignment:
    row = dict(raw)
    quota = row.get("quota_bytes")
    if quota is None:
        return QuotaAssignment(mode="unlimited", quota_bytes=None)
    return QuotaAssignment(mode="custom", quota_bytes=max(0, int(quota)))


def _totals(raw: Any) -> UsageTotals:
    row = dict(raw)
    oldest = row.get("oldest_scan")
    return UsageTotals(
        used_bytes=int(row.get("used_bytes") or 0),
        file_count=int(row.get("file_count") or 0),
        oldest_scan=datetime.fromisoformat(oldest) if oldest else None,
        pending=bool(row.get("pending")),
    )


def _key(raw: Any) -> UsageKey:
    row = dict(raw)
    return UsageKey(str(row["kind"]), str(row["scope_id"]), str(row["user_id"]))  # type: ignore[arg-type]
