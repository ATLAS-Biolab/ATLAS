"""Pre-turn reconciliation for unsettled async sub-agent delegations.

Async ``delegate`` persists a launch ``TOOL_RESULT`` (``status="running"``) once
and never mutates that historical row, while authoritative terminal state lives in
``agent_runs`` (matching ``apps/web_api/history_projection.py``). When a prior
turn ended abnormally (user Stop, deploy restart, crash/OOM, or session fork)
before ``IterationLoop._inject_subagent_completions`` wrote a ``SUBAGENT_RESULT_META``
message, the parent LLM otherwise still sees ``Still running`` in its transcript.

Running this reconciliation once at the start of the next turn (and before manual
``/compact``) keeps the hot path zero-DB-query when all delegations are settled,
preserves append-only KV-cache prefixes, and avoids mid-turn / out-of-band DB
writes from background reapers.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from core.messages.models import (
    SUBAGENT_RESULT_META,
    MessageType,
    UnifiedMessage,
    is_superseded,
    without_superseded,
)
from core.messages.store import MessageStore
from core.session.ids import as_chat_session_id
from core.tools.base import PORT_SESSION_REPO

logger = logging.getLogger(__name__)

_DELEGATION_TOOLS = frozenset({"delegate", "call_agent", "call_subagent"})
_NON_TERMINAL_LAUNCH_STATUSES = frozenset({"running", "pending", "queued", "start"})
_CANCELLED_BEFORE_START = "cancelled_before_start"
_SUBSESSION_PROGRESS_TYPES = (
    MessageType.USER_INPUT.value,
    MessageType.ASSISTANT_RESPONSE.value,
    MessageType.TOOL_RESULT.value,
)


@dataclass(frozen=True)
class UnsettledSubagentLaunch:
    """Async sub-agent launch present in active history without a terminal update."""

    run_id: str
    agent_id: str
    session_id: str = ""
    agent_name: str = ""


def find_unsettled_subagent_launches(
    messages: Sequence[UnifiedMessage],
) -> list[UnsettledSubagentLaunch]:
    """Return async ``delegate`` launches in *messages* lacking a ``SUBAGENT_RESULT_META`` row."""
    active = without_superseded(list(messages))
    launched: list[UnsettledSubagentLaunch] = []
    seen_launched: set[str] = set()
    settled: set[str] = set()

    for message in active:
        if message.metadata.get(SUBAGENT_RESULT_META):
            runs = message.metadata.get("subagent_runs")
            if isinstance(runs, list):
                for ref in runs:
                    if isinstance(ref, dict):
                        rid = str(ref.get("run_id") or "").strip()
                        if rid:
                            settled.add(rid)
            continue

        if (
            message.message_type != MessageType.TOOL_RESULT
            or message.tool_name not in _DELEGATION_TOOLS
        ):
            continue
        data = message.metadata.get("data")
        if not isinstance(data, dict):
            continue
        top_status = str(data.get("status") or "").strip().lower()
        refs = data.get("subagent_runs")
        if isinstance(refs, list) and refs:
            for ref in refs:
                if not isinstance(ref, dict):
                    continue
                rid = str(ref.get("run_id") or "").strip()
                if not rid or rid in seen_launched:
                    continue
                ref_status = str(ref.get("status") or top_status).strip().lower()
                if ref_status not in _NON_TERMINAL_LAUNCH_STATUSES:
                    continue
                seen_launched.add(rid)
                launched.append(
                    UnsettledSubagentLaunch(
                        run_id=rid,
                        agent_id=str(ref.get("agent_id") or data.get("agent_id") or "").strip(),
                        session_id=str(
                            ref.get("session_id") or data.get("session_id") or ""
                        ).strip(),
                        agent_name=str(
                            ref.get("agent_name") or data.get("agent_name") or ""
                        ).strip(),
                    )
                )
        else:
            rid = str(data.get("run_id") or "").strip()
            if rid and rid not in seen_launched and top_status in _NON_TERMINAL_LAUNCH_STATUSES:
                seen_launched.add(rid)
                launched.append(
                    UnsettledSubagentLaunch(
                        run_id=rid,
                        agent_id=str(data.get("agent_id") or "").strip(),
                        session_id=str(data.get("session_id") or "").strip(),
                        agent_name=str(data.get("agent_name") or "").strip(),
                    )
                )

    return [item for item in launched if item.run_id not in settled]


async def reconcile_unsettled_subagents(
    *,
    session_id: str,
    active_messages: Sequence[UnifiedMessage],
    user_context: dict[str, Any],
    store: MessageStore,
    max_summary_chars: int = 12_000,
) -> UnifiedMessage | None:
    """Build a model-only ``[Sub-agent update]`` closing any unsettled async delegations.

    Returns ``None`` (with zero DB queries) when every launch in *active_messages*
    is already closed or still live.
    """
    unsettled = find_unsettled_subagent_launches(active_messages)
    if not unsettled:
        return None

    ports = user_context.get("_ports") if isinstance(user_context, dict) else None
    ports_map = ports if isinstance(ports, dict) else {}
    agent_manager = ports_map.get("agent_manager")
    live_ids = _live_run_ids_for_session(agent_manager, session_id)

    pending = [item for item in unsettled if item.run_id not in live_ids]
    if not pending:
        return None

    agent_runs = ports_map.get("agent_runs")
    session_repo = ports_map.get(PORT_SESSION_REPO)
    user_id = (
        str(user_context.get("user_id") or "").strip() if isinstance(user_context, dict) else ""
    )
    is_single_instance = bool(ports_map.get("is_single_instance", True))
    current_instance_id = str(ports_map.get("instance_id") or "").strip()
    stale_after_seconds = max(1, int(ports_map.get("run_stale_after_seconds") or 60))

    db_runs: dict[str, Any] = {}
    if agent_runs is not None and hasattr(agent_runs, "find_by_ids"):
        try:
            db_runs = await agent_runs.find_by_ids([item.run_id for item in pending])
        except Exception as exc:  # noqa: BLE001 — transient DB error must not seal runs permanently
            logger.warning(
                "subagent_reconcile.find_runs_failed session=%s error=%s",
                session_id,
                exc,
            )
            return None

    from core.agents.tracker import SubagentCompletion, format_reconciled_subagent_notice

    completions: list[SubagentCompletion] = []
    has_other_running = bool(live_ids)
    for item in pending:
        db_row = db_runs.get(item.run_id)
        if _is_peer_instance_live_run(
            db_row,
            session_id=session_id,
            user_id=user_id,
            is_single_instance=is_single_instance,
            current_instance_id=current_instance_id,
            stale_after_seconds=stale_after_seconds,
        ):
            has_other_running = True
            continue
        completion = await _resolve_completion(
            item,
            session_id=session_id,
            user_id=user_id,
            db_row=db_row,
            has_agent_runs=agent_runs is not None,
            agent_manager=agent_manager,
            session_repo=session_repo,
            store=store,
            max_summary_chars=max_summary_chars,
        )
        completions.append(completion)

    if not completions:
        return None

    notice = format_reconciled_subagent_notice(
        completions,
        has_other_running=has_other_running,
    )
    return UnifiedMessage(
        session_id=session_id,
        message_type=MessageType.USER_INPUT,
        content=notice,
        display_content="",
        metadata={
            SUBAGENT_RESULT_META: True,
            "subagent_runs": [item.to_ref() for item in completions],
        },
        message_index=await store.next_index(session_id),
    )


def _live_run_ids_for_session(agent_manager: Any, session_id: str) -> set[str]:
    """Return in-process live sub-agent run IDs owned by *session_id* (never other sessions)."""
    if agent_manager is None:
        return set()
    if hasattr(agent_manager, "active_runs_for_parent"):
        try:
            return {
                str(entry.get("run_id") or "").strip()
                for entry in agent_manager.active_runs_for_parent(session_id)
                if isinstance(entry, dict) and entry.get("run_id")
            }
        except Exception:
            return set()
    if hasattr(agent_manager, "active_run_ids"):
        try:
            return {str(rid).strip() for rid in agent_manager.active_run_ids() if rid}
        except Exception:
            return set()
    return set()


def _is_peer_instance_live_run(
    db_row: Any,
    *,
    session_id: str,
    user_id: str,
    is_single_instance: bool,
    current_instance_id: str,
    stale_after_seconds: int,
) -> bool:
    """True when *db_row* belongs to this session and is actively heartbeating on a peer pod."""
    if is_single_instance or db_row is None:
        return False
    if str(getattr(db_row, "state", "") or "").strip().lower() != "running":
        return False
    if not _db_row_owned_by_session(db_row, session_id=session_id, user_id=user_id):
        return False
    row_instance = str(getattr(db_row, "instance_id", "") or "").strip()
    if not row_instance or (current_instance_id and row_instance == current_instance_id):
        return False
    hb = getattr(db_row, "heartbeat_at", None)
    if isinstance(hb, str) and hb.strip():
        try:
            hb = datetime.fromisoformat(hb)
        except ValueError:
            return False
    if not isinstance(hb, datetime):
        return False
    if hb.tzinfo is None:
        hb = hb.replace(tzinfo=UTC)
    cutoff = datetime.now(UTC) - timedelta(seconds=max(1, stale_after_seconds))
    return hb >= cutoff


def _db_row_owned_by_session(db_row: Any, *, session_id: str, user_id: str) -> bool:
    """Fail-closed tenant & parent-session ownership check matching ``_validate_resume_run_id``."""
    row_kind = str(getattr(db_row, "kind", "") or "").strip().lower()
    if row_kind != "subagent":
        return False
    row_user = str(getattr(db_row, "user_id", "") or "").strip()
    row_parent = str(getattr(db_row, "parent_session_id", "") or "").strip()
    return bool(user_id and row_user == user_id and session_id and row_parent == session_id)


async def _resolve_completion(
    item: UnsettledSubagentLaunch,
    *,
    session_id: str,
    user_id: str,
    db_row: Any,
    has_agent_runs: bool,
    agent_manager: Any,
    session_repo: Any,
    store: MessageStore,
    max_summary_chars: int,
) -> Any:
    if db_row is None:
        return await _resolve_missing_row(
            item,
            session_id=session_id,
            user_id=user_id,
            has_agent_runs=has_agent_runs,
            agent_manager=agent_manager,
            session_repo=session_repo,
            store=store,
        )

    from core.agents.tracker import SubagentCompletion

    db_agent_id = str(getattr(db_row, "agent_id", "") or "").strip()
    agent_id = db_agent_id or item.agent_id or "general"
    agent_name = _resolve_agent_name(item.agent_name, agent_id, agent_manager)

    if not _db_row_owned_by_session(db_row, session_id=session_id, user_id=user_id):
        return SubagentCompletion(
            run_id=item.run_id,
            agent_id=item.agent_id or "general",
            session_id=f"web_sub_{item.run_id}",
            agent_name=_resolve_agent_name(
                item.agent_name, item.agent_id or "general", agent_manager
            ),
            status="cancelled",
            error="not active in this session",
            resumable=False,
        )

    sub_sid = str(getattr(db_row, "session_id", "") or "").strip() or f"web_sub_{item.run_id}"
    owned_sub = await _is_owned_subsession(
        sub_sid,
        session_id=session_id,
        user_id=user_id,
        session_repo=session_repo,
    )
    state = str(getattr(db_row, "state", "") or "").strip().lower()
    reason = str(getattr(db_row, "outcome_reason", "") or "").strip()

    if state == "done":
        return await _resolve_done_row(
            item=item,
            agent_id=agent_id,
            agent_name=agent_name,
            sub_sid=sub_sid,
            owned_sub=owned_sub,
            session_repo=session_repo,
            store=store,
            max_summary_chars=max_summary_chars,
        )

    if state == "failed":
        resumable = owned_sub and await _subsession_has_messages(
            sub_sid, session_repo=session_repo, store=store
        )
        return SubagentCompletion(
            run_id=item.run_id,
            agent_id=agent_id,
            session_id=sub_sid,
            agent_name=agent_name,
            status="failed",
            error=reason or "failed",
            resumable=resumable,
        )

    return await _resolve_stopped_row(
        item=item,
        agent_id=agent_id,
        agent_name=agent_name,
        sub_sid=sub_sid,
        state=state,
        reason=reason,
        owned_sub=owned_sub,
        session_repo=session_repo,
        store=store,
    )


async def _resolve_missing_row(
    item: UnsettledSubagentLaunch,
    *,
    session_id: str,
    user_id: str,
    has_agent_runs: bool,
    agent_manager: Any,
    session_repo: Any,
    store: MessageStore,
) -> Any:
    from core.agents.tracker import SubagentCompletion

    agent_id = item.agent_id or "general"
    agent_name = _resolve_agent_name(item.agent_name, agent_id, agent_manager)
    # Never trust untrusted metadata session_id when DB row is absent.
    sub_sid = f"web_sub_{item.run_id}"
    resumable = False
    if not has_agent_runs:
        owned_sub = await _is_owned_subsession(
            sub_sid,
            session_id=session_id,
            user_id=user_id,
            session_repo=session_repo,
        )
        if owned_sub:
            resumable = await _subsession_has_messages(
                sub_sid, session_repo=session_repo, store=store
            )
    return SubagentCompletion(
        run_id=item.run_id,
        agent_id=agent_id,
        session_id=sub_sid,
        agent_name=agent_name,
        status="interrupted",
        error="" if resumable else "not started",
        resumable=resumable,
    )


async def _resolve_done_row(
    *,
    item: UnsettledSubagentLaunch,
    agent_id: str,
    agent_name: str,
    sub_sid: str,
    owned_sub: bool,
    session_repo: Any,
    store: MessageStore,
    max_summary_chars: int,
) -> Any:
    from core.agents.tracker import SubagentCompletion

    output = ""
    truncated = False
    resumable = False
    if owned_sub:
        output, truncated = await _load_completed_output(
            sub_sid,
            session_repo=session_repo,
            store=store,
            max_chars=max_summary_chars,
        )
        resumable = await _subsession_has_messages(sub_sid, session_repo=session_repo, store=store)
    return SubagentCompletion(
        run_id=item.run_id,
        agent_id=agent_id,
        session_id=sub_sid,
        agent_name=agent_name,
        status="succeeded",
        output=output,
        truncated=truncated,
        resumable=resumable,
    )


async def _resolve_stopped_row(
    *,
    item: UnsettledSubagentLaunch,
    agent_id: str,
    agent_name: str,
    sub_sid: str,
    state: str,
    reason: str,
    owned_sub: bool,
    session_repo: Any,
    store: MessageStore,
) -> Any:
    from core.agents.tracker import SubagentCompletion

    if reason == _CANCELLED_BEFORE_START and sub_sid == f"web_sub_{item.run_id}":
        return SubagentCompletion(
            run_id=item.run_id,
            agent_id=agent_id,
            session_id=sub_sid,
            agent_name=agent_name,
            status="cancelled",
            error="cancelled while queued",
            resumable=False,
        )

    resumable = owned_sub and await _subsession_has_messages(
        sub_sid, session_repo=session_repo, store=store
    )
    normalized_status = "cancelled" if state == "cancelled" else "interrupted"
    if reason == _CANCELLED_BEFORE_START:
        display_reason = "cancelled while queued"
    else:
        display_reason = reason or normalized_status
    return SubagentCompletion(
        run_id=item.run_id,
        agent_id=agent_id,
        session_id=sub_sid,
        agent_name=agent_name,
        status=normalized_status,
        error=display_reason,
        resumable=resumable,
    )


def _resolve_agent_name(explicit_name: str, agent_id: str, agent_manager: Any) -> str:
    if explicit_name:
        return explicit_name
    if agent_manager is not None and hasattr(agent_manager, "resolve_agent_name"):
        try:
            resolved = str(agent_manager.resolve_agent_name(agent_id) or "").strip()
            if resolved:
                return resolved
        except Exception:
            pass
    return agent_id


async def _is_owned_subsession(
    sub_session_id: str,
    *,
    session_id: str,
    user_id: str,
    session_repo: Any,
) -> bool:
    if not sub_session_id or sub_session_id == session_id:
        return False
    if session_repo is not None and hasattr(session_repo, "find_by_id"):
        try:
            sub = await session_repo.find_by_id(as_chat_session_id(sub_session_id))
        except Exception:
            return False
        if sub is None:
            return False
        sub_user = str(getattr(sub, "user_id", "") or "").strip()
        sub_parent = str(getattr(sub, "parent_session_id", "") or "").strip()
        return bool(user_id and sub_user == user_id and session_id and sub_parent == session_id)
    return True


async def _subsession_has_messages(
    sub_session_id: str,
    *,
    session_repo: Any,
    store: MessageStore,
) -> bool:
    if session_repo is not None and hasattr(session_repo, "get_last_message_of_types"):
        try:
            msg = await session_repo.get_last_message_of_types(
                as_chat_session_id(sub_session_id),
                _SUBSESSION_PROGRESS_TYPES,
                for_display=True,
            )
            return msg is not None
        except TypeError:
            try:
                msg = await session_repo.get_last_message_of_types(
                    as_chat_session_id(sub_session_id),
                    _SUBSESSION_PROGRESS_TYPES,
                )
                return msg is not None
            except Exception:
                return False
        except Exception:
            return False
    try:
        rows = await store.list_for_session(sub_session_id, limit=1)
        return bool(rows)
    except Exception:
        return False


async def _load_completed_output(
    sub_session_id: str,
    *,
    session_repo: Any,
    store: MessageStore,
    max_chars: int,
) -> tuple[str, bool]:
    """Recover the final assistant reply from the latest run turn in *sub_session_id*.

    Stops at ``USER_INPUT`` (preventing cross-run leakage on resumed sub-sessions) and
    at non-side-channel ``TOOL_RESULT`` / ``tool_calls`` (matching ``runner.py`` so
    pre-tool narration is never surfaced as a final answer).
    """
    if session_repo is not None and hasattr(session_repo, "get_messages_of_types"):
        try:
            candidates = await session_repo.get_messages_of_types(
                as_chat_session_id(sub_session_id),
                _SUBSESSION_PROGRESS_TYPES,
                newest_first=True,
                limit=16,
            )
        except Exception:
            return "", False
    else:
        try:
            rows = await store.list_for_session(sub_session_id, limit=20)
            candidates = list(reversed(rows))
        except Exception:
            return "", False

    text = ""
    for msg in candidates:
        if is_superseded(msg):
            continue
        if msg.message_type == MessageType.USER_INPUT:
            break
        if msg.message_type == MessageType.TOOL_RESULT:
            if msg.tool_name != "todo_write":
                break
            continue
        if msg.message_type == MessageType.ASSISTANT_RESPONSE:
            if msg.tool_calls:
                break
            candidate = (msg.content or "").strip()
            if candidate:
                text = candidate
                break

    if not text:
        return "", False
    cap = max(500, int(max_chars))
    if len(text) <= cap:
        return text, False
    return text[:cap].rstrip() + "\n\n[... truncated ...]", True
