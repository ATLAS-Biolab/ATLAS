"""Pure helpers & shared constants for headless ``JobSupervisor`` (RT-3.2)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.config.models import OrchestrationConfig
from core.filesystem.sandbox_owner import chown_sandbox, mkdir_sandbox
from core.hpc.jobs import HpcJobRecord
from core.jobs.callback import format_batch_wake_summary, format_job_notification
from core.providers.hpc import JobState
from core.tools.paths import (
    WorkspaceScope,
    conversation_scope,
    mentions_personal_data,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_WAKE_CHAIN_DEPTH = OrchestrationConfig.job_wake_max_chain_depth
DEFAULT_MAX_TOTAL_WAKES = OrchestrationConfig.job_wake_max_total_per_turn
DEFAULT_BARRIER_STALL_SECONDS = OrchestrationConfig.job_wake_barrier_stall_seconds
DEFAULT_BARRIER_MAX_HOLD_SECONDS = OrchestrationConfig.job_wake_barrier_max_hold_seconds
_DEFAULT_MAX_COALESCE_S = 5.0
_COLLECT_UNREACHABLE = "产物未取回：计算服务在等待期内一直没有给出可取的产物"
_TERMINAL_STATES = {state.value for state in JobState if state.is_terminal()}
_MAX_CACHED_SCOPES = 2048
_REDIS_LOCK_WAIT_S = 10.0
_RECENT_CALLBACK_SCAN_LIMIT = 200
_BARRIER_FAIL_FAST_THRESHOLD = 3
_ADAPTIVE_COALESCE_AFTER_WAKES = 5
_DEFAULT_MAX_CONCURRENT_COLLECTS = 4


def _record_to_pending_item(record: HpcJobRecord) -> dict[str, Any]:
    return {
        "job_id": record.job_id,
        "state": record.state,
        "kind": record.kind,
        "log_path": record.log_path,
        "output_dir": record.output_dir,
        "message": record.message,
        "error": "",
        "exit_code": record.exit_code,
        "wake_depth": record.wake_depth,
        "batch_id": record.batch_id,
        "wake_policy": record.wake_policy,
        "finished_at": record.finished_at,
        "updated_at": record.updated_at,
        "user_id": record.user_id,
        "workspace_kind": record.workspace_kind,
        "workspace_id": record.workspace_id,
        "origin_message_id": record.origin_message_id,
        "origin_generation": record.origin_generation,
    }


def _earliest_item_age_seconds(items: list[dict[str, Any]]) -> float:
    """Elapsed seconds since the earliest disk-recorded completion among *items*."""
    now = datetime.now(UTC)
    max_age = 0.0
    for item in items:
        raw = str(item.get("finished_at") or item.get("updated_at") or "").strip()
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            age = (now - dt).total_seconds()
            if age > max_age:
                max_age = age
        except ValueError:
            continue
    return max(0.0, max_age)


def _format_delivered_wake_content(
    delivered: list[dict[str, Any]],
    *,
    sibling_open: int = 0,
    stragglers: list[dict[str, Any]] | None = None,
    final_wake: bool = False,
) -> str:
    """Use compact batch summary for barrier/fail-fast/partial/large multi-job wakes."""
    any_fail_fast = any(bool(item.get("_fail_fast")) for item in delivered)
    any_partial = any(bool(item.get("_partial_progress")) for item in delivered)
    batch_ids = {str(item.get("batch_id") or "").strip() for item in delivered}
    single_batch = next(iter(batch_ids)) if len(batch_ids) == 1 else ""
    is_barrier = bool(single_batch) and any(
        str(item.get("wake_policy") or "") == "barrier" for item in delivered
    )
    if any_fail_fast or any_partial or is_barrier or len(delivered) >= 4:
        return format_batch_wake_summary(
            jobs=delivered,
            batch_id=single_batch,
            sibling_open=sibling_open,
            fail_fast=any_fail_fast,
            partial_progress=any_partial,
            stragglers=stragglers if (any_partial or any_fail_fast) else None,
            final_wake=final_wake,
        )
    return "\n\n".join(
        _format_item_notice(item, sibling_open=sibling_open, final_wake=final_wake)
        for item in delivered
    )


def _format_item_notice(
    item: dict[str, Any],
    *,
    sibling_open: int = 0,
    final_wake: bool = False,
) -> str:
    return format_job_notification(
        job_id=str(item.get("job_id") or ""),
        state=str(item.get("state") or "unknown"),
        log_path=str(item.get("log_path") or ""),
        message=str(item.get("message") or ""),
        kind=str(item.get("kind") or "sandbox"),
        exit_code=item.get("exit_code"),
        output_dir=str(item.get("output_dir") or ""),
        error=str(item.get("error") or ""),
        sibling_open=sibling_open,
        final_wake=final_wake,
    )


def _sandbox_job_touches_data(record: HpcJobRecord | None, payload: dict[str, Any]) -> bool:
    """命令或工作目录点到 ``/data`` 才重扫账号行；两者都没有时仍重扫。"""
    parts: list[object] = []
    if record is not None:
        parts.append(record.output_dir)
        if isinstance(record.input, dict):
            parts.append(record.input.get("command"))
            parts.append(record.input.get("code"))
    parts.append(payload.get("workdir"))
    parts.append(payload.get("command"))
    parts.append(payload.get("output_dir"))
    if not any(str(part or "").strip() for part in parts):
        return True
    return mentions_personal_data(*parts)


def _collect_should_retry(hub_state: str, outcome: dict[str, Any] | None) -> bool:
    """Completed Hub jobs wait for their artifacts, unless asking again cannot help."""
    if hub_state != JobState.COMPLETED.value:
        return False
    if outcome is None:
        return True
    if outcome.get("skipped"):
        return False
    if outcome.get("retryable") is False:
        return False
    return bool(str(outcome.get("error") or "").strip())


def _ids_from_scope(scope: WorkspaceScope, record: HpcJobRecord) -> tuple[str, str]:
    """Derive (user_id, session_id) authoritatively from the directory-verified scope.

    Never let untrusted JSON inside ``.hpc/jobs.json`` override a session directory's
    ``<user_id>/<session_id>`` identity.
    """
    if scope.kind == "session" and "/" in scope.id:
        parts = scope.id.split("/")
        if len(parts) == 2 and all(_is_safe_scope_segment(p) for p in parts):
            return parts[0], parts[1]
    return record.user_id, record.session_id


def _trusted_item_identity(item: dict[str, Any]) -> tuple[str, str, WorkspaceScope | None]:
    """Extract authoritative (user_id, session_id, scope) from a labeled job row."""
    scope_kind = str(item.get("scope_kind") or "")
    scope_id = str(item.get("scope_id") or "")
    if scope_kind == "session" and "/" in scope_id:
        parts = scope_id.split("/")
        if len(parts) == 2 and all(_is_safe_scope_segment(p) for p in parts):
            uid, sid = parts
            return uid, sid, conversation_scope(user_id=uid, session_id=sid)
    sid = str(item.get("session_id") or "")
    uid = str(item.get("user_id") or "")
    scope = _scope_from_payload(item, sid)
    if scope is not None and scope.kind == "session" and "/" in scope.id:
        parts = scope.id.split("/")
        if len(parts) == 2 and all(_is_safe_scope_segment(p) for p in parts):
            return parts[0], parts[1], scope
    return uid, sid, scope


def _is_safe_scope_segment(value: str) -> bool:
    return (
        bool(value)
        and value not in {".", ".."}
        and "/" not in value
        and "\\" not in value
        and ".." not in value
        and "\x00" not in value
    )


def _payload_user_id(
    payload: dict[str, Any], workspace: dict[str, Any], scope: WorkspaceScope | None
) -> str:
    uid = str(workspace.get("user_id") or payload.get("user_id") or "")
    if uid:
        return uid
    kind = str(workspace.get("kind") or "")
    ident = str(workspace.get("id") or "")
    if kind == "member" and "/" in ident:
        parts = ident.split("/")
        if len(parts) == 2 and all(_is_safe_scope_segment(p) for p in parts):
            return parts[1]
    if scope is not None and scope.kind == "session" and "/" in scope.id:
        return scope.id.split("/", 1)[0]
    return ""


def _scope_from_payload(payload: dict[str, Any], session_id: str) -> WorkspaceScope | None:
    """Resolve the pointer-index scope. Sandbox ``workspace`` is the disk, not the index."""
    workspace = payload.get("workspace") if isinstance(payload.get("workspace"), dict) else {}
    kind = str(workspace.get("kind") or "")
    ident = str(workspace.get("id") or "")
    user_id = str(workspace.get("user_id") or payload.get("user_id") or "")
    if kind == "session" and ident and "/" in ident:
        parts = ident.split("/")
        if len(parts) == 2 and all(_is_safe_scope_segment(part) for part in parts):
            return WorkspaceScope(kind="session", id=ident)
        return None
    if not user_id and kind == "member" and "/" in ident:
        parts = ident.split("/")
        if len(parts) == 2 and all(_is_safe_scope_segment(part) for part in parts):
            user_id = parts[1]
    if (
        session_id
        and user_id
        and _is_safe_scope_segment(user_id)
        and _is_safe_scope_segment(session_id)
    ):
        return conversation_scope(user_id=user_id, session_id=session_id)
    return None


def _write_progress_log(dest: Path, text: str) -> None:
    mkdir_sandbox(dest.parent)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(dest)
    chown_sandbox(dest)
