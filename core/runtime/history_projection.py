"""Unified server-side history & subagent run-state projector.

Single source of truth for turning persisted ``UnifiedMessage`` slices into
client-ready ``DisplayMessage`` dicts across BOTH:
- WS ``sync_messages`` (initial load / reconnect)
- REST ``GET /api/sessions/{id}/messages`` (older history pages & readonly view)
- REST ``GET /api/sessions/{id}/messages/{message_id}`` (single-message expand)

Design invariant (SSOT):
Async ``delegate`` persists a launch ``tool_result`` with ``status="running"`` in
``messages`` once and never mutates that historical row. Authoritative run state
lives in ``agent_runs`` (persistent SSOT) overlaid by live in-process execution
(``ActiveQueryRegistry`` / ``AgentManager``). Every read path projects that
authoritative state onto ``delegate`` / ``call_agent`` / ``call_subagent`` rows
so live streaming, F5 refresh, and scroll-up pagination all speak one contract.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from core.messages.models import (
    DisplayMessage,
    UnifiedMessage,
    is_user_visible,
    to_history_display,
)
from core.messages.models import MessageType as CoreMessageType
from core.session.ids import as_chat_session_id
from core.tools.metadata_index import tool_ui_role
from core.tools.remark import (
    pending_display_params,
    pending_tool_details,
    pending_tool_summary,
)

_DELEGATION_TOOLS = frozenset({"delegate", "call_agent", "call_subagent"})
_NON_TERMINAL_STATES = frozenset({"running", "pending", "queued", "start"})
_PROGRESS_MESSAGE_TYPES = (
    CoreMessageType.TOOL_CALL.value,
    CoreMessageType.TOOL_RESULT.value,
    CoreMessageType.ASSISTANT_RESPONSE.value,
    CoreMessageType.SYSTEM.value,
)


def canonical_subagent_status(state: Any) -> str:
    """Map DB/EventLog/live subagent states onto the 4 canonical UI statuses."""
    raw = str(state or "").strip().lower()
    if raw in _NON_TERMINAL_STATES:
        return "running"
    if raw in {"done", "succeeded", "completed"}:
        return "succeeded"
    if raw in {"failed", "error", "timed_out", "timeout"}:
        return "failed"
    if raw in {"cancelled", "canceled", "interrupted"}:
        return "cancelled"
    return "cancelled"


def is_non_terminal_subagent_status(state: Any) -> bool:
    return str(state or "").strip().lower() in _NON_TERMINAL_STATES


def _parse_tool_call_entry(raw: Any) -> tuple[str, str, dict[str, Any]] | None:
    """Extract ``(call_id, tool_name, parameters)`` from a stored tool_call entry."""
    if not isinstance(raw, dict):
        return None
    call_id = str(raw.get("id") or "").strip()
    fn = raw.get("function")
    if isinstance(fn, dict):
        tool_name = str(fn.get("name") or "").strip()
        raw_args = fn.get("arguments")
    else:
        tool_name = str(raw.get("name") or "").strip()
        raw_args = raw.get("parameters") if "parameters" in raw else raw.get("arguments")
    if not call_id or not tool_name:
        return None
    params: dict[str, Any] = {}
    if isinstance(raw_args, dict):
        params = raw_args
    elif isinstance(raw_args, str) and raw_args.strip():
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                params = parsed
        except json.JSONDecodeError:
            params = {}
    return call_id, tool_name, params


def _pending_tool_call_dicts(
    assistant_msg: UnifiedMessage,
    *,
    resolved_ids: set[str],
    tool_lookup: Callable[[str], Any] | None = None,
) -> list[dict[str, Any]]:
    """Synthesize canonical ``tool_call`` DisplayMessage dicts for unresolved calls."""
    if not assistant_msg.tool_calls:
        return []
    out: list[dict[str, Any]] = []
    for entry in assistant_msg.tool_calls:
        parsed = _parse_tool_call_entry(entry)
        if parsed is None:
            continue
        call_id, tool_name, params = parsed
        if call_id in resolved_ids:
            continue
        tool = tool_lookup(tool_name) if tool_lookup is not None else None
        if tool_ui_role(tool_name, tool=tool, parameters=params) not in {"standard", "meta_proxy"}:
            continue
        preview = pending_tool_summary(params)
        slim = pending_display_params(params)
        details = pending_tool_details(params)
        data: dict[str, Any] = {}
        if preview:
            data["summary"] = preview
        if details:
            data["details"] = details
            data.setdefault("prompt", details)
        if slim:
            data["tool_params"] = slim
        if tool_name == "tool_call":
            deferred_name = str(params.get("name") or "").strip()
            if deferred_name:
                data["deferred_tool"] = deferred_name
        out.append(
            DisplayMessage(
                id=f"pending_tc_{call_id}",
                session_id=assistant_msg.session_id,
                message_type=CoreMessageType.TOOL_CALL,
                display_content=preview,
                display_style="tool_call",
                is_error=False,
                message_index=assistant_msg.message_index,
                data=data,
                tool_call_id=call_id,
                tool_name=tool_name,
                created_at=assistant_msg.created_at.isoformat(),
            ).model_dump(mode="json")
        )
    return out


async def _is_session_actively_running(
    *,
    chat_id: str,
    active_queries: Any | None,
    agent_runs: Any | None,
) -> bool:
    if active_queries is not None and active_queries.get(chat_id) is not None:
        return True
    if agent_runs is not None and hasattr(agent_runs, "latest_for_session"):
        try:
            latest = await agent_runs.latest_for_session(chat_id)
        except Exception:
            latest = None
        if latest is not None and is_non_terminal_subagent_status(getattr(latest, "state", None)):
            return True
    return False


async def _synthesize_inflight_tool_calls(
    all_messages: Sequence[UnifiedMessage],
    *,
    chat_id: str,
    sessions: Any | None,
    agent_runs: Any | None,
    active_queries: Any | None,
    tool_lookup: Callable[[str], Any] | None = None,
) -> list[dict[str, Any]]:
    """Project unresolved tool_calls on the trailing assistant turn of a running session.

    Scans *all_messages* (including model-only skipped ``awaiting_user_input``
    tool_results) so protocol-paired skipped calls never re-synthesize as
    in-flight pending pills on reconnect.
    """
    last_asst_pos = -1
    for idx in range(len(all_messages) - 1, -1, -1):
        msg = all_messages[idx]
        if msg.message_type == CoreMessageType.ASSISTANT_RESPONSE and is_user_visible(msg):
            last_asst_pos = idx
            break
    if last_asst_pos < 0:
        return []

    resolved_ids: set[str] = set()
    for trailing in all_messages[last_asst_pos + 1 :]:
        if trailing.message_type in {
            CoreMessageType.USER_INPUT,
            CoreMessageType.COMPACTION_SUMMARY,
        }:
            return []
        if trailing.message_type == CoreMessageType.SYSTEM and trailing.is_error:
            return []
        if trailing.message_type == CoreMessageType.TOOL_RESULT and trailing.tool_call_id:
            resolved_ids.add(str(trailing.tool_call_id))

    if not await _is_session_actively_running(
        chat_id=chat_id,
        active_queries=active_queries,
        agent_runs=agent_runs,
    ):
        return []

    candidate = all_messages[last_asst_pos]
    if not candidate.tool_calls and sessions is not None and hasattr(sessions, "get_message"):
        try:
            full = await sessions.get_message(as_chat_session_id(chat_id), candidate.id)
        except Exception:
            full = None
        if full is not None and full.tool_calls:
            candidate = full
    return _pending_tool_call_dicts(candidate, resolved_ids=resolved_ids, tool_lookup=tool_lookup)


async def latest_subagent_progress_message(
    sessions: Any,
    run_id: str,
    *,
    session_id: str | None = None,
    is_running: bool = False,
) -> dict[str, Any] | None:
    """Single-row slim preview of the latest tool/assistant row in a sub-agent session."""
    target = (session_id or "").strip() or f"web_sub_{run_id}"
    try:
        sub_id = as_chat_session_id(target)
        try:
            message = await sessions.get_last_message_of_types(
                sub_id,
                _PROGRESS_MESSAGE_TYPES,
                for_display=True,
            )
        except TypeError:
            message = await sessions.get_last_message_of_types(
                sub_id,
                _PROGRESS_MESSAGE_TYPES,
            )
    except Exception:
        return None
    if message is None:
        return None
    if message.message_type == CoreMessageType.SYSTEM and not message.is_error:
        return None
    if is_running and message.message_type == CoreMessageType.ASSISTANT_RESPONSE:
        source = message
        if not source.tool_calls and hasattr(sessions, "get_message"):
            try:
                full = await sessions.get_message(sub_id, message.id)
            except Exception:
                full = None
            if full is not None and full.tool_calls:
                source = full
        pending = _pending_tool_call_dicts(source, resolved_ids=set())
        if pending:
            return pending[0]
    # Use slim to_history_display so multi-MB tool stdout never inflates sync_messages.
    return to_history_display(message).model_dump(mode="json")


def _extract_delegation_run_ids(item: dict[str, Any]) -> list[str]:
    if item.get("message_type") != CoreMessageType.TOOL_RESULT.value:
        return []
    if item.get("tool_name") not in _DELEGATION_TOOLS:
        return []
    data = item.get("data")
    if not isinstance(data, dict):
        return []
    found: list[str] = []
    runs = data.get("subagent_runs")
    if isinstance(runs, list):
        for ref in runs:
            if isinstance(ref, dict):
                rid = str(ref.get("run_id") or "").strip()
                if rid:
                    found.append(rid)
    top_rid = str(data.get("run_id") or "").strip()
    if top_rid and top_rid not in found:
        found.append(top_rid)
    return found


def _resolve_agent_name(
    agent_id: str,
    *,
    live_entry: dict[str, Any] | None,
    handle_info: dict[str, Any] | None,
    agent_manager: Any,
) -> str:
    if handle_info and str(handle_info.get("agent_name") or "").strip():
        return str(handle_info["agent_name"]).strip()
    if live_entry and str(live_entry.get("agent_name") or "").strip():
        return str(live_entry["agent_name"]).strip()
    if agent_manager is not None and hasattr(agent_manager, "resolve_agent_name"):
        try:
            resolved = str(agent_manager.resolve_agent_name(agent_id) or "").strip()
            if resolved:
                return resolved
        except Exception:
            pass
    return ""


async def project_history_messages(
    messages: Sequence[UnifiedMessage],
    *,
    chat_id: str,
    sessions: Any,
    agent_runs: Any | None = None,
    agent_manager: Any | None = None,
    active_queries: Any | None = None,
    event_log_summaries: dict[str, dict[str, Any]] | None = None,
    event_log_loader: Callable[[], Awaitable[dict[str, dict[str, Any]]]] | None = None,
    full_display: bool = False,
    is_single_instance: bool = True,
    include_pending_tools: bool = False,
    tool_lookup: Callable[[str], Any] | None = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Serialize visible messages and hydrate authoritative subagent run state.

    Returns ``(serialized_messages, projected_run_ids)`` where
    ``projected_run_ids`` is the set of subagent ``run_id``s whose authoritative
    state was applied directly onto an anchored delegation ``tool_result`` in
    this page.
    """
    visible = [item for item in messages if is_user_visible(item)]
    projector = DisplayMessage.from_unified if full_display else to_history_display
    serialized = [projector(item).model_dump(mode="json") for item in visible]
    if include_pending_tools and visible:
        pending_rows = await _synthesize_inflight_tool_calls(
            messages,
            chat_id=str(chat_id),
            sessions=sessions,
            agent_runs=agent_runs,
            active_queries=active_queries,
            tool_lookup=tool_lookup,
        )
        if pending_rows:
            serialized.extend(pending_rows)

    referenced_ids: list[str] = []
    for row in serialized:
        for rid in _extract_delegation_run_ids(row):
            if rid not in referenced_ids:
                referenced_ids.append(rid)
    if not referenced_ids:
        return serialized, set()

    active = active_queries.get(str(chat_id)) if active_queries is not None else None
    live_subagents: dict[str, dict[str, Any]] = (
        dict(getattr(active, "subagent_live", None) or {}) if active is not None else {}
    )
    live_handles: dict[str, dict[str, Any]] = {}
    if agent_manager is not None and hasattr(agent_manager, "active_runs_for_parent"):
        try:
            for item in agent_manager.active_runs_for_parent(str(chat_id)):
                rid = str(item.get("run_id") or "").strip()
                if rid:
                    live_handles[rid] = item
        except Exception:
            live_handles = {}

    db_runs: dict[str, Any] = {}
    if agent_runs is not None and hasattr(agent_runs, "find_by_ids"):
        try:
            db_runs = await agent_runs.find_by_ids(referenced_ids)
        except Exception:
            db_runs = {}

    ev_map: dict[str, dict[str, Any]] | None = (
        dict(event_log_summaries) if event_log_summaries is not None else None
    )
    # Lazily read legacy EventLog ONLY when a referenced run_id is absent from both
    # live in-process state and the authoritative agent_runs DB table.
    if ev_map is None and event_log_loader is not None:
        needs_legacy = any(
            rid not in db_runs and rid not in live_handles and rid not in live_subagents
            for rid in referenced_ids
        )
        if needs_legacy:
            try:
                ev_map = await event_log_loader()
            except Exception:
                ev_map = {}
    ev_map = ev_map or {}
    resolved_by_run: dict[str, dict[str, Any]] = {}
    projected_run_ids: set[str] = set()
    need_db_progress: list[tuple[str, str | None, bool]] = []

    for rid in referenced_ids:
        handle = live_handles.get(rid)
        live = live_subagents.get(rid)
        db_row = db_runs.get(rid)
        ev_row = ev_map.get(rid)

        status: str | None = None
        session_id = ""
        agent_id = ""

        # Priority 1: live terminal event wins immediately (even in the few ms before
        # the asyncio.Task exits or DB finish commits).
        live_status = (
            canonical_subagent_status(live.get("status"))
            if live is not None and live.get("status")
            else None
        )
        if live_status is not None and live_status != "running":
            status = live_status
            session_id = str(live.get("session_id") or "").strip()
            agent_id = str(live.get("agent_id") or "").strip()
        # Priority 2: live in-process asyncio handle is actively running.
        elif handle is not None:
            status = "running"
            session_id = str(handle.get("session_id") or "").strip()
            agent_id = str(handle.get("agent_id") or "").strip()

        # Priority 3: persistent DB SSOT (`agent_runs`).
        if db_row is not None:
            if not session_id:
                session_id = str(getattr(db_row, "session_id", "") or "").strip()
            if not agent_id:
                agent_id = str(getattr(db_row, "agent_id", "") or "").strip()
            if status is None:
                db_status = canonical_subagent_status(getattr(db_row, "state", None))
                if db_status == "running" and is_single_instance and active is None:
                    # Single-instance idle session cannot have a live worker task.
                    db_status = "cancelled"
                status = db_status

        # Priority 4: live non-terminal state only when no DB row exists yet.
        if status is None and live_status == "running" and active is not None:
            status = "running"
            if not session_id:
                session_id = str(live.get("session_id") or "").strip()
            if not agent_id:
                agent_id = str(live.get("agent_id") or "").strip()

        # Priority 5: legacy EventLog fallback for pre-0079 historical rows.
        if status is None and ev_row is not None:
            if not agent_id:
                agent_id = str(ev_row.get("agent_id") or "").strip()
            ev_status = canonical_subagent_status(ev_row.get("state"))
            if ev_status == "running" and is_single_instance and active is None:
                ev_status = "cancelled"
            status = ev_status

        if status is None:
            continue

        progress_msg: dict[str, Any] | None = None
        if status in {"running", "cancelled", "failed"}:
            if live is not None and isinstance(live.get("progress"), dict):
                progress_msg = dict(live["progress"])
            elif sessions is not None:
                need_db_progress.append((rid, session_id or None, status == "running"))

        agent_name = _resolve_agent_name(
            agent_id,
            live_entry=live,
            handle_info=handle,
            agent_manager=agent_manager,
        )
        resolved_by_run[rid] = {
            "status": status,
            "session_id": session_id,
            "agent_id": agent_id,
            "agent_name": agent_name,
            "progress_message": progress_msg,
        }
        projected_run_ids.add(rid)

    # Fetch DB sub-session preview rows concurrently instead of serially per card.
    if need_db_progress:
        previews = await asyncio.gather(
            *(
                latest_subagent_progress_message(sessions, rid, session_id=sid, is_running=running)
                for rid, sid, running in need_db_progress
            )
        )
        for (rid, _sid, _running), preview in zip(need_db_progress, previews, strict=False):
            if preview is not None and rid in resolved_by_run:
                resolved_by_run[rid]["progress_message"] = preview

    # Second pass: patch every delegation tool_result in place, including idle
    # unrecorded rows still frozen at "running" from pre-SSOT history.
    for row in serialized:
        run_ids = _extract_delegation_run_ids(row)
        if not run_ids:
            continue
        data = dict(row.get("data") or {})
        raw_refs = data.get("subagent_runs")
        refs: list[dict[str, Any]] = []
        if isinstance(raw_refs, list) and raw_refs:
            for item in raw_refs:
                if isinstance(item, dict):
                    refs.append(dict(item))
        else:
            top_rid = str(data.get("run_id") or "").strip()
            if top_rid:
                refs.append(
                    {
                        "run_id": top_rid,
                        "agent_id": str(data.get("agent_id") or ""),
                        "status": str(data.get("status") or ""),
                    }
                )

        was_async_launch = is_non_terminal_subagent_status(data.get("status")) or any(
            is_non_terminal_subagent_status(ref.get("status")) for ref in refs
        )
        if was_async_launch:
            data["async_launch"] = True

        for ref in refs:
            rid = str(ref.get("run_id") or "").strip()
            if not rid:
                continue
            info = resolved_by_run.get(rid)
            if info is not None:
                ref["status"] = info["status"]
                if info["agent_id"] and not ref.get("agent_id"):
                    ref["agent_id"] = info["agent_id"]
                if info["agent_name"]:
                    ref["agent_name"] = info["agent_name"]
                sid = info["session_id"]
                if sid and sid != f"web_sub_{rid}":
                    ref["session_id"] = sid
                if info["progress_message"] is not None:
                    ref["progress_message"] = info["progress_message"]
                else:
                    ref.pop("progress_message", None)
            elif is_non_terminal_subagent_status(ref.get("status")) and (
                is_single_instance and active is None and rid not in live_handles
            ):
                # Historical launch row with neither DB run nor EventLog entry on an
                # idle session must never stay frozen at "running".
                ref["status"] = "cancelled"
                projected_run_ids.add(rid)
            else:
                agent_name = _resolve_agent_name(
                    str(ref.get("agent_id") or ""),
                    live_entry=None,
                    handle_info=None,
                    agent_manager=agent_manager,
                )
                if agent_name and not ref.get("agent_name"):
                    ref["agent_name"] = agent_name

        if refs:
            data["subagent_runs"] = refs
        top_rid = str(data.get("run_id") or "").strip()
        if top_rid:
            top_ref = next((r for r in refs if r.get("run_id") == top_rid), None)
            if top_ref is not None:
                if top_ref.get("status"):
                    data["status"] = top_ref["status"]
                if top_ref.get("session_id"):
                    data["session_id"] = top_ref["session_id"]
                if top_ref.get("agent_name"):
                    data["agent_name"] = top_ref["agent_name"]
        row["data"] = data

    return serialized, projected_run_ids
