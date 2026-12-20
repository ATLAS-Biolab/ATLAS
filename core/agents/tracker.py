"""In-turn async sub-agent lifecycle tracker.

Keeps delegated sub-agents inside the parent's active turn: each ``delegate``
tool call spawns a run and returns immediately, while this tracker watches active
handles and wakes ``IterationLoop`` as soon as any sub-agent completes
(FIRST_COMPLETED + short coalesce window). When the parent turn exits or is
cancelled, ``cancel_all()`` interrupts any still-running sub-agents cleanly.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Any

from core.agents.models import DelegateResult
from core.auth.models import TurnAuthRevokedError
from core.prompts.directives import wrap_system_reminder
from core.runtime.port import RunHandle
from core.tools.base import CancelSignal


@dataclass(frozen=True)
class SubagentCompletion:
    """Normalized outcome of one completed in-turn delegated sub-agent run."""

    run_id: str
    agent_id: str
    session_id: str = ""
    agent_name: str = ""
    status: str = "succeeded"
    output: str = ""
    truncated: bool = False
    full_output_path: str | None = None
    modified_files: tuple[str, ...] = ()
    error: str = ""
    auth_revoked_reason: str | None = None
    auth_revoked_message: str = ""
    resumable: bool = True

    def to_ref(self) -> dict[str, str]:
        ref = {
            "run_id": self.run_id,
            "agent_id": self.agent_id,
            "status": self.status,
        }
        if self.session_id and self.session_id != f"web_sub_{self.run_id}":
            ref["session_id"] = self.session_id
        return ref


class InTurnSubagentTracker:
    """Tracks async sub-agents spawned within a single parent ``QuerySession`` turn."""

    def __init__(self, *, coalesce_seconds: float = 0.15) -> None:
        self._coalesce_seconds = max(0.0, float(coalesce_seconds))
        self._active: dict[str, tuple[RunHandle, asyncio.Task[None], str]] = {}
        self._completed: list[SubagentCompletion] = []
        self._notify = asyncio.Event()

    def register(self, handle: RunHandle, *, agent_name: str = "") -> None:
        """Start watching *handle* in the background until it settles."""
        resolved_name = (
            agent_name.strip()
            or str(getattr(handle, "agent_name", "") or "").strip()
            or handle.agent_id
        )
        watcher = asyncio.create_task(self._watch(handle, resolved_name))
        self._active[handle.run_id] = (handle, watcher, resolved_name)

    async def _watch(self, handle: RunHandle, agent_name: str) -> None:
        completion: SubagentCompletion
        try:
            raw: Any = await handle.await_result()
        except TurnAuthRevokedError as exc:
            completion = SubagentCompletion(
                run_id=handle.run_id,
                agent_id=handle.agent_id,
                session_id=handle.session_id,
                agent_name=agent_name,
                status="failed",
                error=str(exc),
                auth_revoked_reason=exc.reason,
                auth_revoked_message=str(exc),
            )
        except TimeoutError as exc:
            completion = SubagentCompletion(
                run_id=handle.run_id,
                agent_id=handle.agent_id,
                session_id=handle.session_id,
                agent_name=agent_name,
                status="timed_out",
                error=str(exc),
            )
        except asyncio.CancelledError:
            partial = str(getattr(handle, "partial_output", "") or "").strip()
            completion = SubagentCompletion(
                run_id=handle.run_id,
                agent_id=handle.agent_id,
                session_id=handle.session_id,
                agent_name=agent_name,
                status="cancelled",
                output=partial,
            )
        except Exception as exc:
            completion = SubagentCompletion(
                run_id=handle.run_id,
                agent_id=handle.agent_id,
                session_id=handle.session_id,
                agent_name=agent_name,
                status="failed",
                error=str(exc),
            )
        else:
            if isinstance(raw, DelegateResult):
                completion = SubagentCompletion(
                    run_id=raw.run_id or handle.run_id,
                    agent_id=raw.agent_id or handle.agent_id,
                    session_id=raw.session_id or handle.session_id,
                    agent_name=raw.agent_name or agent_name,
                    status=raw.status or "succeeded",
                    output=raw.summary,
                    error=raw.error or "",
                    truncated=raw.truncated,
                    full_output_path=raw.full_output_path,
                    modified_files=raw.modified_files,
                )
            else:
                completion = SubagentCompletion(
                    run_id=handle.run_id,
                    agent_id=handle.agent_id,
                    session_id=handle.session_id,
                    agent_name=agent_name,
                    status="succeeded",
                    output=str(raw or ""),
                )
        finally:
            self._active.pop(handle.run_id, None)
        self._completed.append(completion)
        self._notify.set()

    def has_active(self) -> bool:
        return bool(self._active)

    def has_completed(self) -> bool:
        return bool(self._completed)

    def active_summary(self) -> list[dict[str, str]]:
        return [
            {
                "run_id": run_id,
                "agent_id": handle.agent_id,
                "agent_name": name,
            }
            for run_id, (handle, _watcher, name) in self._active.items()
        ]

    def drain_completed(self) -> list[SubagentCompletion]:
        if not self._completed:
            return []
        drained = list(self._completed)
        self._completed.clear()
        self._notify.clear()
        return drained

    async def wait_next(
        self,
        cancel_signal: CancelSignal | None = None,
        *,
        coalesce_seconds: float | None = None,
    ) -> list[SubagentCompletion]:
        """Suspend until at least one active sub-agent settles or the turn is cancelled."""
        while not self._completed and self._active:
            if cancel_signal is not None and cancel_signal.cancelled:
                return []
            self._notify.clear()
            if self._completed or not self._active:
                break
            if cancel_signal is not None:
                try:
                    await asyncio.wait_for(self._notify.wait(), timeout=0.1)
                except TimeoutError:
                    continue
            else:
                await self._notify.wait()

        if not self._completed:
            return []

        grace = self._coalesce_seconds if coalesce_seconds is None else max(0.0, coalesce_seconds)
        cancelled = cancel_signal is not None and cancel_signal.cancelled
        if grace > 0 and self._active and not cancelled:
            watchers = {watcher for _handle, watcher, _name in self._active.values()}
            if watchers:
                await asyncio.wait(
                    watchers,
                    timeout=grace,
                    return_when=asyncio.ALL_COMPLETED,
                )
        return self.drain_completed()

    async def cancel_all(self) -> None:
        """Interrupt every still-running sub-agent and wait briefly for cleanup."""
        entries = list(self._active.values())
        for handle, _watcher, _name in entries:
            with contextlib.suppress(Exception):
                handle.interrupt("cancelled by parent")
        watchers = [watcher for _handle, watcher, _name in entries]
        if watchers:
            with contextlib.suppress(TimeoutError, asyncio.CancelledError, Exception):
                await asyncio.wait_for(
                    asyncio.gather(*watchers, return_exceptions=True),
                    timeout=5.0,
                )
        self._active.clear()
        self._completed.clear()
        self._notify.clear()

    def format_completion_notice(self, completions: list[SubagentCompletion]) -> str:
        """Format completed sub-agent results and remaining active status for the parent LLM."""
        sections: list[str] = ["[Sub-agent update]"]
        for item in completions:
            sections.append(_format_live_completion_section(item))

        active = self.active_summary()
        if active:
            remaining = ", ".join(f"`{a['agent_id']}` ({a['run_id']})" for a in active)
            sections.append(f"Still running ({len(active)}): {remaining}.")
        else:
            sections.append("All delegated sub-agents in this turn have finished.")
        return wrap_system_reminder("\n\n".join(sections))


def _format_agent_label(item: SubagentCompletion) -> str:
    if not item.agent_name or item.agent_name == item.agent_id:
        return f"{item.agent_id} ({item.run_id})"
    return f"{item.agent_name} [`{item.agent_id}`, {item.run_id}]"


def _format_live_completion_section(item: SubagentCompletion) -> str:
    lines = [f"### {_format_agent_label(item)} — {item.status}"]
    body = (item.output or item.error or "(no output)").strip()
    lines.append(body)
    if item.modified_files:
        lines.append("Modified files: " + ", ".join(item.modified_files))
    if item.truncated and item.full_output_path:
        lines.append(f"Note: summary truncated; full output saved at `{item.full_output_path}`.")
    return "\n".join(lines)


def _sanitize_inline_reason(reason: str, *, max_chars: int = 200) -> str:
    cleaned = " ".join(reason.split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 3].rstrip() + "..."


def _format_reconciled_bullet(item: SubagentCompletion) -> str:
    label = _format_agent_label(item)
    reason = _sanitize_inline_reason(item.error)
    details: list[str] = []
    if item.status == "succeeded":
        details.append("summary missing")
    elif reason and reason.lower() != item.status.lower():
        details.append(reason)
    details.append("resumable" if item.resumable else "not resumable")
    line = f"- {label}: {item.status} ({', '.join(details)})"
    extra: list[str] = []
    if item.modified_files:
        extra.append("  Modified files: " + ", ".join(item.modified_files))
    partial = item.output.strip() if item.status != "succeeded" else ""
    if partial:
        extra.append(f"  Partial output:\n{partial}")
    return "\n".join([line, *extra]) if extra else line


def _format_reconciled_footer(
    completions: list[SubagentCompletion],
    *,
    has_other_running: bool,
) -> str:
    needs_action = [c for c in completions if not (c.status == "succeeded" and c.output.strip())]
    if not has_other_running and not needs_action:
        return "All previous sub-agents have finished."

    lead = (
        "Above sub-agents have stopped; no further updates will arrive for them."
        if has_other_running
        else "No previous sub-agents are running; no further updates will arrive. Do not wait."
    )
    if not needs_action:
        return lead

    has_resumable = any(c.resumable for c in needs_action)
    has_non_resumable = any(not c.resumable for c in needs_action)
    if has_resumable and has_non_resumable:
        guidance = (
            "Act on the user's message — pass `resume_run_id` only for `resumable` runs; "
            "start a fresh `delegate` for `not resumable`."
        )
    elif has_resumable:
        guidance = (
            "Act on the user's message — pass `resume_run_id` or start a fresh `delegate` "
            "if still needed."
        )
    else:
        guidance = (
            "Act on the user's message — do not pass `resume_run_id` for `not resumable` "
            "runs; start a fresh `delegate` if still needed."
        )
    return f"{lead} {guidance}"


def format_reconciled_subagent_notice(
    completions: list[SubagentCompletion],
    *,
    has_other_running: bool = False,
) -> str:
    """Format terminal outcomes reconciled before the next turn after an interrupted turn.

    Uses a compact single-line bullet per interrupted/failed run and one shared footer so
    reconciling many parallel sub-agents consumes minimal context while still explicitly
    ending the background-waiting state and distinguishing resumable vs non-resumable runs.
    """
    blocks: list[str] = ["[Sub-agent update]"]
    bullets: list[str] = []

    def _flush_bullets() -> None:
        if bullets:
            blocks.append("\n".join(bullets))
            bullets.clear()

    for item in completions:
        if item.status == "succeeded" and item.output.strip():
            _flush_bullets()
            lines = [f"### {_format_agent_label(item)} — succeeded", item.output.strip()]
            if item.modified_files:
                lines.append("Modified files: " + ", ".join(item.modified_files))
            if item.truncated:
                lines.append("(recovered summary truncated)")
            blocks.append("\n".join(lines))
        else:
            bullets.append(_format_reconciled_bullet(item))

    _flush_bullets()
    blocks.append(_format_reconciled_footer(completions, has_other_running=has_other_running))
    if len(blocks) >= 2 and blocks[1].startswith("- "):
        head = f"{blocks[0]}\n{blocks[1]}"
        return wrap_system_reminder("\n\n".join([head, *blocks[2:]]))
    return wrap_system_reminder("\n\n".join(blocks))
