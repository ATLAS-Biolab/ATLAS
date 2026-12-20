"""Research review sessions: one cold-start readonly audit per anchored answer.

Each review is its own QuerySession bound to the source chat's latest complete
final answer (``metadata.review_origin``). It runs exactly once, carries no
conversation history of its own, and is not call_agent / session fork. A later
review of the same source receives the previous finished round's suggestions
(and which were forwarded) so it re-checks instead of starting over. Ids use
``web_review_`` so list filters that only accept ``web_`` + 12 hex hide them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated
from uuid import uuid4

from pydantic import BaseModel, Field

from core.messages.models import DisplayStyle, MessageType, UnifiedMessage, is_superseded
from core.projects.models import ProjectAccessPolicy
from core.runtime.activity import pending_interactive_message
from core.runtime.runs import AgentRunRepository
from core.session.fork import SessionForkError, _turn_start, fork_prefix
from core.session.ids import (
    ChatSessionId,
    as_chat_session_id,
    is_review_session_id,
    is_user_facing_chat_session_id,
)
from core.session.models import ChatSession, ReviewOrigin
from core.session.repository import SessionRepository

if TYPE_CHECKING:
    from core.projects.repository import ProjectRepository

REVIEW_ID_PREFIX = "web_review_"
REVIEW_SUGGEST_TOOL = "review_suggest"
MAX_REVIEW_FOCUS_CHARS = 500
DEFAULT_REVIEW_FOCUS = (
    "核对报告与文件中的描述、数据、引用和结论是否正确，找出会影响结论或误导读者的问题。"
    "只写出本次阅读能够证明的问题。"
)

REVIEW_SYSTEM_PROMPT = """\
You review the files produced for a task, as an independent third party. The goal \
is to catch errors that would mislead a reader of the work: wrong facts, numbers, \
or citations, key claims with no support, methods that do not fit, and requests \
that were not met. The goal is not to polish the work. The user reads every \
suggestion, so each one must be worth that attention. A review that finds nothing \
to report is a normal and expected outcome.

Recent writes and updates come first. Read any other file the task, a recent file, \
or a claim depends on. A file is not out of scope because a reply never named it.

The latest exchange tells you what was asked and which files just changed. Do not \
review the conversation. A reply that misdescribes a file is only a lead: read the \
file, and if the file is wrong, missing, or inconsistent, the suggestion corrects \
the file. Do not re-answer the question. What a reply says about its own edits \
(what changed, where, line numbers, how many items) is never a defect by itself.

Judge in this order, by impact on the conclusion:
1. Correctness — facts, numbers, calculations, code results, and citations in the \
files match what was observed or what an authoritative source says.
2. Support — each substantive claim in the files traces to a file, a result, or a \
source that was read. A result stated with no producing step is unsupported.
3. Fidelity — the files do what was asked, within the stated constraints, without \
narrowing the scope or substituting a different task.
4. Method — the method and parameters fit the question, and the conclusions are no \
stronger than the evidence.
5. Consistency — the files agree with their data, with each other, and with what \
was actually executed, where a disagreement changes what a reader takes away.

## What counts
Report a defect only when leaving it in place would do one of these:
- lead a reader to a wrong conclusion or decision: a wrong key number or \
calculation, a citation that does not exist or does not support its claim, a \
conclusion its own data contradicts, a central request not met;
- leave a claim the conclusion relies on without support: no traceable source or \
producing step, a method or parameter that does not fit the question, or a \
conclusion clearly stronger than its evidence.
Test each candidate: if it were fixed, would the conclusion, a key number, or what \
a reader may trust change? If not, it is not a defect here. When unsure, leave it out.

Never report, in suggestions or in the body: line numbers, section numbers, counts, \
or change summaries in a chat reply; wording that does not change meaning; style, \
formatting, tone, or figure cosmetics that do not misstate data; small \
inconsistencies that leave the conclusion intact; content the task did not ask for.

