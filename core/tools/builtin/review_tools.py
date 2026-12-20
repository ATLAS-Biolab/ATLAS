"""Read-only tools for the research review companion session."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any
from uuid import uuid4

from core.messages.models import MessageType, UnifiedMessage, without_superseded
from core.session.ids import as_chat_session_id, is_user_facing_chat_session_id
from core.tools.base import ToolExecutionContext, ToolMetadata, ToolOutput, ToolServices

_REVIEW_READONLY_META = ToolMetadata(
    read_only=True,
    concurrency_safe=True,
    permission_tier="auto",
    timeout_seconds=30.0,
)
_REVIEW_SUBMIT_META = ToolMetadata(
    read_only=True,
    concurrency_safe=False,
    permission_tier="auto",
    timeout_seconds=30.0,
)

_DEFAULT_PAGE = 30
_MAX_PAGE = 50
_MAX_FIELD_CHARS = 8_000


def _source_session_id(ctx: ToolExecutionContext) -> str | None:
    raw = ctx.turn_identity.review_source_session_id
    if isinstance(raw, str) and is_user_facing_chat_session_id(raw):
        return raw
    return None


def _sessions_repo(ctx: ToolExecutionContext, bound: Any | None = None) -> Any | None:
    return bound if bound is not None else ctx.tool_services.session_repo


def _runs_repo(ctx: ToolExecutionContext, bound: Any | None = None) -> Any | None:
    return bound if bound is not None else ctx.tool_services.agent_runs


def _clip(text: str | None, *, limit: int = _MAX_FIELD_CHARS) -> str:
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…[truncated {len(text) - limit} chars]"


def _message_payload(message: UnifiedMessage) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": message.id,
        "message_index": message.message_index,
        "message_type": message.message_type.value
        if isinstance(message.message_type, MessageType)
        else str(message.message_type),
        "created_at": message.created_at.isoformat() if message.created_at else None,
    }
    if message.tool_name:
        payload["tool_name"] = message.tool_name
    if message.tool_call_id:
        payload["tool_call_id"] = message.tool_call_id
    if message.is_error:
        payload["is_error"] = True
    content = message.display_content or message.content
    if content:
        payload["content"] = _clip(content)
    if message.tool_params:
        payload["tool_params"] = _clip(
            message.tool_params
            if isinstance(message.tool_params, str)
            else json.dumps(message.tool_params, ensure_ascii=False)
        )
    if message.tool_result:
        payload["tool_result"] = _clip(message.tool_result)
    return payload


class SessionReadTool:
    """Page canonical messages from the bound source session (full tool fields)."""

    name = "session_read"
    metadata = _REVIEW_READONLY_META
    description = (
        "Read a page of the bound source session's canonical messages "
        "(including tool args and results). Read-only."
    )

    def __init__(self, *, session_repo: Any | None = None) -> None:
        self._session_repo = session_repo

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": f"Page size (default {_DEFAULT_PAGE}).",
                    "minimum": 1,
                    "maximum": _MAX_PAGE,
                },
                "before_index": {
                    "type": "integer",
                    "description": "Messages with message_index < value.",
                    "minimum": 0,
                },
                "after_index": {
                    "type": "integer",
                    "description": "Messages with message_index > value.",
                    "minimum": 0,
                },
            },
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        source_id = _source_session_id(ctx)
        sessions = _sessions_repo(ctx, self._session_repo)
        if not source_id or sessions is None:
            yield ToolOutput(
                summary="review source unavailable",
                details="No bound source session in this review context.",
                is_error=True,
            )
            return
        limit = max(1, min(int(parameters.get("limit") or _DEFAULT_PAGE), _MAX_PAGE))
        before = parameters.get("before_index")
        after = parameters.get("after_index")
        before_index = int(before) if before is not None else None
        after_index = int(after) if after is not None else None
        collected: list[UnifiedMessage] = []
        cursor = before_index
        while len(collected) < limit:
            batch = await sessions.get_messages(
                as_chat_session_id(source_id),
                limit=limit,
                before_index=cursor,
                for_display=False,
            )
            if not batch:
                break
            live = without_superseded(batch)
            if after_index is not None:
                live = [m for m in live if m.message_index > after_index]
            collected = live + collected
            next_cursor = batch[0].message_index
            if len(batch) < limit or (cursor is not None and next_cursor >= cursor):
                break
            if after_index is not None and next_cursor <= after_index + 1:
                break
            cursor = next_cursor
        messages = collected[-limit:]
        items = [_message_payload(m) for m in messages]
        oldest = items[0]["message_index"] if items else None
        newest = items[-1]["message_index"] if items else None
        body = json.dumps(
            {
                "source_session_id": source_id,
                "count": len(items),
                "oldest_index": oldest,
                "newest_index": newest,
                "messages": items,
            },
            ensure_ascii=False,
            indent=2,
        )
        yield ToolOutput(
            summary=f"read {len(items)} source messages",
            details=body,
            extra_data={
                "source_session_id": source_id,
                "count": len(items),
                "oldest_index": oldest,
                "newest_index": newest,
            },
        )


class SessionSearchTool:
    """Locate methods, numbers, citations, and paths in the source transcript."""

    name = "session_search"
    metadata = _REVIEW_READONLY_META
    description = (
        "Search the bound source session across user/assistant text, tool args, "
        "and results; returns matching messages. Read-only."
    )

    def __init__(self, *, session_repo: Any | None = None) -> None:
        self._session_repo = session_repo

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Case-insensitive substring.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": _MAX_PAGE,
                    "description": "Max matches (default 20).",
                },
                "before_index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Messages with message_index < value.",
                },
            },
            "required": ["query"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        source_id = _source_session_id(ctx)
        sessions = _sessions_repo(ctx, self._session_repo)
        query = str(parameters.get("query") or "").strip()
        if not source_id or sessions is None:
            yield ToolOutput(
                summary="review source unavailable",
                details="No bound source session in this review context.",
                is_error=True,
            )
            return
        if not query:
            yield ToolOutput(
                summary="missing query",
                details="query is required.",
                is_error=True,
            )
            return
        limit = int(parameters.get("limit") or 20)
        before = parameters.get("before_index")
        messages = without_superseded(
            await sessions.search_session_messages(
                as_chat_session_id(source_id),
                query=query,
                limit=limit,
                before_index=int(before) if before is not None else None,
            )
        )
        items = [_message_payload(m) for m in messages]
        body = json.dumps(
            {
                "source_session_id": source_id,
                "query": query,
                "count": len(items),
                "messages": items,
            },
            ensure_ascii=False,
            indent=2,
        )
        yield ToolOutput(
            summary=f"found {len(items)} matches for {query!r}",
            details=body,
            extra_data={"source_session_id": source_id, "query": query, "count": len(items)},
        )


class RunReadTool:
    """List or expand main-agent runs on the bound source session."""

    name = "run_read"
    metadata = _REVIEW_READONLY_META
    description = (
        "List main-agent runs of the bound source session, or expand a run's messages "
        "(tool calls, results, errors). Index only; missing records mean incomplete "
        "history. Read-only."
    )

    def __init__(
        self,
        *,
        session_repo: Any | None = None,
        agent_runs: Any | None = None,
    ) -> None:
        self._session_repo = session_repo
        self._agent_runs = agent_runs

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "run_id": {
                    "type": "string",
                    "description": "Expand this run; omit to list recent runs.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Max runs to list (default 20).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "List pagination offset.",
                },
            },
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        source_id = _source_session_id(ctx)
        sessions = _sessions_repo(ctx, self._session_repo)
        runs = _runs_repo(ctx, self._agent_runs)
        if not source_id or sessions is None or runs is None:
            yield ToolOutput(
                summary="review source unavailable",
                details="No bound source session or run index in this review context.",
                is_error=True,
            )
            return
        run_id = str(parameters.get("run_id") or "").strip()
        if not run_id:
            limit = int(parameters.get("limit") or 20)
            offset = int(parameters.get("offset") or 0)
            items = await runs.list_for_session(source_id, limit=limit, offset=offset)
            payload = [
                {
                    "run_id": item.run_id,
                    "state": item.state,
                    "trigger_source": item.trigger_source,
                    "started_at": item.started_at.isoformat() if item.started_at else None,
                    "ended_at": item.ended_at.isoformat() if item.ended_at else None,
                    "last_message_index": item.last_message_index,
                    "outcome_reason": item.outcome_reason or "",
                }
                for item in items
            ]
            body = json.dumps(
                {"source_session_id": source_id, "count": len(payload), "runs": payload},
                ensure_ascii=False,
                indent=2,
            )
            yield ToolOutput(
                summary=f"listed {len(payload)} runs",
                details=body,
                extra_data={"count": len(payload)},
            )
            return

        listed = await runs.list_for_session(source_id, limit=100, offset=0)
        target = next((item for item in listed if item.run_id == run_id), None)
        if target is None:
            yield ToolOutput(
                summary="run not found",
                details=f"No run {run_id} on source session {source_id}.",
                is_error=True,
            )
            return
        # Expand by message_index window ending at last_message_index.
        end = int(target.last_message_index or 0)
        window = await sessions.get_messages(
            as_chat_session_id(source_id),
            limit=80,
            before_index=end + 1 if end >= 0 else None,
            for_display=False,
        )
        # Keep messages belonging to this turn: from previous user_input through end.
        selected: list[UnifiedMessage] = []
        for message in reversed(window):
            if message.message_index > end:
                continue
            selected.append(message)
            if message.message_type == MessageType.USER_INPUT:
                break
        selected.reverse()
        items = [_message_payload(m) for m in selected]
        body = json.dumps(
            {
                "source_session_id": source_id,
                "run": {
                    "run_id": target.run_id,
                    "state": target.state,
                    "started_at": target.started_at.isoformat() if target.started_at else None,
                    "ended_at": target.ended_at.isoformat() if target.ended_at else None,
                    "last_message_index": target.last_message_index,
                    "outcome_reason": target.outcome_reason or "",
                },
                "messages": items,
            },
            ensure_ascii=False,
            indent=2,
        )
        yield ToolOutput(
            summary=f"expanded run {run_id} ({len(items)} messages)",
            details=body,
            extra_data={"run_id": run_id, "count": len(items)},
        )


MIN_EXCERPT_CHARS = 6
_EXCERPT = re.compile(r"「(.*?)」", re.DOTALL)
_ELLIPSIS = re.compile(r"\.{3,}")
_LINE_NUMBER = re.compile(r"(?m)^[ \t]*\d+\|")
_IGNORED = re.compile(r"[\s*`]+")
_FOLD = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'", "–": "-", "—": "-"})
_HAYSTACK_JOIN = "\x1f"


def _normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold().translate(_FOLD)
    return _IGNORED.sub("", folded)


def _string_leaves(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in _string_leaves(item)]
    if isinstance(value, list):
        return [leaf for item in value for leaf in _string_leaves(item)]
    return []


def _result_views(content: str) -> list[str]:
    """Raw output plus forms a model quotes from: JSON-unescaped, line-number-free."""
    views = [content]
    with suppress(ValueError):
        views.extend(_string_leaves(json.loads(content)))
    views.extend([_LINE_NUMBER.sub("", view) for view in views if _LINE_NUMBER.search(view)])
    return views


def _run_haystack(messages: list[UnifiedMessage]) -> str:
    """Normalized tool outputs of the current review run, excluding review_suggest."""
    start = 0
    for position, message in enumerate(messages):
        if message.message_type == MessageType.USER_INPUT:
            start = position
    parts: list[str] = []
    for message in messages[start:]:
        if message.message_type != MessageType.TOOL_RESULT:
            continue
        if message.tool_name == ReviewSuggestTool.name:
            continue
        content = message.tool_result or message.content or ""
        parts.extend(_normalize(view) for view in _result_views(content))
    return _HAYSTACK_JOIN.join(parts)


def _missing_excerpts(evidence: str, haystack: str) -> tuple[list[str], str | None]:
    """Excerpts not found in this run's tool outputs, or a reason the evidence is unusable."""
    excerpts = [item.strip() for item in _EXCERPT.findall(evidence) if item.strip()]
    if not excerpts:
        return [], "evidence has no 「…」 excerpt"
    missing: list[str] = []
    for excerpt in excerpts:
        segments = [s for s in _ELLIPSIS.split(_normalize(excerpt)) if s]
        if not segments or max(len(s) for s in segments) < MIN_EXCERPT_CHARS:
            return [], f"excerpt 「{excerpt}」 is shorter than {MIN_EXCERPT_CHARS} characters"
        if any(segment not in haystack for segment in segments):
            missing.append(excerpt)
    return missing, None


