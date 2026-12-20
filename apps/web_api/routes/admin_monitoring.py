"""Admin monitoring routes — read-only trace view over existing core contracts.

Reuses ``SessionActivity`` (via ``activities_for_sessions``), ``AgentRun`` (``agent_runs``),
``UnifiedMessage`` slim history paging (``get_history_page(for_display=True)``), and
``UsageMeterService`` (``usage.counts``) instead of introducing a parallel schema.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from core.messages.compression.usage_anchor import USAGE_ANCHOR_META
from core.messages.history import HISTORY_PAGE_SIZE, HistoryPage
from core.messages.models import (
    FORK_CONTEXT_META,
    PERSONAL_MEMORY_META,
    PLUGIN_CONTEXT_META,
    SKILL_RESTORE_META,
    SUBAGENT_RESULT_META,
    SUBAGENT_WAIT_META,
    TODO_RESTORE_META,
    MessageType,
    UnifiedMessage,
    is_superseded,
    model_only_kind,
    preserves_empty_display,
    slim_delegation_refs,
)
from core.runtime.runs import AgentRun
from core.session.repository import redact_personal_memory, resolve_session_model_id
from core.usage.repository import empty_usage_counts
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from apps.web_api.auth_deps import require_admin
from apps.web_api.routes.sessions import (
    activities_for_sessions,
    resolve_session_or_subagent_alias,
)
from apps.web_api.runtime_view import runtime_state_payload

router = APIRouter(prefix="/api/auth/admin/monitoring", tags=["admin-monitoring"])

_PREVIEW_LIMIT = 240
# Non-internal user/assistant text stays readable in full on first paint (matching
# GET /api/sessions/{id}/messages); tool stdout, reasoning, and tool_params stay omitted.
_CONVERSATION_TEXT_LIMIT = 32_000
_HYDRATE_TEXT_LIMIT = 512_000
_HYDRATE_METADATA_LIMIT = 256_000
_RUN_PAGE_LIMIT = 100
_SLIM_META_KEYS: frozenset[str] = frozenset(
    {
        FORK_CONTEXT_META,
        SKILL_RESTORE_META,
        TODO_RESTORE_META,
        PERSONAL_MEMORY_META,
        PLUGIN_CONTEXT_META,
        SUBAGENT_RESULT_META,
        SUBAGENT_WAIT_META,
        "source",
        "superseded",
        "model_id",
        "vision_model_id",
        "finish_reason",
        "duration_ms",
        "usage",
        "subagent",
        "is_subagent",
        "subagent_runs",
        "reasoning_omitted",
    }
)
_SLIM_DATA_KEYS: frozenset[str] = frozenset(
    {
        "deferred_tool",
        "run_id",
        "agent_id",
        "session_id",
        "status",
        "subagent_runs",
    }
)
_SLIM_SILENT_DROP_KEYS: frozenset[str] = frozenset({"data", USAGE_ANCHOR_META, "reasoning_content"})
_HYDRATE_PROTECTED_META_KEYS: frozenset[str] = _SLIM_META_KEYS - {"subagent_runs"}


def _get_container(request: Request):
    return request.app.state.container


def _serialize_run(run: AgentRun) -> dict[str, Any]:
    """Single REST shape for ``AgentRun`` across list and detail monitoring views."""
    duration_ms: int | None = None
    if run.ended_at is not None:
        duration_ms = max(0, int((run.ended_at - run.started_at).total_seconds() * 1000))
    return {
        "run_id": run.run_id,
        "session_id": run.session_id,
        "kind": run.kind,
        "agent_id": run.agent_id,
        "parent_run_id": run.parent_run_id,
        "parent_session_id": run.parent_session_id,
        "state": run.state,
        "trigger_source": run.trigger_source,
        "started_at": run.started_at.isoformat(),
        "ended_at": run.ended_at.isoformat() if run.ended_at is not None else None,
        "duration_ms": duration_ms,
        "elapsed_seconds": round(run.elapsed_seconds(), 1),
        "outcome_reason": run.outcome_reason,
        "user_message_id": run.user_message_id,
        "last_message_index": run.last_message_index,
    }


def _copy_metadata(raw: dict[str, Any]) -> dict[str, Any]:
    copied = dict(raw)
    nested = copied.get("data")
    if isinstance(nested, dict):
        copied["data"] = dict(nested)
    return copied


def _copy_tool_calls(raw: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    if not raw:
        return None
    out: list[dict[str, Any]] = []
    for call in raw:
        if isinstance(call, dict):
            entry = dict(call)
            fn = entry.get("function")
            if isinstance(fn, dict):
                entry["function"] = dict(fn)
            out.append(entry)
    return out


def _compact_preview(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= _PREVIEW_LIMIT:
        return collapsed
    return collapsed[:_PREVIEW_LIMIT] + "…"


def _slim_subagent_refs_in_place(container_dict: dict[str, Any]) -> bool:
    raw = container_dict.get("subagent_runs")
    if not isinstance(raw, list):
        return False
    refs = slim_delegation_refs(container_dict, None, "")
    if refs:
        changed = refs != raw
        container_dict["subagent_runs"] = refs
        return changed
    container_dict.pop("subagent_runs", None)
    return True


def _json_byte_len(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8"))


def _cap_metadata(meta: dict[str, Any], limit: int) -> tuple[dict[str, Any], bool]:
    """Bound hydrated ``metadata`` byte size while keeping telemetry/routing fields."""
    if not meta:
        return meta, False
    candidates: list[tuple[int, bool, str]] = []
    # 逐项计一次字节数，避免对超大 metadata 整块重复 json.dumps。
    total = 2
    data = meta.get("data")
    for key, value in meta.items():
        if key == "data" and isinstance(value, dict):
            total += len(key.encode("utf-8")) + 6
            for sub_key, sub_val in value.items():
                size = _json_byte_len(sub_val)
                total += len(sub_key.encode("utf-8")) + size + 4
                if sub_key not in _SLIM_DATA_KEYS or sub_key == "subagent_runs":
                    candidates.append((size, True, sub_key))
            continue
        size = _json_byte_len(value)
        total += len(key.encode("utf-8")) + size + 4
        if key not in _HYDRATE_PROTECTED_META_KEYS:
            candidates.append((size, False, key))
    if total <= limit:
        return meta, False
    out = dict(meta)
    data_copy = dict(data) if isinstance(data, dict) else None
    if data_copy is not None:
        out["data"] = data_copy
    candidates.sort(reverse=True)
    for size, in_data, key in candidates:
        if total <= limit:
            break
        target = data_copy if in_data and data_copy is not None else out
        if key == "subagent_runs":
            _slim_subagent_refs_in_place(target)
            new_size = _json_byte_len(target[key]) if key in target else 0
        else:
            stub = {"_truncated": True, "_original_bytes": size}
            target[key] = stub
            new_size = _json_byte_len(stub)
        total = total - size + new_size
    if _json_byte_len(out) > limit:
        minimal = {
            k: v
            for k, v in out.items()
            if k in {"model_id", "vision_model_id", "finish_reason", "duration_ms"}
        }
        minimal["_truncated"] = True
        minimal["_original_bytes"] = total
        return minimal, True
    return out, True


def _slim_admin_item(
    item: dict[str, Any], message_type: MessageType, *, is_internal: bool
) -> dict[str, Any]:
    meta = item["metadata"]
    item["preview"] = _compact_preview(str(item["display_content"] or item["content"] or ""))
    full_content = str(item["content"] or "")
    raw_disp = str(item["display_content"] or "")
    keep_conversation = not is_internal and message_type in (
        MessageType.USER_INPUT,
        MessageType.ASSISTANT_RESPONSE,
    )
    text_limit = _CONVERSATION_TEXT_LIMIT if keep_conversation else _PREVIEW_LIMIT
    body_omitted = message_type == MessageType.TOOL_RESULT or len(full_content) > text_limit
    disp_truncated = len(raw_disp) > text_limit
    item["content_omitted"] = body_omitted or disp_truncated
    item["content"] = "" if body_omitted else full_content
    if disp_truncated:
        item["display_content"] = raw_disp[:text_limit] + "…"
    item["tool_params"] = None
    item["tool_result"] = None
    item["tool_calls"] = None
    item["reasoning_content"] = None

    dropped = any(key not in _SLIM_META_KEYS and key not in _SLIM_SILENT_DROP_KEYS for key in meta)
    kept = {key: value for key, value in meta.items() if key in _SLIM_META_KEYS}
    if _slim_subagent_refs_in_place(kept):
        dropped = True
    nested_data = meta.get("data")
    if isinstance(nested_data, dict):
        if any(key not in _SLIM_DATA_KEYS for key in nested_data):
            dropped = True
        kept_data = {key: value for key, value in nested_data.items() if key in _SLIM_DATA_KEYS}
        if _slim_subagent_refs_in_place(kept_data):
            dropped = True
        if kept_data:
            kept["data"] = kept_data
    item["metadata"] = kept
    # tool_result rows may also have had metadata.data stripped in SQL before reaching Python.
    item["metadata_omitted"] = dropped or message_type == MessageType.TOOL_RESULT
    return item


def _hydrate_admin_item(item: dict[str, Any]) -> dict[str, Any]:
    meta = item["metadata"]
    reasoning_val = meta.pop("reasoning_content", None)
    item["reasoning_content"] = (
        reasoning_val if isinstance(reasoning_val, str) and reasoning_val.strip() else None
    )
    if item["tool_result"] == item["content"]:
        item["tool_result"] = None
    nested_data = meta.get("data")
    if isinstance(nested_data, dict):
        if item["tool_params"] is not None and "tool_params" in nested_data:
            nested_data.pop("tool_params", None)
        elif item["tool_params"] is None and nested_data.get("tool_params") is not None:
            raw_tp = nested_data.pop("tool_params")
            item["tool_params"] = (
                raw_tp if isinstance(raw_tp, str) else json.dumps(raw_tp, ensure_ascii=False)
            )
    item["preview"] = _compact_preview(str(item["display_content"] or item["content"] or ""))
    text_truncated = False
    for field in ("content", "display_content", "tool_result"):
        val = item.get(field)
        if isinstance(val, str) and len(val) > _HYDRATE_TEXT_LIMIT:
            item[field] = val[:_HYDRATE_TEXT_LIMIT] + "\n… [truncated]"
            text_truncated = True
    capped_meta, meta_truncated = _cap_metadata(meta, _HYDRATE_METADATA_LIMIT)
    item["metadata"] = capped_meta
    item["content_omitted"] = False
    item["metadata_omitted"] = False
    item["content_truncated"] = text_truncated
    item["metadata_truncated"] = meta_truncated
    return item


def _serialize_admin_message(
    msg: UnifiedMessage,
    *,
    slim: bool,
    has_tool_calls: bool,
) -> dict[str, Any]:
    metadata = _copy_metadata(msg.metadata)
    keep_empty = preserves_empty_display(msg.message_type, metadata)
    display_content = msg.display_content if keep_empty else (msg.display_content or msg.content)
    item: dict[str, Any] = {
        "id": msg.id,
        "session_id": msg.session_id,
        "message_type": msg.message_type.value,
        "content": msg.content,
        "display_content": display_content,
        "tool_name": msg.tool_name,
        "tool_params": msg.tool_params,
        "tool_result": msg.tool_result,
        "tool_call_id": msg.tool_call_id,
        "tool_calls": _copy_tool_calls(msg.tool_calls),
        "display_style": msg.display_style or "default",
        "is_error": bool(msg.is_error),
        "llm_mode": msg.llm_mode,
        "original_role": msg.original_role,
        "metadata": metadata,
        "message_index": int(msg.message_index),
        "llm_call_seq": int(msg.llm_call_seq),
        "created_at": msg.created_at.isoformat(),
    }
    if not slim:
        item["content_parts"] = [part.model_dump(mode="json") for part in msg.content_parts]
    # 个人记忆脱敏必须在裁剪预览与返回前执行，同时覆盖 content_parts。
    redact_personal_memory(item)

    meta = item["metadata"]
    internal_kind = model_only_kind(meta)
    if internal_kind is None and meta.get("source") == "run_inbox":
        internal_kind = "run_inbox"
    elif internal_kind is None and msg.message_type == MessageType.VISION_ANALYSIS:
        internal_kind = "vision_analysis"
    superseded = is_superseded(msg)
    raw_reasoning = meta.get("reasoning_content")
    images = msg.images()
    item["has_tool_calls"] = bool(has_tool_calls)
    item["has_reasoning"] = bool(meta.get("reasoning_omitted")) or (
        isinstance(raw_reasoning, str) and bool(raw_reasoning.strip())
    )
    item["has_images"] = bool(images)
    item["image_count"] = len(images)
    item["is_superseded"] = superseded
    item["internal_kind"] = internal_kind
    item["is_turn_start"] = (
        msg.message_type == MessageType.USER_INPUT and not superseded and internal_kind is None
    )
    item["hydrated"] = not slim
    return (
        _slim_admin_item(item, msg.message_type, is_internal=internal_kind is not None)
        if slim
        else _hydrate_admin_item(item)
    )


def _page_assistant_model_id(messages: list[UnifiedMessage]) -> str | None:
    for msg in reversed(messages):
        if msg.message_type == MessageType.ASSISTANT_RESPONSE and not is_superseded(msg):
            mid = str(msg.metadata.get("model_id") or "").strip()
            if mid:
                return mid
    return None


async def _usage_for_sessions(container: Any, session_ids: list[str]) -> dict[str, dict[str, int]]:
    usage_meter = getattr(container, "usage_meter", None)
    if usage_meter is None:
        return {}
    return await usage_meter.summaries_by_sessions(session_ids)


async def _usage_for_session(container: Any, session_id: str) -> dict[str, Any]:
    usage_meter = getattr(container, "usage_meter", None)
    if usage_meter is None:
        return {"session_id": session_id, **empty_usage_counts(), "models": []}
    return await usage_meter.summary_by_session(session_id)


async def _load_session_header(
    container: Any,
    resolved_sid: str,
    session: Any,
    page: HistoryPage,
) -> dict[str, Any]:
    sessions = container.sessions
    agent_runs = container.agent_runs
    page_model_id = _page_assistant_model_id(page.messages)

    async def _noop(value: Any) -> Any:
        return value

    (
        owner,
        prefs,
        runs_raw,
        sub_runs,
        review_sessions,
        usage,
        fallback_models,
    ) = await asyncio.gather(
        container.users.find_by_id(session.user_id) if session.user_id else _noop(None),
        sessions.get_preferences(resolved_sid),
        agent_runs.list_for_session(resolved_sid, limit=_RUN_PAGE_LIMIT),
        agent_runs.list_for_parent_session(resolved_sid, limit=_RUN_PAGE_LIMIT),
        sessions.list_reviews_for_source(resolved_sid, user_id=None)
        if session.parent_session_id is None
        and not resolved_sid.startswith(("web_sub_", "web_review_", "web_coord_"))
        else _noop([]),
        _usage_for_session(container, resolved_sid),
        sessions.latest_assistant_model_ids([resolved_sid])
        if page_model_id is None and page.has_more
        else _noop({}),
    )

    run_count = len(runs_raw)
    subagent_count = len(sub_runs)
    if run_count == _RUN_PAGE_LIMIT or subagent_count == _RUN_PAGE_LIMIT:
        summary = (await agent_runs.summarize_for_sessions([resolved_sid])).get(resolved_sid)
        if summary is not None:
            run_count = summary.run_count
            subagent_count = summary.subagent_count

    review_ids = [str(rev.id) for rev in review_sessions]
    latest_states: dict[str, tuple[str, str]] | None = None
    if not review_ids:
        latest_states = {resolved_sid: (runs_raw[0].state, runs_raw[0].run_id)} if runs_raw else {}
    activities = await activities_for_sessions(
        container, [resolved_sid, *review_ids], latest_states=latest_states
    )
    activity, _ = activities.get(resolved_sid, ("idle", ""))
    locked_model_id = str(prefs.get("model_override") or "").strip() or None
    last_model_id = page_model_id or fallback_models.get(resolved_sid)
    active = container.active_queries.get(resolved_sid)

    return {
        "session": {
            "id": str(session.id),
            "user_id": session.user_id,
            "kind": session.kind,
            "username": owner.username if owner is not None else "",
            "nickname": owner.nickname if owner is not None else "",
            "title": session.title,
            "project_id": session.project_id,
            "parent_session_id": session.parent_session_id,
            "model_id": resolve_session_model_id(last_model_id, locked_model_id),
            "locked_model_id": locked_model_id,
            "activity": activity,
            "runtime_state": runtime_state_payload(active),
            "created_at": session.created_at.isoformat(),
            "updated_at": session.updated_at.isoformat(),
        },
        "runs": [_serialize_run(run) for run in reversed(runs_raw)],
        "subagent_runs": [_serialize_run(run) for run in sub_runs],
        "run_count": run_count,
        "subagent_count": subagent_count,
        "reviews": [
            {
                "id": str(rev.id),
                "title": rev.title,
                "activity": activities.get(str(rev.id), ("idle", ""))[0],
                "created_at": rev.created_at.isoformat(),
                "updated_at": rev.updated_at.isoformat(),
            }
            for rev in review_sessions
        ],
        "usage": usage,
    }


@router.get("/sessions")
async def list_all_sessions(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    q: str = Query("", max_length=100),
    kind: str | None = Query(None, pattern="^(chat|assistant)$"),
    state: str | None = Query(None, pattern="^(running|done|failed|cancelled|interrupted|idle)$"),
    container=Depends(_get_container),
    _admin=Depends(require_admin),
) -> dict[str, Any]:
    """平台级会话列表（跨用户，管理员视角；复用 ``SessionActivity`` / ``AgentRun`` / ``usage``）。"""
    del _admin
    items, total = await container.sessions.list_all_sessions(
        limit=limit, offset=offset, query=q, kind=kind, state=state
    )
    if not items:
        return {"items": [], "total": total}
    page_ids = [str(row["id"]) for row in items]
    run_summaries, usage_summaries = await asyncio.gather(
        container.agent_runs.summarize_for_sessions(page_ids),
        _usage_for_sessions(container, page_ids),
    )
    latest_states = {
        sid: (summary.latest_run.state, summary.latest_run.run_id)
        for sid, summary in run_summaries.items()
        if summary.latest_run is not None
    }
    activities = await activities_for_sessions(container, page_ids, latest_states=latest_states)
    for row in items:
        sid = str(row["id"])
        activity, _ = activities.get(sid, ("idle", ""))
        summary = run_summaries.get(sid)
        row["activity"] = activity
        row["run_count"] = summary.run_count if summary is not None else 0
        row["subagent_count"] = summary.subagent_count if summary is not None else 0
        row["latest_run"] = (
            _serialize_run(summary.latest_run)
            if summary is not None and summary.latest_run is not None
            else None
        )
        row["usage"] = usage_summaries.get(sid) or empty_usage_counts()
    return {"items": items, "total": total}


@router.get("/sessions/{session_id}/messages")
async def get_session_messages(
    session_id: str,
    limit: int = Query(200, ge=1, le=HISTORY_PAGE_SIZE),
    before_index: int | None = Query(None, ge=0),
    container=Depends(_get_container),
    _admin=Depends(require_admin),
) -> dict[str, Any]:
    """按最新窗口分页返回 slim 消息（与 ``/api/sessions/{id}/messages`` 同契约），首屏附 run/review/usage。"""
    del _admin
    sessions = container.sessions
    resolved_id, session = await resolve_session_or_subagent_alias(
        session_id,
        sessions=sessions,
        agent_runs=container.agent_runs,
    )
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    resolved_sid = str(resolved_id)
    page = await sessions.get_history_page(
        resolved_id,
        limit=limit,
        before_index=before_index,
        for_display=True,
        drop_tool_data=True,
    )
    tc_candidates = [
        msg.id
        for msg in page.messages
        if msg.message_type in (MessageType.ASSISTANT_RESPONSE, MessageType.TOOL_CALL)
    ]
    tc_ids = await sessions.message_ids_with_tool_calls(resolved_sid, tc_candidates)
    payload: dict[str, Any] = {
        "items": [
            _serialize_admin_message(msg, slim=True, has_tool_calls=msg.id in tc_ids)
            for msg in page.messages
        ],
        "total": page.total,
        "has_more": page.has_more,
        "oldest_index": page.oldest_index,
    }
    if before_index is None:
        payload.update(await _load_session_header(container, resolved_sid, session, page))
    return payload


@router.get("/sessions/{session_id}/messages/{message_id}")
async def get_session_message(
    session_id: str,
    message_id: str,
    container=Depends(_get_container),
    _admin=Depends(require_admin),
) -> dict[str, Any]:
    """按需水合单条完整消息（含 ``reasoning_content``、``tool_params``、``content_parts``、脱敏）。"""
    del _admin
    sessions = container.sessions
    resolved_id, session = await resolve_session_or_subagent_alias(
        session_id,
        sessions=sessions,
        agent_runs=container.agent_runs,
    )
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    message = await sessions.get_message(resolved_id, message_id)
    if message is None:
        raise HTTPException(status_code=404, detail="message not found")
    return _serialize_admin_message(
        message,
        slim=False,
        has_tool_calls=bool(message.tool_calls),
    )