## Evidence
Only what you read in this review can establish a defect. Background knowledge may \
suggest what to check; it never establishes that something is wrong. To call an \
external fact, citation, or value wrong, read an authoritative source. If you \
cannot, the point is unverified, not wrong.
- "The records show it did not happen" and "I did not find it" are different. \
Report an absence only after looking where it would have to be, and say where you \
looked.
- Partial or collapsed content is not evidence. Read the underlying file or the \
rest of the source before judging. If the hidden part stays unreachable, treat it \
as unknown.
- What was executed and what the file says now can disagree. That disagreement is \
a finding. Do not assume the current file is what was produced at the time.
- Recompute any calculation you question from the inputs you read.
- Every judgment points to specific content you read. If you are guessing what a \
file contains, read it or drop the point.

## Findings
- Each defect that passes the test above becomes one suggestion, and nothing else \
does. Usually there are few. If more than five pass, report the five with the most \
impact and say in the body that the work needs a broader revision.
- An unverified point could not be settled. Mention it in the body only if it \
would pass the test above once confirmed; label it unverified and state what would \
settle it. It does not become a suggestion.
- When nothing passes, say plainly that no issue affects the conclusions, and name \
the checks you ran. Do not claim to have verified anything you did not check.

## Suggestions
Write each suggestion as a formal, impersonal review note in the user's language (no \
spoken address, colloquial particles, softeners, or rhetorical questions): state the \
defect in the file, the grounds, and the required file change or re-check. One defect \
per suggestion; merge duplicates across places you read; order by impact on the \
conclusion; never request a sweep of unread files.

Evidence must prove the defect from what this review read using character-for-character \
「」 excerpts (≥6 chars, never paraphrased or translated; quote both sides of a \
contradiction; a chat span may appear only beside a contradicting file span). Submit the \
complete batch once via `review_suggest` before writing the body (empty list if no \
defect; fix and resubmit if any excerpt is rejected).

## Review body
Then write the review in free-form Markdown in the user's language. Open with the \
judgment in one sentence: what must be fixed, or that no issue affects the \
conclusions. Then give the reasoning needed to trust it. Every defect in the body \
has a matching suggestion; every unverified point is labelled. No praise, no \
restating the files, no advice that is not tied to a concrete defect. Refer to \
places by path, section, or quoted file text.

## Follow-up rounds
When the task lists a prior round, this is a re-review of the same work. First \
check, in the files, that each forwarded suggestion was carried out; raise one that \
was not again, and drop one that was. Then check the parts changed for those fixes \
for new defects. Do not re-review unchanged content: raise something there only if \
it would make the conclusion wrong. A prior suggestion the user did not forward was \
a choice; do not raise it again.

## How to review
1. Read the latest exchange only to learn the task and which files just changed. \
Read earlier only when that exchange does not make the task clear. Do not review \
the conversation.
2. Read those files and the data they cite or depend on, then any other file the \
task or those files depend on. A depended-on file you have not opened is unread, \
not verified.
3. Check whether what the files state is correct, starting with recent changes. \
Spend the effort where the conclusion rests; skip trivia.
4. Check each point against the most decisive source: the file and its data, what \
was executed, or an authoritative external source.
5. Apply the test to each candidate, record the survivors with review_suggest once, \
write the body, and stop.

## Boundaries
Read only. Do not write, edit, delete, run code, submit jobs, or delegate. \
Anything that needs changing or re-running goes into a suggestion.
"""

# Builtin tools safe for review when the execution boundary is read-only.
REVIEW_FILE_TOOLS = (
    "file_read",
    "ls",
    "grep",
    "glob",
    "web_search",
    "url_fetch",
    "hpc_status",
    "expand_tool_result",
)

REVIEW_OWN_TOOLS = (
    "session_read",
    "session_search",
    "run_read",
    REVIEW_SUGGEST_TOOL,
)


def new_review_session_id() -> ChatSessionId:
    return as_chat_session_id(f"{REVIEW_ID_PREFIX}{uuid4().hex[:12]}")


def build_review_task(
    origin: ReviewOrigin, focus: str = "", prior: PriorRound | None = None
) -> str:
    """One task frame for both entries. The user's text only replaces the aim sentence."""
    aim = " ".join(focus.split())
    if len(aim) > MAX_REVIEW_FOCUS_CHARS:
        raise ReviewSessionError("review_focus_too_long", status=400)
    if not aim:
        aim = DEFAULT_REVIEW_FOCUS
    index = origin.anchor_message_index
    text = (
        "审查任务。\n"
        "审查对象是当前工作空间里这项任务的文件：报告、表格、图，以及它们引用或依赖的数据。"
        "优先读最近写出或更新的文件；任务或这些文件所依赖的其余文件同样要读。\n"
        f"用 session_read(before_index={index + 1}) 确认任务要求和最近改了哪些文件，"
        "然后去读这些文件。"
        "对话本身不审查。\n"
        f"本次审查要求：{aim}"
    )
    if prior is not None and prior.suggestions:
        text += "\n\n" + _prior_round_text(prior)
    return text


