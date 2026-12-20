"""Short job-completion notices and the HTTP completion callback."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from core.prompts.directives import wrap_system_reminder

logger = logging.getLogger(__name__)

_DEFAULT_CALLBACK_BASE = "http://127.0.0.1:8000"
_CALLBACK_PATH = "/internal/sandbox-jobs/completed"


def default_callback_url() -> str:
    """URL the sandbox-runner should POST when a detached job ends."""
    base = ""
    try:
        from core.config import load_settings

        base = str(load_settings().container.callback_base_url or "").rstrip("/")
    except Exception:  # noqa: BLE001 — runner/host must still have a fallback
        base = ""
    if not base:
        base = str(os.environ.get("ATLAS_CALLBACK_BASE_URL") or "").rstrip("/")
    if not base:
        base = _DEFAULT_CALLBACK_BASE
    return f"{base}{_CALLBACK_PATH}"


async def post_job_finished(
    *,
    url: str,
    token: str,
    payload: dict[str, Any],
    attempts: int = 3,
) -> None:
    """POST a terminal job payload; retry on transport / HTTP errors."""
    if not url:
        logger.warning("sandbox job callback skipped: empty url job=%s", payload.get("job_id"))
        return
    import httpx

    last_exc: Exception | None = None
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    for attempt in range(1, attempts + 1):
        try:
            async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
                response = await client.post(url, json=payload, headers=headers)
                response.raise_for_status()
            logger.info(
                "sandbox job callback ok job=%s state=%s",
                payload.get("job_id"),
                payload.get("state"),
            )
            return
        except Exception as exc:  # noqa: BLE001 — retried, then surfaced to caller
            last_exc = exc
            logger.warning(
                "sandbox job callback failed attempt=%s/%s job=%s: %s",
                attempt,
                attempts,
                payload.get("job_id"),
                exc,
            )
            if attempt < attempts:
                await asyncio.sleep(0.4 * attempt)
    raise RuntimeError(f"sandbox job callback failed: {last_exc}") from last_exc


def format_job_notification(
    *,
    job_id: str,
    state: str,
    log_path: str = "",
    message: str = "",
    kind: str = "sandbox",
    exit_code: Any = None,
    output_dir: str = "",
    error: str = "",
    sibling_open: int = 0,
    final_wake: bool = False,
) -> str:
    """Status + log / output pointer only — never dump the full stdout into the prompt."""
    lines = [
        "A background job has FINISHED. This is a completion callback, not a new user request.",
        f"Job `{job_id}` ({kind}) state={state}.",
    ]
    if exit_code is not None and str(exit_code) != "":
        lines.append(f"exit_code={exit_code}")
    if output_dir:
        lines.append(f"Output: `{output_dir}`")
    if log_path:
        lines.append(f"Log: `{log_path}`")
    detail = (error or message).strip()
    if detail:
        lines.append(detail)
    if sibling_open > 0:
        lines.append(
            f"Note: {sibling_open} other background job(s) in this session are still running; "
            "you will be notified as they finish."
        )
    if final_wake:
        lines.append(
            "This is the final automatic wake for this turn. Tell the user the job is done "
            "(or failed), summarize current results and remaining work clearly, and do NOT "
            "submit additional background jobs in this turn."
        )
    else:
        lines.append(
            "Tell the user the job is done (or failed). Do not say it has just been started. "
            "Do not sleep or poll. Read the log only if you still need the output, "
            "then continue the user's original task if it is unfinished."
        )
    return wrap_system_reminder("\n".join(lines))


def format_batch_wake_summary(
    *,
    jobs: list[dict[str, Any]],
    batch_id: str = "",
    sibling_open: int = 0,
    fail_fast: bool = False,
    partial_progress: bool = False,
    stragglers: list[dict[str, Any]] | None = None,
    final_wake: bool = False,
) -> str:
    """Compact summary for a multi-job barrier, partial-progress, or drain wake."""
    total = len(jobs)
    counts: dict[str, int] = {}
    for item in jobs:
        st = str(item.get("state") or "unknown")
        counts[st] = counts.get(st, 0) + 1
    summary_parts = [f"{state}={n}" for state, n in sorted(counts.items())]
    open_list = list(stragglers or [])
    still_open = len(open_list) or sibling_open
    if fail_fast and batch_id:
        header = (
            f"Batch `{batch_id}` FAIL-FAST ALERT: the first {total} job(s) failed while "
            f"{still_open} sibling job(s) are still pending/running."
        )
    elif partial_progress and batch_id:
        header = (
            f"Batch `{batch_id}` PARTIAL PROGRESS UPDATE: {total} job(s) finished "
            f"({', '.join(summary_parts)}), while {still_open} straggler job(s) are still open."
        )
    elif partial_progress:
        header = (
            f"PARTIAL PROGRESS UPDATE: {total} background job(s) finished "
            f"({', '.join(summary_parts)}), while {still_open} straggler job(s) are still open."
        )
    elif batch_id:
        header = f"Batch `{batch_id}` has FINISHED ({total} job(s): {', '.join(summary_parts)})."
    else:
        header = f"{total} background job(s) have FINISHED ({', '.join(summary_parts)})."
    lines = [
        "This is a completion callback, not a new user request.",
        header,
    ]
    max_listed = 30
    for item in jobs[:max_listed]:
        jid = str(item.get("job_id") or "")
        st = str(item.get("state") or "unknown")
        out = str(item.get("output_dir") or "").strip()
        err = str(item.get("error") or item.get("message") or "").strip()
        row = f"- `{jid}` state={st}"
        if item.get("exit_code") is not None and str(item.get("exit_code")) != "":
            row += f" exit={item['exit_code']}"
        if out:
            row += f" output=`{out}`"
        if err and st != "completed":
            row += f" ({err[:160]})"
        lines.append(row)
    if total > max_listed:
        lines.append(f"... and {total - max_listed} more job(s) in the same batch.")
    if open_list:
        lines.append("Still-open straggler job(s):")
        for st_item in open_list[:10]:
            sjid = str(st_item.get("job_id") or "")
            sstate = str(st_item.get("state") or "unknown")
            sname = str(st_item.get("job_name") or "").strip()
            label = f" ({sname})" if sname and sname != sjid else ""
            lines.append(f"- `{sjid}`{label} state={sstate}")
        if len(open_list) > 10:
            lines.append(f"... and {len(open_list) - 10} more still-open job(s).")
    if fail_fast:
        lines.append(
            "Inspect the failure log(s) immediately. If this is a systematic script/input error, "
            "cancel the remaining queued jobs with `hpc_cancel` to avoid wasting compute, then "
            "explain the issue to the user."
        )
    elif partial_progress and final_wake:
        lines.append(
            "This is the final automatic wake for this turn. Report the completed results and "
            "the still-open straggler job(s) clearly to the user, and do NOT submit additional "
            "background jobs in this turn."
        )
    elif partial_progress:
        lines.append(
            "Report the completed results to the user now. For still-open straggler job(s), "
            "inspect with `hpc_status` or cancel stuck ones with `hpc_cancel` if needed; "
            "otherwise you will be notified again once they finish. Do not sleep or poll."
        )
    elif final_wake:
        lines.append(
            "This is the final automatic wake for this turn. Summarize all finished results "
            "clearly for the user and do NOT submit additional background jobs in this turn."
        )
    else:
        if sibling_open > 0:
            lines.append(
                f"Note: {sibling_open} other background job(s) in this session are still running; "
                "you will be notified as they finish."
            )
        lines.append(
            "Inspect the outputs/summary metrics, report findings clearly to the user, and "
            "continue the original task if unfinished. Do not sleep or poll."
        )
    return "\n".join(lines)


def format_wake_budget_handoff(
    *,
    jobs: list[dict[str, Any]],
    language: str | None = None,
) -> str:
    """Deterministic assistant handoff when automatic job-wake budget is exhausted."""
    is_en = str(language or "").lower().startswith("en")
    lines: list[str] = [
        (
            "The following background job(s) have finished, and this turn has reached the "
            "automatic continuation limit:"
            if is_en
            else "以下后台作业已完成，当前回合已达到自动续跑上限，已暂停自动唤醒："
        )
    ]
    for item in jobs:
        job_id = str(item.get("job_id") or "")
        state = str(item.get("state") or "unknown")
        output_dir = str(item.get("output_dir") or "").strip()
        log_path = str(item.get("log_path") or "").strip()
        parts = [f"- `{job_id}` ({state})"]
        if output_dir:
            parts.append(f"output: `{output_dir}`" if is_en else f"产物：`{output_dir}`")
        elif log_path:
            parts.append(f"log: `{log_path}`" if is_en else f"日志：`{log_path}`")
        lines.append(" · ".join(parts))
    lines.append(
        'Reply **"Continue"** whenever you want me to inspect these results and proceed.'
        if is_en
        else "请回复 **「继续」**，我将接着汇总结果并推进后续步骤。"
    )
    return "\n".join(lines)
