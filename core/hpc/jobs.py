"""Session-level job pointer index (HPC + sandbox).

A lightweight pointer index (not a scheduler state store) so the right-rail job
panel can show jobs an agent has submitted. Pointers live next to todos under
the chat-session workspace (``users/<uid>/sessions/<sid>/.hpc/jobs.json``),
even when the sandbox disk itself is a project ``/workspace``. The REST list
reads the current session only. On read it lazily polls non-terminal *HPC*
jobs through the ``HpcClient``. Sandbox jobs are updated by completion
callbacks, not HPC poll. Real scheduling/admission/billing state stays in each
backend (the kernel holds no ``hpc_jobs`` table).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.monitoring.metrics import observe_hpc_job
from core.providers.hpc import HpcClient, JobHandle, JobState
from core.tools.paths import WorkspaceScope, conversation_scope, metadata_root

logger = logging.getLogger(__name__)
_POLL_CONCURRENCY = 8

_INDEX_DIRNAME = ".hpc"
_INDEX_FILENAME = "jobs.json"

_TERMINAL = {state.value for state in JobState if state.is_terminal()}
_SANDBOX_KIND = "sandbox"
_REMOTE_SSH_KIND = "remote_ssh"
_INTERNAL_SESSION_PREFIXES = ("web_sub_", "web_review_", "web_coord_")
_WAKE_POLICIES = frozenset({"each", "barrier"})


def _normalize_wake_policy(raw: Any) -> str:
    value = str(raw or "each").strip().lower()
    return value if value in _WAKE_POLICIES else "each"


def client_owns_service(client: HpcClient, service: str) -> bool:
    """True if *client* can poll/cancel jobs recorded under *service*.

    Delegates to ``client.owns_service(service)`` so backend-specific alias rules
    (such as URL-based service identifiers) stay strictly inside the backend plugin.
    """
    owns = getattr(client, "owns_service", None)
    if callable(owns):
        return bool(owns(service))
    token = (service or "").strip().rstrip("/")
    name = str(getattr(client, "name", "") or "").strip().rstrip("/")
    return not token or token == name


@dataclass
class HpcJobRecord:
    job_id: str
    service: str
    job_name: str
    state: str
    submitted_at: str
    updated_at: str
    message: str = ""
    kind: str = "hpc"
    session_id: str = ""
    log_path: str = ""
    user_id: str = ""
    # Strict 3-state delivery lifecycle:
    # OPEN (collected=False, reported=False)
    # -> COLLECTED (collected=True, reported=False; durable pending-delivery queue on disk)
    # -> REPORTED (collected=True, reported=True; set ONLY after DB persist/retire/cancel)
    collected: bool = False
    reported: bool = False
    # Causal re-spawn chain depth (0 = submitted during a user turn; d+1 = submitted in wake d).
    wake_depth: int = 0
    # Optional batch grouping + wake policy ("each" | "barrier").
    batch_id: str = ""
    wake_policy: str = "each"
    app: str = ""
    output_dir: str = ""
    input: dict[str, Any] = field(default_factory=dict)
    stage_dir: str = ""
    workspace_kind: str = ""
    workspace_id: str = ""
    origin_message_id: str = ""
    origin_generation: int = 0
    queue: dict[str, Any] | None = None
    started_at: str = ""
    finished_at: str = ""
    exit_code: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> HpcJobRecord:
        raw_exit = data.get("exit_code")
        exit_code = (
            int(raw_exit)
            if isinstance(raw_exit, (int, float)) and not isinstance(raw_exit, bool)
            else None
        )
        raw_queue = data.get("queue")
        queue = dict(raw_queue) if isinstance(raw_queue, dict) and raw_queue else None
        return cls(
            job_id=str(data.get("job_id", "")),
            service=str(data.get("service", "")),
            job_name=str(data.get("job_name", "")),
            state=str(data.get("state", JobState.UNKNOWN.value)),
            submitted_at=str(data.get("submitted_at", "")),
            updated_at=str(data.get("updated_at", "")),
            message=str(data.get("message", "")),
            kind=str(data.get("kind") or "hpc"),
            session_id=str(data.get("session_id") or ""),
            log_path=str(data.get("log_path") or ""),
            user_id=str(data.get("user_id") or ""),
            collected=bool(data.get("collected", data.get("reported", False))),
            reported=bool(data.get("reported", False)),
            wake_depth=max(0, int(data.get("wake_depth") or 0)),
            batch_id=str(data.get("batch_id") or ""),
            wake_policy=_normalize_wake_policy(data.get("wake_policy")),
            app=str(data.get("app") or ""),
            output_dir=str(data.get("output_dir") or ""),
            input=dict(data["input"]) if isinstance(data.get("input"), dict) else {},
            stage_dir=str(data.get("stage_dir") or ""),
            workspace_kind=str(data.get("workspace_kind") or ""),
            workspace_id=str(data.get("workspace_id") or ""),
            origin_message_id=str(data.get("origin_message_id") or ""),
            origin_generation=int(data.get("origin_generation") or 0),
            queue=queue,
            started_at=str(data.get("started_at") or ""),
            finished_at=str(data.get("finished_at") or ""),
            exit_code=exit_code,
        )

    def handle(self) -> JobHandle:
        return JobHandle(service=self.service, job_id=self.job_id)

    @property
    def is_terminal(self) -> bool:
        return self.state in _TERMINAL

    @property
    def is_sandbox(self) -> bool:
        return self.kind == _SANDBOX_KIND or self.service == _SANDBOX_KIND

    @property
    def is_remote_ssh(self) -> bool:
        return self.kind == _REMOTE_SSH_KIND


class HpcJobIndexService:
    """Read/refresh the per-scope job pointer index."""

    def __init__(self, *, storage_root: str) -> None:
        self._storage_root = storage_root
        # In-process lock guards concurrent RMW without relying on NAS-unsafe fcntl/flock.
        self._io_lock = threading.RLock()

    def _index_path(self, scope: WorkspaceScope) -> Path:
        return metadata_root(self._storage_root, scope) / _INDEX_DIRNAME / _INDEX_FILENAME

    def allocate_job_id(self, scope: WorkspaceScope, preferred: str) -> str:
        """Return ``preferred`` or ``preferred_2`` … so ids stay unique in this scope."""
        with self._io_lock:
            existing = {item.job_id for item in self._read(scope)}
        candidate = preferred or f"bash_{uuid4().hex[:8]}"
        if candidate not in existing:
            return candidate
        for index in range(2, 1000):
            suffixed = f"{preferred}_{index}"
            if suffixed not in existing:
                return suffixed
        return f"{preferred}_{uuid4().hex[:8]}"

    def record(
        self,
        scope: WorkspaceScope,
        *,
        handle: JobHandle,
        job_name: str,
        state: str = JobState.PENDING.value,
        submitted_at: str,
        message: str = "",
        kind: str = "hpc",
        session_id: str = "",
        log_path: str = "",
        user_id: str = "",
        collected: bool = False,
        reported: bool = False,
        wake_depth: int = 0,
        batch_id: str = "",
        wake_policy: str = "each",
        app: str = "",
        output_dir: str = "",
        input: dict[str, Any] | None = None,
        stage_dir: str = "",
        workspace_kind: str = "",
        workspace_id: str = "",
        origin_message_id: str = "",
        origin_generation: int = 0,
    ) -> HpcJobRecord:
        record = HpcJobRecord(
            job_id=handle.job_id,
            service=handle.service,
            job_name=job_name,
            state=state,
            submitted_at=submitted_at,
            updated_at=submitted_at,
            message=message,
            kind=kind or "hpc",
            session_id=session_id,
            log_path=log_path,
            user_id=user_id,
            collected=bool(collected or reported),
            reported=reported,
            wake_depth=max(0, int(wake_depth or 0)),
            batch_id=str(batch_id or ""),
            wake_policy=_normalize_wake_policy(wake_policy),
            app=app,
            output_dir=output_dir,
            input=dict(input or {}),
            stage_dir=stage_dir,
            workspace_kind=workspace_kind,
            workspace_id=workspace_id,
            origin_message_id=origin_message_id,
            origin_generation=int(origin_generation or 0),
        )
        with self._io_lock:
            records = [item for item in self._read(scope) if item.job_id != handle.job_id]
            records.append(record)
            self._write(scope, records)
        observe_hpc_job(status=state)
        return record

    def get(self, scope: WorkspaceScope, job_id: str) -> HpcJobRecord | None:
        with self._io_lock:
            for item in self._read(scope):
                if item.job_id == job_id:
                    return item
        return None

    def update(
        self,
        scope: WorkspaceScope,
        job_id: str,
        *,
        allow_regress: bool = False,
        **changes: Any,
    ) -> HpcJobRecord | None:
        """Patch a single job pointer atomically.

        By default enforces monotonic lifecycle progress: never regresses
        ``reported: True -> False``, ``collected: True -> False``, or a terminal
        ``state`` back to non-terminal. ``allow_regress=True`` is reserved for
        cancel-error rollback and still refuses to revert an already-terminal job.
        """
        with self._io_lock:
            records = self._read(scope)
            updated: HpcJobRecord | None = None
            for index, item in enumerate(records):
                if item.job_id != job_id:
                    continue
                payload = asdict(item)
                for key, value in changes.items():
                    if key not in payload:
                        continue
                    if not allow_regress or item.is_terminal:
                        if key == "reported" and item.reported and not value:
                            continue
                        if key == "collected" and item.collected and not value:
                            continue
                        if key == "state" and item.is_terminal and str(value) not in _TERMINAL:
                            continue
                        if (
                            key == "state"
                            and item.state == JobState.CANCELLED.value
                            and item.reported
                            and str(value) != item.state
                        ):
                            continue
                    payload[key] = value
                if (
                    "state" in changes
                    and str(payload["state"]) != JobState.PENDING.value
                    and "queue" not in changes
                ):
                    payload["queue"] = None
                payload["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
                updated = HpcJobRecord.from_dict(payload)
                records[index] = updated
                break
            if updated is None:
                return None
            self._write(scope, records)
        observe_hpc_job(status=updated.state)
        return updated

    def update_many(
        self,
        scope: WorkspaceScope,
        patches: dict[str, dict[str, Any]],
    ) -> list[HpcJobRecord]:
        """Atomically apply monotonic patches to multiple jobs in ONE file rewrite."""
        if not patches:
            return []
        now_iso = datetime.now(UTC).isoformat(timespec="seconds")
        updated_records: list[HpcJobRecord] = []
        with self._io_lock:
            records = self._read(scope)
            changed = False
            for index, item in enumerate(records):
                changes = patches.get(item.job_id)
                if not changes:
                    continue
                payload = asdict(item)
                for key, value in changes.items():
                    if key not in payload:
                        continue
                    if key == "reported" and item.reported and not value:
                        continue
                    if key == "collected" and item.collected and not value:
                        continue
                    if key == "state" and item.is_terminal and str(value) not in _TERMINAL:
                        continue
                    if (
                        key == "state"
                        and item.state == JobState.CANCELLED.value
                        and item.reported
                        and str(value) != item.state
                    ):
                        continue
                    payload[key] = value
                if (
                    "state" in changes
                    and str(payload["state"]) != JobState.PENDING.value
                    and "queue" not in changes
                ):
                    payload["queue"] = None
                payload["updated_at"] = now_iso
                updated = HpcJobRecord.from_dict(payload)
                records[index] = updated
                updated_records.append(updated)
                changed = True
            if changed:
                self._write(scope, records)
        for rec in updated_records:
            observe_hpc_job(status=rec.state)
        return updated_records

    def mark_collected_if_unreported(
        self,
        scope: WorkspaceScope,
        job_id: str,
        **changes: Any,
    ) -> tuple[HpcJobRecord | None, bool]:
        """Atomically transition an unreported job to ``collected=True, reported=False``.

        Returns ``(record, transitioned)``. If the pointer was already marked
        ``reported=True`` concurrently (e.g. manual cancel, turn replace, or a
        parallel completion pass), returns ``(existing, False)`` without mutating it.
        """
        with self._io_lock:
            records = self._read(scope)
            for index, item in enumerate(records):
                if item.job_id != job_id:
                    continue
                if item.reported:
                    return item, False
                payload = asdict(item)
                for key, value in changes.items():
                    if key in payload and key not in {"collected", "reported"}:
                        payload[key] = value
                payload["collected"] = True
                payload["reported"] = False
                if str(payload.get("state") or "") != JobState.PENDING.value:
                    payload["queue"] = None
                payload["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
                updated = HpcJobRecord.from_dict(payload)
                records[index] = updated
                self._write(scope, records)
                observe_hpc_job(status=updated.state)
                return updated, True
        return None, False

    def list(self, scope: WorkspaceScope) -> list[HpcJobRecord]:
        """Return newest-first job pointers (no live polling)."""
        with self._io_lock:
            return list(reversed(self._read(scope)))

    def list_pending_delivery(self, scope: WorkspaceScope) -> list[HpcJobRecord]:
        """Chronological records that finished & collected but are not yet persisted to DB."""
        with self._io_lock:
            return [item for item in self._read(scope) if item.collected and not item.reported]

    def count_open(self, scope: WorkspaceScope) -> int:
        """Count records not yet collected or reported (incl. terminal jobs mid-collect)."""
        with self._io_lock:
            return sum(1 for item in self._read(scope) if not item.collected and not item.reported)

    def mark_reported_many(self, scope: WorkspaceScope, job_ids: set[str]) -> int:
        """Atomically mark ``job_ids`` as ``reported=True`` while preserving ``collected``."""
        if not job_ids:
            return 0
        now_iso = datetime.now(UTC).isoformat(timespec="seconds")
        with self._io_lock:
            records = self._read(scope)
            changed = 0
            for index, item in enumerate(records):
                if item.job_id not in job_ids or item.reported:
                    continue
                payload = asdict(item)
                payload["reported"] = True
                payload["updated_at"] = now_iso
                records[index] = HpcJobRecord.from_dict(payload)
                changed += 1
            if changed:
                self._write(scope, records)
            return changed

    def iter_unreported_records(self) -> list[tuple[WorkspaceScope, HpcJobRecord]]:
        """All user-facing session pointers with ``reported=False`` (all kinds, incl. collected)."""
        root = Path(self._storage_root).expanduser().resolve()
        found: list[tuple[WorkspaceScope, HpcJobRecord]] = []
        for index in root.glob("users/*/sessions/*/.hpc/jobs.json"):
            try:
                rel = index.relative_to(root)
            except ValueError:
                continue
            parts = rel.parts
            if len(parts) < 6 or parts[0] != "users" or parts[2] != "sessions":
                continue
            session_id = parts[3]
            if session_id.startswith(_INTERNAL_SESSION_PREFIXES):
                continue
            scope = conversation_scope(user_id=parts[1], session_id=session_id)
            with self._io_lock:
                records = self._read(scope)
            for record in records:
                if record.reported:
                    continue
                found.append((scope, record))
        return found

    def iter_open_hpc_records(self) -> list[tuple[WorkspaceScope, HpcJobRecord]]:
        """Session-index HPC pointers that still need follow or collect."""
        return [
            (scope, record)
            for scope, record in self.iter_unreported_records()
            if not record.is_sandbox and not record.is_remote_ssh and not record.collected
        ]

    def iter_open_remote_ssh_records(self) -> list[tuple[WorkspaceScope, HpcJobRecord]]:
        """Session-index remote SSH pointers that still need follow / wake."""
        return [
            (scope, record)
            for scope, record in self.iter_unreported_records()
            if record.is_remote_ssh and not record.collected
        ]

    def iter_open_sandbox_records(self) -> list[tuple[WorkspaceScope, HpcJobRecord]]:
        """Session-index sandbox pointers that still need completion reconciliation."""
        return [
            (scope, record)
            for scope, record in self.iter_unreported_records()
            if record.is_sandbox and not record.collected
        ]

    async def list_refreshed(
        self,
        scope: WorkspaceScope,
        client: HpcClient,
        *,
        skip_job_ids: set[str] | None = None,
    ) -> list[HpcJobRecord]:
        """Like ``list`` but polls non-terminal HPC jobs through ``client``.

        Jobs already freshly tracked by the central batch poller can be skipped
        via *skip_job_ids* to avoid duplicate Hub round-trips on panel refreshes.
        """
        patches = await self._poll_status_patches(
            self._read(scope),
            client,
            skip_job_ids=skip_job_ids,
        )
        if patches:
            self._merge_status(scope, patches)
        return list(reversed(self._read(scope)))

    async def refresh_one(
        self, scope: WorkspaceScope, job_id: str, client: HpcClient
    ) -> HpcJobRecord | None:
        record = self.get(scope, job_id)
        if record is None:
            return None
        patches = await self._poll_status_patches([record], client)
        if patches:
            self._merge_status(scope, patches)
            return self.get(scope, job_id)
        return record

    async def _poll_status_patches(
        self,
        records: list[HpcJobRecord],
        client: HpcClient,
        *,
        skip_job_ids: set[str] | None = None,
    ) -> dict[str, dict[str, Any]]:
        skipped = skip_job_ids or set()
        eligible = [
            record
            for record in records
            if not (record.is_terminal or record.is_sandbox or record.is_remote_ssh)
            and record.job_id not in skipped
            and client_owns_service(client, record.service)
        ]
        if not eligible:
            return {}
        client_name = str(getattr(client, "name", "") or "")
        canonical_fn = getattr(client, "canonical_service", None)

        def _build_patch(record: HpcJobRecord, status: Any) -> dict[str, Any] | None:
            if isinstance(getattr(status, "raw", None), dict) and status.raw.get("missing"):
                return None
            canonical_name = (
                str(canonical_fn(record.service) or "") if callable(canonical_fn) else client_name
            )
            service_changed = bool(canonical_name) and record.service != canonical_name
            next_queue = (
                status.queue.to_dict()
                if status.state is JobState.PENDING and status.queue is not None
                else None
            )
            next_started = status.started_at or record.started_at
            next_finished = status.finished_at or record.finished_at
            next_exit = status.exit_code if status.exit_code is not None else record.exit_code
            changed = (
                status.state.value != record.state
                or status.message != record.message
                or service_changed
                or next_queue != record.queue
                or next_started != record.started_at
                or next_finished != record.finished_at
                or next_exit != record.exit_code
            )
            if not changed:
                return None
            patch: dict[str, Any] = {
                "state": status.state.value,
                "message": status.message,
                "queue": next_queue,
                "started_at": next_started,
                "finished_at": next_finished,
                "exit_code": next_exit,
                "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            }
            if service_changed:
                patch["service"] = canonical_name
            observe_hpc_job(status=status.state.value)
            return patch

        batch_fn = getattr(client, "poll_batch", None)
        if callable(batch_fn) and len(eligible) >= 2:
            try:
                statuses = await batch_fn([rec.handle() for rec in eligible])
                patches: dict[str, dict[str, Any]] = {}
                for rec in eligible:
                    st = statuses.get(rec.job_id)
                    if st is None:
                        continue
                    patch = _build_patch(rec, st)
                    if patch is not None:
                        patches[rec.job_id] = patch
                return patches
            except Exception as exc:  # noqa: BLE001 — fall back to resilient per-job poll
                logger.debug("hpc panel batch poll failed (falling back): %s", exc)

        sem = asyncio.Semaphore(_POLL_CONCURRENCY)

        async def _poll_one(record: HpcJobRecord) -> tuple[str, dict[str, Any] | None]:
            async with sem:
                try:
                    status = await client.poll(record.handle())
                except Exception as exc:  # noqa: BLE001 — keep panel resilient without clobbering disk
                    logger.debug("hpc panel poll failed job=%s: %s", record.job_id, exc)
                    return record.job_id, None
            return record.job_id, _build_patch(record, status)

        results = await asyncio.gather(*(_poll_one(rec) for rec in eligible))
        return {job_id: patch for job_id, patch in results if patch is not None}

    def _merge_status(self, scope: WorkspaceScope, patches: dict[str, dict[str, Any]]) -> None:
        """把轮询结果合并进磁盘上的最新索引，而不是写回轮询前的整份快照。

        面板轮询期间 ``record()`` 追加的新指针、``update()`` 写入的终态都要保留：
        前者靠重读磁盘，后者靠跳过已终态的作业（这条 patch 必然比它旧）。
        """
        with self._io_lock:
            merged: list[HpcJobRecord] = []
            changed = False
            for item in self._read(scope):
                patch = patches.get(item.job_id)
                if patch is None or item.is_terminal:
                    merged.append(item)
                    continue
                payload = asdict(item)
                payload.update({key: value for key, value in patch.items() if key in payload})
                merged.append(HpcJobRecord.from_dict(payload))
                changed = True
            if changed:
                self._write(scope, merged)

    async def list_refreshed_labeled(
        self,
        scopes: list[tuple[WorkspaceScope, str]],
        client: HpcClient,
        *,
        skip_job_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Aggregate jobs across scopes; each item includes ``scope_*`` labels for UI."""
        items: list[dict[str, Any]] = []
        for scope, label in scopes:
            for job in await self.list_refreshed(scope, client, skip_job_ids=skip_job_ids):
                row = job.to_dict()
                row["scope_kind"] = scope.kind
                row["scope_id"] = scope.id
                row["scope_label"] = label
                items.append(row)
        items.sort(key=lambda row: str(row.get("submitted_at", "")), reverse=True)
        return items

    def _read(self, scope: WorkspaceScope) -> list[HpcJobRecord]:
        index = self._index_path(scope)
        if not index.is_file():
            return []
        try:
            data = json.loads(index.read_text(encoding="utf-8"))
        except (ValueError, json.JSONDecodeError):
            return []
        raw = data.get("jobs") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            return []
        return [HpcJobRecord.from_dict(item) for item in raw if isinstance(item, dict)]

    def _write(self, scope: WorkspaceScope, records: list[HpcJobRecord]) -> None:
        index = self._index_path(scope)
        index.parent.mkdir(parents=True, exist_ok=True)
        payload = {"jobs": [item.to_dict() for item in records]}
        # 整份重写。先落临时文件再 rename，避免读到写了一半的 JSON 而把索引当空的。
        temporary = index.with_name(f".{index.name}.{uuid4().hex}.tmp")
        body = json.dumps(payload, ensure_ascii=False, indent=2)
        try:
            temporary.write_text(body, encoding="utf-8")
            os.replace(temporary, index)
        finally:
            temporary.unlink(missing_ok=True)