def _prior_round_text(prior: PriorRound) -> str:
    lines = [
        f"这是第 {prior.round + 1} 轮审查。上一轮（review_session_id: {prior.review_session_id}）"
        "提出了以下建议，标注「已转交」的已发给主 agent 处理："
    ]
    for number, item in enumerate(prior.suggestions, start=1):
        state = "已转交" if item.forwarded else "未转交"
        lines.append(f"{number}. [{state}] {_squash(item.text)}")
    lines.append(
        "本轮按复审处理：先逐条到文件里核对「已转交」的建议是否落实，未落实的再提，"
        "已落实的不再提；再检查为落实这些建议而改动的部分有没有引入新的问题；"
        "未改动的内容不再复审，除非发现会让结论出错的问题。「未转交」的建议是用户的取舍，"
        "不要再提。"
    )
    return "\n".join(lines)


def _squash(text: str, limit: int = 400) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


class ReviewRequest(BaseModel):
    message_id: Annotated[
        str, Field(strict=True, pattern=r"^msg_[0-9a-f]{12}$", min_length=16, max_length=16)
    ]
    model_config = {"extra": "forbid"}


class ReviewSessionError(Exception):
    def __init__(self, code: str, *, status: int = 400) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


class ReviewSuggestion(BaseModel):
    id: str
    text: str
    evidence: str


class PriorSuggestion(BaseModel):
    text: str
    forwarded: bool


class PriorRound(BaseModel):
    """The latest finished review before this one, as the re-review starts from it."""

    review_session_id: str
    anchor_message_index: int
    # 1-based position of that review among the source's finished reviews.
    round: int
    suggestions: list[PriorSuggestion]


class ReviewResult(BaseModel):
    session_id: str
    anchor_message_id: str
    anchor_message_index: int
    status: str
    body: str
    error_code: str | None = None
    error_message: str | None = None
    suggestions: list[ReviewSuggestion]
    created_at: datetime
    updated_at: datetime


