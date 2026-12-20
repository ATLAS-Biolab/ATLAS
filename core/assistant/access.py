"""What the personal assistant may read and change in the user's projects.

Every call re-checks ownership, membership and project state; nothing is cached.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from core.assistant.turns import (
    TURN_MESSAGE_TYPES,
    Turn,
    TurnPart,
    extract_turns,
    last_question,
    page_text,
)
from core.auth.repository import UserRepository
from core.config.models import AssistantConfig
from core.messages.models import MessageType
from core.projects.creation import ProjectCreateError, create_project
from core.projects.models import (
    Project,
    ProjectAccessPolicy,
    ProjectMember,
    ProjectRole,
    ProjectState,
)
from core.projects.repository import ProjectRepository
from core.runtime.runs import AgentRun, AgentRunRepository
from core.session.ids import is_user_facing_chat_session_id
from core.session.models import ChatSession
from core.session.repository import SessionRepository

ASSISTANT_ACCESS_PORT = "assistant_projects"

# 项目概览里“最后一轮提问”往回看几条输入：记忆快照等 model-only 行和被替换行也是 user_input。
_LAST_QUESTION_LOOKBACK = 16


class AssistantAccessError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ProjectEntry:
    project_id: str
    name: str
    role: ProjectRole
    updated_at: datetime
    session_count: int
    last_session_at: datetime | None


@dataclass(frozen=True)
class MemberEntry:
    user_id: str
    name: str
    role: ProjectRole


@dataclass(frozen=True)
class SessionEntry:
    session_id: str
    title: str
    updated_at: datetime
    running: bool
    last_question: str | None


@dataclass(frozen=True)
class ProjectOverview:
    project_id: str
    name: str
    role: ProjectRole
    created_at: datetime
    updated_at: datetime
    members: list[MemberEntry]
    member_total: int
    sessions: list[SessionEntry]
    session_total: int


@dataclass(frozen=True)
class SessionRef:
    session_id: str
    title: str
    kind: str
    project_id: str | None
    project_name: str | None
    latest_run: AgentRun | None


@dataclass(frozen=True)
class TurnPage:
    session: SessionRef
    turns: list[Turn]
    matched: int
    next_cursor: int | None


@dataclass(frozen=True)
class TurnChunk:
    session: SessionRef
    turn: Turn
    part: TurnPart
    text: str
    offset: int
    next_offset: int | None
    total_chars: int


class AssistantProjectAccess:
    def __init__(
        self,
        *,
        projects: ProjectRepository,
        sessions: SessionRepository,
        users: UserRepository,
        agent_runs: AgentRunRepository,
        is_running: Callable[[str], bool],
        config: AssistantConfig,
    ) -> None:
        self._projects = projects
        self._sessions = sessions
        self._users = users
        self._agent_runs = agent_runs
        self._is_running = is_running
        self.config = config

    async def list_projects(self, user_id: str) -> list[ProjectEntry]:
        memberships = await self._projects.list_memberships(user_id)
        mine: dict[str, list[ChatSession]] = {}
        for session in await self._sessions.list_sessions(user_id):
            if session.project_id is not None:
                mine.setdefault(session.project_id, []).append(session)
        return [
            ProjectEntry(
                project_id=project.id,
                name=project.name,
                role=member.role,
                updated_at=project.updated_at,
                session_count=len(mine.get(project.id, [])),
                last_session_at=max(
                    (item.updated_at for item in mine.get(project.id, [])), default=None
                ),
            )
            for project, member in memberships
        ]

    async def project_overview(self, user_id: str, project_id: str) -> ProjectOverview:
        project, member = await self.require_project(user_id, project_id)
        limit = self.config.overview_list_limit
        members = await self._projects.list_members(project.id)
        sessions = await self._sessions.list_sessions(user_id, project.id, filter_by_project=True)
        return ProjectOverview(
            project_id=project.id,
            name=project.name,
            role=member.role,
            created_at=project.created_at,
            updated_at=project.updated_at,
            members=[await self._member_entry(item) for item in members[:limit]],
            member_total=len(members),
            sessions=[await self._session_entry(item) for item in sessions[:limit]],
            session_total=len(sessions),
        )

    async def list_turns(
        self,
        user_id: str,
        session_id: str | None,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        keywords: Sequence[str] = (),
        cursor: int | None = None,
    ) -> TurnPage:
        """Newest turns first; ``cursor`` is the start index the next page goes below."""
        session, ref = await self._readable_session(user_id, session_id)
        turns = await self._turns(session.id)
        needles = [word.casefold() for word in keywords if word.strip()]
        matched = [
            turn
            for turn in reversed(turns)
            if (since is None or _aware(turn.started_at) >= _aware(since))
            and (until is None or _aware(turn.started_at) < _aware(until))
            and (not needles or _mentions(turn, needles))
        ]
        remaining = [turn for turn in matched if cursor is None or turn.start_index < cursor]
        page = remaining[: self.config.turn_list_limit]
        more = len(remaining) > len(page)
        return TurnPage(
            session=ref,
            turns=page,
            matched=len(matched),
            next_cursor=page[-1].start_index if more and page else None,
        )

    async def read_turn(
        self,
        user_id: str,
        session_id: str | None,
        turn_id: str,
        *,
        part: TurnPart = "answer",
        offset: int = 0,
    ) -> TurnChunk:
        session, ref = await self._readable_session(user_id, session_id)
        turns = await self._turns(session.id)
        turn = next((item for item in turns if item.turn_id == turn_id), None)
        if turn is None:
            raise AssistantAccessError("turn_not_found", f"No turn {turn_id} in {session.id}.")
        text = turn.text(part)
        chunk, next_offset = page_text(text, offset, self.config.turn_read_page_chars)
        return TurnChunk(
            session=ref,
            turn=turn,
            part=part,
            text=chunk,
            offset=max(0, offset),
            next_offset=next_offset,
            total_chars=len(text),
        )

    async def require_project(self, user_id: str, project_id: str) -> tuple[Project, ProjectMember]:
        project = await self._projects.find_by_id(project_id)
        member = await self._projects.get_member(project_id, user_id)
        if project is None or member is None or project.state != ProjectState.ACTIVE:
            raise AssistantAccessError(
                "project_not_accessible",
                f"Project {project_id} does not exist or you are not a member.",
            )
        return project, member

    def is_session_running(self, session_id: str) -> bool:
        return self._is_running(session_id)

    async def create_project(self, user_id: str, name: str, description: str) -> Project:
        try:
            return await create_project(
                self._projects, owner_id=user_id, name=name, description=description
            )
        except ProjectCreateError as exc:
            raise AssistantAccessError("invalid_argument", str(exc)) from exc

    async def require_dispatch_target(
        self, user_id: str, project_id: str, session_id: str | None
    ) -> tuple[Project, ChatSession | None]:
        """Writable project, plus the user's own session in it when one is named."""
        project, member = await self.require_project(user_id, project_id)
        if not ProjectAccessPolicy.can_write(member):
            raise AssistantAccessError(
                "project_read_only", f"Your role in {project.name} cannot start work there."
            )
        if session_id is None:
            return project, None
        session = (
            await self._sessions.find_by_id(session_id)
            if is_user_facing_chat_session_id(session_id)
            else None
        )
        if (
            session is None
            or session.user_id != user_id
            or not session.is_active
            or session.kind != "chat"
            or session.project_id != project.id
        ):
            raise AssistantAccessError(
                "session_not_writable",
                f"{session_id} is not one of your sessions in project {project.name}.",
            )
        return project, session

    async def _readable_session(
        self, user_id: str, session_id: str | None
    ) -> tuple[ChatSession, SessionRef]:
        if session_id is None:
            session = await self._sessions.find_assistant(user_id)
        elif is_user_facing_chat_session_id(session_id):
            session = await self._sessions.find_by_id(session_id)
        else:
            session = None
        # 不存在、他人会话、子代理会话统一同一错误，不泄露会话是否存在。
        if session is None or session.user_id != user_id or not session.is_active:
            raise AssistantAccessError(
                "session_not_readable",
                "Only your assistant thread and your own project sessions can be read.",
            )
        if session.kind == "assistant":
            run = await self._agent_runs.latest_for_session(session.id)
            return session, SessionRef(session.id, session.title, "assistant", None, None, run)
        if session.project_id is None:
            raise AssistantAccessError(
                "session_not_readable",
                "Only your assistant thread and your own project sessions can be read.",
            )
        project, _member = await self.require_project(user_id, session.project_id)
        run = await self._agent_runs.latest_for_session(session.id)
        return session, SessionRef(session.id, session.title, "chat", project.id, project.name, run)

    async def _turns(self, session_id: str) -> list[Turn]:
        rows = await self._sessions.get_messages_of_types(session_id, TURN_MESSAGE_TYPES)
        return extract_turns(rows)

    async def _member_entry(self, member: ProjectMember) -> MemberEntry:
        user = await self._users.find_by_id(member.user_id)
        name = (user.nickname or user.username) if user is not None else member.user_id
        return MemberEntry(user_id=member.user_id, name=name, role=member.role)

    async def _session_entry(self, session: ChatSession) -> SessionEntry:
        inputs = await self._sessions.get_messages_of_types(
            session.id,
            (MessageType.USER_INPUT.value,),
            newest_first=True,
            limit=_LAST_QUESTION_LOOKBACK,
        )
        return SessionEntry(
            session_id=session.id,
            title=session.title,
            updated_at=session.updated_at,
            running=self._is_running(session.id),
            last_question=last_question(inputs),
        )


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _mentions(turn: Turn, needles: list[str]) -> bool:
    haystack = f"{turn.question}\n{turn.answer or ''}".casefold()
    return any(needle in haystack for needle in needles)