def _preview(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


class ReviewSuggestTool:
    """Record evidenced suggestions for the files under review."""

    name = "review_suggest"
    metadata = _REVIEW_SUBMIT_META
    description = (
        "Record all review suggestions once, alone, before the final reply. Atomic: "
        "any 「…」 excerpt in evidence failing verbatim match against this run's tool "
        "outputs rejects the whole batch."
    )

    def __init__(self, *, session_repo: Any | None = None) -> None:
        self._session_repo = session_repo

    def get_schema(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "suggestions": {
                    "type": "array",
                    "description": "Defects ordered by impact; pass [] if none.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "text": {
                                "type": "string",
                                "description": (
                                    "Formal review note: file defect, location "
                                    "(path/section/PMID/DOI/URL/quote), grounds, and "
                                    "required file fix."
                                ),
                            },
                            "evidence": {
                                "type": "string",
                                "description": (
                                    "Proof with >=1 verbatim 「…」 excerpt "
                                    f"(>={MIN_EXCERPT_CHARS} chars) from this run's tool outputs."
                                ),
                            },
                        },
                        "required": ["text", "evidence"],
                    },
                },
            },
            "required": ["suggestions"],
        }

    async def needs_permission(self, parameters: dict) -> bool:
        del parameters
        return False

    async def call(self, parameters: dict, ctx: ToolExecutionContext) -> AsyncIterator[ToolOutput]:
        raw = parameters.get("suggestions")
        if raw is None:
            raw = []
        if not isinstance(raw, list):
            yield ToolOutput(
                summary="invalid suggestions",
                details="suggestions must be an array.",
                is_error=True,
            )
            return
        entries: list[tuple[str, str]] = []
        problems: list[str] = []
        for number, entry in enumerate(raw, start=1):
            if not isinstance(entry, dict):
                problems.append(f"suggestion {number}: must be an object with text and evidence")
                continue
            text = str(entry.get("text") or "").strip()
            evidence = str(entry.get("evidence") or "").strip()
            if not text or not evidence:
                problems.append(f"suggestion {number}: text and evidence are both required")
                continue
            entries.append((text, evidence))
        if entries and not problems:
            problems = await self._verify_evidence(entries, ctx)
        if problems:
            yield ToolOutput(
                summary=f"rejected: {len(problems)} problem(s)",
                details=(
                    "No suggestions were recorded.\n"
                    + "\n".join(f"- {item}" for item in problems)
                    + "\nCopy each 「…」 excerpt character-for-character from a tool output "
                    "of this run (read the source first if needed), then resubmit the full list."
                ),
                is_error=True,
            )
            return
        items = [
            {"id": f"sug_{uuid4().hex[:12]}", "text": text, "evidence": evidence}
            for text, evidence in entries
        ]
        body = json.dumps({"suggestions": items}, ensure_ascii=False, indent=2)
        yield ToolOutput(
            summary=(
                f"recorded {len(items)} suggestion(s)" if items else "no suggestions this turn"
            ),
            details=body,
            extra_data={"suggestions": items, "review_suggestions": True},
        )

    async def _verify_evidence(
        self, entries: list[tuple[str, str]], ctx: ToolExecutionContext
    ) -> list[str]:
        sessions = _sessions_repo(ctx, self._session_repo)
        if sessions is None or not ctx.session_id:
            return ["review transcript unavailable; evidence cannot be verified"]
        messages = await sessions.get_messages(as_chat_session_id(str(ctx.session_id)))
        haystack = _run_haystack(messages)
        problems: list[str] = []
        for number, (_text, evidence) in enumerate(entries, start=1):
            missing, reason = _missing_excerpts(evidence, haystack)
            if reason is not None:
                problems.append(f"suggestion {number}: {reason}")
            for excerpt in missing:
                problems.append(
                    f"suggestion {number}: 「{_preview(excerpt)}」 not found in this run's "
                    "tool outputs"
                )
        return problems


def build_review_own_tools(services: ToolServices | None = None) -> list[Any]:
    session_repo = services.session_repo if services is not None else None
    agent_runs = services.agent_runs if services is not None else None
    return [
        SessionReadTool(session_repo=session_repo),
        SessionSearchTool(session_repo=session_repo),
        RunReadTool(session_repo=session_repo, agent_runs=agent_runs),
        ReviewSuggestTool(session_repo=session_repo),
    ]