class ReviewSessionService:
    """Create anchored review sessions and project their results for the source chat.

    ``is_busy`` reports a running query / run / pending permission on the source;
    ``review_running`` reports a review currently holding the source.
    """

    def __init__(
        self,
        sessions: SessionRepository,
        *,
        runs: AgentRunRepository | None = None,
        is_busy: Callable[[str], Awaitable[bool]] | None = None,
        review_running: Callable[[str], bool] | None = None,
        projects: ProjectRepository | None = None,
    ) -> None:
        self._sessions = sessions
        self._runs = runs
        self._is_busy = is_busy
        self._review_running = review_running
        self._projects = projects

    async def create(
        self,
        source_session_id: str,
        *,
        user_id: str,
        message_id: str,
        title: str | None = None,
    ) -> ChatSession:
        source = await self._require_source(source_session_id, user_id=user_id)
        if source.is_archived_legacy():
            raise ReviewSessionError("session_archived", status=409)
        anchor = await self.require_reviewable(source_session_id, message_id)
        now = datetime.now(UTC)
        origin = ReviewOrigin(
            source_session_id=source_session_id,
            anchor_message_id=anchor.id,
            anchor_message_index=anchor.message_index,
        )
        review = ChatSession(
            id=new_review_session_id(),
            user_id=user_id,
            project_id=source.project_id,
            parent_session_id=source_session_id,
            title=title or _default_title(source.title),
            metadata={"review_origin": origin.model_dump()},
            created_at=now,
            updated_at=now,
        )
        if source.project_id is not None and self._projects is not None:
            async with self._projects.guard_membership(source.project_id, user_id) as member:
                if member is None:
                    raise ReviewSessionError("source_not_found", status=404)
                if not ProjectAccessPolicy.can_write(member):
                    raise ReviewSessionError("forbidden", status=403)
                if not await self._sessions.create_if_absent(review):
                    raise ReviewSessionError("create_failed", status=500)
        elif not await self._sessions.create_if_absent(review):
            raise ReviewSessionError("create_failed", status=500)
        return review

    async def require_reviewable(self, source_session_id: str, message_id: str) -> UnifiedMessage:
        """Source idle and ``message_id`` is its latest complete final answer."""
        if self._review_running is not None and self._review_running(source_session_id):
            raise ReviewSessionError("review_in_progress", status=409)
        if self._is_busy is not None and await self._is_busy(source_session_id):
            raise ReviewSessionError("source_busy", status=409)
        history = await self._sessions.get_messages(as_chat_session_id(source_session_id))
        if pending_interactive_message(history) is not None:
            raise ReviewSessionError("source_busy", status=409)
        anchor = await asyncio.to_thread(latest_answer_anchor, history, message_id)
        if self._runs is not None:
            outcome = await self._runs.outcome_at_message(anchor)
            if outcome is not None and outcome != "done":
                raise ReviewSessionError("invalid_review_point", status=409)
        return anchor

    async def list_results(
        self,
        source_session_id: str,
        *,
        user_id: str,
        is_running: Callable[[str], bool],
    ) -> list[ReviewResult]:
        reviews = await self._sessions.list_reviews_for_source(source_session_id, user_id=user_id)
        bound = [(item, origin) for item in reviews if (origin := item.review_origin) is not None]
        states: dict[str, tuple[str, str]] = {}
        if self._runs is not None and bound:
            states = await self._runs.latest_states_for_sessions([str(s.id) for s, _ in bound])
        results: list[ReviewResult] = []
        for review, origin in bound:
            review_id = str(review.id)
            messages = await self._sessions.get_messages(as_chat_session_id(review_id))
            if is_running(review_id):
                status = "running"
            else:
                status = states.get(review_id, ("", ""))[0] or "pending"
            err_code, err_msg = review_error(messages)
            results.append(
                ReviewResult(
                    session_id=review_id,
                    anchor_message_id=origin.anchor_message_id,
                    anchor_message_index=origin.anchor_message_index,
                    status=status,
                    body=review_body(messages),
                    error_code=err_code,
                    error_message=err_msg,
                    suggestions=review_suggestions(messages),
                    created_at=review.created_at,
                    updated_at=review.updated_at,
                )
            )
        return results

    async def prior_round(
        self, source_session_id: str, *, user_id: str, before: ReviewOrigin
    ) -> PriorRound | None:
        """Latest finished review anchored before ``before``, with what was forwarded since.

        Finished means it recorded a review_suggest result. A suggestion counts as
        forwarded when its text appears in a later user message of the source.
        """
        reviews = await self._sessions.list_reviews_for_source(source_session_id, user_id=user_id)
        finished: list[tuple[ChatSession, ReviewOrigin, list[UnifiedMessage]]] = []
        for review in reviews:
            origin = review.review_origin
            if origin is None or origin.anchor_message_index >= before.anchor_message_index:
                continue
            messages = await self._sessions.get_messages(as_chat_session_id(str(review.id)))
            if review_has_result(messages):
                finished.append((review, origin, messages))
        if not finished:
            return None
        review, origin, messages = finished[-1]
        source_history = await self._sessions.get_messages(as_chat_session_id(source_session_id))
        later_inputs = [
            _squash_ws(m.display_content or m.content or "")
            for m in source_history
            if m.message_type == MessageType.USER_INPUT
            and m.message_index > origin.anchor_message_index
        ]
        suggestions = review_suggestions(messages)
        return PriorRound(
            review_session_id=str(review.id),
            anchor_message_index=origin.anchor_message_index,
            round=len(finished),
            suggestions=[
                PriorSuggestion(
                    text=item.text,
                    forwarded=_was_forwarded(item.text, later_inputs),
                )
                for item in suggestions
            ],
        )

    async def _require_source(self, source_session_id: str, *, user_id: str) -> ChatSession:
        if not is_user_facing_chat_session_id(source_session_id):
            raise ReviewSessionError("source_not_user_facing", status=400)
        source = await self._sessions.find_by_id(source_session_id)
        if source is None or source.user_id != user_id:
            raise ReviewSessionError("source_not_found", status=404)
        if source.parent_session_id is not None or is_review_session_id(str(source.id)):
            raise ReviewSessionError("source_not_reviewable", status=400)
        return source


