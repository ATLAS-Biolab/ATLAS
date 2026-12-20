"""Current-session activity for the open transcript.

One status, persisted by the latest ``agent_runs`` row plus an unanswered
interactive card. Opening the session does not clear it; the next user
message starts a new run and replaces it. Not an unread bit.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from core.messages.models import (
    JOB_CALLBACK_SOURCE,
    MessageType,
    UnifiedMessage,
    is_model_only_metadata,
    is_superseded,
)
from core.messages.run_errors import RUN_ERROR_SOURCE
from core.runtime.models import AgentRunState
from core.session.ids import as_chat_session_id

ASK_USER_UI_KIND = "feedback.form"

# Historical interactive chat_ui kinds retained read-only so old persisted
# sessions paused on legacy cards still resolve ``needs_answer`` cleanly.
_LEGACY_INTERACTIVE_UI_KINDS: frozenset[str] = frozenset(
    {
        "feedback.quick_pick",
        "feedback.multi_select",
        "feedback.confirm",
        "feedback.text_input",
        "feedback.date_input",
        "feedback.date_range",
        "workflow.node_editor",
    }
)


def is_interactive_kind(kind: str) -> bool:
    """Return True when a persisted UI card kind awaits a user answer."""
    return kind == ASK_USER_UI_KIND or kind in _LEGACY_INTERACTIVE_UI_KINDS


SessionActivity = Literal[
    "idle",
    "running",
    "needs_answer",
    "needs_auth",
    "done",
    "failed",
    "cancelled",
    "interrupted",
]


def resolve_session_activity(
    *,
    run_state: str | None,
    pending_permission: bool,
    pending_ui_kind: str | None,
) -> SessionActivity:
    """Pick the one status the open session should show.

    Permission wins over a still-running turn (the run does not stop to ask).
    A failed, stopped, or interrupted run wins over a leftover card. Waiting
    is only the unanswered card of a turn that ended cleanly.
    """
    if pending_permission:
        return "needs_auth"
    if AgentRunState.is_active(run_state):
        return "running"
    if run_state == "failed":
        return "failed"
    if run_state == "cancelled":
        return "cancelled"
    if run_state == "interrupted":
        return "interrupted"
    if pending_ui_kind and is_interactive_kind(pending_ui_kind):
        return "needs_answer"
    if run_state == "done":
        return "done"
    return "idle"


def _opted_out_of_await_input(metadata: dict) -> bool:
    if metadata.get("await_input") is False:
        return True
    data = metadata.get("data")
    return isinstance(data, dict) and data.get("await_input") is False


def _breaks_pending_interactive_scan(
    message_type: str,
    metadata: dict,
    *,
    is_error: bool = False,
) -> bool:
    """True when this row closes any older unanswered interactive card."""
    if message_type == MessageType.USER_INPUT.value:
        return not is_model_only_metadata(metadata)
    if message_type == MessageType.SYSTEM.value:
        if metadata.get("source") in {JOB_CALLBACK_SOURCE, RUN_ERROR_SOURCE}:
            return True
        if is_error:
            return True
    return False


def pending_interactive_message(messages: Sequence[UnifiedMessage]) -> UnifiedMessage | None:
    """Latest unanswered interactive card, if no real user reply / wake / run error follows it."""
    for message in reversed(messages):
        if is_superseded(message) or message.metadata.get("fork_source_message_id"):
            continue
        if _breaks_pending_interactive_scan(
            message.message_type.value,
            message.metadata,
            is_error=message.is_error,
        ):
            return None
        if _opted_out_of_await_input(message.metadata):
            continue
        kind = _ui_kind(message)
        if kind and is_interactive_kind(kind):
            return message
    return None


def has_pending_interactive_card(messages: Sequence[UnifiedMessage]) -> bool:
    """True when the session is currently awaiting user input on an interactive card."""
    return pending_interactive_message(messages) is not None


async def session_has_pending_interactive_card(sessions: Any, session_id: str) -> bool:
    """Check whether *session_id* currently ends on an unanswered interactive card."""
    get_messages = getattr(sessions, "get_messages", None)
    if not callable(get_messages):
        return False
    try:
        recent = await get_messages(as_chat_session_id(session_id), limit=20)
    except Exception:  # noqa: BLE001 — fail open if session store lacks history
        return False
    return has_pending_interactive_card(recent)


def pending_interactive_kind(messages: Sequence[UnifiedMessage]) -> str | None:
    """Kind of an interactive card newer than the last real user reply."""
    message = pending_interactive_message(messages)
    return _ui_kind(message) if message is not None else None


def pending_interactive_kind_from_rows(
    rows_desc: list[tuple[str, str | dict | None]],
) -> str | None:
    """Fast path of ``pending_interactive_kind`` over raw ``(message_type, metadata)`` rows.

    Expects ``rows_desc`` ordered newest-first (``message_index DESC``) so scanning
    stops immediately at the first real ``user_input`` without instantiating Pydantic models.
    """
    import json

    for message_type, raw_meta in rows_desc:
        if isinstance(raw_meta, dict):
            meta = raw_meta
        elif not raw_meta or raw_meta == "{}":
            meta = {}
        else:
            try:
                parsed = json.loads(raw_meta)
                meta = parsed if isinstance(parsed, dict) else {}
            except (TypeError, ValueError):
                meta = {}
        if isinstance(meta.get("superseded"), dict) or meta.get("fork_source_message_id"):
            continue
        if _breaks_pending_interactive_scan(message_type, meta):
            return None
        if _opted_out_of_await_input(meta):
            continue
        kind = _ui_kind_from_meta(meta)
        if kind and is_interactive_kind(kind):
            return kind
    return None


def _ui_kind(message: UnifiedMessage) -> str | None:
    return _ui_kind_from_meta(message.metadata)


def _ui_kind_from_meta(metadata: dict) -> str | None:
    kind = _kind_of(metadata.get("ui"))
    if kind:
        return kind
    data = metadata.get("data")
    if isinstance(data, dict):
        return _kind_of(data.get("ui"))
    return None


def _kind_of(ui: object) -> str | None:
    if not isinstance(ui, dict):
        return None
    kind = ui.get("kind")
    if isinstance(kind, str) and kind:
        return kind
    return None
