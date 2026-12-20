"""Canonical persistence for user- and LLM-safe run-terminating errors.

Single contract across ALL agent types (main chat, personal assistant, subagents,
job_wake turns, review mode) and interrupted-run recovery:

- Persists one ``UnifiedMessage`` with ``message_type=MessageType.SYSTEM``,
  ``display_style=DisplayStyle.ERROR.value``, ``is_error=True``, and
  ``metadata={"source": "run_error", "data": {"error_code": ..., "run_id": ...}}``.
- **No platform internals in user transcripts**: never writes Python exception
  class names, raw ``str(exc)``, upstream HTTP bodies/status codes, host paths,
  or infra jargon (e.g. ``process_restart`` / ``heartbeat_expired``) into
  ``messages``. Full ops forensics stay in server logs and ``agent_runs.outcome_reason``.
- Never stores structured fields under ``data["details"]`` (which ``to_history_display``
  strips on slim history restore).
- Mapped to wire ``role="user"`` in all LLM protocol adapters so next-turn models
  see why the previous run stopped without mid-conversation system 400s or prompt
  injection privilege escalation.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from core.auth.permissions import TurnAuthRevokedError
from core.llm.errors import (
    ModelInputModalityUnsupportedError,
    NoModelAvailableError,
    VisionAnalysisFailedError,
    VisionModelUnavailableError,
)
from core.llm.personal import ModelAccessError
from core.messages.compression import ContextOverBudgetError
from core.messages.context import MessageContext
from core.messages.models import DisplayStyle, MessageType, UnifiedMessage
from core.messages.sanitize import strip_null_bytes
from core.messages.store import MessageStore
from core.prompts.directives import wrap_system_reminder

logger = logging.getLogger(__name__)

RUN_ERROR_SOURCE = "run_error"

_MAX_SUMMARY_CHARS = 240

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization / Bearer tokens
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer [REDACTED]"),
    # Common provider API keys (OpenAI/Anthropic/Google/AWS/etc.)
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}"), "[REDACTED_KEY]"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{16,}"), "[REDACTED_KEY]"),
    (re.compile(r"\bya29\.[A-Za-z0-9._-]{16,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_KEY]"),
    # Query parameters / key=value secrets
    (
        re.compile(r"(?i)([?&](?:api_?key|token|key|secret|password|auth)=)[^&\s'\"]+"),
        r"\1[REDACTED]",
    ),
    (
        re.compile(
            r"(?i)(\b(?:api_?key|authorization|x-api-key|secret|password|access_token)\s*[:=]\s*)"
            r"['\"]?[^\s,'\";]{6,}['\"]?"
        ),
        r"\1[REDACTED]",
    ),
    # Embedded credentials in URLs (scheme://user:pass@host)
    (re.compile(r"(https?://)[^/\s@]+:[^/\s@]+@"), r"\1[REDACTED]@"),
    # Absolute host filesystem paths (macOS / Linux deployment roots)
    (
        re.compile(r"(?<!\w)/(?:Users|home|var|opt|srv|root|etc|private|mnt|data)/[^\s'\",;:)]+"),
        "[host-path]",
    ),
)

_DEFAULT_SUMMARIES: dict[str, str] = {
    "context_over_budget": "Context exceeded the model window limit.",
    "llm_api_error": "Model service request failed.",
    "model_unavailable": "Selected model is currently unavailable.",
    "no_llm_credentials": "No model credentials are configured on this platform yet.",
    "no_model_available": "No available model could serve this request.",
    "account_disabled": "Account access is no longer active; turn stopped.",
    "project_access_revoked": "Project write access was revoked; turn stopped.",
    "model_input_modality_unsupported": "Selected model does not support this input modality.",
    "vision_model_unavailable": "No image-capable model is available.",
    "vision_analysis_failed": "Image analysis failed.",
    "vision_analysis_timeout": "Image analysis timed out.",
    "run_interrupted": "This turn was interrupted before completing.",
    "subagent_timeout": "Subagent timed out due to inactivity.",
    "run_timeout": "This turn timed out before completing.",
    "query_failed": "This turn stopped due to an unexpected error.",
}


@dataclass(frozen=True)
class RunErrorInfo:
    code: str
    summary: str
    llm_notice: str = ""


def sanitize_error_summary(text: str, *, max_chars: int = _MAX_SUMMARY_CHARS) -> str:
    """Redact credentials, headers, host paths, tracebacks, and control chars."""
    cleaned = strip_null_bytes(str(text or ""))
    # Keep only the first line before any traceback block.
    if "Traceback (most recent call last):" in cleaned:
        cleaned = cleaned.split("Traceback (most recent call last):", 1)[0]
    cleaned = " ".join(cleaned.splitlines()).strip()
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1].rstrip() + "…"
    return cleaned


def reason_to_error_code(reason: str) -> str:
    """Map any internal interruption reason onto the user-safe ``run_interrupted`` code.

    Exact operational causes (``process_restart``, ``heartbeat_expired``, etc.)
    remain on ``agent_runs.outcome_reason`` and server logs, not in user messages.
    """
    del reason
    return "run_interrupted"


def _has_http_status(exc: BaseException) -> bool:
    raw = getattr(exc, "status_code", None)
    if isinstance(raw, int) and not isinstance(raw, bool):
        return True
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None) if resp is not None else None
    return isinstance(status, int) and not isinstance(status, bool)


def classify_run_error(
    exc: BaseException | None = None,
    *,
    error_code: str = "",
    summary: str = "",
    interrupt_reason: str = "",
) -> RunErrorInfo:
    """Normalize any run-terminating failure into a platform-agnostic RunErrorInfo.

    Never copies raw ``str(exc)``, Python exception class names, HTTP status codes,
    or internal infrastructure reasons into the persisted message.
    """
    if exc is None:
        code = error_code or reason_to_error_code(interrupt_reason)
        if code in {"process_restart", "heartbeat_expired"}:
            code = "run_interrupted"
        safe = _DEFAULT_SUMMARIES.get(code) or (
            sanitize_error_summary(summary) if summary else _DEFAULT_SUMMARIES["run_interrupted"]
        )
        return RunErrorInfo(code=code, summary=safe, llm_notice=_llm_notice_for(code, safe))

    err_cls = type(exc).__name__
    if error_code:
        code = (
            "run_interrupted"
            if error_code in {"process_restart", "heartbeat_expired"}
            else error_code
        )
    elif isinstance(exc, ContextOverBudgetError):
        code = "context_over_budget"
    elif isinstance(exc, TurnAuthRevokedError):
        code = (
            "project_access_revoked"
            if exc.reason == "project_access_revoked"
            else "account_disabled"
        )
    elif isinstance(exc, ModelAccessError):
        code = str(exc.code or "model_unavailable")
    elif isinstance(exc, NoModelAvailableError):
        code = str(exc.code or "no_model_available")
    elif isinstance(exc, ModelInputModalityUnsupportedError):
        code = str(getattr(exc, "code", "") or "model_input_modality_unsupported")
    elif isinstance(exc, VisionModelUnavailableError):
        code = str(getattr(exc, "code", "") or "vision_model_unavailable")
    elif isinstance(exc, VisionAnalysisFailedError):
        code = str(getattr(exc, "error_code", "") or "vision_analysis_failed")
    elif err_cls in {"LlmApiError", "HTTPStatusError"} or _has_http_status(exc):
        code = "llm_api_error"
    elif isinstance(exc, TimeoutError):
        code = "run_timeout"
    else:
        code = "query_failed"

    default_fallback = (
        _DEFAULT_SUMMARIES["model_unavailable"]
        if isinstance(exc, ModelAccessError)
        else _DEFAULT_SUMMARIES["query_failed"]
    )
    safe = (
        sanitize_error_summary(summary)
        if summary
        else _DEFAULT_SUMMARIES.get(code, default_fallback)
    )
    return RunErrorInfo(code=code, summary=safe, llm_notice=_llm_notice_for(code, safe))


def _llm_notice_for(code: str, safe_summary: str) -> str:
    """Concise, platform-agnostic notice for next-turn LLM context."""
    parts = [f"Previous turn did not complete (code={code})."]
    if safe_summary:
        parts.append(safe_summary)
    parts.append(
        "Prior work before this point may be incomplete. Verify existing files or state "
        "before assuming the previous task finished."
    )
    return " ".join(parts)


def build_run_error_message(
    *,
    session_id: str,
    info: RunErrorInfo,
    message_index: int = 0,
    run_id: str = "",
) -> UnifiedMessage:
    """Build the canonical persisted error UnifiedMessage (never populates data.details)."""
    data: dict[str, Any] = {"error_code": info.code}
    if run_id:
        data["run_id"] = run_id
    content = wrap_system_reminder(f"[Run error: {info.code}]\n{info.llm_notice}")
    return UnifiedMessage(
        session_id=session_id,
        message_type=MessageType.SYSTEM,
        content=content,
        display_content=info.summary,
        display_style=DisplayStyle.ERROR.value,
        is_error=True,
        metadata={"source": RUN_ERROR_SOURCE, "data": data},
        message_index=message_index,
    )


async def persist_run_error(
    store: MessageStore,
    *,
    session_id: str,
    context: MessageContext | None = None,
    exc: BaseException | None = None,
    error_code: str = "",
    summary: str = "",
    run_id: str = "",
    interrupt_reason: str = "",
) -> UnifiedMessage | None:
    """Idempotently persist one canonical run-error message into ``store`` (and ``context``).

    Best-effort: logs and returns ``None`` if storage is unavailable so it never
    masks the caller's original exception or breaks shutdown/startup recovery.
    """
    if not session_id:
        return None
    info = classify_run_error(
        exc,
        error_code=error_code,
        summary=summary,
        interrupt_reason=interrupt_reason,
    )
    try:
        if run_id:
            recent = await store.list_for_session(session_id, limit=5)
            for existing in reversed(recent):
                if (
                    existing.message_type == MessageType.SYSTEM
                    and existing.metadata.get("source") == RUN_ERROR_SOURCE
                ):
                    data = existing.metadata.get("data")
                    if isinstance(data, dict) and data.get("run_id") == run_id:
                        return None
        index = await store.next_index(session_id)
        message = build_run_error_message(
            session_id=session_id,
            info=info,
            message_index=index,
            run_id=run_id,
        )
        await store.append(message)
        if context is not None:
            context.append(message)
        return message
    except Exception:  # noqa: BLE001 — never mask caller exception or crash recovery
        logger.warning(
            "run_error.persist_failed session_id=%s code=%s run_id=%s",
            session_id,
            info.code,
            run_id,
            exc_info=True,
        )
        return None