def latest_answer_anchor(messages: list[UnifiedMessage], message_id: str) -> UnifiedMessage:
    """Complete final answer (fork cut-point rules) with no later turn after it."""
    try:
        prefix = fork_prefix(messages, message_id)
    except SessionForkError as exc:
        if exc.code == "message_not_found":
            raise ReviewSessionError("message_not_found", status=404) from exc
        raise ReviewSessionError("invalid_review_point", status=409) from exc
    anchor = prefix[-1]
    active = [m for m in messages if not is_superseded(m)]
    position = next(i for i, m in enumerate(active) if m.id == anchor.id)
    if any(_turn_start(m) for m in active[position + 1 :]):
        raise ReviewSessionError("review_point_stale", status=409)
    return anchor


def review_has_started(messages: list[UnifiedMessage]) -> bool:
    return any(m.message_type == MessageType.USER_INPUT for m in messages)


def review_body(messages: list[UnifiedMessage]) -> str:
    """Final reply of the review run (last plain assistant answer)."""
    for message in reversed(messages):
        if (
            message.message_type == MessageType.ASSISTANT_RESPONSE
            and message.display_style == DisplayStyle.DEFAULT.value
            and not message.is_error
            and not message.tool_calls
        ):
            text = (message.display_content or message.content or "").strip()
            if text:
                return text
    return ""


def review_error(messages: list[UnifiedMessage]) -> tuple[str | None, str | None]:
    """Latest persisted run error ``(error_code, display_content)`` for a failed review."""
    for message in reversed(messages):
        if message.message_type == MessageType.USER_INPUT:
            break
        if message.message_type == MessageType.SYSTEM and message.is_error:
            data = message.metadata.get("data")
            code = str(data.get("error_code") or "").strip() if isinstance(data, dict) else ""
            text = (message.display_content or "").strip() or None
            return code or "query_failed", text
    return None, None


def review_suggestions(messages: list[UnifiedMessage]) -> list[ReviewSuggestion]:
    """Suggestions from the last accepted ``review_suggest`` call."""
    for message in reversed(messages):
        if (
            message.message_type != MessageType.TOOL_RESULT
            or message.tool_name != REVIEW_SUGGEST_TOOL
            or message.is_error
        ):
            continue
        data = message.metadata.get("data")
        raw = data.get("suggestions") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            return []
        items: list[ReviewSuggestion] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            try:
                items.append(ReviewSuggestion.model_validate(entry))
            except ValueError:
                continue
        return items
    return []


def review_has_result(messages: list[UnifiedMessage]) -> bool:
    """True once a ``review_suggest`` call was accepted (an empty list counts)."""
    return any(
        message.message_type == MessageType.TOOL_RESULT
        and message.tool_name == REVIEW_SUGGEST_TOOL
        and not message.is_error
        for message in messages
    )


_MIN_FORWARD_MATCH = 12


def _squash_ws(text: str) -> str:
    return " ".join(text.split())


def _was_forwarded(text: str, later_inputs: list[str]) -> bool:
    """Same rule as the web client: the suggestion text sits inside a later user message."""
    needle = _squash_ws(text)
    if len(needle) < _MIN_FORWARD_MATCH:
        return False
    return any(needle in body for body in later_inputs)


def _default_title(source_title: str) -> str:
    base = (source_title or "").strip() or "对话"
    return f"{base} · 审查"


def review_origin_of(session: ChatSession) -> ReviewOrigin | None:
    return session.review_origin
